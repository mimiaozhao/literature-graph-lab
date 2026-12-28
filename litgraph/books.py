"""Book, chapter and thesis metadata. A volume ISBN never identifies a chapter."""
from __future__ import annotations

import re
import unicodedata
from urllib.parse import parse_qs, unquote, urlsplit

BOOK_TYPES = {"book", "monograph", "editedbook", "referencebook", "bookset", "专著", "书籍", "图书"}
CHAPTER_TYPES = {"bookchapter", "booksection", "bookpart", "chapter", "incollection", "章节", "书籍章节"}
THESIS_TYPES = {"thesis", "dissertation", "phdthesis", "mastersthesis", "学位论文"}
SCOPES = {"all", "book", "chapter", "thesis", "article"}
CATALOG_FIELDS = ("type", "authors", "editors", "publisher", "edition", "isbns", "book_title", "pages")


def work_kind(paper):
    value = paper.get("type") or paper.get("itemType") or paper.get("work_kind") or ""
    values = value if isinstance(value, list) else str(value).split(",")
    types = {re.sub(r"[\s_-]+", "", str(t)).casefold() for t in values}
    if types & CHAPTER_TYPES:
        return "chapter"
    if types & THESIS_TYPES:
        return "thesis"
    if types & BOOK_TYPES:
        return "book"
    if types & {"article", "journalarticle", "researcharticle", "conferencepaper", "conference",
                "proceedingsarticle", "review", "journal", "reviewarticle", "systematicreview"}:
        return "article"
    return "other"


def preview_url(value):
    try:
        parsed = urlsplit(value or "")
    except ValueError:
        return False
    path = unquote(parsed.path).lower()
    query = parse_qs(parsed.query.lower())
    return (any(item in {"googlepdf", "preview", "sample", "toc"} for item in query.get("type", []))
            or bool(re.search(r"(?:^|[/_.-])(?:preview|sample(?:[-_]?chapter)?|excerpt|toc|frontmatter|table[-_]?of[-_]?contents)(?:[/_.-]|$)", path)))


def isbn13(raw):
    """Validate a single ISBN and compare its 10- and 13-digit forms consistently."""
    text = unicodedata.normalize("NFKC", str(raw or "")).upper().strip()
    text = re.sub(r"^ISBN(?:[- ]?1[03])?\s*:?\s*", "", text)
    value = re.sub(r"[\s\-‐‑–—]", "", text)
    if re.fullmatch(r"[0-9]{9}[0-9X]", value):
        digits = [10 if c == "X" else int(c) for c in value]
        if sum((10-i)*n for i,n in enumerate(digits)) % 11:
            return ""
        body = "978" + value[:9]
    elif re.fullmatch(r"97[89][0-9]{10}", value):
        body = value[:12]
    else:
        return ""
    check = -sum(int(n)*(1 if i%2 == 0 else 3) for i,n in enumerate(body)) % 10
    canonical = body + str(check)
    return canonical if len(value) == 10 or canonical == value else ""


def isbns(*fields):
    found = []
    for field in fields:
        for raw in field if isinstance(field, (list,tuple)) else [field]:
            if isinstance(raw, dict):
                raw = raw.get("value")
            if not raw:
                continue
            for part in re.split(r"[,;，；|/\n]+", str(raw)):
                # Zotero can store several numbers with format labels in one field.
                for match in re.finditer(r"(?<![0-9])(?:97[89](?:[ \-‐‑–—]*[0-9]){10}|[0-9](?:[ \-‐‑–—]*[0-9]){8}[ \-‐‑–—]*[0-9Xx])(?![0-9])", part):
                    value = isbn13(match[0])
                    if value and value not in found:
                        found.append(value)
    return found


def book_isbns(paper):
    ids = paper.get("ids") or {}
    numbers = isbns(paper.get("isbns"), paper.get("isbn"), paper.get("ISBN"), ids.get("isbn"), ids.get("ISBN"))
    if not numbers and work_kind(paper) == "book":
        # Some publisher DOIs encode the entire eISBN as their suffix.
        # This is a comparison hint only, never an inferred DOI.
        suffix = str(paper.get("doi") or "").partition("/")[2]
        suffix = re.sub(r"^books", "", suffix, flags=re.I)
        hint = isbn13(suffix) if suffix.startswith(("978", "979")) else ""
        if hint:
            numbers.append(hint)
    return numbers


def catalog_fields(paper):
    kind = work_kind(paper)
    fields = {"work_kind":kind}
    if kind not in {"book", "chapter", "thesis"}:
        return fields
    fields.update({k:paper[k] for k in CATALOG_FIELDS if paper.get(k)})
    for key in ("authors","editors"):
        if isinstance(fields.get(key),list):
            fields[key] = fields[key][:6]
    if kind in {"book", "chapter"}:
        numbers = book_isbns(paper)
        if numbers:
            fields["isbns"] = numbers
        if kind == "chapter" and not fields.get("book_title") and paper.get("venue"):
            fields["book_title"] = paper["venue"]
    return fields


def can_screen_catalog(paper):
    """No-abstract screening is limited to identifiable long-form records."""
    if work_kind(paper) not in {"book", "chapter", "thesis"} or not (paper.get("title") or "").strip():
        return False
    has_author = paper.get("authors") or paper.get("editors")
    identified = paper.get("doi") or book_isbns(paper)
    context = paper.get("publisher") or paper.get("book_title") or paper.get("year")
    return bool((has_author and (identified or context)) or (identified and context))
