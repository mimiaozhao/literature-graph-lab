"""Verified public versions for a paper with a registered publication DOI.

A preprint is a separate version, not evidence of the final publisher layout.
Only accept an explicitly indexed public copy, with an exact title, authors,
a matching independent identifier and no conflicting identifiers in the PDF.
Ordinary DOI verification remains unchanged for unbound uploads.
"""
from __future__ import annotations

import re
import unicodedata
from urllib.parse import urlsplit

from .providers import extract_pdf_metadata, norm_title, normalize_doi


def _norm(value):
    return " ".join(re.findall(r"[^\W_]+",unicodedata.normalize("NFKD",str(value or ""))
                               .encode("ascii","ignore").decode().casefold()))


def _authors(paper, work, front):
    # Match complete, accent-normalized names (not just common family names).
    def names(seq):
        return [_norm(n).replace(" ","") for n in seq if isinstance(n,str) and len(_norm(n).split())>=2]
    target=names(paper.get("authors") or [])
    catalog=names([(a.get("author") or {}).get("display_name") for a in work.get("authorships",[])])
    if not target or not catalog or target[0]!=catalog[0]:
        return False
    visible=_norm(front[:2600])
    matches=set()
    for name in target[:8]:
        if len(name)<5 or name not in catalog:
            continue
        if re.search(r"(?<![a-z])"+" *".join(map(re.escape,name))+r"(?![a-z])",visible):
            matches.add(name)
    if target[0] in matches:
        return len(matches)>=min(2,len(target),len(catalog))
    # The catalogue may include a middle name omitted in print. Only
    # allow the complete given + family name with two other complete names
    # from the same record, never surname/initial matches alone.
    words=_norm(paper["authors"][0]).split()
    if len(matches)<2 or len(words)!=3 or min(len(words[0]),len(words[-1]))<2:
        return False
    concise=words[0]+words[-1]
    if concise in set(target[1:])|set(catalog[1:]):
        return False
    return bool(re.search(r"(?<![a-z])"+re.escape(words[0])+r" +"+re.escape(words[-1])+r"(?![a-z])",visible[:900]))


def _printed_byline(paper,work,front):
    """Distinguish an article's submitted byline from later profile names.

    Only two complete, ordered names printed on the title page and recorded
    as raw authors of this exact work can supply this extra evidence.
    """
    names=paper.get("authors") or []
    people=work.get("authorships") or []
    if min(len(names),len(people))<2:
        return False
    text=_norm(front[:1450])
    found=[]
    position=0
    for i in range(2):
        ref=people[i]
        raw=ref.get("raw_author_name")
        if not isinstance(raw,str) or not isinstance(names[i],str):
            return False
        if raw.count(",")==1:
            family,given=raw.split(",")
            raw=given+" "+family
        printed=_norm(raw).split()
        display=_norm((ref.get("author") or {}).get("display_name")).split()
        target=_norm(names[i]).split()
        if min(len(printed),len(target),len(display))<2 or min(len(printed[0]),len(printed[-1]))<2:
            return False
        if target!=printed and target!=display:
            if (i==0 or target[1:]!=printed[1:] or target[0]!=printed[0][:1]):
                return False
        if (display[0][:1]!=printed[0][:1] or display[-1]!=printed[-1]
                or (len(display[0])>1 and display[0]!=printed[0])):
            return False
        full=" ".join(printed)
        m=re.search(r"(?<![a-z])"+re.escape(full)+r"(?![a-z])",text[position:])
        if not m or full in found:
            return False
        found.append(full)
        position+=m.end()
    return True


def _author_lines(path,*,sort=False):
    # Author affiliations may be single superscript letters. Remove only
    # spans flagged as superscripts by the PDF layout engine.
    import pymupdf
    with pymupdf.open(path) as doc:
        blocks=doc[0].get_text("dict",flags=0,sort=sort)["blocks"]
        return "\n".join("".join(" " if span["flags"] & pymupdf.TEXT_FONT_SUPERSCRIPT else span["text"]
                                  for span in line["spans"])
                         for block in blocks for line in block.get("lines",[]))


def stamp_title_variant(path,paper,stamp):
    """Only spelling/dimension equivalence for an already verified versioned stamp."""
    doi=normalize_doi(paper.get("doi") or (paper.get("ids") or {}).get("doi"))
    if (not stamp or not stamp.get("version") or not stamp.get("arxiv_id")
            or doi!="10.48550/arxiv."+stamp["arxiv_id"] or len(paper.get("authors") or [])<2):
        return False
    work=paper.get("open_version_catalog") or {}
    if not _work_bound(paper,work):
        return False
    def normalize(value):
        words=norm_title(value)
        words=re.sub(r"\btwo dimensional\b","2d",words)
        words=re.sub(r"\bthree dimensional\b","3d",words)
        return re.sub(r"\bmodelling\b","modeling",words)
    front=_author_lines(path,sort=True)
    title=normalize(paper.get("title") or "")
    return bool(len(title)>=38 and len(title.split())>=6 and
                " "+title+" " in " "+normalize(front[:950])+" " and
                _authors(paper,work,front))


def _work_bound(paper,work):
    if not isinstance(work,dict):
        return False
    doi=normalize_doi(paper.get("doi"))
    oid=str((paper.get("ids") or {}).get("openalex") or "").rsplit("/",1)[-1]
    title=norm_title(paper.get("title") or "")
    return bool(doi and re.fullmatch(r"W\d+",oid) and work.get("id")=="https://openalex.org/"+oid
                and normalize_doi(work.get("doi"))==doi and len(title)>=16
                and title==norm_title(work.get("title") or work.get("display_name") or ""))


def verify_version(path, paper, work, url, basic=None):
    from .downloads import validate_pdf
    if not supported_url(url) or not _work_bound(paper,work):
        return None
    loc=next((loc for loc in work.get("locations") or [] if isinstance(loc,dict) and loc.get("is_oa") is True and loc.get("pdf_url")==url),None)
    if not loc or urlsplit(url).scheme!="https" or not urlsplit(url).hostname or urlsplit(url).username is not None:
        return None
    basic=basic or validate_pdf(path,paper,source_url=url)
    if basic.get("valid"):
        return basic
    if basic.get("error")!="doi_not_found_in_front_matter" or basic.get("page_count",0)<2:
        return None
    info=extract_pdf_metadata(path)
    if info.get("doi_candidates") or info.get("publication_dois"):
        return None
    front=info["first_page_text"]
    title=norm_title(paper["title"])
    if title not in norm_title(front[:2400]):
        return None
    if not _authors(paper,work,front):
        byline=_author_lines(path)
        if not _authors(paper,work,byline) and not (
                info.get("arxiv_stamps") and _printed_byline(paper,work,byline)):
            return None
    doi=normalize_doi(paper["doi"])
    conference=re.fullmatch(r"https://proceedings\.neurips\.cc/paper_files/paper/(\d{4})/file/([a-f0-9]{32})-Paper(-[A-Za-z_]+)?\.pdf",url)
    if not conference and (not isinstance(loc.get("source"),dict) or loc["source"].get("type")!="repository"):
        return None
    ax=re.fullmatch(r"https://arxiv\.org/pdf/(\d{4}\.\d{4,5})(?:\.pdf)?",url)
    hal=re.fullmatch(r"https://(?:[a-z0-9-]+\.)?hal\.science/(hal-\d{8})(v\d+)/file/[^?#/]+\.pdf",url)
    aaai=_aaai_record(paper,loc)
    if aaai:
        if (info.get("arxiv_stamps") or not re.search(r"(?i)\bAAAI\s+Conference\s+on\s+Artificial\s+Intelligence\b|\bAAAI[- ]\d{2,4}\b",front)
                or not paper.get("year") or str(paper["year"]) not in front):
            return None
        proof={"kind":"aaai_proceedings","record":aaai,"proceedings_id":aaai.split("/")[-1],
               "version_note":"AAAI 论文集，已核对官方编号、作者、题名和会议年份。"}
    elif conference:
        year,identifier,track=conference.groups()
        page=f"https://proceedings.neurips.cc/paper_files/paper/{year}/hash/{identifier}-Abstract{track or ''}.html"
        if (loc.get('version')!='publishedVersion' or loc.get('is_published') is not True
                or loc.get("id")!=f"pmh:oai:proceedings.neurips.cc:{year}/{identifier}"
                or loc.get('landing_page_url')!=page or str(paper.get("year"))!=year
                or not re.search(r"(?i)\bNeurIPS\s+"+year+r"\b",front)
                or info.get("arxiv_stamps")):
            return None
        proof={"kind":"neurips_proceedings","record":page,"proceedings_id":identifier,
               "version_note":f"NeurIPS {year} 官方论文集版本。"}
    elif ax:
        aid=ax[1]
        stamps=info.get("arxiv_stamps") or []
        if (doi.startswith("10.48550/") or loc.get("id","").lower()!="pmh:oai:arxiv.org:"+aid
                or loc.get("version")!="submittedVersion"
                or not re.fullmatch(r"https?://arxiv\.org/abs/"+re.escape(aid),loc.get("landing_page_url") or "")
                or len(stamps)!=1 or stamps[0].get("arxiv_id")!=aid or not isinstance(stamps[0].get("version"),int)
                or stamps[0]["version"]<1):
            return None
        edition=f'{aid}v{stamps[0]["version"]}'
        proof={"kind":"indexed_arxiv_preprint","arxiv_id":aid,"arxiv_version":stamps[0]["version"],
               "version_doi":"10.48550/arxiv."+aid,"record":"https://arxiv.org/abs/"+edition,
               "version_note":"作者预印本，证据页码对应此 arXiv 版本。"}
    elif hal:
        if (loc.get("id","").lower()!="pmh:oai:hal:"+hal[1]+hal[2]
                or not re.search(r"(?im)^HAL Id:\s*"+re.escape(hal[1])+r"\b",front[:240])
                or hal[1]+hal[2] not in front[:240] or "To cite this version:" not in front):
            return None
        field=front.partition("To cite this version:")[2]
        if set(re.findall(r"10\.\d{4,9}/[^\s<>⟨⟩]+",field.casefold()))!={doi}:
            return None
        proof={"kind":"hal_version_cover","record":url.partition("/file/")[0],"deposit_id":hal[1]+hal[2],
               "version_note":"HAL 机构库存档版。"}
    else:
        return None
    proof.update(doi=doi,source_url=url,catalog=work["id"],pages=[1],verified_sha256=basic["sha256"],
                 matched=["catalog_doi","title","authors","repository_identifier"])
    return {**basic,"valid":True,"error":"","identity_status":"verified","identity_evidence":proof}


def _aaai_record(paper,loc):
    """OJS uses separate article and galley numbers. Verify the article in all three records."""
    m=re.fullmatch(r"https://ojs\.aaai\.org/index\.php/AAAI/article/download/([1-9]\d*)/[1-9]\d*(?:/[1-9]\d*)?",loc.get("pdf_url") or "")
    if not m:
        return None
    entry="https://ojs.aaai.org/index.php/AAAI/article/view/"+m[1]
    if (loc.get("is_oa") is not True or loc.get("is_published") is not True
            or loc.get("version")!="publishedVersion" or loc.get("landing_page_url")!=entry
            or loc.get("id")!="pmh:oai:ojs.aaai.org:article/"+m[1]
            or not re.fullmatch(r"10\.1609/aaai\.v\d+i\d+\."+m[1],normalize_doi(paper.get("doi")))):
        return None
    return entry


def supported_url(url):
    if (not isinstance(url,str) or len(url)>1500 or "/.." in url or "%2e" in url.lower()
            or any(c.isspace() or c in "\\?#" for c in url)):
        return False
    return bool(re.fullmatch(
        r"https://(?:arxiv\.org/pdf/\d{4}\.\d{4,5}(?:v[1-9]\d*)?(?:\.pdf)?"
        r"|(?:[a-z0-9-]+\.)?hal\.science/hal-\d{8}v[1-9]\d*/file/[^/]+\.pdf"
        r"|infoscience\.epfl\.ch/bitstreams/[a-f0-9-]{36}/download"
        r"|iris\.uniroma1\.it/(?:bitstream|retrieve)/[A-Za-z0-9_./%-]+\.pdf"
        r"|ojs\.aaai\.org/index\.php/AAAI/article/download/[1-9]\d*/[1-9]\d*(?:/[1-9]\d*)?"
        r"|proceedings\.neurips\.cc/paper_files/paper/\d{4}/file/[a-f0-9]{32}-Paper(?:-[A-Za-z_]+)?\.pdf)",url))


def catalog_record(paper, work):
    """Keep only the bibliographic evidence needed for checking indexed copies."""
    if not isinstance(work,dict) or not _work_bound(paper,work):
        return None
    locations=[]
    for loc in work.get("locations") or []:
        if not isinstance(loc,dict) or loc.get("is_oa") is not True or not supported_url(loc.get("pdf_url")):
            continue
        landing=loc.get("landing_page_url")
        if not isinstance(landing,str) or len(landing)>1500 or any(c in landing for c in "?#\\"):
            continue
        source=loc.get("source")
        if not isinstance(source,dict):
            continue
        if urlsplit(loc["pdf_url"]).hostname=="ojs.aaai.org" and not _aaai_record(paper,loc):
            continue
        if urlsplit(loc["pdf_url"]).hostname in {"infoscience.epfl.ch","iris.uniroma1.it"}:
            handle=re.fullmatch(r"https://hdl\.handle\.net/(\d+/\d+)",landing)
            bound_handle=(handle and loc["pdf_url"].startswith("https://iris.uniroma1.it/bitstream/"+handle[1]+"/")
                          and loc.get("id")=="pmh:oai:iris.uniroma1.it:"+handle[1])
            if (source.get("type")!="repository" or not str(loc.get("id","")).startswith("pmh:oai:")
                    or (not bound_handle and urlsplit(landing).hostname!=urlsplit(loc["pdf_url"]).hostname)):
                continue
        locations.append({k:loc[k] for k in ("id","pdf_url","landing_page_url","is_oa","version","is_published")
                          if k in loc and isinstance(loc[k],(str,bool))} |
                         {"source":{"type":source.get("type")}})
        if len(locations)==8:
            break
    if not locations:
        return None
    authors=[]
    for a in (work.get('authorships') or [])[:12]:
        if not isinstance(a,dict) or not isinstance(a.get("author"),dict):
            return None
        name=a["author"].get("display_name")
        if isinstance(name,str):
            author={"author":{"display_name":name[:250]}}
            if isinstance(a.get("raw_author_name"),str):
                author["raw_author_name"]=a["raw_author_name"][:250]
            authors.append(author)
    return {"id":work["id"],"title":work.get("title") or work.get("display_name"),
            "doi":normalize_doi(work["doi"]),"authorships":authors,"locations":locations}


def version_urls(paper, work):
    """Non-exclusive candidates. A positive version proof is still required at import."""
    record=catalog_record(paper,work)
    if not record:
        return []
    preferred={"publishedVersion":0,"acceptedVersion":1,"submittedVersion":2}
    locations=sorted(record['locations'],key=lambda x:preferred.get(x.get('version'),3))
    return list(dict.fromkeys(loc['pdf_url'] for loc in locations))


def retry_links(paper,row,permitted=None):
    """Retry a broken transfer or a new verified route, never an access gate."""
    from .books import work_kind
    if work_kind(paper) in {'book','chapter'} or row.get("status")!="failed":
        return []
    from .repository_download import ssrn_record
    repository=ssrn_record(paper)
    if repository and (permitted is None or "repository" in permitted):
        if not any(a.get("provider")=="scansci-pdf:repository" for a in row.get("attempts") or []):
            return [repository]
        return []
    if permitted is not None and not set(permitted).intersection({"direct_url","openalex_oa"}):
        return []
    links=[]
    direct=(paper.get('urls') or {}).get('pdf')
    if permitted is None or "openalex_oa" in permitted:
        links=version_urls(paper,paper.get("open_version_catalog"))
    if direct and supported_url(direct) and (permitted is None or "direct_url" in permitted):
        if direct not in links and normalize_doi(paper.get("doi")).startswith("10.48550/arxiv."):
            links.insert(0,direct)
    blocked=set()
    visited={}
    for attempt in row.get('attempts') or []:
        provider=attempt.get('provider','')
        if not provider.startswith('scansci-pdf:'):
            continue
        url=attempt.get("source_url") or (direct if provider.endswith(":direct_url") else "")
        error=attempt.get('error','')
        if url:
            visited[url]=error
        for e in attempt.get('events') or []:
            item=e.get('url') or url
            if not item:
                continue
            if e.get('status_code') in {401,403,407,429,503} or e.get('error') in {"access_required","rate_limited","browser_action_required"}:
                blocked.add(urlsplit(item).hostname)
            visited.setdefault(item,e.get('error') or error)
        if url and error in {"access_required","captcha","rate_limited","publisher_verification_required"}:
            blocked.add(urlsplit(url).hostname)
    recoverable={"network_error","timeout","partial_download","worker_unavailable","dns_unavailable",
                 "doi_not_found_in_front_matter","title_mismatch"}
    from .epfl_public import resource
    for attempt in row.get("attempts") or []:
        for event in attempt.get("events") or []:
            if event.get("status_code")==405 and resource(event.get("url") or ""):
                visited.pop(event["url"],None)
    return [url for url in links if urlsplit(url).hostname not in blocked and
            (url not in visited or visited[url] in recoverable)][:3]


def ssrn_footer(path,paper,source_url,check):
    from .repository_download import ssrn_record,_ssrn_host
    if (not ssrn_record(paper) or not _ssrn_host(source_url) or
            check.get("error")!="doi_not_found_in_front_matter" or check.get("page_count",0)<2):
        return None
    expected=normalize_doi(paper["doi"])
    identifier=expected.rsplit(".",1)[1]
    info=extract_pdf_metadata(path)
    title=norm_title(paper.get('title') or '')
    if (len(title)<20 or title not in norm_title(info['first_page_text'][:2200])
            or info.get("doi_candidates") or info.get("publication_dois") or info.get("arxiv_stamps")):
        return None
    authors=paper.get("authors") or []
    if len(authors)<1 or not _authors(paper,{"authorships":[{"author":{"display_name":a}} for a in authors]},_author_lines(path)):
        return None
    import pymupdf
    with pymupdf.open(path) as pdf:
        for page in (pdf[0],pdf[1]):
            bbox=page.rect
            text=page.get_text(clip=pymupdf.Rect(0,bbox.height*.8,bbox.width,bbox.height))
            numbers=re.findall(r"(?i)Electronic copy available at:\s*https?://(?:www\.)?ssrn\.com/abstract=(\d+)\b",text)
            if numbers!=[identifier]:
                return None
    return {"kind":"ssrn_footer","doi":expected,"record":ssrn_record(paper),
            "source_url":source_url,"pages":[1,2],"verified_sha256":check["sha256"],
            "version_note":"SSRN 存档版，题名、作者及前两页存档编号匹配。"}
