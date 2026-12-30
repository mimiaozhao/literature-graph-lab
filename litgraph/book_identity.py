"""Identity and coverage checks for whole volumes and individual chapters."""
from __future__ import annotations

import re

import pymupdf

from .books import book_isbns, isbns, preview_url, work_kind
from .providers import norm_title, normalize_doi
from .repository_download import _author_match

_CONTENTS = re.compile(r"(?im)^(?:table\s+of\s+)?contents\b|^目\s*录\s*$")
_PREVIEW = re.compile(r"(?im)^\s*(?:free\s+)?(?:book\s+preview|sample\s+(?:chapter|pages)|"
                      r"limited\s+preview|preview\s+only|this is a preview|试读样章|仅供试读|样章)\b")
_CHAPTER = re.compile(r"(?im)^\s*(?:chapter\s+\d+\b|第[一二三四五六七八九十\d]+章)")
_DOI = re.compile(r"(?:\bdoi\s*[:：]\s*(?:https?://(?:dx\.)?doi\.org/)?|https?://(?:dx\.)?doi\.org/)"
                  r"(10\.\d{4,9}/[^\s<>\"{}]+)", re.I)


def _edition(text):
    numbers = {"first":1, "second":2, "third":3, "fourth":4, "fifth":5, "sixth":6,
               "seventh":7, "eighth":8, "ninth":9, "tenth":10}
    value = str(text or "").strip().casefold()
    if value.isdigit():
        return int(value)
    m = re.search(r"\b(\d+)(?:st|nd|rd|th)?\s+(?:edition|ed\.)|第\s*(\d+)\s*版", value)
    if m:
        return int(m[1] or m[2])
    m = re.search(r"第\s*([一二三四五六七八九十])\s*版", value)
    if m:
        return "一二三四五六七八九十".index(m[1])+1
    return next((n for word,n in numbers.items() if word+" edition" in value), None)


def _book_identifiers(pages):
    numbers, dois = {}, {}
    for n,text in enumerate(pages,1):
        if _CONTENTS.search(text[:160]) or (n>1 and _CHAPTER.search(text[:120])):
            break
        # Use labelled publication fields only. Running citations, bibliography
        # entries, catalogue control numbers and unrelated chapter IDs do not count.
        for m in re.finditer(r"(?i)\b(?:e-?)?isbn(?:[- ]?1[03])?\s*[:：]?\s*([0-9][0-9Xx \-‐‑–—]{8,32})", text):
            for code in isbns(m[1]):
                numbers[code] = n
        if n == 1 or re.search(r"(?i)\bisbn|copyright|©|published|publisher|出版社|版权所有", text):
            for m in _DOI.finditer(text):
                doi = normalize_doi(m[1].rstrip(".,;)]"))
                if doi:
                    dois[doi] = n
    return numbers, dois


def _coverage(doc, pages):
    # A long publisher preview can contain a genuine copyright page and ISBN.
    # Compare the file with the destinations that the book itself advertises.
    if doc.page_count < 8 or any(_PREVIEW.search(text) for text in pages[:4]):
        return "book_preview"
    contents = [t for t in pages if _CONTENTS.search(t[:160])]
    targets = [int(p) for text in contents for p in re.findall(r"(?:\.{3,}|…+|\t)\s*(\d{1,5})\s*$",text,re.M)]
    if len(targets) >= 3 and max(targets) > doc.page_count:
        return "book_incomplete"
    toc = doc.get_toc()
    if any(page > doc.page_count for _,_,page in toc):
        return "book_incomplete"
    if not contents and len({p for _,_,p in toc if p>0}) < 3:
        return "book_structure_unverified"
    for i in range(doc.page_count//2, doc.page_count, max(1,doc.page_count//12)):
        text = doc[i].get_text().strip()
        if len(text) >= 80 and not _CONTENTS.search(text[:160]) and text.count("....") < 5:
            return None
    return "book_structure_unverified"


def _chapter_headers(doc,paper,title,expected,first):
    """A repeated chapter heading can identify its own DOI after an unnumbered title page."""
    authors=paper.get("authors") or []
    if (not expected or len(title)<25 or not authors or not _author_match(authors[0],first[:1800])
            or not re.search(r"(?im)^\s*(?:chapter\b|第[一二三四五六七八九十\d]+章)",first[:200])):
        return []
    evidence=[]
    for i in range(1,min(10,doc.page_count)):
        page=doc[i]
        if re.search(r"(?im)^\s*(?:references|bibliography|参考文献)\s*$",page.get_text()):
            break
        for x0,y0,x1,y1,block,*_ in page.get_text("blocks",flags=0):
            if y0<0 or y1>page.rect.height*.13 or len(block)>500:
                continue
            lines=[line.strip() for line in block.splitlines() if line.strip()]
            if len(lines)<2 or not re.match(r"(?i)^doi\s*[:：]",lines[-1]):
                continue
            match=_DOI.fullmatch(lines[-1])
            if not match:
                continue
            heading=" ".join(lines[:-1])
            printed=norm_title(heading)
            if printed!=title and not (heading.endswith(("…","...")) and len(printed)>=32 and title.startswith(printed)):
                return []
            if normalize_doi(match[1])!=expected:
                return []
            evidence.append(i+1)
    return sorted(set(evidence)) if len(set(evidence))>=2 else []


def validate_book(path, paper, info, source_url=""):
    kind = work_kind(paper)
    if preview_url(source_url):
        return {"error":"book_preview"}
    title = norm_title(paper.get("title") or "")
    expected = normalize_doi(paper.get("doi") or (paper.get("ids") or {}).get("doi"))
    expected_isbns = set(book_isbns(paper))
    with pymupdf.open(path) as doc:
        # Front covers are frequently images. Title, imprint and contents
        # often begin several physical pages into the PDF.
        pages = [doc[i].get_text()[:16000] for i in range(min(24, doc.page_count))]
        if kind == "book":
            problem = _coverage(doc, pages)
            if problem:
                return {"error":problem}
        elif _PREVIEW.search(pages[0]):
            return {"error":"book_preview"}
        front = pages[:10] if kind == "book" else pages[:2]
        title_page = next((i for i,text in enumerate(front,1)
                           if not _CONTENTS.search(text[:160]) and title and
                           " "+title+" " in " "+norm_title(text[:3000])+" "), None)
        if not title_page:
            return {"error":"title_mismatch", "identity_status":"mismatch"}
        linked = set(info.get("publication_dois", []))
        if kind == "chapter":
            # Chapters share their parent's ISBN. A chapter needs its own
            # identifier or title + author + book binding, never just the ISBN.
            if any(_CONTENTS.search(t[:140]) for t in pages[:8]):
                return {"error":"chapter_expected"}
            first = "\n".join(front)
            chapter_dois = set(info.get("doi_candidates",[]))
            if title_page == 2:
                chapter_dois.update(normalize_doi(m[1].rstrip(".,;)]")) for m in _DOI.finditer(front[1]))
            if expected:
                header_pages=[]
                if not chapter_dois and not linked:
                    header_pages=_chapter_headers(doc,paper,title,expected,front[title_page-1])
                    if header_pages:
                        chapter_dois.add(expected)
                if chapter_dois != {expected} or (linked and linked != {expected}):
                    return {"error":"chapter_doi_mismatch"}
                proof = {"kind":"chapter_doi","doi":expected}
                if header_pages:
                    proof["doi_header_pages"]=header_pages
            else:
                authors = paper.get("authors") or []
                numbers,_ = _book_identifiers(front)
                matched = sorted(expected_isbns.intersection(numbers))
                if (not matched or not authors or not _author_match(authors[0], first)
                        or not _CHAPTER.search(first) or chapter_dois):
                    return {"error":"chapter_identity_unverified"}
                proof = {"kind":"chapter_imprint","isbn":matched[0]}
        else:
            numbers, dois = _book_identifiers(front)
            matched = sorted(expected_isbns.intersection(numbers))
            if expected_isbns and numbers and not matched:
                return {"error":"book_isbn_mismatch", "identity_status":"mismatch"}
            actual_edition = _edition("\n".join(front[:6]))
            edition = _edition(paper.get("edition"))
            if edition and actual_edition and edition != actual_edition:
                return {"error":"book_edition_mismatch", "identity_status":"mismatch"}
            if expected and ((linked and linked != {expected}) or (dois and set(dois) != {expected})):
                return {"error":"doi_mismatch", "identity_status":"mismatch"}
            if expected and (expected in dois or expected in linked):
                proof = {"kind":"book_doi","doi":expected, "imprint_page":dois.get(expected)}
            elif matched:
                contributors = paper.get("authors") or paper.get("editors") or []
                if contributors and not any(_author_match(a, text) for text in front[:6] for a in contributors):
                    return {"error":"repository_author_mismatch"}
                proof = {"kind":"book_isbn","isbn":matched[0],"imprint_page":numbers[matched[0]]}
            else:
                return {"error":"book_identity_unverified"}
            if matched:
                proof["isbn"] = matched[0]
                proof["verified_isbns"] = matched
            if actual_edition:
                proof["edition"] = actual_edition
    proof["pages"] = sorted({title_page, proof.get("imprint_page") or title_page,*proof.get("doi_header_pages",[])})
    return {"valid":True, "identity_status":"verified", "error":"", "identity_evidence":proof}


def extract_chapter(path, chapter, candidate):
    """Keep exactly one chapter when its bookmark and published page range agree.

    The caller verifies the parent first, then independently checks the chapter
    title and its own DOI on the extracted pages before admitting the new file.
    """
    match = re.fullmatch(r"\s*(\d{1,6})\s*[-‐‑–—]\s*(\d{1,6})\s*",
                         str(chapter.get("pages") or ""))
    title = norm_title(chapter.get("title") or "")
    if not match or not title or not normalize_doi(chapter.get("doi")):
        return None
    first, last = map(int, match.groups())
    if first < 1 or last < first:
        return None
    with pymupdf.open(path) as book:
        if book.needs_pass or not (book.permissions & pymupdf.PDF_PERM_COPY):
            return None
        toc = book.get_toc()
        positions = []
        for index, (level, text, page) in enumerate(toc):
            heading = re.sub(r"^\s*(?:(?:chapter\s+)?(?:\d+|[ivxlcdm]+)\b|"
                             r"第[一二三四五六七八九十百\d]+章)[.\s:：–—-]*", "", text, flags=re.I)
            if title not in {norm_title(text), norm_title(heading)}:
                continue
            following = next((p for l,_,p in toc[index+1:] if l <= level), book.page_count + 1)
            if 1 < page < following <= book.page_count + 1 and following-page == last-first+1:
                positions.append((page,following-1))
        if len(positions) != 1:
            return None
        start, end = positions[0]
        if book.get_page_labels() and any(book[i-1].get_label() != str(first+i-start)
                                          for i in range(start,end+1)):
            return None
        with pymupdf.open() as section:
            section.insert_pdf(book, from_page=start-1, to_page=end-1)
            section.set_page_labels([{"startpage":0,"firstpagenum":first,"style":"D"}])
            section.save(candidate, garbage=3)
    return {"pdf_start":start, "pdf_end":end, "printed_start":first, "printed_end":last}
