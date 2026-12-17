"""Explicit verification of a local copy against the independently deposited file."""
import hashlib
import json
import re
from urllib.parse import quote, urljoin, urlsplit

import requests

from .providers import extract_pdf_metadata, normalize_doi, norm_title
from .scansci_worker import public_url, validate_public_url


def _read(url, *, digest=False, allow_fake=False):
    for _ in range(6):
        validate_public_url(url, allow_fake_ip_dns=allow_fake)
        with requests.get(url, stream=True, allow_redirects=False, timeout=(6, 16)) as r:
            if r.is_redirect:
                url = urljoin(url, r.headers['Location'])
                continue
            r.raise_for_status()
            result = hashlib.sha256() if digest else bytearray()
            size = 0
            for block in r.iter_content(65536):
                size += len(block)
                if size > (150_000_000 if digest else 5_000_000):
                    raise ValueError('REPOSITORY_RESPONSE_TOO_LARGE')
                if digest:
                    result.update(block)
                else:
                    result.extend(block)
            return result.hexdigest() if digest else json.loads(result)
    raise ValueError('REPOSITORY_REDIRECT_LIMIT')


def verify_repository_copy(path, paper, check, *, allow_fake=False, prior_receipts=()):
    if check.get('error') != 'doi_not_found_in_front_matter':
        return None
    doi = normalize_doi(paper.get('doi'))
    if not doi or paper.get('type') == 'component':
        return None
    info = extract_pdf_metadata(path)
    title = norm_title(paper.get('title',''))
    front = norm_title(re.sub(r'(?<=\w)-\s*\n\s*(?=\w)', '', info['front_text']))
    if len(title)<16 or title not in front or info.get('doi_candidates') or info.get('publication_dois'):
        return None
    oa_url = 'https://api.openalex.org/works/https://doi.org/' + quote(doi, safe='/')
    oa = _read(oa_url, allow_fake=allow_fake)
    exact_catalog = normalize_doi(oa.get('doi')) == doi and norm_title(oa.get('title') or '') == title
    candidates = []
    osti_ids = set()
    for loc in oa.get('locations', []) if exact_catalog else ():
        landing = loc.get('landing_page_url') or ''
        bound = re.fullmatch(r'https?://www\.osti\.gov/(?:biblio|pages/biblio)/(\d+)/?', landing)
        if bound:
            osti_ids.add(bound[1])
        url = loc.get('pdf_url') or ''
        if (loc.get('is_oa') and (loc.get('source') or {}).get('type') == 'repository'
                and urlsplit(url).hostname in {'pure.hud.ac.uk','infoscience.epfl.ch','riubu.ubu.es','eprints.soton.ac.uk'}):
            candidates.append((url, loc.get('landing_page_url') or oa_url, 'institutional_repository'))
    # OSTI's own record binds the registered article directly to its deposited manuscript.
    if not candidates:
        records = []
        for identifier in sorted(osti_ids):
            records.extend(_read('https://www.osti.gov/api/v1/records/'+identifier, allow_fake=allow_fake))
        if not records:
            records = _read('https://www.osti.gov/api/v1/records?doi='+quote(doi, safe=''), allow_fake=allow_fake)
        for row in records if isinstance(records,list) else ():
            if normalize_doi(row.get('doi')) != doi or norm_title(row.get('title','')) != title:
                continue
            for link in row.get('links',[]):
                url = link.get('href','')
                if link.get('rel')=='fulltext' and re.fullmatch(r'https://www\.osti\.gov/servlets/purl/\d+', url):
                    candidates.append((url, 'https://www.osti.gov/biblio/'+str(row['osti_id']), 'osti_deposit'))
    for url, landing, kind in candidates:
        receipt = next((r for r in prior_receipts if r.get('sha256') == check['sha256']
                        and r.get('paper_id') == paper.get('id') and r.get('source_url') == url
                        and r.get('provider') in {'scansci-pdf:openalex_oa','scansci-pdf:direct_url'}
                        and any(e.get('url') == url and e.get('status_code') == 200 and
                                (e.get('content_type') or '').lower().startswith('application/pdf')
                                for a in r.get('attempts',[]) for e in a.get('events',[]))), None)
        if receipt or _read(url, digest=True, allow_fake=allow_fake) == check['sha256']:
            return {'kind':kind, 'doi':doi, 'catalog':oa_url if kind!='osti_deposit' else
                    'https://www.osti.gov/api/v1/records/'+landing.rsplit('/',1)[-1], 'record':public_url(landing),
                    'source_url':public_url(url), 'verified_sha256':check['sha256'],
                    'download_receipt':receipt['id'] if receipt else None,
                    'version_note':'Repository copy; publication layout/version is not inferred.'}
    return None
