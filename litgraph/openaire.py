"""Bounded, anonymous OpenAIRE lookup for approved article rechecks.

Graph API V3: https://graph.openaire.eu/docs/apis/graph-api/
Only a publication's own open-access instances may advertise another file.
Every request here runs under the isolated worker's HTTPS and rate-limit guard.
"""
from __future__ import annotations

import json
import re
from urllib.parse import urlsplit

import requests

from .providers import normalize_doi, norm_title
from .repository_download import _read_response, https_url
from .scansci_worker import public_url
from .sciencedirect import publisher_host

ENDPOINT="https://api.openaire.eu/graph/v3/research-products"


def _dois(record):
    result=set()
    for key in ("pids","alternateIdentifiers"):
        for item in record.get(key) or []:
            if isinstance(item,dict) and str(item.get("scheme")).lower()=="doi":
                doi=normalize_doi(item.get("value"))
                if doi:
                    result.add(doi)
    return result


def _candidate(raw):
    if not isinstance(raw,str) or not raw.startswith("https://") or not https_url(raw):
        return None
    url=urlsplit(raw)
    if (url.fragment or url.query or not url.hostname or url.hostname in
            {"doi.org","dx.doi.org","api.openaire.eu","api.openalex.org"}):
        return None
    if re.search(r"(?i)(?:^|[./_-])(?:preview|supplement\w*|appendix|abstract|dataset|erratum|cover)(?:[./_-]|$)",url.path):
        return None
    if re.search(r"(?i)\.pdf$|/bitstreams/[a-z0-9-]+/download$",url.path):
        return (0,raw)
    if re.fullmatch(r"(?i)/(?:handle/\d+/\d+|id/eprint/\d+|records?/\d+|items/[a-f0-9-]{36})/?",url.path):
        return (1,raw)
    if url.hostname=="hdl.handle.net" and re.fullmatch(r"/\d+(?:\.\d+)?/[A-Za-z0-9_.-]+",url.path):
        return (1,raw)
    return None


def locations(data,paper):
    doi=normalize_doi(paper.get("doi"))
    title=norm_title(paper.get("title") or "")
    routes=set()
    if not doi or len(title)<16 or not isinstance(data,dict) or not isinstance(data.get("results"),list):
        return []
    for product in data["results"][:5]:
        if (not isinstance(product,dict) or product.get("isRetracted") or product.get("retracted")
                or product.get("type","publication")!="publication" or doi not in _dois(product)):
            continue
        name=product.get("mainTitle") or product.get("title")
        if not isinstance(name,str) or norm_title(name)!=title:
            continue
        for item in product.get("instances") or []:
            if not isinstance(item,dict):
                continue
            rights=item.get("accessRight")
            if (not isinstance(rights,dict) or rights.get("code")!="c_abf2"
                    or str(rights.get("label","OPEN")).casefold() not in {"open","open access"}
                    or re.search(r"(?i)dataset|supplement|preprint|software|protocol|thesis|chapter|book",str(item.get("type")))):
                continue
            ids=_dois(item)
            if (ids and ids!={doi}) or (not ids and _dois(product)!={doi}):
                continue
            for raw in item.get("urls") or []:
                link=_candidate(raw)
                if link:
                    routes.add(link)
    return sorted(routes)


def lookup(paper,output,config,events):
    doi=normalize_doi(paper.get("doi"))
    def failed(error):
        return {"success":False,"error":error,"events":events}
    if not doi or paper.get("_repair") is None:
        return failed("source_outside_allowlist")
    denied=set(config.get("denied_sources") or [])
    seen=set(paper.get("_attempted_pdf_urls") or [])
    def allowed(url):
        return (url not in seen and urlsplit(url).hostname not in denied and
                not (config.get("sciencedirect_public_only") and publisher_host(url)))
    timeout=(6,min(12,config["read_timeout"]))
    with requests.Session() as client:
        client.trust_env=False
        client.max_redirects=4
        try:
            with client.get(ENDPOINT,params={"pid":doi,"pageSize":5},headers={"Accept":"application/json"},
                            stream=True,allow_redirects=False,timeout=timeout) as reply:
                if reply.status_code!=200:
                    return failed("rate_limited" if reply.status_code==429 else "index_unavailable")
                buf=bytearray()
                for part in reply.iter_content(32768):
                    if len(buf)+len(part)>3_000_000:
                        return failed("repository_page_too_large")
                    buf.extend(part)
                data=json.loads(buf)
            links=locations(data,paper)
        except (requests.RequestException,ValueError,TypeError,AttributeError):
            return failed("index_unavailable")
        options=[(kind,link) for kind,link in links if allowed(link)]
        events.append({"repository_lookup":"openaire","matches":len(links),"new_locations":len(options)})
        last_error="not_found"
        for kind,link in options[:2]:
            try:
                for step in range(1+kind):
                    if not allowed(link):
                        break
                    seen.add(link)
                    with client.get(link,stream=True,timeout=timeout) as response:
                        if response.status_code!=200:
                            last_error={401:"access_required",403:"access_required",429:"rate_limited"}.get(
                                response.status_code,"repository_http_error")
                            if last_error in {"access_required","rate_limited"}:
                                return failed(last_error)
                            break
                        if not https_url(response.url) or urlsplit(response.url).hostname in denied:
                            break
                        metadata=_read_response(response,output,config["max_pdf_bytes"])
                        if metadata is None:
                            return {"success":True,"source_url":public_url(response.url),"events":events}
                        if (step or not kind or normalize_doi(metadata.get("doi"))!=doi or
                                norm_title(metadata.get("title",""))!=norm_title(paper["title"])):
                            last_error="repository_pdf_not_listed"
                            break
                        pdf=metadata["urls"]["pdf"]
                        if urlsplit(pdf).hostname!=urlsplit(response.url).hostname or not _candidate(pdf):
                            break
                        link=pdf
            except requests.RequestException:
                last_error="prior_source_blocked" if any(e.get("error")=="prior_source_blocked" for e in events) else "network_error"
            except ValueError as exc:
                if str(exc)=="publisher_verification_required":
                    return failed("publisher_verification_required")
                last_error="repository_pdf_not_listed"
    return failed(last_error)
