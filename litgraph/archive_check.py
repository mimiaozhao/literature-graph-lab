"""Verify an earlier library acquisition without trusting a file name or user URL."""
from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import urlsplit

from .providers import extract_pdf_metadata, normalize_doi, norm_title
from .open_version import _work_bound, _authors, _author_lines, _norm, _printed_byline
from .repository_download import https_url, _author, repository_urls
from .scansci_worker import public_url

ALLOWED={"scansci-pdf:direct_url","scansci-pdf:openalex_oa","scansci-pdf:indexed_open_copy"}


def repository_receipt(paper,row):
    """Recover an approved record-to-PDF chain from the original guarded transaction."""
    if (row.get("provider")!="repository" or row.get("paper_id")!=paper.get("id")
            or normalize_doi(paper.get("doi") or (paper.get("ids") or {}).get("doi"))
            or row.get("status") not in {"identity_unverified","identity_mismatch"}):
        return None
    link=row.get("source_url") or ""
    if not link or https_url(link)!=link:
        return None
    records={public_url(url) for url in repository_urls(paper)}
    for attempt in row.get("attempts") or []:
        if attempt.get("provider")!="repository" or attempt.get("source_url")!=link:
            continue
        events=attempt.get("events") or []
        ok=[e for e in events if e.get("status_code")==200]
        if row.get("path") and row.get("record_url")==link and link in records:
            try:
                length=Path(row["path"]).stat().st_size
            except (OSError,ValueError):
                length=0
            joined=any(e.get("repository_lookup")=="repository_resume" and
                       e.get("total")==length and type(e.get("offset")) is int and 0<e["offset"]<length
                       for e in events)
            if joined:
                ok.extend(e for e in events if e.get("status_code")==206 and e.get("url")==link)
        if not any(e.get("url")==link and (e.get("content_type") or "").lower()=="application/pdf" for e in ok):
            continue
        matched=records.intersection(e.get("url") for e in ok)
        if row.get("record_url"):
            matched.intersection_update([row["record_url"]])
        if len(matched)==1:
            return {"record_url":matched.pop(),"source_url":link}
    return None


def receipt_url(row):
    link=row.get("source_url")
    if (not link or row.get("provider") not in ALLOWED or https_url(link)!=link or urlsplit(link).query
            or row.get("status")!="identity_unverified" or not row.get("id") or not row.get("sha256")):
        return ""
    for a in row.get("attempts") or []:
        if a.get("provider")!=row["provider"]:
            continue
        for event in a.get("events") or []:
            if (event.get("url")==link and event.get("status_code")==200
                    and (event.get("content_type") or "").split(";")[0].strip().lower()=="application/pdf"):
                return link
    return ""


def _solo_deposit(paper,catalog,aid,byline):
    """A single-author exception only for a DOI naming this exact repository deposit."""
    names=paper.get("authors") or []
    authors=catalog.get("authorships") or []
    if (len(names)!=1 or len(authors)!=1 or normalize_doi(paper.get("doi"))!="10.48550/arxiv."+aid
            or paper.get("year")!=2000+int(aid[:2])):
        return False
    raw=_norm(_author(authors[0].get("raw_author_name"))).split()
    canonical=_norm(_author((authors[0].get("author") or {}).get("display_name"))).split()
    target=_norm(_author(names[0])).split()
    if (not 2<=len(raw)<=5 or len(raw)!=len(canonical) or target!=canonical
            or len(raw[0])<3 or len(raw[-1])<3 or raw[0]!=target[0] or raw[-1]!=target[-1]):
        return False
    if not all(word in {full,full[:1]} for word,full in zip(raw[1:-1],target[1:-1])):
        return False
    page=_norm(byline[:1400])
    title=_norm(paper.get("title") or "")
    index=page.find(title)
    if len(title)<32 or index<0 or index>500:
        return False
    near=page[index+len(title):][:250]
    return bool(re.search(r"(?<![a-z])"+re.escape(" ".join(raw))+r"(?![a-z])",near))


def official_archive_check(path,paper,catalog,row,check):
    """An unnumbered, unstamped deposit needs an exact official receipt AND a bound catalogue.

    This is deliberately unavailable to arbitrary local uploads and does not
    infer a version number, publication layout or missing DOI from the title.
    """
    if (check.get("error")!="doi_not_found_in_front_matter" or check.get("page_count",0)<2
            or row.get("paper_id")!=paper.get("id") or check.get("sha256")!=row.get("sha256")
            or not _work_bound(paper,catalog)):
        return None
    url=receipt_url(row)
    match=re.fullmatch(r"https://arxiv\.org/pdf/(\d{4}\.\d{4,5})(?:\.pdf)?",url)
    if not match:
        return None
    aid=match[1]
    expected=normalize_doi(paper.get("doi"))
    if expected.startswith("10.48550/") and expected!="10.48550/arxiv."+aid:
        return None
    matching=[loc for loc in catalog.get("locations") or [] if loc.get("pdf_url")==url]
    if len(matching)!=1:
        return None
    loc=matching[0]
    if (loc.get("is_oa") is not True or loc.get("version")!="submittedVersion"
            or (loc.get("source") or {}).get("type")!="repository"
            or (loc.get("id") or "").lower()!="pmh:oai:arxiv.org:"+aid
            or not re.fullmatch(r"https?://arxiv\.org/abs/"+re.escape(aid),loc.get("landing_page_url") or "")):
        return None
    info=extract_pdf_metadata(path)
    front=info["first_page_text"]
    if (info.get("doi_candidates") or info.get("publication_dois") or info.get("arxiv_stamps")
            or re.search(r"(?i)\barxiv\s*[:.]\s*(?:org/abs/)?\d{4}\.\d{4,5}",front)):
        return None
    title=norm_title(paper.get("title") or "")
    ordered=_author_lines(path,sort=True)
    if len(title)<32 or title not in norm_title(ordered[:2000]):
        return None
    if len(paper.get("authors") or [])==len(catalog.get("authorships") or [])==1:
        if not _solo_deposit(paper,catalog,aid,ordered):
            return None
    elif (min(len(paper.get("authors") or []),len(catalog.get("authorships") or []))<2
            or not (_authors(paper,catalog,ordered) or _printed_byline(paper,catalog,ordered))):
        return None
    proof={"kind":"arxiv_deposit_receipt","doi":expected,"source_url":url,
           "arxiv_id":aid,"version_doi":"10.48550/arxiv."+aid,"catalog":catalog["id"],
           "record":"https://arxiv.org/abs/"+aid,"download_receipt":row["id"],
           "verified_sha256":check["sha256"],"pages":[1],
           "version_note":"arXiv 存档预印本，已核对原始文件回执、题录、作者和存档编号。文件未注明修订版次。"}
    return {**check,"valid":True,"error":"","identity_status":"verified","identity_evidence":proof}


def published_location(paper,work):
    """An open journal file explicitly registered on this DOI, never a suggestion by title."""
    if (not _work_bound(paper,work) or work.get("is_retracted")
            or work.get("publication_year")!=paper.get("year") or not isinstance(paper.get("year"),int)):
        return None
    doi=normalize_doi(paper.get("doi"))
    link=(paper.get("urls") or {}).get("pdf")
    if not link or https_url(link)!=link or urlsplit(link).query:
        return None
    matches=[loc for loc in work.get("locations") or [] if isinstance(loc,dict) and loc.get("pdf_url")==link]
    if len(matches)!=1:
        return None
    item=matches[0]
    source=item.get("source") or {}
    if (not isinstance(source,dict) or source.get("type")!="journal"
            or not re.fullmatch(r"https://openalex\.org/S\d+",str(source.get("id")))
            or item.get("version")!="publishedVersion" or item.get("is_oa") is not True
            or item.get("is_published") is not True or normalize_doi(item.get("landing_page_url"))!=doi
            or str(item.get("id")).lower()!="doi:"+doi):
        return None
    names=[(a.get("author") or {}).get("display_name") for a in (work.get("authorships") or [])[:12]
           if isinstance(a,dict) and isinstance(a.get("author"),dict)]
    if sum(isinstance(n,str) and len(n.split())>=2 for n in names)<2:
        return None
    return {"id":work['id'],"doi":doi,"title":paper["title"],"publication_year":paper["year"],
            "authorships":[{"author":{"display_name":n}} for n in names if isinstance(n,str)],
            "biblio":{k:(work.get("biblio") or {}).get(k) for k in ("first_page","last_page")},
            "locations":[{k:item.get(k) for k in ("id","landing_page_url","pdf_url","version","is_oa","is_published")}|
                         {"source":{k:source.get(k) for k in ("id","display_name","issn","type")}}]}


def journal_archive_check(path,paper,work,row,check):
    """Require the approved paper's actual original HTTP PDF and corroboration on the first page."""
    if (not work or check.get("error")!="doi_not_found_in_front_matter" or check.get("page_count",0)<2
            or row.get("paper_id")!=paper.get("id") or row.get("sha256")!=check.get("sha256")
            or not check.get("sha256") or len(paper.get("authors") or [])<2):
        return None
    bound=published_location(paper,work)
    if not bound:
        return None
    location=bound["locations"][0]
    if receipt_url(row)!=location["pdf_url"]:
        return None
    info=extract_pdf_metadata(path)
    front=info.get('first_page_text') or ''
    if (info.get("doi_candidates") or info.get("publication_dois") or info.get("arxiv_stamps")
            or re.search(r"(?i)(?:\b10\.\d{4,9}/|arxiv\s*[:.]|accepted manuscript|withdrawn|preprint\b|retracted article)",front)):
        return None
    title=norm_title(bound["title"])
    if (len(title)<32 or title not in norm_title(front[:2500]) or
            not _authors(paper,bound,_author_lines(path)) or str(bound["publication_year"]) not in front):
        return None
    source=location["source"]
    venue=norm_title(source.get("display_name") or "")
    name_match=len(venue)>=14 and venue in norm_title(front)
    issn_match=any(isinstance(code,str) and re.fullmatch(r"[\d]{4}-\d{3}[0-9X]",code) and code in front
                   for code in source.get("issn") or [])
    if not (name_match or issn_match):
        return None
    left,right=(str(bound["biblio"].get(k) or '') for k in ("first_page","last_page"))
    if left.isdigit() and right.isdigit() and int(right)>int(left) and int(right)-int(left)+1!=check["page_count"]:
        return None
    proof={"kind":"indexed_journal_receipt","catalog":bound["id"],"doi":bound["doi"],
           "record":location["landing_page_url"],"download_receipt":row["id"],"source_url":location["pdf_url"],
           "verified_sha256":check["sha256"],"pages":[1],"venue":source["id"],
           "matched":["catalog_doi","published_pdf_url","original_receipt","title","authors","year",
                      "issn" if issn_match else "journal_title"],
           "version_note":"按出版题录绑定的期刊文件。正文首页未印 DOI，已核对原始下载记录、作者、题名、期刊与年份。"}
    return {**check,"valid":True,"error":"","identity_status":"verified","identity_evidence":proof}


def dissertation_location(paper,work):
    """Bind a stored thesis to the public deposit of exactly that work."""
    if (not _work_bound(paper,work) or work.get("is_retracted") or work.get("type")!="dissertation"
            or not paper.get("year") or work.get("publication_year")!=paper["year"]):
        return None
    doi=normalize_doi(paper['doi'])
    expected=(paper.get("authors") or [""])[0]
    authors=work.get("authorships") or []
    if not authors or not isinstance(authors[0],dict) or not isinstance(authors[0].get("author"),dict):
        return None
    first=authors[0]["author"].get("display_name") or ""
    if _norm(_author(expected))!=_norm(_author(first)) or len(_norm(_author(first)).split())<2:
        return None
    locations=[]
    for loc in work.get("locations") or []:
        if not isinstance(loc,dict) or loc.get("is_oa") is not True:
            continue
        link=https_url(loc.get("pdf_url"))
        landing=https_url(loc.get("landing_page_url"))
        if (not link or not landing or urlsplit(link).query or urlsplit(landing).query
                or re.search(r"(?i)(?:supplement|appendix|preview|sample|abstract)\b",urlsplit(link).path)):
            continue
        aid=loc.get("id") or ""
        kind=loc.get("version")
        publisher=(kind=="publishedVersion" and loc.get("is_published") is True and
                   str(aid).lower()=="doi:"+doi and normalize_doi(landing)==doi)
        archive=(kind in {"submittedVersion","acceptedVersion"} and str(aid).startswith("pmh:")
                 and isinstance(loc.get("source"),dict) and loc["source"].get("type")=="repository")
        if not (publisher or archive):
            continue
        locations.append({"id":aid,"pdf_url":link,"landing_page_url":landing,"is_oa":True,"version":kind,
                          "is_published":bool(publisher),"source":{"type":"repository" if archive else None}})
    if not locations:
        return None
    return {"type":"dissertation","publication_year":work["publication_year"],"id":work["id"],
            "doi":doi,"title":paper["title"],"authorships":[{"author":{"display_name":first}}],
            "locations":locations[:6]}


def dissertation_archive_check(path,paper,work,row,check):
    if (check.get("error")!="doi_not_found_in_front_matter" or check.get("page_count",0)<12
            or row.get("paper_id")!=paper.get("id") or row.get("sha256")!=check.get("sha256")
            or not check.get("sha256")):
        return None
    bound=dissertation_location(paper,work)
    if not bound:
        return None
    link=receipt_url(row)
    matches=[loc for loc in bound["locations"] if loc["pdf_url"]==link]
    if len(matches)!=1:
        return None
    info=extract_pdf_metadata(path)
    cover=_author_lines(path,sort=True)
    if (info.get("doi_candidates") or info.get("publication_dois") or info.get("arxiv_stamps")
            or re.search(r"(?i)\b10\.\d{4,9}/|abstracts only|book of abstracts|withdrawn|limited preview",cover)):
        return None
    title=norm_title(bound["title"])
    if (len(title)<25 or title not in norm_title(cover[:3500])
            or not re.search(r"\b"+str(paper["year"])+r"\b",cover)):
        return None
    words=_norm(_author(paper["authors"][0])).split()
    byline=" "+_norm(cover[:3000])+" "
    if len(words)<2 or min(len(words[0]),len(words[-1]))<2 or not any(
            " "+" ".join(seq)+" " in byline for seq in (words,words[-1:]+words[:-1])):
        return None
    import pymupdf
    with pymupdf.open(path) as doc:
        pages=[n+1 for n in range(3) if re.search(
            r"(?i)\b(?:thesis|dissertation|doctoral|doctor of philosophy|thèse|tese|doutoramento|mestrado)\b|学位论文",
            doc[n].get_text()[:4500])]
    if not pages:
        return None
    proof={"kind":"thesis_deposit_receipt","doi":bound["doi"],"source_url":link,
           "catalog":bound["id"],"record":matches[0]["landing_page_url"],"deposit_id":matches[0]["id"],
           "download_receipt":row["id"],"verified_sha256":check["sha256"],"pages":sorted({1,pages[0]}),
           "matched":["catalog_doi","original_receipt","title","author","year","thesis_declaration"],
           "version_note":"学位论文存档版。已核对登记 DOI、文件回执、封面题名、作者、年份和学位声明。"}
    return {**check,"valid":True,"error":"","identity_status":"verified","identity_evidence":proof}
