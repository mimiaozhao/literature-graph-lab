"""Look for the selected title in prior, explicitly versioned arXiv records.

Only for a preprint DOI for which a downloaded, stamped later version has a
different title. No inferred PDF path and no substitution for a journal DOI.
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path
from urllib.parse import urljoin

from bs4 import BeautifulSoup
import requests

from .providers import extract_pdf_metadata, normalize_doi, norm_title
from .repository_download import _author, _publisher_gate
from .open_version import _norm


def target(paper):
    doi=normalize_doi(paper.get("doi"))
    match=re.fullmatch(r"10\.48550/arxiv\.(\d{4}\.\d{4,5})",doi)
    if not match:
        return ""
    aid=match[1]
    link=(paper.get("urls") or {}).get("pdf") or ""
    return aid if link in {"https://arxiv.org/pdf/"+aid,"https://arxiv.org/pdf/"+aid+".pdf"} else ""


def prior_version(paper,folder,prior):
    aid=target(paper)
    if not aid:
        return None
    url=paper["urls"]["pdf"]
    stage=Path(folder).resolve()/".unverified"
    for row in prior:
        if (row.get("paper_id")!=paper.get("id") or row.get("status")!="identity_mismatch"
                or row.get("error")!="title_mismatch" or row.get("source_url")!=url
                or not row.get("path") or row.get("provider") not in {"scansci-pdf:direct_url","scansci-pdf:openalex_oa"}):
            continue
        if not any(e.get("url")==url and e.get("status_code")==200 and e.get("content_type")=="application/pdf"
                   for a in row.get("attempts",[]) if a.get("provider")==row.get("provider") for e in a.get("events",[])):
            continue
        try:
            source=Path(row["path"]).resolve(strict=True)
            if source.parent!=stage or source.suffix.casefold()!=".pdf":
                continue
            with source.open("rb") as stream:
                if hashlib.file_digest(stream,"sha256").hexdigest()!=row.get("sha256"):
                    continue
            m=extract_pdf_metadata(source)
        except (ValueError,OSError,RuntimeError):
            continue
        stamps=m.get("arxiv_stamps") or []
        if (m.get("doi_candidates") or m.get("publication_dois") or len(stamps)!=1
                or stamps[0].get("arxiv_id")!=aid):
            continue
        version=stamps[0].get("version")
        if type(version) is int and 1<version<=999:
            return version
    return None


def declared_file(html,url,paper,version):
    aid=target(paper)
    if not aid or url!=f"https://arxiv.org/abs/{aid}v{version}":
        return ""
    soup=BeautifulSoup(html,"html.parser")
    if _publisher_gate(soup) or soup.select_one(".withdrawn,.withdrawal"):
        return ""
    def fields(name):
        return [tag["content"] for tag in soup.select(f'meta[name="{name}" i][content]')]
    titles=fields("citation_title")
    if len(titles)!=1 or norm_title(titles[0])!=norm_title(paper["title"]):
        return ""
    if any(v.strip() not in {aid,f"{aid}v{version}"} for v in fields("citation_arxiv_id")):
        return ""
    authors={_norm(_author(v)) for v in fields("citation_author")}
    expected={_norm(_author(v)) for v in paper.get("authors") or []}
    matches=[v for v in authors & expected if len(v.split())>=2 and len(v.split()[0])>=2]
    if len(matches)<2:
        return ""
    candidates=fields("citation_pdf_url")+[a["href"] for a in soup.select("a.download-pdf[href],a[href][title='Download PDF' i]")]
    permitted=f"https://arxiv.org/pdf/{aid}v{version}"
    for href in candidates:
        link=urljoin(url,href)
        if link in {permitted,permitted+".pdf"}:
            return link
    return ""


def earlier(paper,output,config,events):
    from .public_pdf import download_public
    from .downloads import validate_pdf
    aid=target(paper)
    previous=(paper.get("_repair") or {}).get("replaced_version")
    def fail(code):
        return {"success":False,"error":code,"events":events}
    if not aid or type(previous) is not int or not 1<previous<=999:
        return fail("source_outside_allowlist")
    with requests.Session() as client:
        client.trust_env=False
        for version in dict.fromkeys([previous-1,1]):
            record=f"https://arxiv.org/abs/{aid}v{version}"
            events.append({"repository_lookup":"arxiv_previous_version","version":version})
            try:
                with client.get(record,stream=True,allow_redirects=False,timeout=(8,config["read_timeout"])) as response:
                    if response.status_code!=200:
                        return fail({401:"access_required",403:"access_required",429:"rate_limited"}.get(
                            response.status_code,"repository_http_error"))
                    if response.url!=record or "html" not in response.headers.get("Content-Type","").casefold():
                        return fail("repository_record_mismatch")
                    buf=bytearray()
                    for part in response.iter_content(16384):
                        if len(part)+len(buf)>1_500_000:
                            return fail("repository_page_too_large")
                        buf.extend(part)
                    html=bytes(buf)
                    if _publisher_gate(BeautifulSoup(html,"html.parser")):
                        return fail("publisher_verification_required")
                    link=declared_file(html,record,paper,version)
                if not link:
                    continue
                result=download_public(link,output,paper,config,events)
                if not result.get("success"):
                    return fail(result.get("error_type","not_found"))
                proof=validate_pdf(output,paper,source_url=link)
                checked=proof.get("identity_evidence") or {}
                if (not proof.get("valid") or checked.get("arxiv_id")!=aid or checked.get("version")!=version):
                    output.unlink(missing_ok=True)
                    return fail("repository_record_mismatch")
                return {"success":True,"source_url":link,"events":events}
            except requests.RequestException:
                return fail("network_error")
    return fail("arxiv_edition_not_found")
