"""Official OSTI report metadata. Never infer a file link from a report title.

The id route returns only bibliographic data: https://www.osti.gov/api/v1/docs
"""
from __future__ import annotations

import json
import re
from datetime import date
import requests

from .providers import normalize_doi, norm_title, extract_pdf_metadata
from .archive_check import receipt_url
from .open_version import _norm, _author_lines
from .repository_download import _author


def identity(paper):
    doi=normalize_doi(paper.get("doi"))
    match=re.fullmatch(r"10\.2172/([1-9]\d{2,12})",doi)
    if not match or paper.get("type")!="report":
        return ""
    number=match[1]
    return number if (paper.get("urls") or {}).get("pdf")=="https://www.osti.gov/servlets/purl/"+number else ""


def metadata(paper,config,events):
    number=identity(paper)
    def fail(code):
        return {"success":False,"error":code,"events":events}
    if not number or not (paper.get("_repair") or {}).get("historical"):
        return fail("source_outside_allowlist")
    url="https://www.osti.gov/api/v1/records/"+number
    with requests.Session() as session:
        session.trust_env=False
        try:
            with session.get(url,stream=True,allow_redirects=False,headers={"Accept":"application/json"},
                             timeout=(6,min(12,config.get("read_timeout",10)))) as response:
                if response.status_code!=200 or "json" not in response.headers.get("Content-Type","").lower():
                    return fail("rate_limited" if response.status_code==429 else "index_unavailable")
                data=bytearray()
                for block in response.iter_content(16384):
                    if len(data)+len(block)>600000:
                        return fail("repository_page_too_large")
                    data.extend(block)
                rows=json.loads(data)
        except (ValueError,requests.RequestException):
            return fail("index_unavailable")
    rows=[rows] if isinstance(rows,dict) else rows
    if not isinstance(rows,list) or len(rows)!=1 or not isinstance(rows[0],dict):
        return fail("repository_record_mismatch")
    row=rows[0]
    if (str(row.get("osti_id"))!=number or normalize_doi(row.get("doi"))!=normalize_doi(paper.get("doi"))
            or row.get("withdrawn") or row.get("retracted")
            or not isinstance(row.get("title"),str) or not isinstance(row.get("authors"),list)
            or not isinstance(row.get("links"),list)):
        return fail("repository_record_mismatch")
    record={k:row.get(k) for k in ("osti_id","title","publication_date","doi","report_number","product_type")}
    record["authors"]=[a[:260] for a in row["authors"][:32] if isinstance(a,str)]
    links=[l["href"] for l in row["links"] if isinstance(l,dict) and l.get("rel")=="fulltext" and l.get("href")]
    if paper["urls"]["pdf"] not in links:
        return fail("repository_pdf_not_listed")
    record["pdf"]=paper["urls"]["pdf"]
    return {"success":True,"publication":record,"events":events}


def _named(authors,issued,front):
    visible=" "+_norm(front[:2000])+" "
    for entry in authors[:16]:
        name=_norm(_author(entry))
        words=name.split()
        if len(words)<2 or len(words[0])<2 or len(words[-1])<3:
            continue
        if " "+name+" " not in visible:
            continue
        for original in issued:
            if not isinstance(original,str):
                continue
            raw=re.split(r"\s*[\[(]",original,1)[0]
            tokens=_norm(_author(raw)).split()
            if not tokens:
                continue
            if name==" ".join(tokens) or (len(tokens)>=2 and tokens[-1]==words[-1]
                                        and tokens[0] in {words[0],words[0][0]}):
                return True
    return False


def _institutional_cover(paper,record,front):
    """Some laboratory manuals credit the team on the cover and individuals in the index."""
    expected={_norm(_author(a)) for a in (paper.get("authors") or [])[:20]}
    confirmed=set()
    page=" "+_norm(front)+" "
    for entry in record.get("authors") or []:
        pair=re.fullmatch(r"([^\[]+)\s*\[([^\]]+)\]",entry)
        if not pair:
            continue
        name=_norm(_author(pair[1].strip()))
        institution=_norm(re.split(r"[,(]",pair[2],1)[0])
        if (len(institution)>=16 and len(institution.split())>=3 and " "+institution+" " in page
                and name in expected and len(name.split())>=2):
            confirmed.add(name)
    try:
        recorded=date.fromisoformat(str(record["publication_date"])[:10])
    except (ValueError,KeyError):
        return False
    month="January February March April May June July August September October November December".split()[recorded.month-1]
    return len(confirmed)>=2 and f" {month.lower()} {recorded.day} {recorded.year} " in page


def publication_for(lab,paper,prior,plan):
    """Only the historical download job can request this read-only lookup."""
    if not (plan or {}).get("historical") or (plan or {}).get("local_only") or not identity(paper):
        return (plan or {}).get("publication")
    if "www.osti.gov" in plan.get("blocked_hosts",[]) or not any(
            receipt_url(row)==paper["urls"]["pdf"] and row.get("paper_id")==paper["id"] for row in prior):
        return None
    permitted=lab.downloader.settings.get("sources")
    if permitted is not None and "direct_url" not in permitted:
        return None
    req={**paper,"_repair":{"historical":True}}
    item=lab.downloader._worker(req,"osti_metadata",lab.state/"scansci"/"metadata-only",timeout_override=18)
    return item.get("publication") if item.get("success") else None


def verify(path,paper,record,row,check):
    number=identity(paper)
    if (not number or not isinstance(record,dict) or str(record.get("osti_id"))!=number
            or normalize_doi(record.get("doi"))!=normalize_doi(paper["doi"])
            or row.get("paper_id")!=paper.get("id") or row.get("sha256")!=check.get("sha256")
            or not check.get("sha256") or check.get("error")!="doi_not_found_in_front_matter"
            or check.get("page_count",0)<2 or not paper.get("year") or
            receipt_url(row)!=paper["urls"]["pdf"] or record.get("pdf")!=paper["urls"]["pdf"]
            or not str(record.get("publication_date","")).startswith(str(paper["year"])+"-")):
        return None
    title=norm_title(paper.get("title") or "")
    if len(title)<30 or title!=norm_title(record.get("title") or ""):
        return None
    info=extract_pdf_metadata(path)
    if info.get("doi_candidates") or info.get("publication_dois") or info.get("arxiv_stamps"):
        return None
    front=_author_lines(path,sort=True)
    if (len(front.strip())<100 or re.search(r"(?i)\b10\.\d{4,9}/|withdrawn report|abstracts only",front)
            or str(paper["year"]) not in front):
        return None
    printed=norm_title(front)
    exact=title in printed
    report=str(record.get("report_number") or "")
    serial=norm_title(report)
    named=_named(paper.get("authors") or [],record.get("authors") or [],front)
    if not named and not _institutional_cover(paper,record,front):
        return None
    # Some technical manuals use a different subtitle on the cover.
    # The same explicit report number and versioned series must then occur.
    if not exact or not named:
        edition=re.match(r"(.{10,65}?\b\d+\s+\d+)\b",title)
        if (not edition or " "+edition[1]+" " not in " "+printed+" " or len(serial)<10
                or " "+serial+" " not in " "+printed[:360]+" "
                or not re.search(r"\d{4}",report) or not re.search(r"[a-zA-Z]",report)):
            return None
    proof={"kind":"osti_report","doi":normalize_doi(paper["doi"]),"record":"https://www.osti.gov/biblio/"+number,
           "osti_id":number,"report_number":report[:120],"source_url":record["pdf"],"pages":[1],
           "download_receipt":row["id"],"verified_sha256":check["sha256"],"exact_cover_title":exact,
           "version_note":"OSTI 技术报告，已核对官方 DOI、文件回执、作者或机构及出版日期。"+
               ("" if exact else "封面副标题与题录不同，已核对报告编号和系列版次。")}
    return {**check,"valid":True,"error":"","identity_status":"verified","identity_evidence":proof}
