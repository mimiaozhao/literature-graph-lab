"""Project-local R12 Sci-Hub-Search integration. No school browser state in this process.

SciHubSearch.search_by_doi is from the supplied EPQA-0.9.0-20261222-R12
vendor/sci-hub-search-skill/sci_hub_search.py (SHA-256 f9d4ff65c66950e3caf14a6a850930f3c30ca4c10c6b8f2e53ea4008b8eed22f).
The mirror list and single-fetch approach come from question_agent/_scihub_bridge.py.
Use a bounded HTTPS transport instead of loading the package's vendored site directory.
"""
from __future__ import annotations

import ipaddress
import json
import re
import socket
import sys
import time
from pathlib import Path
from typing import Any, Dict
from urllib.parse import quote, urljoin, urlsplit, urlunsplit

import requests
from bs4 import BeautifulSoup

from .providers import normalize_doi, norm_title

MIRRORS = ["sci-hub.ee","sci-hub.ru","sci-hub.st","sci-hub.se","sci-hub.bz","sci-hub.al","sci-hub.mk","sci-hub.vg"]
PDF_HOSTS = ('sci.bban.top',)
MAX_HTML = 2 * 1024 * 1024
MAX_PDF = 100 * 1024 * 1024
CHALLENGE = re.compile(r'captcha|are you (?:a )?robot|verify (?:that )?you are human|'
                       r'checking your browser|проверка на робота|вы робот|机器人|人机验证|验证码',re.I)


class RetrievalError(Exception):
    """A stable code, safe to include in a receipt."""


def check_url(url, *, metadata=False, allow_fake=False):
    """Allow only the configured service origins, including on every redirect."""
    try:
        u = urlsplit(url)
        host = u.hostname or ''
        allowed = host == 'api.crossref.org' if metadata else (
            host in PDF_HOSTS or any(host == m or host.endswith('.'+m) for m in MIRRORS))
        if (not allowed or u.scheme != 'https' or u.username is not None or u.password is not None
                or u.port not in (None, 443) or '\\' in url or any(ord(c)<32 for c in url)):
            raise RetrievalError('destination_rejected')
    except (ValueError, TypeError):
        raise RetrievalError('destination_rejected') from None
    try:
        endpoints = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except OSError:
        raise RetrievalError('dns_unavailable') from None
    if not endpoints:
        raise RetrievalError('dns_unavailable')
    for endpoint in endpoints:
        ip = ipaddress.ip_address(endpoint[4][0])
        if not (ip.is_global and not ip.is_multicast or
                allow_fake and ip.version == 4 and ip in ipaddress.ip_network('198.18.0.0/15')):
            raise RetrievalError('non_public_destination')
    return urlunsplit((u.scheme,u.netloc,u.path,u.query,''))


class Transport:
    def __init__(self, timeout, allow_fake=False, session=None):
        self.session = session or requests.Session()
        self.session.trust_env = False
        self.deadline = time.monotonic() + timeout
        self.allow_fake = allow_fake
        self.events = []
        self.pdf = None
        self.error = ''

    def remaining(self):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise RetrievalError('timeout')
        return remaining

    def get(self, url, *, metadata=False):
        for _ in range(5):
            url = check_url(url, metadata=metadata, allow_fake=self.allow_fake)
            self.session.cookies.clear()
            left = self.remaining()
            try:
                with self.session.get(url, stream=True, timeout=(min(left, 4),min(left, 10)),
                                      verify=True, allow_redirects=False) as r:
                    if r.status_code in (301,302,303,307,308) and r.headers.get('Location'):
                        url = urljoin(url, r.headers['Location'])
                        continue
                    if r.status_code != 200:
                        raise RetrievalError({404:'not_found',429:'rate_limited',403:'access_required'}.get(
                            r.status_code, 'http_error'))
                    data = bytearray()
                    for piece in r.iter_content(chunk_size=65536):
                        self.remaining()
                        data.extend(piece)
                        limit = MAX_PDF if not metadata and data.startswith(b'%PDF-') else MAX_HTML
                        if len(data)>limit:
                            raise RetrievalError('file_too_large')
                    return url, bytes(data)
            except requests.Timeout:
                raise RetrievalError('timeout') from None
            except requests.exceptions.SSLError:
                raise RetrievalError('tls_error') from None
            except requests.RequestException:
                raise RetrievalError('network_error') from None
        raise RetrievalError('redirect_limit')

    def from_title(self, title, year):
        # R12 uses Crossref when the DOI is absent. Do not trust the first fuzzy match.
        if not title or len(title)>700 or not norm_title(title):
            raise RetrievalError('doi_required_for_verified_download')
        _, raw = self.get('https://api.crossref.org/works?query.title='+quote(title,safe='')+'&rows=5',metadata=True)
        try:
            candidates=set()
            for item in json.loads(raw)['message']['items']:
                names=item.get('title') or []
                if not names or norm_title(names[0])!=norm_title(title):continue
                date=(item.get('issued') or {}).get('date-parts') or [[]]
                if year and date[0] and str(date[0][0])!=str(year):continue
                doi=normalize_doi(item.get('DOI'))
                if doi:candidates.add(doi)
        except (ValueError,KeyError,IndexError,AttributeError,TypeError):
            raise RetrievalError('metadata_unavailable') from None
        if len(candidates)!=1:raise RetrievalError('title_not_unique')
        return candidates.pop()

    def fetch(self, identifier):
        doi=normalize_doi(identifier)
        if not doi:raise RetrievalError('doi_required_for_verified_download')
        # Start with the two direct HTTPS entry points. The first R12 host
        # currently redirects its landing page and may require authentication.
        for mirror in ("sci-hub.ru", "sci-hub.st", "sci-hub.ee"):
            self.remaining()
            try:
                url, data = self.get('https://'+mirror+'/'+quote(doi, safe='/'))
                if not data.startswith(b'%PDF-'):
                    doc=BeautifulSoup(data,'html.parser')
                    title=doc.title.get_text(' ',strip=True) if doc.title else ''
                    if CHALLENGE.search(title) or doc.select_one(
                            'input[name*="captcha"], img[src*="captcha"], .g-recaptcha, .h-captcha, #challenge-form'):
                        raise RetrievalError('captcha')
                    candidates=[node.get('src') or node.get('data') for node in doc.select(
                        'iframe[src],embed[src],object[data]')]
                    candidates=[v.strip() for v in candidates if isinstance(v,str) and v.strip()]
                    if not candidates:
                        raise RetrievalError('captcha' if CHALLENGE.search(doc.get_text(' ',strip=True)[:400]) else 'not_found')
                    target=next((v for v in candidates if '.pdf' in v.lower()),candidates[0])
                    url,data=self.get(urljoin(url,target))
                    if not data.startswith(b'%PDF-'):raise RetrievalError('not_pdf')
                self.pdf=data
                self.events.append({'mirror':mirror,'status':'downloaded'})
                # Persist only the lookup address, not signed file URLs.
                return {'url':'https://'+mirror+'/'+quote(doi,safe='/')}
            except RetrievalError as e:
                self.error=str(e)
                self.events.append({'mirror':mirror,'error':self.error})
                if self.error in ('captcha','rate_limited','access_required','file_too_large',
                                  'destination_rejected','non_public_destination'):break
        raise RetrievalError(self.error or 'not_found')


class SciHubSearch:
    def __init__(self, transport):
        self.sh=transport

    def search_by_doi(self, doi: str) -> Dict[str, Any]:
        """
        通过 DOI 在 Sci-Hub 上搜索论文

        Args:
            doi: Digital Object Identifier

        Returns:
            论文信息字典
        """
        try:
            result = self.sh.fetch(doi)
            return {
                'doi': doi,
                'pdf_url': result['url'],
                'status': 'success',
                'title': result.get('title', ''),
                'author': result.get('author', ''),
                'year': result.get('year', '')
            }
        except Exception as e:
            return {
                'doi': doi,
                'status': 'not_found',
                'error': str(e)
            }


def retrieve(job, session=None):
    transport=Transport(float(job['timeout']),job.get('allow_fake_ip_dns') is True,session=session)
    result={'success':False,'events':transport.events,'query_type':'doi' if job.get('doi') else 'title'}
    try:
        doi=normalize_doi(job['doi']) if job.get('doi') else transport.from_title(job.get('title',''),job.get('year'))
        found=SciHubSearch(transport).search_by_doi(doi)
        if found['status']!='success' or not transport.pdf:
            code=transport.error or 'not_found'
            if code=='captcha' and transport.events:
                origin=transport.events[-1]['mirror']
                result.update(source_url='https://'+origin+'/'+quote(doi,safe='/'))
            return {**result,'error':code}
        with Path(job['output_path']).open('xb') as stream:
            stream.write(transport.pdf)
        return {**result,'success':True,'resolved_doi':doi,'source_url':found['pdf_url']}
    except RetrievalError as exc:
        return {**result,'error':str(exc)}
    except OSError:
        return {**result,'error':'local_write_failed'}
    finally:
        transport.session.close()


if __name__=='__main__':
    try:
        answer=retrieve(json.load(sys.stdin))
    except Exception:
        answer={'success':False,'error':'worker_error'}
    print(json.dumps(answer,ensure_ascii=True))
