"""Source-aware scholarly metadata clients. No browser state is used."""
from __future__ import annotations

import hashlib
import html
import json
import os
import re
import sqlite3
import threading
import time
import unicodedata
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlparse

import requests

from .publication_identity import normalize_publication_text, printed_doi, publication_proofs
from .books import book_isbns, isbn13, isbns, work_kind

DOI_RE = re.compile(r"10\.\d{4,9}/[^\s<>\"{}]+", re.I)
BASES = {"semantic_scholar": "https://api.semanticscholar.org/graph/v1", "openalex": "https://api.openalex.org", "crossref": "https://api.crossref.org"}
S2_FIELDS = "paperId,externalIds,title,authors,year,abstract,publicationTypes,citationCount,referenceCount,url,openAccessPdf,venue"
_LOCK = threading.RLock()


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


def normalize_doi(value: str | None) -> str:
    value = unicodedata.normalize("NFKC", str(value or "")).strip()
    value = re.sub(r"^doi\s*:\s*", "", value, flags=re.I)
    if re.match(r"^https?://(?:dx\.)?doi\.org/", value, flags=re.I):
        # Drop URL-only query/fragment before unquoting the actual DOI suffix.
        value = re.split(r"[?#]", value, maxsplit=1)[0]
    value = unquote(value)
    value = re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi\s*:\s*)", "", value, flags=re.I)
    match = DOI_RE.fullmatch(value.rstrip(".,;"))
    return match.group(0).rstrip(".,;").lower() if match else ""


def norm_title(value: str) -> str:
    return re.sub(r"[^\w]+", " ", unicodedata.normalize("NFKC", html.unescape(value)).casefold()).strip()


def title_similarity(a: str, b: str) -> float:
    from difflib import SequenceMatcher
    aa, bb = norm_title(a), norm_title(b)
    if not aa or not bb:
        return 0.0
    return max(SequenceMatcher(None, aa, bb).ratio(), len(set(aa.split()) & set(bb.split())) / max(len(set(aa.split())), len(set(bb.split()))))


def extract_pdf_metadata(path: str | Path) -> dict:
    """Inspect front matter only; references must never nominate the seed DOI."""
    import pymupdf as fitz
    with fitz.open(path) as doc:
        if not doc.page_count or doc.needs_pass:
            raise ValueError("empty_or_encrypted_pdf")
        texts = [doc[i].get_text() for i in range(min(3, doc.page_count))]
        front = re.split(r"(?im)^\s*(?:references|bibliography|参考文献)\s*$", "\n".join(texts))[0]
        first = re.split(r"(?im)^\s*(?:references|bibliography|参考文献)\s*$", texts[0])[0]
        metadata = doc.metadata or {}
        # arXiv's vertical first-page stamp is a direct identifier for its
        # e-print. Keep this as separate evidence: it is not a DOI printed in
        # the PDF and must never be mixed into doi_candidates/publication_dois.
        arxiv_stamps = []
        page0 = doc[0]
        for block in page0.get_text("dict").get("blocks", []):
            for line in block.get("lines", []):
                line_text = " ".join(str(span.get("text") or "") for span in line.get("spans", []))
                match = re.fullmatch(r"\s*arxiv\s*:\s*(\d{4}\.\d{4,5})(?:v(\d+))?\s*(?:\[[^\]]+\])?\s*(?:\d{1,2}\s+[A-Za-z]{3}\s+\d{4})?\s*", line_text, re.I)
                if not match:
                    continue
                x0, y0, x1, y1 = line.get("bbox", (0, 0, 0, 0))
                # Standard arXiv PDFs place the stamp vertically in the outer
                # left margin. Requiring both its narrow edge location and tall
                # bounding box excludes ordinary body/citation mentions.
                # Older narrow proceedings pages retain a fixed 20 pt
                # arXiv mark even when the page is only about 408 pt wide.
                narrow_margin = (
                    page0.rect.width < 480 and 0 <= x0 < page0.rect.width * .04
                    and x1 <= min(39, page0.rect.width * .10)
                    and tuple(line.get("dir",())) == (0.0,-1.0)
                    and re.fullmatch(r"arXiv:\d{4}\.\d{4,5}v\d+\s+\[[^\]]+\]\s+\d{1,2}\s+[A-Za-z]{3}\s+\d{4}",line_text.strip(),re.I)
                )
                # Older US-letter submissions can have a centered 20 pt
                # stamp shifted inward. Require all the stamp typography and
                # date fields before admitting this additional margin.
                shifted_stamp = (
                    500 <= page0.rect.width <= 650 and 0 <= x0 <= page0.rect.width*.065
                    and x1 <= min(65,page0.rect.width*.105)
                    and abs((y0+y1)/2-page0.rect.height/2) <= page0.rect.height*.045
                    and tuple(line.get("dir",())) == (0.0,-1.0)
                    and all(19.5 <= s.get("size",0) <= 20.5 for s in line.get("spans",[]))
                    and re.fullmatch(r"arXiv:\d{4}\.\d{4,5}v[1-9]\d*\s+\[[^\]]+\]\s+\d{1,2}\s+[A-Za-z]{3}\s+\d{4}",line_text.strip(),re.I)
                )
                if not narrow_margin and not shifted_stamp and (x0 >= page0.rect.width * .08 or x1 > page0.rect.width * .08):
                    continue
                if y1 - y0 < page0.rect.height * .35:
                    continue
                arxiv_stamps.append({"arxiv_id": match.group(1), "version": int(match.group(2)) if match.group(2) else None,
                                     "page": 1, "bbox": [round(float(v), 2) for v in (x0, y0, x1, y1)], "text": line_text.strip()})
        # DOI printed in first-page publication header/footer or metadata only.
        # Restrict explicit DOI evidence; incidental DOIs in later prose cannot seed.
        doi_text = normalize_publication_text(first + "\n" + " ".join(str(metadata.get(k) or "") for k in ("subject", "keywords")))
        matches = re.finditer(r"(?:https?://(?:dx\.)?doi\.org/|(?<![\w.-])(?:https?://)?(?:www\.)?pnas\.org/cgi/doi/|\bdoi\s*[:：]?\s*)(10\.\d{4,9}/[^\s<>\"{}]+)", doi_text, re.I)
        # PNAS prints its publication DOI in a /cgi/doi/ footer. A nearby
        # /lookup/suppl/doi:.../-/DCSupplemental URL is an asset link, not a
        # distinct article DOI; never nominate that suffix as the paper ID.
        explicit = []
        # APS author manuscripts identify the version of record on a cover
        # with a labelled, first-party journal link.
        for cover in re.finditer(r'the\s+final\s+publication\s+is\s+available\s+at:\s*'
                r'https://journals\.aps\.org/[a-z]+/abstract/(10\.1103/[a-z0-9.]+)', doi_text, re.I):
            explicit.append(cover.group(1))
        for match in matches:
            prefix = re.sub(r"\s+", "", doi_text[max(0, match.start()-80):match.start()])
            if re.search(r"/lookup/suppl/$", prefix, re.I):
                continue
            if not re.search(r"/-/DCSupplemental", match[1], re.I):
                explicit.append(match[1])
        # A wrapped printed DOI may be complete in its own PDF hyperlink.
        # Corroborate the whole link in visible front matter before replacing
        # a truncated token; unrelated hyperlinks do not nominate an identity.
        compact_first = re.sub(r"\s+", "", first).lower()
        publication_dois, links = [], set()
        for link in doc[0].get_links():
            uri = str(link.get("uri") or "")
            parsed = urlparse(uri)
            if parsed.scheme not in {"http", "https"}:
                continue
            host = (parsed.hostname or "").lower()
            if host in {"doi.org", "dx.doi.org"}:
                linked = normalize_doi(uri)
                if linked:
                    links.add(linked)
                if linked and ("doi.org/" + linked) in compact_first:
                    explicit = [x for x in explicit if not (
                        linked.startswith(x.lower()) and x.lower() != linked)]
                    explicit.append(linked)
            # Publisher Crossmark badges encode the article DOI in a query.
            # Accept only the exact Crossref host/path and a first-page header
            # badge, never a later reference or an arbitrary doi query string.
            elif host == "crossmark.crossref.org" and parsed.path.rstrip("/") == "/dialog":
                query = parse_qs(parsed.query)
                box = link.get("from")
                if query.get("domain") == ["pdf"] and box is not None and box.y1 < doc[0].rect.height * .3:
                    linked = normalize_doi(query.get("doi", [""])[0])
                    if linked:
                        explicit.append(linked)
                        publication_dois.append(linked)
        proofs = publication_proofs(doc, texts, first, links, normalize_doi)
        printed = list(dict.fromkeys(d for d in (normalize_doi(printed_doi(x)) for x in explicit) if d))
        publication_dois.extend(item["doi"] for item in proofs)
        dois = list(dict.fromkeys(printed + publication_dois))
        meta_title = str(metadata.get("title") or "").strip()
        if not meta_title or len(meta_title) < 10 or re.search(r"(?:untitled|microsoft word|\.pdf$|\.docx?$)", meta_title, re.I):
            spans = []
            for block in doc[0].get_text("dict").get("blocks", []):
                for line in block.get("lines", []):
                    text = " ".join(s.get("text", "") for s in line.get("spans", [])).strip()
                    size = max((s.get("size", 0) for s in line.get("spans", [])), default=0)
                    if len(text) >= 8 and line.get("bbox", (0, 0, 0, 0))[1] < doc[0].rect.height * .6:
                        spans.append((size, text))
            if spans:
                max_size = max(s[0] for s in spans)
                meta_title = " ".join(text for size, text in spans if size >= max_size - .8)[:500]
        return {"doi": dois[0] if len(dois) == 1 else "", "doi_candidates": dois,
                "publication_dois": list(dict.fromkeys(publication_dois)), "publication_proofs": proofs,
                "printed_dois": printed, "arxiv_stamps": arxiv_stamps, "title": meta_title,
                "front_text": front[:40000], "first_page_text": first[:20000], "page_count": doc.page_count}


def _abstract(inv: dict | None) -> str:
    if not inv:
        return ""
    positions = {p: word for word, idxs in inv.items() for p in idxs}
    return " ".join(positions[p] for p in sorted(positions))


def _paper(data: dict, provider: str) -> dict:
    now = data.get("_litgraph_fetched_at") or utcnow()
    ids, doi, title, authors, year, abstract, typ, landing, pdf, metrics = {}, "", "", [], None, "", "", "", "", {}
    if provider == "semantic_scholar":
        doi = normalize_doi((data.get("externalIds") or {}).get("DOI"))
        ids["semantic_scholar"] = data.get("paperId", "")
        title, authors, year = data.get("title") or "", [a.get("name", "") for a in data.get("authors") or []], data.get("year")
        abstract, typ = data.get("abstract") or "", ",".join(data.get("publicationTypes") or [])
        landing, pdf = data.get("url") or "", (data.get("openAccessPdf") or {}).get("url") or ""
        metrics = {"citation_count": data.get("citationCount"), "reference_count": data.get("referenceCount"), "fetched_at": now}
    elif provider == "openalex":
        doi = normalize_doi(data.get("doi"))
        ids["openalex"] = (data.get("id") or "").rsplit("/", 1)[-1]
        title, authors, year = data.get("display_name") or data.get("title") or "", [(a.get("author") or {}).get("display_name", "") for a in data.get("authorships") or []], data.get("publication_year")
        abstract, typ = _abstract(data.get("abstract_inverted_index")), data.get("type") or ""
        loc = data.get("best_oa_location") or data.get("primary_location") or {}
        landing, pdf = loc.get("landing_page_url") or "", loc.get("pdf_url") or ""
        metrics = {"citation_count": data.get("cited_by_count"), "fwci": data.get("fwci"), "reference_count": len(data.get("referenced_works") or []), "fetched_at": now}
    else:
        doi = normalize_doi(data.get("DOI"))
        titles = data.get("title") or [""]
        title = titles if isinstance(titles, str) else titles[0]
        authors = [" ".join(filter(None, [a.get("given"), a.get("family")])) or a.get("name", "") for a in data.get("author") or []]
        date = data.get("published") or data.get("published-print") or data.get("published-online") or data.get("issued") or {}
        parts = date.get("date-parts") or [[]]
        year = parts[0][0] if parts[0] else None
        abstract, typ, landing = re.sub(r"<[^>]+>", " ", data.get("abstract") or "").strip(), data.get("type") or "", data.get("URL") or ""
        pdf = next((x.get("URL", "") for x in data.get("link") or [] if x.get("content-type") == "application/pdf"), "")
        metrics = {"citation_count": data.get("is-referenced-by-count"), "reference_count": data.get("reference-count"), "fetched_at": now}
    if doi:
        ids["doi"] = doi
    pid = "doi:" + doi if doi else ("s2:" + ids["semantic_scholar"] if ids.get("semantic_scholar") else "openalex:" + ids.get("openalex", ""))
    result={"id": pid, "doi": doi, "title": title, "authors": authors, "year": year, "abstract": abstract, "type": typ, "ids": ids, "metrics": {provider: metrics}, "urls": {"landing": landing or ("https://doi.org/" + doi if doi else ""), "pdf": pdf}, "sources": [{"provider": provider, "fetched_at": now}]}
    kind = work_kind(result)
    if provider == "openalex" and kind not in {"book","chapter"}:
        from .open_version import catalog_record
        record = catalog_record(result,data)
        if record:
            result["open_version_catalog"] = record
    if kind in {"book", "chapter", "thesis"}:
        resource = data.get("resource") or {}
        primary = resource.get("primary") if isinstance(resource, dict) else None
        if isinstance(primary,dict) and isinstance(primary.get("URL"),str) and primary["URL"].startswith("https://"):
            result["urls"]["landing"] = primary["URL"]
        numbers = isbns(data.get("ISBN"), data.get("isbn"), data.get("isbn-type"),
                        (data.get("ids") or {}).get("isbn"), (data.get("externalIds") or {}).get("ISBN"))
        if numbers:
            result["isbns"] = numbers
            if pid == "openalex:" and kind == "book":
                result["id"] = "isbn:" + numbers[0]
        for key, value in (("publisher", data.get("publisher")), ("edition", data.get("edition-number") or data.get("edition")),
                           ("pages", data.get("page")), ("book_title", data.get("container-title") if kind == "chapter" else None)):
            if isinstance(value, list):
                value = next(iter(value), None)
            if value and isinstance(value, (str,int)):
                result[key] = str(value).strip()
        editors = [e.get("name") or " ".join(filter(None,(e.get("given"),e.get("family"))))
                   for e in (data.get("editor") or []) if isinstance(e,dict)]
        if any(editors):
            result["editors"] = list(filter(None, editors))
    source=((data.get('primary_location') or {}).get('source') or {}) if provider=='openalex' else {}
    venue=source.get('display_name') or data.get('container-title') or data.get('venue')
    if isinstance(venue,list):venue=next(iter(venue),None)
    if isinstance(venue,str) and venue.strip():result['venue']=venue.strip()
    issn=source.get('issn') or data.get('ISSN')
    if isinstance(issn,str):issn=[issn]
    if isinstance(issn,list) and issn:result['issn']=issn
    return result


def _search_hits(provider, raws):
    """Reject an invalid page, but isolate individual malformed metadata records."""
    if not isinstance(raws, list):
        raise ProviderError(provider, 'invalid_payload')
    hits=[]
    for rank, raw in enumerate(raws):
        if not isinstance(raw,dict):
            continue
        try:
            paper=_paper(raw,provider)
        except (KeyError,IndexError,TypeError,AttributeError,ValueError):
            continue
        if (paper['id']=='openalex:' or not isinstance(paper['title'],str) or not paper['title'].strip()
                or not isinstance(paper['abstract'],str)):
            continue
        hits.append((rank,paper))
    if raws and not hits:
        raise ProviderError(provider, 'invalid_payload')
    return hits


def merge_papers(a: dict, b: dict) -> dict:
    result = dict(a)
    for key in ("doi", "title", "authors", "year", "abstract", "type", "venue", "issn",
                "publisher", "edition", "book_title", "editors", "pages", "open_version_catalog"):
        if not result.get(key) and b.get(key):
            result[key] = b[key]
    if a.get("isbns") or b.get("isbns"):
        result["isbns"] = isbns(a.get("isbns"), b.get("isbns"))
    for key in ("ids", "metrics"):
        result[key] = {**a.get(key, {}), **b.get(key, {})}
    result["urls"] = {k: a.get("urls", {}).get(k) or b.get("urls", {}).get(k, "") for k in ("landing", "pdf")}
    result["sources"] = a.get("sources", []) + [s for s in b.get("sources", []) if s not in a.get("sources", [])]
    if result.get("doi"):
        result["id"] = "doi:" + result["doi"]
    return result


def _stamp_response(payload: dict, provider: str, timestamp: float, *, served_from_cache: bool = False) -> dict:
    """Attach the network observation time, never the cache read time."""
    stamp = datetime.fromtimestamp(timestamp, timezone.utc).isoformat()
    def mark(value: dict) -> None:
        value["_litgraph_fetched_at"] = stamp
        value["_litgraph_served_from_cache"] = served_from_cache
    mark(payload)
    if provider == "semantic_scholar":
        for entry in payload.get("data", []):
            if isinstance(entry, dict):
                mark(entry)
                for key in ("citingPaper", "citedPaper"):
                    if isinstance(entry.get(key), dict):
                        mark(entry[key])
    elif provider == "openalex":
        for entry in payload.get("results", []):
            if isinstance(entry, dict):
                mark(entry)
    elif provider == "crossref" and isinstance(payload.get("message"), dict):
        mark(payload["message"])
        for entry in payload["message"].get("items", []):
            if isinstance(entry, dict):
                mark(entry)
    return payload


class ProviderError(RuntimeError):
    def __init__(self, provider: str, code: str, blocked_until: float | None = None):
        self.provider, self.code, self.blocked_until = provider, code, blocked_until
        super().__init__(f"{provider}: {code}")


class ProviderClient:
    def __init__(self, state_dir: Path, config: dict | None = None):
        self.state_dir = Path(state_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.config = config or {}
        self.settings = self.config.get("providers", {})
        self.request_count = 0
        self.request_budget: int | None = None
        self.request_deadline: float | None = None
        self.session = requests.Session()
        self.session.trust_env = False
        self.session.headers["User-Agent"] = "LiteratureGraphLab/1.0 (+academic metadata research)"
        proxy = self.settings.get("proxy") or self.config.get("metadata_proxy")
        if proxy:
            self.session.proxies.update({"https": proxy, "http": proxy})
        self.db_path = self.state_dir / "provider_cache.sqlite3"
        with self._db() as db:
            db.execute("CREATE TABLE IF NOT EXISTS cache (key TEXT PRIMARY KEY, provider TEXT, payload TEXT, fetched REAL, expires REAL)")
            db.execute("CREATE TABLE IF NOT EXISTS rate (provider TEXT PRIMARY KEY, next_at REAL DEFAULT 0, blocked_until REAL DEFAULT 0)")

    def _db(self):
        return sqlite3.connect(self.db_path, timeout=30)

    def _setting(self, provider: str, key: str, default=None):
        cfg = self.settings.get(provider, {})
        aliases = {"semantic_scholar": "s2", "openalex": "openalex", "crossref": "crossref"}
        return cfg.get(key, self.settings.get(f"{provider}_{key}", self.settings.get(f"{aliases[provider]}_{key}", self.config.get(f"{provider}_{key}", self.config.get(f"{aliases[provider]}_{key}", default)))))

    def _check_budget(self, provider: str) -> None:
        if self.request_budget is not None and self.request_count >= self.request_budget:
            raise ProviderError(provider, "request_budget")
        if self.request_deadline is not None and time.monotonic() >= self.request_deadline:
            raise ProviderError(provider, "time_budget")

    def _request_key(self, provider, endpoint, params, headers):
        email = self.settings.get("crossref_mailto") or self.settings.get("email") or self.config.get("email")
        if email and provider in ("crossref", "openalex"):
            params["mailto"] = email
        # Secret values are included only in a hash, never in cached/logged URLs.
        return hashlib.sha256(json.dumps([provider, endpoint, params, headers], sort_keys=True).encode()).hexdigest()

    def openalex_cache_key(self, endpoint, params):
        params=dict(params)
        key = self._setting("openalex","api_key") or os.getenv("OPENALEX_API_KEY")
        if key:
            params["api_key"] = key
        return self._request_key("openalex",endpoint,params,{})

    def _request(self, provider: str, endpoint: str, params: dict | None = None) -> dict:
        params = dict(params or {})
        headers = {}
        if provider == "semantic_scholar":
            key = self._setting(provider, "api_key") or os.getenv("SEMANTIC_SCHOLAR_API_KEY") or os.getenv("S2_API_KEY")
            if key:
                headers["x-api-key"] = key
        if provider == "openalex":
            key = self._setting(provider, "api_key") or os.getenv("OPENALEX_API_KEY")
            if key:
                params["api_key"] = key
        cache_key = self._request_key(provider, endpoint, params, headers)
        now = time.time()
        with self._db() as db:
            cached = db.execute("SELECT payload,fetched FROM cache WHERE key=? AND expires>?", (cache_key, now)).fetchone()
            if cached:
                return _stamp_response(json.loads(cached[0]), provider, cached[1], served_from_cache=True)
        self._check_budget(provider)
        interval = float(self._setting(provider, "min_interval", {"semantic_scholar": 1.1, "openalex": .25, "crossref": .25}[provider]))
        with _LOCK, self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT next_at,blocked_until FROM rate WHERE provider=?", (provider,)).fetchone() or (0, 0)
            if row[1] > now:
                raise ProviderError(provider, "rate_limited", row[1])
            slot = max(now, row[0])
            if slot - now > 10:
                raise ProviderError(provider, "throttled", slot)
            db.execute("INSERT INTO rate(provider,next_at,blocked_until) VALUES(?,?,0) ON CONFLICT(provider) DO UPDATE SET next_at=excluded.next_at", (provider, slot + max(0, interval)))
        if slot > now:
            if self.request_deadline is not None and slot - now >= self.request_deadline - time.monotonic():
                raise ProviderError(provider, "time_budget")
            time.sleep(slot - now)
        self._check_budget(provider)
        self.request_count += 1
        url = BASES[provider] + endpoint
        try:
            remaining = max(.1, self.request_deadline - time.monotonic()) if self.request_deadline is not None else 60
            response = self.session.get(url, params=params, headers=headers, timeout=(min(8, remaining), min(float(self.settings.get("timeout", 20)), remaining)))
        except requests.RequestException:
            raise ProviderError(provider, "network_error") from None
        if response.status_code == 429 or (response.status_code == 503 and response.headers.get("Retry-After")):
            retry = response.headers.get("Retry-After", "60")
            try:
                delay = float(retry)
            except (TypeError, ValueError):
                try:
                    delay = parsedate_to_datetime(retry).timestamp() - time.time()
                except (ValueError, TypeError, OverflowError):
                    delay = 60
            until = time.time() + max(1, delay)
            with self._db() as db:
                db.execute("INSERT INTO rate(provider,next_at,blocked_until) VALUES(?,?,?) ON CONFLICT(provider) DO UPDATE SET blocked_until=excluded.blocked_until", (provider, until, until))
            raise ProviderError(provider, "rate_limited", until)
        if response.status_code >= 400:
            raise ProviderError(provider, f"http_{response.status_code}")
        try:
            payload = response.json()
        except (ValueError, requests.exceptions.JSONDecodeError):
            raise ProviderError(provider, "invalid_json") from None
        if not isinstance(payload, dict):
            raise ProviderError(provider, "invalid_payload")
        fetched_at = time.time()
        ttl = float(self._setting(provider, "cache_ttl", self.settings.get("cache_ttl", 86400)))
        with self._db() as db:
            db.execute("INSERT OR REPLACE INTO cache VALUES(?,?,?,?,?)", (cache_key, provider, json.dumps(payload, ensure_ascii=False), fetched_at, fetched_at + ttl))
        return _stamp_response(payload, provider, fetched_at)

    def _lookup(self, identifier: str, provider: str) -> tuple[dict, dict]:
        doi = normalize_doi(identifier)
        if provider == "semantic_scholar":
            key = "DOI:" + doi if doi else identifier.removeprefix("s2:")
            raw = self._request(provider, "/paper/" + quote(key, safe=""), {"fields": S2_FIELDS})
        elif provider == "openalex":
            key = "https://doi.org/" + doi if doi else identifier.removeprefix("openalex:").rsplit("/", 1)[-1]
            raw = self._request(provider, "/works/" + quote(key, safe=""))
        else:
            if not doi:
                raise ProviderError(provider, "doi_required")
            raw = self._request(provider, "/works/" + quote(doi, safe=""))["message"]
        paper = _paper(raw, provider)
        if not paper.get("title") or (doi and paper.get("doi") != doi):
            raise ProviderError(provider, "identifier_mismatch")
        return paper, raw

    @staticmethod
    def _book_fields(paper, detail, raw, *, historical=False):
        """Only fill bibliographic gaps. Never change the selected identity."""
        kind = work_kind(paper)
        doi = normalize_doi(paper.get("doi"))
        if not doi or kind not in {"book", "chapter"}:
            return {}
        title = norm_title(paper.get("title") or "")
        subtitle = raw.get("subtitle") or []
        if isinstance(subtitle, str):
            subtitle = [subtitle]
        alternatives = {norm_title(detail["title"]), norm_title(" ".join([detail["title"], *subtitle]))}
        if (not title or work_kind(detail) != kind or title not in alternatives
                or normalize_doi(detail.get("doi")) != doi):
            return {}
        existing = set(book_isbns(paper))
        if existing and detail.get("isbns") and existing.isdisjoint(detail["isbns"]):
            return {}
        if (kind == "chapter" and paper.get("book_title") and detail.get("book_title")
                and norm_title(paper["book_title"]) != norm_title(detail["book_title"])):
            return {}
        fields = {k:detail[k] for k in ("authors","editors","publisher","book_title","pages","edition","isbns")
                  if not paper.get(k) and detail.get(k)}
        urls = {key:url for key,url in detail.get("urls",{}).items()
                if url and url.startswith("https://") and not (paper.get("urls") or {}).get(key)}
        # Archived metadata is useful even after its network TTL. Never reuse
        # expired download links or interpret it as evidence of current access.
        if urls and not historical:
            fields["urls"] = urls
        if fields:
            fields["sources"] = detail["sources"]
        return fields

    def cached_book_fields(self, papers):
        """Batch-read prior exact DOI lookups, including records from pre-ISBN versions."""
        keys = {}
        for pid,paper in papers.items():
            doi = normalize_doi(paper.get("doi"))
            if doi and work_kind(paper) in {"book","chapter"}:
                key = self._request_key("crossref", "/works/"+quote(doi, safe=""), {}, {})
                keys[key] = pid
        if not keys:
            return {}
        result = {}
        try:
            with self._db() as db:
                records = db.execute("""SELECT key,payload,fetched FROM cache
                    WHERE provider='crossref' AND key IN (SELECT value FROM json_each(?))""",
                    (json.dumps(list(keys)),)).fetchall()
        except sqlite3.Error:
            return {}
        for key,payload,fetched in records:
            try:
                pid = keys[key]
                raw = _stamp_response(json.loads(payload),"crossref",fetched,served_from_cache=True)["message"]
                patch = self._book_fields(papers[pid],_paper(raw,"crossref"),raw,historical=True)
                if patch:
                    result[pid] = patch
            except (ValueError, KeyError, IndexError, TypeError, AttributeError, OverflowError, OSError):
                continue
        return result

    def book_supplement(self, paper):
        detail, raw = self._lookup(paper["doi"], "crossref")
        return self._book_fields(paper, detail, raw)

    def search(self, title: str, limit: int = 5) -> dict:
        candidates, warnings = {}, []
        for provider in ("semantic_scholar", "openalex", "crossref"):
            try:
                if provider == "semantic_scholar":
                    raws = self._request(provider, "/paper/search", {"query": title, "limit": min(limit, 100), "fields": S2_FIELDS}).get("data", [])
                elif provider == "openalex":
                    raws = self._request(provider, "/works", {"search": title, "per-page": min(limit, 100)}).get("results", [])
                else:
                    raws = self._request(provider, "/works", {"query.title": title, "rows": min(limit, 100)}).get("message", {}).get("items", [])
                for _, paper in _search_hits(provider,raws):
                    paper["match_score"] = round(title_similarity(title, paper["title"]), 4)
                    candidates[paper["id"]] = merge_papers(candidates[paper["id"]], paper) if paper["id"] in candidates else paper
                if any(norm_title(p["title"]) == norm_title(title) for p in candidates.values()):
                    break
            except (ProviderError, KeyError, TypeError, AttributeError) as exc:
                warnings.append(str(exc) if isinstance(exc, ProviderError) else f"{provider}: invalid_payload")
        return {"candidates": sorted(candidates.values(), key=lambda p: p.get("match_score", 0), reverse=True)[:limit], "warnings": warnings}

    def search_topic(self, query: str, limit: int = 20) -> dict:
        """Topic discovery shares clients/caches but never uses title-identity scores."""
        if not str(query).strip() or not 1 <= limit <= 100:
            raise ValueError("TOPIC_SEARCH_INVALID")
        candidates, ranks, warnings = {}, {}, []
        for provider in ("semantic_scholar", "openalex", "crossref"):
            try:
                if provider == "semantic_scholar":
                    payload = self._request(provider, "/paper/search", {"query": query, "limit": limit, "fields": S2_FIELDS})
                    raws = payload.get("data", [])
                elif provider == "openalex":
                    raws = self._request(provider, "/works", {"search": query, "per-page": limit}).get("results", [])
                else:
                    raws = self._request(provider, "/works", {"query.bibliographic": query, "rows": limit}).get("message", {}).get("items", [])
                for position, paper in _search_hits(provider,raws):
                    key = "doi:" + normalize_doi(paper["doi"]) if paper.get("doi") else paper["id"]
                    candidates[key] = merge_papers(candidates[key], paper) if key in candidates else paper
                    ranks[key] = ranks.get(key, 0) + 1 / (60 + position + 1)
            except (ProviderError, KeyError, TypeError, AttributeError) as exc:
                warnings.append(str(exc) if isinstance(exc, ProviderError) else f"{provider}: invalid_payload")
        ranked = sorted(candidates, key=lambda key: (-ranks[key], candidates[key].get("title", "")))[:limit]
        return {"candidates": [{**candidates[key], "topic_score": round(ranks[key], 6)} for key in ranked],
                "warnings": warnings}

    def openalex_cursor_available(self):
        return bool(self._setting("openalex", "api_key") or os.getenv("OPENALEX_API_KEY"))

    def search_topic_page(self, query: str, provider: str, *, cursor=None, limit=50,
                          year_from=None, year_to=None, document_scope="all") -> dict:
        """One source page; errors retain their retry metadata and never imply exhaustion."""
        if not query.strip() or provider not in BASES or not 1 <= limit <= 100:
            raise ValueError("TOPIC_PAGE_INVALID")
        if year_from is not None and year_to is not None and year_from > year_to:
            raise ValueError("YEAR_RANGE_INVALID")
        number = isbn13(query)
        if provider == "semantic_scholar":
            params = {"query": query, "limit": limit, "offset": cursor or 0, "fields": S2_FIELDS}
            kinds = {"book":"Book", "chapter":"BookSection", "thesis":"Dissertation",
                     "article":"JournalArticle,Conference,Review"}
            if document_scope in kinds:
                params["publicationTypes"] = kinds[document_scope]
            if year_from is not None or year_to is not None:
                params["year"] = f"{year_from or ''}-{year_to or ''}"
            payload = self._request(provider, "/paper/search", params)
            raws, nxt = payload.get("data", [] if payload.get("total")==0 else None), payload.get("next")
        elif provider == "openalex":
            # Anonymous cursor continuation now requires a key. Basic paging is
            # a separate, documented public mode up to 10,000 results.
            basic = isinstance(cursor, dict) or not self.openalex_cursor_available()
            if basic:
                if cursor is None or cursor == "*":
                    page = 1
                elif (isinstance(cursor, dict) and set(cursor) == {"mode", "page", "per_page"}
                      and cursor["mode"] == "page" and type(cursor["page"]) is int
                      and cursor["page"] >= 1 and cursor["per_page"] == limit):
                    page = cursor["page"]
                else:
                    raise ProviderError(provider, "paging_mode_requires_migration")
                if page * limit > 10000:
                    raise ProviderError(provider, "basic_paging_limit_requires_api_key")
                params = {"search": query, "per_page": limit, "page": page}
            else:
                params = {"search": query, "per_page": limit, "cursor": cursor or "*"}
            filters = []
            kinds = {"book":"book", "chapter":"book-chapter", "thesis":"dissertation", "article":"article|review"}
            if document_scope in kinds:
                filters.append("type:" + kinds[document_scope])
            if year_from is not None: filters.append(f"from_publication_date:{year_from}-01-01")
            if year_to is not None: filters.append(f"to_publication_date:{year_to}-12-31")
            if filters: params["filter"] = ",".join(filters)
            payload = self._request(provider, "/works", params)
            if not isinstance(payload.get("meta",{}),dict):
                raise ProviderError(provider,"invalid_payload")
            raws, nxt = payload.get("results"), payload.get("meta", {}).get("next_cursor")
            if basic:
                total = payload.get("meta", {}).get("count")
                more = isinstance(raws, list) and len(raws) == limit and (not isinstance(total, int) or page * limit < total)
                nxt = {"mode": "page", "page": page+1, "per_page": limit} if more else None
        else:
            # Cursor search must state its order on every request. The source's
            # default cursor order can differ from its non-paged relevance order.
            params = {"query.bibliographic": query, "rows": limit, "cursor": cursor or "*",
                      "sort": "relevance", "order": "desc"}
            filters = []
            kinds = {"book":("book","monograph","edited-book","reference-book"),
                     "chapter":("book-chapter","book-section","book-part"),
                     "thesis":("dissertation",), "article":("journal-article","proceedings-article")}
            filters.extend("type:" + kind for kind in kinds.get(document_scope, ()))
            if number:
                params.pop("query.bibliographic")
                filters.append("isbn:" + number)
            if year_from is not None: filters.append(f"from-pub-date:{year_from}-01-01")
            if year_to is not None: filters.append(f"until-pub-date:{year_to}-12-31")
            if filters: params["filter"] = ",".join(filters)
            payload = self._request(provider, "/works", params).get("message")
            if not isinstance(payload,dict) or not isinstance(payload.get("items"),list):
                raise ProviderError(provider,"invalid_payload")
            raws, nxt = payload["items"], payload.get("next-cursor")
            if len(raws) < limit: nxt = None
        hits = _search_hits(provider,raws)
        invalid_count = len(raws) - len(hits)
        if number:
            hits = [(rank, item) for rank, item in hits if number in book_isbns(item)]
        if document_scope != "all":
            hits = [(rank, item) for rank, item in hits if work_kind(item) == document_scope]
        papers = [paper for _,paper in hits]
        if not raws: nxt = None
        return {"candidates": papers, "cursor": nxt, "exhausted": nxt is None,
                "invalid_count":invalid_count, "rank_positions":[index+1 for index,_ in hits],
                "raw_count": len(raws), "provider": provider}

    def resolve(self, identifier: str) -> dict:
        warnings = []
        value = str(identifier).strip()
        number = isbn13(value)
        if number:
            try:
                page = self.search_topic_page(number, "crossref", limit=25, document_scope="book")
            except ProviderError as error:
                return {"status":"unresolved", "paper":None, "candidates":[], "warnings":[str(error)]}
            books = page["candidates"]
            if len(books) == 1:
                return {"status":"resolved", "paper":books[0], "candidates":[], "warnings":[]}
            return {"status":"ambiguous" if books else "unresolved", "paper":None,
                    "candidates":books, "warnings":[] if books else ["未查到此 ISBN 对应的整书记录。"]}
        if value.lower().endswith(".pdf") and Path(value).is_file():
            try:
                meta = extract_pdf_metadata(value)
            except Exception:
                return {"status": "unresolved", "paper": None, "candidates": [], "warnings": ["pdf_front_matter_unreadable"]}
            if len(meta["doi_candidates"]) > 1:
                warnings.append("multiple_front_page_dois_require_confirmation")
            if meta["doi"]:
                result = self.resolve(meta["doi"])
                if result["status"] == "resolved":
                    title = norm_title(result["paper"]["title"])
                    if title and (title in norm_title(meta["front_text"]) or title_similarity(meta["title"], result["paper"]["title"]) >= .85):
                        return {**result, "warnings": warnings + result["warnings"]}
                    warnings.append("pdf_doi_title_disagreement")
            value = meta["title"]
            if not value:
                return {"status": "unresolved", "paper": None, "candidates": [], "warnings": warnings + ["pdf_no_identifiable_front_matter"]}
        doi = normalize_doi(value)
        if value.startswith("doi:"):
            doi = normalize_doi(value[4:])
        is_s2, is_oa = value.startswith("s2:"), bool(re.fullmatch(r"(?:openalex:|https://openalex.org/)?W\d+", value, re.I))
        if doi or is_s2 or is_oa:
            providers = ("semantic_scholar", "openalex", "crossref") if doi else (("semantic_scholar",) if is_s2 else ("openalex",))
            found = None
            for provider in providers:
                try:
                    paper, _ = self._lookup(doi or value, provider)
                    found = merge_papers(found, paper) if found else paper
                except (ProviderError, KeyError, TypeError, AttributeError, IndexError, ValueError) as exc:
                    warnings.append(str(exc) if isinstance(exc, ProviderError) else f"{provider}: invalid_payload")
            return {"status": "resolved" if found else "unresolved", "paper": found, "candidates": [], "warnings": warnings}
        if not value:
            return {"status": "unresolved", "paper": None, "candidates": [], "warnings": ["empty_identifier"]}
        result = self.search(value)
        exact = [p for p in result["candidates"] if norm_title(p["title"]) == norm_title(value)]
        # A PDF whose DOI and title disagree is never silently resolved by title.
        if len(exact) == 1 and "pdf_doi_title_disagreement" not in warnings and "multiple_front_page_dois_require_confirmation" not in warnings:
            return {"status": "resolved", "paper": exact[0], "candidates": [], "warnings": warnings + result["warnings"]}
        return {"status": "ambiguous" if result["candidates"] else "unresolved", "paper": None, "candidates": result["candidates"], "warnings": warnings + result["warnings"]}

    def neighbors(self, paper: dict, direction: str, cursor: dict | None = None) -> dict:
        if direction not in ("references", "citations"):
            raise ValueError("direction must be references or citations")
        cursor = dict(cursor or {})
        providers = [cursor["provider"]] if cursor.get("provider") and not cursor.get("retry") else ["semantic_scholar", "openalex", "crossref"]
        warnings, blocked = [], []
        limit = min(100, max(1, int(self.settings.get("page_size", self.config.get("page_size", 50)))))
        for provider in providers:
            try:
                papers, raw_edges, nxt = [], [], None
                relation_fetched_at = None
                coverage = {"bibliographic_complete": None, "scope": "provider_index", "unlinked_records": 0, "reason": "provider_pagination_does_not_establish_complete_bibliography"}
                ids = paper.get("ids") or {}
                doi = paper.get("doi") or ids.get("doi")
                if provider == "semantic_scholar":
                    key = ids.get("semantic_scholar") or ("DOI:" + doi if doi else "")
                    if not key:
                        raise ProviderError(provider, "identifier_missing")
                    offset = int(cursor.get("offset", 0)) if cursor.get("provider") == provider else 0
                    raw = self._request(provider, "/paper/" + quote(key, safe="") + "/" + direction, {"fields": S2_FIELDS + ",contexts,intents,isInfluential", "limit": limit, "offset": offset})
                    relation_fetched_at = raw.get("_litgraph_fetched_at")
                    coverage["served_from_cache"] = bool(raw.get("_litgraph_served_from_cache"))
                    if not isinstance(raw.get("data"), list):
                        raise ProviderError(provider, "invalid_payload")
                    for record in raw["data"]:
                        target = record.get("citedPaper" if direction == "references" else "citingPaper") or {}
                        if target.get("paperId"):
                            item = _paper(target, provider)
                            papers.append(item)
                            raw_edges.append({"contexts": record.get("contexts") or [], "intents": record.get("intents") or [], "is_influential": record.get("isInfluential"), "relation_endpoint": direction})
                        else:
                            warnings.append("semantic_scholar: unlinked_neighbor_not_fabricated")
                            coverage["unlinked_records"] += 1
                            coverage["bibliographic_complete"] = False
                    if raw.get("next") is not None:
                        nxt = {"provider": provider, "offset": raw["next"]}
                elif provider == "openalex":
                    key = ids.get("openalex")
                    if not key:
                        if not doi:
                            raise ProviderError(provider, "identifier_missing")
                        found, raw_work = self._lookup(doi, provider)
                        key = found["ids"][provider]
                    else:
                        raw_work = None
                    if direction == "references":
                        if cursor.get("provider") == provider and "work_ids" in cursor:
                            work_ids = cursor["work_ids"]
                            relation_fetched_at = cursor.get("reference_fetched_at")
                            coverage["served_from_cache"] = True
                            if relation_fetched_at is None:
                                warnings.append("openalex: legacy_cursor_reference_timestamp_unknown")
                        else:
                            raw_work = raw_work or self._request(provider, "/works/" + quote(key, safe=""))
                            relation_fetched_at = raw_work.get("_litgraph_fetched_at")
                            coverage["served_from_cache"] = bool(raw_work.get("_litgraph_served_from_cache"))
                            coverage["reference_field_present"] = "referenced_works" in raw_work
                            if not coverage["reference_field_present"]:
                                warnings.append("openalex: reference_metadata_missing")
                                coverage["bibliographic_complete"] = False
                            work_ids = raw_work.get("referenced_works") or []
                        offset = int(cursor.get("offset", 0)) if cursor.get("provider") == provider else 0
                        chunk = work_ids[offset:offset + limit]
                        raws = self._request(provider, "/works", {"filter": "openalex_id:" + "|".join(x.rsplit("/", 1)[-1] for x in chunk), "per-page": len(chunk)}).get("results", []) if chunk else []
                        if len(raws) < len(chunk):
                            warnings.append("openalex: some_reference_records_missing")
                            coverage["unlinked_records"] += len(chunk) - len(raws)
                            coverage["bibliographic_complete"] = False
                        if offset + limit < len(work_ids):
                            nxt = {"provider": provider, "offset": offset + limit, "work_ids": work_ids, "reference_fetched_at": relation_fetched_at}
                    else:
                        token = cursor.get("token", "*") if cursor.get("provider") == provider else "*"
                        basic=not self.openalex_cursor_available() or cursor.get('mode')=='page'
                        if basic:
                            # Opaque legacy cursors have no reliable offset;
                            # restart page 1 and let exact identity deduplication
                            # retain prior results, rather than guess an offset.
                            page=int(cursor.get('page',1))
                            if page*limit>10000:raise ProviderError(provider,'basic_paging_limit_requires_api_key')
                            params={'filter':'cites:'+key.rsplit('/',1)[-1],'per_page':limit,'page':page}
                            if token!='*' and cursor.get('mode')!='page':warnings.append('openalex: pagination_migrated_restart_with_dedup')
                        else:params={"filter": "cites:" + key.rsplit("/", 1)[-1], "per_page": limit, "cursor": token}
                        raw = self._request(provider, "/works",params)
                        relation_fetched_at = raw.get("_litgraph_fetched_at")
                        coverage["served_from_cache"] = bool(raw.get("_litgraph_served_from_cache"))
                        if not isinstance(raw.get("results"), list):
                            raise ProviderError(provider, "invalid_payload")
                        raws = raw["results"]
                        next_token = (raw.get("meta") or {}).get("next_cursor")
                        if basic and len(raws)==limit and (not isinstance(raw.get('meta',{}).get('count'),int) or page*limit<raw['meta']['count']):
                            nxt={'provider':provider,'mode':'page','page':page+1}
                        elif not basic and raws and next_token and next_token != token:
                            nxt = {"provider": provider, "token": next_token}
                    papers = [_paper(r, provider) for r in raws]
                    raw_edges = [{"relation_endpoint": "referenced_works" if direction == "references" else "filter:cites"} for _ in papers]
                else:
                    if direction == "citations":
                        raise ProviderError(provider, "citing_works_not_available")
                    if not doi:
                        raise ProviderError(provider, "doi_required")
                    _, raw = self._lookup(doi, provider)
                    relation_fetched_at = raw.get("_litgraph_fetched_at")
                    coverage["served_from_cache"] = bool(raw.get("_litgraph_served_from_cache"))
                    coverage["reference_field_present"] = "reference" in raw
                    coverage["reported_reference_count"] = raw.get("reference-count")
                    if not coverage["reference_field_present"]:
                        warnings.append("crossref: reference_metadata_not_deposited")
                        coverage["bibliographic_complete"] = False
                    refs = raw.get("reference") or []
                    if isinstance(raw.get("reference-count"), int) and raw["reference-count"] > len(refs):
                        warnings.append("crossref: deposited_reference_list_shorter_than_reported_count")
                        coverage["bibliographic_complete"] = False
                    offset = int(cursor.get("offset", 0)) if cursor.get("provider") == provider else 0
                    for ref in refs[offset:offset + limit]:
                        refdoi = normalize_doi(ref.get("DOI"))
                        if not refdoi:
                            warnings.append("crossref: unlinked_reference_not_fabricated")
                            coverage["unlinked_records"] += 1
                            coverage["bibliographic_complete"] = False
                            continue
                        # Do not issue one lookup per reference: preserve deposited
                        # metadata now; expansion will resolve that DOI separately.
                        item = _paper({"DOI": refdoi, "title": [ref.get("article-title") or ref.get("unstructured") or refdoi], "type": "reference-stub", "_litgraph_fetched_at": raw.get("_litgraph_fetched_at")}, provider)
                        item["metadata_status"] = "reference_stub"
                        papers.append(item)
                        raw_edges.append({"reference_key": ref.get("key"), "unstructured": ref.get("unstructured", ""), "relation_endpoint": "deposited_reference"})
                    if offset + limit < len(refs):
                        nxt = {"provider": provider, "offset": offset + limit}
                    warnings.append("crossref: coverage_is_deposited_doi_linked_references_only")
                edges = [{"source": paper["id"] if direction == "references" else p["id"], "target": p["id"] if direction == "references" else paper["id"], "kind": "citation", "provider": provider, "fetched_at": relation_fetched_at, "evidence": evidence} for p, evidence in zip(papers, raw_edges)]
                return {"papers": papers, "edges": edges, "cursor": nxt, "complete": nxt is None, "provider": provider, "warnings": list(dict.fromkeys(warnings)), "coverage": {**coverage, "pagination_complete": nxt is None, "page_linked_records": len(papers)}}
            except (ProviderError, KeyError, TypeError, ValueError) as exc:
                warnings.append(str(exc) if isinstance(exc, ProviderError) else f"{provider}: invalid_payload")
                if isinstance(exc, ProviderError) and exc.blocked_until:
                    blocked.append(exc.blocked_until)
                # Mid-pagination failures keep the exact cursor; switching provider
                # without restarting would lose records and invent completeness.
                if cursor.get("provider") and not cursor.get("retry"):
                    break
        return {"papers": [], "edges": [], "cursor": cursor or {"retry": True}, "complete": False, "provider": cursor.get("provider", ""), "warnings": list(dict.fromkeys(warnings)), "blocked_until": min(blocked) if blocked else time.time() + 60, "coverage": {"pagination_complete": False, "bibliographic_complete": None, "scope": "provider_index", "reason": "provider_request_incomplete"}}
