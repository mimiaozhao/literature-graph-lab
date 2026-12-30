"""Read public academic records and their primary PDFs inside the guarded HTTP worker."""
from __future__ import annotations

import re
import unicodedata
from urllib.parse import unquote, urljoin, urlsplit, parse_qs

from bs4 import BeautifulSoup
import requests

from .providers import norm_title, normalize_doi
from .books import book_isbns, preview_url, work_kind
from .scansci_worker import public_url

# EPrints formerly published short /number/... URLs on these repositories.
_SHORT_HOSTS = {"etheses.whiterose.ac.uk", "eprints.whiterose.ac.uk", "eprints.soton.ac.uk"}
_EPRINT = re.compile(r"/(?P<long>id/eprint/)?(?P<id>[1-9]\d{0,12})(?:/(?P<file>\d+/[^/]+\.pdf)?)?", re.I)
_AUXILIARY = re.compile(r"(?i)(?:^|[\W_])(?:appendix|supplement\w*|data\s*set|abstract|preview|cover|errata)(?:[\W_]|$)")


def https_url(value):
    """Reject untrusted schemes and credentials. The worker checks DNS on every hop."""
    if not isinstance(value, str) or len(value) > 4096 or "\\" in value or any(ord(c) < 32 for c in value):
        return ""
    try:
        url = urlsplit(value)
        if (url.scheme not in {"http", "https"} or not url.hostname or url.username is not None
                or url.password is not None or url.port not in (None, 443)):
            return ""
        return url._replace(scheme="https", fragment="").geturl()
    except ValueError:
        return ""


def eprint_record_url(value):
    url = urlsplit(https_url(value))
    match = _EPRINT.fullmatch(url.path)
    if not match or ":" in url.hostname or not (match["long"] or url.hostname in _SHORT_HOSTS):
        return ""
    return f"https://{url.hostname}/id/eprint/{match['id']}/"


def ssrn_record(paper):
    doi=normalize_doi(paper.get("doi") or (paper.get("ids") or {}).get("doi"))
    return "https://doi.org/"+doi if re.fullmatch(r"10\.2139/ssrn\.[1-9]\d{0,11}",doi) else ""


def ssrn_landing(paper):
    record=ssrn_record(paper)
    if not record:
        return ""
    return "https://papers.ssrn.com/sol3/papers.cfm?abstract_id="+record.rsplit(".",1)[1]


def _ssrn_host(url):
    host=urlsplit(https_url(url)).hostname
    return bool(host and (host=="ssrn.com" or host.endswith(".ssrn.com")))


def scitepress_record(paper):
    doi=normalize_doi(paper.get("doi") or (paper.get("ids") or {}).get("doi"))
    return "https://doi.org/"+doi if re.fullmatch(r"10\.5220/\d{16}",doi) else ""


def _scitepress_host(url):
    return urlsplit(https_url(url)).hostname in {"scitepress.org","www.scitepress.org"}


def _publisher_gate(soup):
    heading=" ".join(x.get_text(" ",strip=True) for x in soup.find_all(["title","h1"],limit=4))
    return bool(re.search(r"(?i)are you a robot|verify (?:that )?you are (?:a )?human|just a moment\.{2,}|security (?:check|verification)|captcha challenge|access denied|attention required|人机验证",heading)
                or soup.select_one('form#challenge-form, #challenge-running, [name="cf-turnstile-response"]'))


def _scitepress_page(soup,url,events):
    """A Link.aspx interstitial can point to one article page. No script is evaluated."""
    if not _scitepress_host(url) or not re.fullmatch(r"(?i)/(?:DigitalLibrary/)?Link\.aspx",urlsplit(url).path):
        return ""
    declared=[a["href"] for a in soup.select('link[rel~="canonical"][href], a[href]')]
    for tag in soup.select('meta[http-equiv="refresh" i][content]'):
        ref=re.fullmatch(r"(?i)\s*\d+\s*;\s*url\s*=\s*(.+)",tag.get("content",""))
        if ref:
            declared.append(ref[1].strip().strip("'\""))
    for tag in soup.find_all("script",src=False):
        # Accept only a literal statement that points to an official record.
        value=(tag.string or "").strip().strip(";")
        match=re.fullmatch(r"""(?is)(?:(?:window|document)\.)?location(?:\.href\s*=|\s*=|\.(?:replace|assign)\()\s*['"]([^'"\s]+)['"]\s*\)?""",value)
        if match:
            declared.append(match[1])
    pages=set()
    for raw in declared:
        try:
            dest=https_url(urljoin(url,raw))
            if not _scitepress_host(dest):
                continue
            parts=urlsplit(dest)
            if not re.fullmatch(r"(?i)/(?:DigitalLibrary/)?PaperInformation\.aspx",parts.path):
                continue
            if re.fullmatch(r"(?i)paperid=[a-z0-9%+/=_-]{1,250}",parts.query):
                pages.add(dest)
        except ValueError:
            continue
    events.append({"repository_lookup":"scitepress_link","declared_pages":len(pages),
                   "citation_fields":len(soup.select('meta[name^="citation_" i]'))})
    if len(pages)>1:
        raise ValueError("repository_multiple_files")
    return next(iter(pages),"")


def _ssrn_ids(url):
    fields=parse_qs(urlsplit(url).query.casefold(),keep_blank_values=True)
    return fields.get("abstract_id",[])+fields.get("abstractid",[])


def _scitepress_fields(soup,fields,url):
    """Record only structural diagnostics, never the HTML, form values or user identifiers."""
    from collections import Counter
    signals=Counter()
    for elem in soup.select("a[href], input[type=image], button, iframe[src], embed[src], link[rel=alternate]"):
        path=elem.get("href") or elem.get("src") or ""
        label=" ".join([elem.get("title",""),elem.get("alt",""),elem.get("id",""),
                        elem.get_text(" ",strip=True)[:70],*(e.get("src","") for e in elem.find_all("img"))])
        combined=path+" "+label
        if not re.search(r"(?i)pdf|download|full.?text|read paper|publishedpapers|paperinformation|downloadpaper",combined):
            continue
        kind="button" if not path or path.startswith(("javascript:", "#")) else (
            "pdf" if re.search(r"(?i)\.pdf(?:[?#]|$)",path) else
            "html" if re.search(r"(?i)(?:\.html?|/publishedpapers/)",path) else
            "record" if "paperinformation" in path.casefold() else
            "form" if ".aspx" in path.casefold() else "other")
        signals[elem.name+"_"+kind]+=1
        if kind=="other":
            suffix=re.search(r"(?i)\.([a-z]{1,6})(?:[?#]|$)",path)
            if suffix:
                signals["ext_"+suffix[1].lower()]+=1
        if kind=="button" and "__dopostback" in path.lower():
            signals["postback"]+=1
    return {"repository_lookup":"publication_fields","controls":dict(signals),
            "citation_fields":[k for k in fields if re.fullmatch(r"citation_[a-z_]{1,35}",k)][:18],
            "declared_doi":bool(parse_qs(urlsplit(url).query.lower()).get("doi")),
            "has_printed_doi":bool(re.search(r"(?i)10\.5220/\d{16}",soup.get_text(" ",strip=True)))}


_ONLINE_EDITION=re.compile(
    r"(?i)/(?:DigitalLibrary/)?publishedpapers/(\d{4})/([1-9]\d{1,9})/(?:pdf|html)/(?:index\.html?)?")


def scitepress_reader(url):
    """Strip tracking parameters only after verifying the official, public edition path."""
    if not _scitepress_host(url):
        return ""
    parts=urlsplit(https_url(url))
    if not _ONLINE_EDITION.fullmatch(parts.path):
        return ""
    return parts._replace(query="",fragment="").geturl()


def _scitepress_controls(soup,url):
    """Visible, declared links only. Treat a form post as requiring user action."""
    for anchor in soup.select('a[href],a[onclick],button[onclick]'):
        if anchor.has_attr("hidden") or anchor.get('aria-hidden')=='true' or anchor.find_parent(["aside","nav","footer"]):
            continue
        for value in (anchor.get("href","").strip(),anchor.get("onclick","").strip()):
            if not value or value.startswith("#"):
                continue
            match=re.fullmatch(r"""(?is)(?:javascript:\s*)?(?:return\s+)?(?:window\.)?open\(\s*['"]([^'"\s]+)['"](?:\s*,[^()]+)?\)\s*;?(?:\s*return false;?)?""",value)
            if match:
                value=match[1]
            try:
                dest=https_url(urljoin(url,value.replace("\\/","/")))
                if _scitepress_host(dest):
                    yield dest
            except ValueError:
                continue


def _scitepress_reading_link(soup,url,fields,paper,events):
    """Bound online edition. A reading link is never treated as an acquired PDF."""
    if not paper or not scitepress_record(paper):
        return
    doi=normalize_doi(scitepress_record(paper))
    query=parse_qs(urlsplit(url).query.lower())
    declared=[normalize_doi(v) for k in ("citation_doi","dc.identifier.doi") for v in fields.get(k,[])]
    printed=set(re.findall(r"(?i)\b10\.5220/\d{16}\b",soup.get_text(" ",strip=True)))
    if declared and set(declared)!={doi} or query.get("doi") and query["doi"]!=[doi]:
        raise ValueError("repository_doi_conflict")
    if not declared and query.get("doi")==[doi] and doi in printed:
        fields["citation_doi"]=[doi]
        declared=[doi]
    title=(fields.get("citation_title") or [""])[0]
    authors=fields.get("citation_author") or []
    target=paper.get("authors") or []
    matched=bool(target and authors and _author_match(target[0],_author(authors[0])))
    title_match=bool(title and norm_title(title)==norm_title(paper.get("title") or ""))
    choices=set()
    paths=set()
    # Some pages put the public HTML reader in a literal open() handler
    # of a visible button instead of href. Do not execute page code.
    for tag in soup.select("a[onclick],a[href],button[onclick],input[onclick]"):
        if tag.has_attr("hidden") or tag.get("aria-hidden")=="true" or tag.get("type")=="hidden":
            continue
        value=" ".join([tag.get("href",""),tag.get("onclick","")]).replace("\\/","/")
        for ref in re.findall(r"""(?i)['"]((?:https://(?:www\.)?scitepress\.org)?/(?:DigitalLibrary/)?publishedpapers/\d{4}/\d+/(?:html|pdf)/(?:index\.html?)?)['"]""",value):
            dest=scitepress_reader(urljoin(url,ref))
            if dest and str(paper.get("year"))==_ONLINE_EDITION.fullmatch(urlsplit(dest).path)[1]:
                choices.add(dest)
    for dest in _scitepress_controls(soup,url):
        path=urlsplit(dest).path
        if re.fullmatch(r"(?i)/[a-z./]*publishedpapers/[0-9a-z./_-]{1,100}",path):
            paths.add(path)
        link=scitepress_reader(dest)
        if link and str(paper.get("year"))==_ONLINE_EDITION.fullmatch(urlsplit(link).path)[1]:
            choices.add(link)
    if events is not None:
        event={"repository_lookup":"scitepress_reading","same_title":title_match,
               "same_author":matched,"same_doi":bool(declared),"reader_links":len(choices),
               "declared_editions":sorted(paths)[:4]}
        if declared and matched and title_match and len({_ONLINE_EDITION.fullmatch(urlsplit(a).path)[2] for a in choices})==1:
            event["online_reader"]=min(choices,key=lambda link:("/pdf/" not in link.lower(),link))
        events.append(event)


def _check_online_edition(client,paper,events,timeout):
    """A suggested public HTML reader must identify itself before we offer it.

    This checks HTML page metadata only. It never constructs a PDF endpoint,
    saves an HTML copy as a PDF or changes the file verification result.
    """
    event=next((e for e in events if e.get("repository_lookup")=="scitepress_reading"),None)
    if (not event or not all(event.get(k) for k in ("same_doi","same_author","same_title"))
            or event.get("reader_links") or any(e.get("status_code",0)>=400 for e in events)):
        return
    doi=normalize_doi(scitepress_record(paper))
    match=re.fullmatch(r"10\.5220/(0\d{7})\d{8}",doi)
    year=paper.get("year")
    if not match or not isinstance(year,int) or not 2000<=year<=2100:
        return
    article=int(match[1])
    if article<10:
        return
    link=f"https://www.scitepress.org/publishedPapers/{year}/{article}/pdf/index.html"
    try:
        with client.get(link,stream=True,allow_redirects=False,timeout=(6,min(timeout,12)),
                        headers={"Accept":"text/html,application/xhtml+xml"}) as response:
            if (response.status_code!=200 or scitepress_reader(response.url)!=link
                    or "html" not in response.headers.get("Content-Type","").lower()):
                return
            data=bytearray()
            for part in response.iter_content(16384):
                data.extend(part)
                if len(data)>=384*1024:
                    break
            soup=BeautifulSoup(bytes(data),"html.parser")
            if _publisher_gate(soup):
                return
            heading=soup.get_text(" ",strip=True)[:7000]
            title=norm_title(paper["title"])
            if len(title)<20 or title.replace(" ","") not in norm_title(heading).replace(" ",""):
                return
            printed=set(re.findall(r"(?i)\b10\.5220/\d{16}\b",heading))
            if printed and printed!={doi}:
                return
            if doi not in printed and not _author_match(paper["authors"][0],heading):
                return
            event["online_reader"]=link
            event["reader_identity_verified"]=True
    except (requests.RequestException,ValueError,TypeError):
        return


_PROCEEDINGS=re.compile(r"https://proceedings\.neurips\.cc/paper_files/paper/((?:19|20)\d{2})/hash/([a-f0-9]{32})-Abstract(-[A-Za-z_]+)?\.html")
_DELFT=re.compile(r"https://repository\.tudelft\.nl/record/uuid:[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}/?")


def _proceedings_pdf(record,link):
    match=_PROCEEDINGS.fullmatch(record)
    return bool(match and link=="https://proceedings.neurips.cc/paper_files/paper/"+match[1]+
                "/file/"+match[2]+"-Paper"+(match[3] or "")+".pdf")


def repository_urls(paper):
    urls = paper.get("urls") or {}
    pdf = https_url(urls.get("pdf"))
    landing = https_url(urls.get("landing"))
    record = eprint_record_url(landing) or eprint_record_url(pdf)
    if record:
        return [record]
    if ssrn_record(paper):
        return [ssrn_record(paper)]
    if scitepress_record(paper):
        return [scitepress_record(paper)]
    if not paper.get("doi") and isinstance(paper.get("title"),str) and paper.get("authors") and paper.get("year"):
        proc=_PROCEEDINGS.fullmatch(landing)
        if proc and str(paper["year"])==proc[1] and work_kind(paper)=="article":
            return [landing]
        if _DELFT.fullmatch(landing) and work_kind(paper)=="thesis":
            return [landing]
    if work_kind(paper) in {"book", "chapter"} and (book_isbns(paper) or paper.get("doi")):
        return list(dict.fromkeys(url for url in (pdf, landing) if url))
    ids = paper.get("ids") or {}
    indexed = (ids.get("openalex") or ids.get("semantic_scholar")
               or str(paper.get("id", "")).startswith(("openalex:W", "s2:")))
    if not indexed:
        return []
    # An indexed PDF may be a repository viewer or a Handle resolver.
    return list(dict.fromkeys(url for url in (pdf, landing) if url and urlsplit(url).hostname not in
                              {"doi.org", "dx.doi.org", "openalex.org", "www.semanticscholar.org"}))


def _author(value):
    if isinstance(value, dict):
        value = value.get("display_name") or value.get("name") or ""
    if not isinstance(value, str):
        return ""
    value=re.sub(r"\s*,?\s*\d{4}\s*[-–]\s*(?:\d{4})?\s*$","",value).strip()
    value=re.sub(r"\s*\([^()]+\)\s*$","",value).strip()
    family, comma, given = value.partition(",")
    return (given.strip() + " " + family.strip()) if comma else value.strip()


def _author_text(value):
    text=unicodedata.normalize("NFKD",str(value or "").casefold())
    text="".join(c for c in text if unicodedata.category(c)!="Mn")
    text=text.translate(str.maketrans({"ł":"l","ø":"o","đ":"d"}))
    text=re.sub(r"(?<=[a-z])[-‐‑](?=[a-z])","",text)
    # Superscript affiliation labels can be extracted as part of a surname.
    return norm_title(re.sub(r"(?<=[^\W\d_])\d{1,2}\b","",text))


def _author_match(name, line):
    """Require the given name or its initial beside the exact family name."""
    words = _author_text(_author(name)).split()
    full = "".join(words)
    if re.fullmatch(r"[\u3400-\u9fff]{2,5}", full):
        # Chinese names often appear as a single token followed by 著 or 主编.
        pattern = " *".join(full)
        return bool(re.search(rf"(?:^| ){pattern}(?:编著|主编|著|编|等)?(?= |$)", norm_title(line)))
    if len(words) < 2 or len(words[-1]) < 2:
        return False
    surname=len(words)-1
    while surname>1 and words[surname-1] in {"van","de","du","den","der","von","da","del","la","di","des"}:
        surname-=1
    given, family = map(re.escape, (words[0], " ".join(words[surname:])))
    first = f"(?:{given}|{given[0]})"
    middle = r"(?: [^\W\d_]){0,3}"
    line=re.sub(r"(?i)\s*\(\s*(?:[bm]\.?s\.?c\.?|[bm]\.?eng\.?|m\.?a\.?|ph\.?d\.?)"
                r"(?:\s*[,;/]\s*(?:[bm]\.?s\.?c\.?|[bm]\.?eng\.?|m\.?a\.?|ph\.?d\.?))*\s*\)\s*$","",line)
    normalized=_author_text(line)
    text = " " + normalized + " "
    individual=re.sub(r"^(?:by|author|written by) ","",normalized).split()
    if (3<=len(words)<=5 and len(individual)==len(words) and min(len(words[0]),len(words[-1]))>=3
            and individual[0]==words[0] and individual[-1]==words[-1]
            and all((x==y or (min(len(x),len(y))==1 and x[0]==y[0]))
                    for x,y in zip(words[1:-1],individual[1:-1]))):
        return True
    # A repository may give two initials while the byline spells them
    # out. Require the complete surname including any particles.
    if surname>=2 and all(len(t)==1 for t in words[:surname]):
        parts=re.sub(r"^(?:by|author|written by) ","",normalized).split()
        if (len(parts)==len(words) and parts[surname:]==words[surname:] and
                [t[0] for t in parts[:surname]]==words[:surname]):
            return True
    if len(words)==2 and min(map(len,words))>=3:
        # A full extra middle name is permitted on a single byline only,
        # never by jumping across two authors or matching unrelated prose.
        if (len(individual)==3 and individual[0]==words[0] and individual[-1]==words[-1]
                and individual[1].isalpha() and individual[1] not in {"and","or","et","with","by"}):
            return True
    return (" " + " ".join(words) + " " in text or
            bool(re.search(rf" (?:{first}{middle} {family}|{family} {first}) ", text)))


def _year(value):
    year = re.search(r"\b(?:1[5-9]\d{2}|20\d{2}|21\d{2})\b", str(value or ""))
    return int(year[0]) if year else None


def parse_record(html, url, *, events=None, allow_interstitial=False, paper=None):
    """Only use bibliographic fields, never links in the abstract or recommended papers."""
    soup = BeautifulSoup(html, "html.parser")
    if _publisher_gate(soup):
        raise ValueError("publisher_verification_required")
    if _scitepress_host(url) or _ssrn_host(url):
        if allow_interstitial and not soup.select_one('meta[name="citation_pdf_url" i]'):
            page=_scitepress_page(soup,url,events if events is not None else [])
            if page:
                return {"publisher_page":page}
    fields = {}
    for tag in soup.find_all("meta", attrs={"name": True}):
        key = str(tag.get("name", "")).lower()
        content = str(tag.get("content", "")).strip()
        if content:
            fields.setdefault(key, []).append(content)
    for key,other in (("citation_title","bepress_citation_title"),("citation_title","dcterms.title"),
                      ("citation_author","bepress_citation_author"),("citation_author","dcterms.creator"),
                      ("citation_pdf_url","bepress_citation_pdf_url"),
                      ("citation_publication_date","bepress_citation_publication_date"),
                      ("dc.date.issued","dcterms.issued")):
        if not fields.get(key) and fields.get(other):
            fields[key]=fields[other]
    if not fields.get("citation_author") and fields.get("citation_authors"):
        fields["citation_author"]=[n.strip() for authors in fields["citation_authors"]
                                   for n in authors.split(";") if n.strip()]

    def values(*keys):
        return next((fields[k] for k in keys if k in fields), [])

    def first(*keys):
        return next(iter(values(*keys)), "")

    record = eprint_record_url(url)
    number = first("eprints.eprintid")
    if record and number and number != record.rstrip("/").split("/")[-1]:
        raise ValueError("repository_record_mismatch")
    links = fields.get("citation_pdf_url", []) + fields.get("dc.identifier", []) + fields.get("dc.identifier.uri", [])
    if _ssrn_host(url):
        # Use only explicitly published PDF links, never synthesize delivery URLs.
        numbers=_ssrn_ids(url)
        if len(numbers)==1 and re.fullmatch(r"[1-9]\d{0,11}",numbers[0]):
            number=numbers[0]
            if first("citation_doi") and normalize_doi(first("citation_doi"))!="10.2139/ssrn."+number:
                raise ValueError("repository_doi_conflict")
            if not first("citation_doi") and first("citation_title") and first("citation_author"):
                fields["citation_doi"]=["10.2139/ssrn."+number]
            if not fields.get("citation_pdf_url"):
                for a in soup.select('a[href]'):
                    absolute=https_url(urljoin(url,a["href"]))
                    if not absolute or not _ssrn_host(absolute):
                        continue
                    src=urlsplit(absolute)
                    if (re.fullmatch(r"(?i)/sol3/(?:papers/)?delivery\.cfm",src.path)
                            and _ssrn_ids(absolute)==[number]
                            and re.search(r"(?i)\b(?:download|pdf)\b",a.get_text(" ",strip=True))):
                        fields.setdefault("citation_pdf_url",[]).append(absolute)
                        links.append(absolute)
    if _scitepress_host(url):
        # Accept explicitly published paper files, never turn the HTML
        # reader URL into a guessed PDF or follow the related-paper sidebar.
        if events is not None:
            events.append(_scitepress_fields(soup,fields,url))
        _scitepress_reading_link(soup,url,fields,paper,events)
        if not first("citation_doi","dc.identifier.doi"):
            declared=set(filter(None,(normalize_doi(x) for x in fields.get("dc.identifier",[]))))
            if len(declared)==1:
                fields["citation_doi"]=list(declared)
        links=list(fields.get("citation_pdf_url",[]))
        if not links:
            links.extend(dest for dest in _scitepress_controls(soup,url) if re.fullmatch(
                r"(?i)/(?:DigitalLibrary/)?(?:Published)?Papers/\d{4}/([1-9]\d{1,9})/\1\.pdf",urlsplit(dest).path))
        links.extend(tag["href"] for tag in soup.select('link[rel~="alternate"][type="application/pdf"][href]'))
        if not links:
            for a in soup.select('a[href]'):
                if a.find_parent(["aside","nav","footer"]) or a.has_attr("hidden") or a.get('aria-hidden')=='true':
                    continue
                label=" ".join([a.get_text(" ",strip=True),a.get("title",""),a.get("aria-label",""),
                                *(img.get("alt","") for img in a.find_all("img"))])
                if re.search(r"(?i)\b(?:pdf|download paper|full paper)\b",label) and re.search(r"(?i)\.pdf(?:[?#]|$)",a["href"]):
                    links.append(a["href"])
        if events is not None:
            events.append({"repository_lookup":"scitepress_article","declared_pdfs":len(links),
                           "citation_title":bool(first("citation_title","dc.title")),
                           "citation_doi":bool(first("citation_doi","dc.identifier.doi"))})
    proceedings=_PROCEEDINGS.fullmatch(url)
    if proceedings:
        # Only the official file linked by this exact archive record,
        # including its year and track. Never synthesize a request.
        links=[link for link in (*links,*(a["href"] for a in soup.select("a[href]")))
               if _proceedings_pdf(url,https_url(urljoin(url,link)))]
        if not first("citation_title"):
            headings=[a.get_text(" ",strip=True) for a in soup.select("h1,h4") if len(a.get_text(strip=True))>15]
            if len(headings)==1:
                fields["citation_title"]=headings
        if not first("citation_publication_date","citation_date","dc.date.issued","dc.date"):
            fields["citation_date"]=[proceedings[1]]
    # Some EPrints installations only put the file in a download anchor.
    if record:
        links = [*links, *(a["href"] for a in soup.select("a[href]"))]
    elif (paper and not paper.get("doi") and not proceedings and not _ssrn_host(url)
          and not _scitepress_host(url) and not fields.get("citation_pdf_url")):
        # Use only explicitly identified full-text controls from the actual
        # record. The ordinary title, author, date and PDF checks still apply.
        links.extend(a["href"] for a in soup.select('link[type="application/pdf" i][rel~="alternate"][href]'))
        for a in soup.select('a[href]'):
            if (a.find_parent(["aside","nav","footer"]) or a.has_attr("hidden") or a.get("aria-hidden")=="true"
                    or a.find_parent(class_=re.compile("related|references|recommend|abstract",re.I))):
                continue
            value=a["href"]
            label=" ".join([a.get_text(" ",strip=True),a.get("title",""),a.get("aria-label","")])
            if (not _AUXILIARY.search(label) and
                    (re.fullmatch(r"(?i)/bitstreams/[a-z0-9-]{8,72}/download",value) or
                     re.fullmatch(r"(?i)(?:download(?:\s+(?:file|pdf|full text|document))?|view pdf|full text|pdf|全文下载)",label.strip()))):
                links.append(value)
    pdfs = []
    for link in links:
        if not re.search(r"\.pdf(?:[?#]|$)|/bitstreams?/|/viewcontent\.cgi\b", link, re.I) and link not in fields.get("citation_pdf_url", []):
            continue
        try:
            target = https_url(urljoin(url, link))
        except ValueError:
            continue
        if not target:
            continue
        if _scitepress_host(url) and not _scitepress_host(target):
            continue
        # A publisher may name a separate content host in citation_pdf_url.
        # Never follow an arbitrary off-site anchor. Every hop is HTTP-guarded.
        if (urlsplit(target).netloc.lower() != urlsplit(url).netloc.lower()
                and not (_scitepress_host(url) and _scitepress_host(target))
                and (record or link not in fields.get("citation_pdf_url", []))):
            continue
        path = unquote(urlsplit(target).path)
        if record and (eprint_record_url(target) != record or not path.lower().endswith(".pdf")):
            continue
        if _AUXILIARY.search(path.rsplit("/", 1)[-1]) or preview_url(target):
            continue
        if record:
            # A record can list both the old short path and the canonical link.
            suffix = _EPRINT.fullmatch(urlsplit(target).path)["file"]
            target = record + suffix
        if target not in pdfs:
            pdfs.append(target)
    if len(pdfs) != 1:
        raise ValueError("repository_multiple_files" if pdfs else "repository_pdf_not_listed")
    title = first("eprints.title", "citation_title", "dc.title")
    authors = [_author(v) for v in values("eprints.creators_name", "citation_author", "dc.creator", "dc.contributor.author")]
    year = _year(first("eprints.date", "citation_publication_date", "citation_date", "dc.date.issued", "dc.date"))
    doi = normalize_doi(first("citation_doi", "eprints.id_number", "dc.identifier.doi"))
    numbers = book_isbns({"isbns":values("citation_isbn","dc.identifier.isbn")})
    if not title or (not proceedings and (record or not (doi or numbers)) and (not authors or not authors[0] or not year)):
        raise ValueError("repository_metadata_incomplete")
    kind = first("eprints.type", "dc.type").lower()
    return {"title": title, "authors": authors, "year": year, "doi": doi, "isbns":numbers,
            "type": "dissertation" if "thesis" in kind or "dissertation" in kind else kind,
            "venue": first("eprints.institution", "citation_dissertation_institution", "dc.publisher"),
            "urls": {"landing": record or public_url(url), "pdf": pdfs[0]}}


def _entry_title(paper):
    """Some feeds include a separate resolver URL after the complete article title."""
    title=paper.get("title") or ""
    if not paper.get("doi") and work_kind(paper)=="article" and len(paper.get("authors") or [])>=2:
        m=re.fullmatch(r"(?is)(.{32,})\s*[:：]\s*(https://(?:dx\.)?doi\.org/10\.\d{4,9}/[^\s?#]+)\s*",title)
        if m and normalize_doi(m[2]) and "://" not in m[1]:
            return norm_title(m[1]),True
    return norm_title(title),False


def _delft_placeholder(paper,metadata):
    """Ignore a literal placeholder only on the exact approved Delft thesis."""
    if (work_kind(paper)!="thesis" or not paper.get("authors") or not paper.get("year")
            or metadata.get("year")!=paper["year"] or metadata.get("doi")):
        return False
    landing=metadata["urls"]["landing"]
    if not _DELFT.fullmatch(landing):
        return False
    resolved=landing.rstrip("/").split("/")[-1]
    if not any(item.rstrip("/") in {landing.rstrip("/"),"https://resolver.tudelft.nl/"+resolved}
               for item in repository_urls(paper)):
        return False
    if urlsplit(metadata["urls"]["pdf"]).hostname!="repository.tudelft.nl":
        return False
    authors=metadata.get("authors") or []
    return bool(authors and all(norm_title(a) in {"none none","none","null null"} for a in authors))


def _check_record(paper, metadata):
    if norm_title(metadata["title"]) not in {norm_title(paper.get("title") or ""),_entry_title(paper)[0]}:
        raise ValueError("repository_record_mismatch")
    proceedings=_PROCEEDINGS.fullmatch(metadata["urls"]["landing"])
    if proceedings and not paper.get("doi"):
        if (not _proceedings_pdf(metadata["urls"]["landing"],metadata["urls"]["pdf"])
                or metadata.get("year")!=paper.get("year") or metadata.get("doi")):
            raise ValueError("repository_record_mismatch")
        if metadata.get("authors") and not _author_match(paper["authors"][0],metadata["authors"][0]):
            raise ValueError("repository_author_mismatch")
        return
    if ssrn_record(paper):
        if not _ssrn_host(metadata["urls"]["pdf"]):
            raise ValueError("repository_record_mismatch")
        ids=_ssrn_ids(metadata["urls"]["pdf"])
        if ids and ids!=[ssrn_record(paper).rsplit(".",1)[1]]:
            raise ValueError("repository_record_mismatch")
        if not metadata.get("doi") or normalize_doi(metadata["doi"])!=normalize_doi(ssrn_record(paper)):
            raise ValueError("repository_doi_conflict")
        return
    if scitepress_record(paper):
        if not _scitepress_host(metadata["urls"]["pdf"]):
            raise ValueError("repository_record_mismatch")
        if not metadata.get("doi") or normalize_doi(metadata["doi"])!=normalize_doi(scitepress_record(paper)):
            raise ValueError("repository_doi_conflict")
        authors=paper.get("authors") or []
        if authors and metadata["authors"] and not _author_match(authors[0],metadata["authors"][0]):
            raise ValueError("repository_author_mismatch")
        if paper.get("year") and metadata.get("year") and _year(paper["year"])!=metadata["year"]:
            raise ValueError("repository_year_mismatch")
        return
    if work_kind(paper) in {"book","chapter"}:
        expected = normalize_doi(paper.get("doi"))
        if expected and metadata["doi"] and expected != metadata["doi"]:
            raise ValueError("repository_doi_conflict")
        numbers = book_isbns(paper)
        if metadata["isbns"] and numbers and not set(numbers).intersection(metadata["isbns"]):
            raise ValueError("book_isbn_mismatch")
        if (expected and expected == metadata["doi"]) or (numbers and metadata["isbns"]):
            return
    authors = paper.get("authors") or []
    if authors and (not metadata["authors"] or not _author_match(authors[0], metadata["authors"][0])) and not _delft_placeholder(paper,metadata):
        raise ValueError("repository_author_mismatch")
    if paper.get("year") and _year(paper["year"]) != metadata["year"]:
        raise ValueError("repository_year_mismatch")
    if metadata["doi"] and metadata["doi"] != normalize_doi(paper.get("doi")):
        raise ValueError("repository_doi_conflict")


def _read_response(response, output, limit, *, events=None, allow_interstitial=False, paper=None,checkpoint=None):
    blocks = response.iter_content(chunk_size=16384)
    head = next(blocks, b"")
    if checkpoint is not None and output is not None:
        from .public_pdf import _validator
        can_resume=(_validator(response.headers) and response.headers.get("Content-Length","").isdigit()
                    and response.headers.get("Content-Encoding","identity").lower()=="identity")
        if response.status_code==206 or (head.startswith(b"%PDF-") and can_resume):
            checkpoint.receive(response,head,blocks,output,events)
            return None
    if head.startswith(b"%PDF-"):
        if output is None:
            raise ValueError("repository_metadata_incomplete")
        length = response.headers.get("Content-Length", "")
        if length.isdigit() and not response.headers.get("Content-Encoding") and int(length) > limit:
            raise ValueError("file_too_large")
        part = output.with_suffix(output.suffix + ".part")
        try:
            with part.open("wb") as file:
                if len(head) > limit:
                    raise ValueError("file_too_large")
                file.write(head)
                for block in blocks:
                    if file.tell() + len(block) > limit:
                        raise ValueError("file_too_large")
                    file.write(block)
            with part.open("rb") as file:
                file.seek(max(0, part.stat().st_size - 1024))
                if b"%%EOF" not in file.read():
                    raise ValueError("partial_download")
            part.replace(output)
        finally:
            part.unlink(missing_ok=True)
        return None
    if "html" not in response.headers.get("Content-Type", "").lower() and not head.lstrip().startswith(b"<"):
        raise ValueError("not_a_pdf")
    html = bytearray(head)
    for block in blocks:
        if len(html) + len(block) > 2_000_000:
            raise ValueError("repository_page_too_large")
        html.extend(block)
    return parse_record(bytes(html),response.url,events=events,allow_interstitial=allow_interstitial,paper=paper)


def fetch_repository(paper, output, config, events):
    """Installed HTTP guard controls destination, TLS, credentials and rate limits."""
    urls = repository_urls(paper)
    if not urls:
        return {"success": False, "error": "repository_pdf_not_listed", "events": events}
    context=paper.get("_repair") or {}
    if ssrn_record(paper):
        if any(host=="ssrn.com" or host.endswith(".ssrn.com") for host in context.get("blocked_hosts",[])):
            return {"success":False,"error":"prior_source_blocked","events":events}
        if context.get("record_timeout"):
            # The DOI resolver already timed out on this record. Give the
            # canonical abstract page its own opportunity within the same budget.
            urls=[ssrn_landing(paper)]
            events.append({"repository_lookup":"ssrn_abstract_record"})
    record = eprint_record_url(urls[0])
    volume = work_kind(paper) in {"book", "chapter"}
    error = "repository_pdf_not_listed"
    with requests.Session() as session:
        session.trust_env = False
        session.max_redirects = 5
        for start in urls:
            url = start
            try:
                interstitial=False
                for step in range(3 if scitepress_record(paper) else 2):
                    if volume and preview_url(url):
                        raise ValueError("book_preview")
                    checkpoint=None
                    options={}
                    if (output is not None and config.get("repository_checkpoints") and config.get("state_dir")
                            and paper.get("id") and not normalize_doi(paper.get("doi"))):
                        from .repository_transfer import Checkpoint
                        checkpoint=Checkpoint(config["state_dir"],paper,url,config["max_pdf_bytes"])
                        options["headers"]=checkpoint.headers()
                    with session.get(url, stream=True, timeout=(8, config["read_timeout"]),**options) as response:
                        if response.status_code == 206 and (not checkpoint or not checkpoint.offset):
                            raise ValueError("partial_download")
                        if record and step == 0 and output is not None and response.status_code in (404, 410):
                            # Some repositories retire the page while continuing to serve
                            # the catalogued file. Never guess filenames or other records.
                            direct = https_url(paper["urls"].get("pdf"))
                            if eprint_record_url(direct) == record and urlsplit(direct).path.lower().endswith(".pdf"):
                                url = direct
                                continue
                        if response.status_code not in (200,206):
                            if response.status_code == 429 or (events and events[-1].get("error") == "rate_limited"):
                                raise ValueError("rate_limited")
                            if response.status_code in (401,403,407):
                                return {"success":False,"error":"source_access_blocked","events":events}
                            error = "repository_http_error"
                            break
                        if record and eprint_record_url(response.url) != record:
                            raise ValueError("repository_record_mismatch")
                        if _PROCEEDINGS.fullmatch(start) and (
                                (not step and response.url!=start) or (step and not _proceedings_pdf(start,response.url))):
                            raise ValueError("repository_record_mismatch")
                        if ssrn_record(paper):
                            ids=_ssrn_ids(response.url)
                            if not _ssrn_host(response.url) or ids and ids!=[ssrn_record(paper).rsplit(".",1)[1]]:
                                raise ValueError("repository_record_mismatch")
                        if scitepress_record(paper) and not _scitepress_host(response.url):
                            raise ValueError("repository_record_mismatch")
                        if volume and preview_url(response.url):
                            raise ValueError("book_preview")
                        if output is None and paper.get("id") and "html" not in response.headers.get("Content-Type","").lower():
                            return {"success":False,"error":"not_an_html_record","events":events}
                        metadata = _read_response(response,output,config["max_pdf_bytes"],events=events,paper=paper,checkpoint=checkpoint,
                                                  allow_interstitial=not step and bool(scitepress_record(paper)))
                        if metadata is None:
                            return {"success": True, "source_url": public_url(response.url),
                                    "record_url": record or public_url(start), "events": events}
                        if output is None:
                            if paper.get("id") and not paper.get("doi") and metadata.get("urls"):
                                # A read-only diagnostic of the first bibliographic record.
                                # End here even if a full-text URL was declared.
                                return {"success":True,"events":events,"record_fields":{
                                    "same_title":norm_title(metadata["title"])==norm_title(paper.get("title") or ""),
                                    "year":metadata.get("year"),
                                    "first_author":(metadata.get("authors") or [""])[0][:110],
                                    "authors":len(metadata.get("authors",[]))}}
                            if scitepress_record(paper) and metadata.get("publisher_page") and not step:
                                interstitial=True
                                url=metadata["publisher_page"]
                                continue
                            if scitepress_record(paper):
                                _check_record(paper,metadata)
                                return {"success":True,"paper":metadata,"events":events}
                            if volume:
                                _check_record(paper,metadata)
                                return {"success":True,"paper":metadata,"events":events}
                            if not record:
                                raise ValueError("repository_record_mismatch")
                            return {"success": True, "paper": metadata}
                        if not step and metadata.get("publisher_page"):
                            interstitial=True
                            url=metadata["publisher_page"]
                            continue
                        if step>int(interstitial):
                            raise ValueError("repository_pdf_not_listed")
                        _check_record(paper, metadata)
                        url = metadata["urls"]["pdf"]
            except requests.RequestException as exc:
                error = "timeout" if isinstance(exc, requests.Timeout) else "network_error"
                if checkpoint and checkpoint.file.is_file() and checkpoint.marker.is_file():
                    events.append({"repository_lookup":"repository_checkpoint","received_bytes":checkpoint.file.stat().st_size})
                    break
                if any(e.get("error")=="prior_source_blocked" for e in events):
                    error="prior_source_blocked"
                    break
                if events and events[-1].get("error") == "rate_limited":
                    error = "rate_limited"
                    break
                if (not step and start==ssrn_record(paper) and ssrn_landing(paper) not in urls
                        and isinstance(exc,(requests.ConnectionError,requests.Timeout))
                        and not isinstance(exc,requests.exceptions.SSLError)
                        and not any(e.get("status_code") in {401,403,407,429,503} for e in events)):
                    urls.append(ssrn_landing(paper))
                    events.append({"repository_lookup":"ssrn_abstract_record"})
            except ValueError as exc:
                error = str(exc) if re.fullmatch(r"[a-z_]{1,90}", str(exc)) else "repository_metadata_incomplete"
                if (error=="repository_pdf_not_listed" and scitepress_record(paper)
                        and output is not None and paper.get("_repair") is not None and not step):
                    _check_online_edition(session,paper,events,config["read_timeout"])
                if error=="publisher_verification_required":
                    events.append({"url":public_url(response.url),"error":error})
                if error not in {"repository_pdf_not_listed", "repository_metadata_incomplete", "not_a_pdf"}:
                    break
    return {"success": False, "error": error, "events": events}


def _delft_title_pages(path,paper,info,source_url,record_url):
    """Delft theses may put a second title/degree page after the graphic cover."""
    if (not path or work_kind(paper)!="thesis" or info["page_count"]<12 or not paper.get("authors")
            or not _year(paper.get("year")) or not re.fullmatch(
                r"https://repository\.tudelft\.nl/file/File_[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}",source_url)):
        return None
    canonical=record_url.replace("https://resolver.tudelft.nl/uuid:","https://repository.tudelft.nl/record/uuid:",1)
    if not _DELFT.fullmatch(canonical):
        return None
    import pymupdf
    with pymupdf.open(path) as pdf:
        pages=[pdf[i].get_text()[:4200] for i in range(3)]
    title=norm_title(paper["title"])
    if len(title)<25:
        return None
    def same_title(text):
        parts=[norm_title(v) for v in text.splitlines() if v.strip()]
        for i in range(min(16,len(parts))):
            for end in range(i+1,min(i+8,len(parts))+1):
                printed=" ".join(parts[i:end])
                if printed==title:
                    return True
                if (len(title)>=32 and sum(len(w)==1 for w in printed.split())>=8
                        and printed.replace(" ","")==title.replace(" ","")):
                    return True
        return False
    def author(text):
        return any(_author_match(paper["authors"][0],line) for line in text.splitlines() if line.strip())
    if (not same_title(pages[0]) or not author(pages[0]) or not re.search(
            r"(?i)\b(?:TU Delft|Delft TU|Delft University of Technology)\b",pages[0])):
        return None
    year=str(_year(paper["year"]))
    dates=set(re.findall(r"\b(?:19|20)\d{2}\b",pages[0]))
    if dates and year not in dates:
        return None
    for i,text in enumerate(pages[1:],2):
        if (re.search(r"(?im)^\s*(?:references|bibliography|contents|abstract)\s*$",text)
                or re.search(r"(?i)\b10\.\d{4,9}/|preview only",text)):
            break
        if not re.search(r"\b"+year+r"\b",text) or not author(text[:1500]):
            continue
        repeated=same_title(text) and re.search(r"(?i)\b(?:thesis|degree of master|master of science|doctoral)\b",text)
        student=re.search(r"(?im)^\s*student\s*:\s*([^\n]+)",text)
        committee=(student and _author_match(paper["authors"][0],student[1])
                   and re.search(r"(?i)\bgraduation committee\b",text)
                   and re.search(r"(?i)\bDelft\b[^\n]{0,50}\b"+year+r"\b",text))
        if repeated or committee:
            return {"valid":True,"identity_status":"verified","error":"",
                    "identity_evidence":{"kind":"repository_cover","record":record_url,"source_url":source_url,
                    "year":int(year),"pages":[1,i],"matched":["title","first_author","year","delft_degree_page"]}}
    return None


def verify_cover(paper, info, source_url, record_url, *, path=None):
    """Independent cover evidence for a catalogue entry that has no DOI."""
    expected = {public_url(url) for url in repository_urls(paper)}
    if record_url not in expected or not source_url.startswith("https://") or not https_url(source_url):
        return {"error": "repository_record_mismatch"}
    record = eprint_record_url(record_url)
    if record and (eprint_record_url(source_url) != record or not urlsplit(source_url).path.lower().endswith(".pdf")):
        return {"error": "repository_record_mismatch"}
    if re.search(r"(?im)^\s*(?:book of abstracts|abstract book|collection of abstracts|会议摘要集)\s*$",
                 info["first_page_text"][:1200]) and work_kind(paper) in {"article","thesis"}:
        return {"error":"abstract_collection"}
    if info["doi_candidates"] or info.get("publication_dois"):
        return {"error": "repository_doi_conflict"}
    if info["page_count"] < 2 or _AUXILIARY.search(unquote(urlsplit(source_url).path).rsplit("/", 1)[-1]):
        return {"error": "suspicious_pdf"}
    delft=_delft_title_pages(path,paper,info,source_url,record_url)
    if delft:
        return delft
    title,extra_url = _entry_title(paper)
    cover = info["first_page_text"][:4500]
    raw_lines=[line.strip() for line in cover.splitlines() if line.strip()]
    lines = list(filter(None, map(norm_title, raw_lines)))
    if len(title) < 15 or not any(
        " ".join(lines[i:j]) == title for i in range(min(20, len(lines)))
        for j in range(i+1, min(i+10, len(lines))+1)
    ):
        return {"error": "title_mismatch", "identity_status": "mismatch"}
    authors = paper.get("authors") or []
    if not authors or not any(_author_match(authors[0], line) for line in raw_lines):
        return {"error": "repository_author_mismatch"}
    if _PROCEEDINGS.fullmatch(record_url):
        if not _proceedings_pdf(record_url,source_url):
            return {"error":"repository_record_mismatch"}
        if (len(authors)>1 and not any(_author_match(authors[1],line) for line in raw_lines[:32])):
            return {"error":"repository_author_mismatch"}
    if extra_url and (len(authors)<2 or not any(_author_match(authors[1],line) for line in lines[:30])):
        return {"error":"repository_author_mismatch"}
    year = _year(paper.get("year"))
    if not year or not re.search(rf"\b{year}\b", cover):
        return {"error": "repository_year_mismatch"}
    thesis = work_kind(paper) == "thesis"
    master_page=(
        info.get("page_count",0)>=12 and re.search(r"(?i)\buniversi(?:ty|t[a-zà-ÿ]*|dade)\b",cover)
        and re.search(r"(?im)^\s*master[’']s\s+(?:degree\s+)?in\s+\w+",cover)
        and re.search(r"(?im)^\s*(?:co[- ])?supervisor\s*:",cover)
        and not re.search(r"(?im)^\s*(?:research proposal|abstracts?|curriculum vitae)\s*$",cover))
    if thesis and not master_page and not re.search(
            r"\b(?:thesis|dissertation|doctoral|doctor of philosophy|doktor[- ]ingenieur|"
            r"thèse de doctorat|tese de doutoramento|dissertação de mestrado)\b|学位论文", cover, re.I):
        return {"error": "repository_thesis_unverified"}
    matched = ["title", "first_author", "year"]
    if extra_url:
        matched.extend(["second_author","trailing_resolver_separated"])
    if thesis:
        matched.append("thesis_declaration")
    return {"valid": True, "identity_status": "verified", "error": "",
            "identity_evidence": {"kind": "repository_cover", "record": record_url,
                                  "source_url": source_url, "year": year, "pages": [1],
                                  "matched": matched}}
