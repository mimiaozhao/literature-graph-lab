"""Read public academic records and their primary PDFs inside the guarded HTTP worker."""
from __future__ import annotations

import re
from urllib.parse import unquote, urljoin, urlsplit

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


def repository_urls(paper):
    urls = paper.get("urls") or {}
    pdf = https_url(urls.get("pdf"))
    landing = https_url(urls.get("landing"))
    record = eprint_record_url(landing) or eprint_record_url(pdf)
    if record:
        return [record]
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
    family, comma, given = value.partition(",")
    return (given.strip() + " " + family.strip()) if comma else value.strip()


def _author_match(name, line):
    """Require the given name or its initial beside the exact family name."""
    words = norm_title(_author(name)).split()
    full = "".join(words)
    if re.fullmatch(r"[\u3400-\u9fff]{2,5}", full):
        # Chinese names often appear as a single token followed by 著 or 主编.
        pattern = " *".join(full)
        return bool(re.search(rf"(?:^| ){pattern}(?:编著|主编|著|编|等)?(?= |$)", norm_title(line)))
    if len(words) < 2 or len(words[-1]) < 2:
        return False
    given, family = map(re.escape, (words[0], words[-1]))
    first = f"(?:{given}|{given[0]})"
    middle = r"(?: [^\W\d_]){0,3}"
    text = " " + norm_title(line) + " "
    return (" " + " ".join(words) + " " in text or
            bool(re.search(rf" (?:{first}{middle} {family}|{family} {first}) ", text)))


def _year(value):
    year = re.search(r"\b(?:1[5-9]\d{2}|20\d{2}|21\d{2})\b", str(value or ""))
    return int(year[0]) if year else None


def parse_record(html, url):
    """Only use bibliographic fields, never links in the abstract or recommended papers."""
    soup = BeautifulSoup(html, "html.parser")
    fields = {}
    for tag in soup.find_all("meta", attrs={"name": True}):
        key = str(tag.get("name", "")).lower()
        content = str(tag.get("content", "")).strip()
        if content:
            fields.setdefault(key, []).append(content)

    def values(*keys):
        return next((fields[k] for k in keys if k in fields), [])

    def first(*keys):
        return next(iter(values(*keys)), "")

    record = eprint_record_url(url)
    number = first("eprints.eprintid")
    if record and number and number != record.rstrip("/").split("/")[-1]:
        raise ValueError("repository_record_mismatch")
    links = fields.get("citation_pdf_url", []) + fields.get("dc.identifier", []) + fields.get("dc.identifier.uri", [])
    # Some EPrints installations only put the file in a download anchor.
    if record:
        links = [*links, *(a["href"] for a in soup.select("a[href]"))]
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
        # A publisher may name a separate content host in citation_pdf_url.
        # Never follow an arbitrary off-site anchor. Every hop is HTTP-guarded.
        if (urlsplit(target).netloc.lower() != urlsplit(url).netloc.lower()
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
    if not title or ((record or not (doi or numbers)) and (not authors or not authors[0] or not year)):
        raise ValueError("repository_metadata_incomplete")
    kind = first("eprints.type", "dc.type").lower()
    return {"title": title, "authors": authors, "year": year, "doi": doi, "isbns":numbers,
            "type": "dissertation" if "thesis" in kind or "dissertation" in kind else kind,
            "venue": first("eprints.institution", "citation_dissertation_institution", "dc.publisher"),
            "urls": {"landing": record or public_url(url), "pdf": pdfs[0]}}


def _check_record(paper, metadata):
    if norm_title(metadata["title"]) != norm_title(paper.get("title") or ""):
        raise ValueError("repository_record_mismatch")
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
    if authors and (not metadata["authors"] or not _author_match(authors[0], metadata["authors"][0])):
        raise ValueError("repository_author_mismatch")
    if paper.get("year") and _year(paper["year"]) != metadata["year"]:
        raise ValueError("repository_year_mismatch")
    if metadata["doi"] and metadata["doi"] != normalize_doi(paper.get("doi")):
        raise ValueError("repository_doi_conflict")


def _read_response(response, output, limit):
    blocks = response.iter_content(chunk_size=16384)
    head = next(blocks, b"")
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
    return parse_record(bytes(html), response.url)


def fetch_repository(paper, output, config, events):
    """Installed HTTP guard controls destination, TLS, credentials and rate limits."""
    urls = repository_urls(paper)
    if not urls:
        return {"success": False, "error": "repository_pdf_not_listed", "events": events}
    record = eprint_record_url(urls[0])
    volume = work_kind(paper) in {"book", "chapter"}
    error = "repository_pdf_not_listed"
    with requests.Session() as session:
        session.trust_env = False
        session.max_redirects = 5
        for start in urls:
            url = start
            try:
                for step in range(2):
                    if volume and preview_url(url):
                        raise ValueError("book_preview")
                    with session.get(url, stream=True, timeout=(8, config["read_timeout"])) as response:
                        if response.status_code == 206:
                            raise ValueError("partial_download")
                        if record and step == 0 and output is not None and response.status_code in (404, 410):
                            # Some repositories retire the page while continuing to serve
                            # the catalogued file. Never guess filenames or other records.
                            direct = https_url(paper["urls"].get("pdf"))
                            if eprint_record_url(direct) == record and urlsplit(direct).path.lower().endswith(".pdf"):
                                url = direct
                                continue
                        if response.status_code != 200:
                            if response.status_code == 429 or (events and events[-1].get("error") == "rate_limited"):
                                raise ValueError("rate_limited")
                            error = "source_access_blocked" if response.status_code in (401, 403) else "repository_http_error"
                            break
                        if record and eprint_record_url(response.url) != record:
                            raise ValueError("repository_record_mismatch")
                        if volume and preview_url(response.url):
                            raise ValueError("book_preview")
                        metadata = _read_response(response, output, config["max_pdf_bytes"])
                        if metadata is None:
                            return {"success": True, "source_url": public_url(response.url),
                                    "record_url": record or public_url(start), "events": events}
                        if output is None:
                            if not record:
                                raise ValueError("repository_record_mismatch")
                            return {"success": True, "paper": metadata}
                        if step:
                            raise ValueError("repository_pdf_not_listed")
                        _check_record(paper, metadata)
                        url = metadata["urls"]["pdf"]
            except requests.RequestException as exc:
                error = "timeout" if isinstance(exc, requests.Timeout) else "network_error"
                if events and events[-1].get("error") == "rate_limited":
                    error = "rate_limited"
                    break
            except ValueError as exc:
                error = str(exc) if re.fullmatch(r"[a-z_]{1,90}", str(exc)) else "repository_metadata_incomplete"
                if error not in {"repository_pdf_not_listed", "repository_metadata_incomplete", "not_a_pdf"}:
                    break
    return {"success": False, "error": error, "events": events}


def verify_cover(paper, info, source_url, record_url):
    """Independent cover evidence for a catalogue entry that has no DOI."""
    expected = {public_url(url) for url in repository_urls(paper)}
    if record_url not in expected or not source_url.startswith("https://") or not https_url(source_url):
        return {"error": "repository_record_mismatch"}
    record = eprint_record_url(record_url)
    if record and (eprint_record_url(source_url) != record or not urlsplit(source_url).path.lower().endswith(".pdf")):
        return {"error": "repository_record_mismatch"}
    if info["doi_candidates"] or info.get("publication_dois"):
        return {"error": "repository_doi_conflict"}
    if info["page_count"] < 2 or _AUXILIARY.search(unquote(urlsplit(source_url).path).rsplit("/", 1)[-1]):
        return {"error": "suspicious_pdf"}
    title = norm_title(paper.get("title") or "")
    cover = info["first_page_text"][:4500]
    lines = list(filter(None, map(norm_title, cover.splitlines())))
    if len(title) < 15 or not any(
        " ".join(lines[i:j]) == title for i in range(min(20, len(lines)))
        for j in range(i+1, min(i+10, len(lines))+1)
    ):
        return {"error": "title_mismatch", "identity_status": "mismatch"}
    authors = paper.get("authors") or []
    if not authors or not any(_author_match(authors[0], line) for line in lines):
        return {"error": "repository_author_mismatch"}
    year = _year(paper.get("year"))
    if not year or not re.search(rf"\b{year}\b", cover):
        return {"error": "repository_year_mismatch"}
    thesis = work_kind(paper) == "thesis"
    if thesis and not re.search(
            r"\b(?:thesis|dissertation|doctoral|doctor of philosophy)\b|学位论文", cover, re.I):
        return {"error": "repository_thesis_unverified"}
    matched = ["title", "first_author", "year"]
    if thesis:
        matched.append("thesis_declaration")
    return {"valid": True, "identity_status": "verified", "error": "",
            "identity_evidence": {"kind": "repository_cover", "record": record_url,
                                  "source_url": source_url, "year": year, "pages": [1],
                                  "matched": matched}}
