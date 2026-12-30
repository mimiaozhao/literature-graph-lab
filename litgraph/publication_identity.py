"""Narrow, publisher-specific evidence for the identity of an existing PDF."""
from __future__ import annotations

import re
import unicodedata
from xml.etree import ElementTree as ET


_RDF = "{http://www.w3.org/1999/02/22-rdf-syntax-ns#}"
_FIELDS = {
    "{http://purl.org/dc/elements/1.1/}identifier",
    "{http://ns.adobe.com/pdfx/1.3/}WPS-ArticleDOI",
    *("{http://prismstandard.org/namespaces/basic/" + v + "/}doi"
      for v in ("1.2", "2.0", "2.1", "3.0", "3.1")),
}


def _xmp(doc):
    """Only direct publication fields of the described document. Never free text, relations or bibliography."""
    try:
        xml = doc.get_xml_metadata()
        if not xml or len(xml) > 2_000_000 or re.search(r"<!\s*(?:DOCTYPE|ENTITY)", xml, re.I):
            return
        root = ET.fromstring(xml)
    except (ET.ParseError, ValueError, LookupError, RuntimeError):
        return
    rdf = root if root.tag == _RDF + "RDF" else root.find(_RDF + "RDF")
    if rdf is None:
        return
    for desc in rdf.findall(_RDF + "Description"):
        if desc.get(_RDF + "about", "") or desc.get(_RDF + "nodeID", ""):
            continue
        for key in _FIELDS:
            if desc.get(key):
                yield desc.get(key)
        for child in desc:
            if child.tag in _FIELDS and not len(child) and child.text:
                yield child.text


_WILEY = re.compile(
    r"Downloaded from https://onlinelibrary\.wiley\.com/doi/(10\.(?:1002|1111)/\S+) "
    r"by [^\n]{1,220}?, Wiley Online Library on \[\d{1,2}/\d{1,2}/\d{4}\]", re.I)
_IOP = re.compile(r"(?:\bdoi\s*:\s*|https?://(?:dx\.)?doi\.org/)(10\.1088/[a-z0-9./-]+)(?=\s|$)", re.I)


def publication_proofs(doc, texts, first, links, normalize):
    proofs = []
    def add(kind, raw, pages):
        doi = normalize(raw)
        if doi and len(doi) <= 255 and not any(x["doi"] == doi and x["kind"] == kind for x in proofs):
            proofs.append({"kind": kind, "doi": doi, "pages": pages})

    for raw in _xmp(doc):
        add("publication_xmp", raw, [])
    # The IOP cover has a citation and a link, the journal's first body page
    # prints the article identifier. Neither page alone is sufficient.
    if len(texts) > 1 and re.search(r"\bTo cite this article\s*:", first, re.I):
        body = re.split(r"(?im)^\s*(?:references|bibliography|参考文献)\s*$", texts[1])[0]
        for raw in _IOP.findall(body):
            if normalize(raw) in links:
                add("iop_cover_and_body", raw, [1, 2])
    # Older Wiley PDFs stamp the same article DOI in two separate page footers.
    # Do not extract names, dates, or institution details into the receipt.
    stamps = {}
    for i, text in enumerate(texts, 1):
        for raw in _WILEY.findall(text):
            stamps.setdefault(normalize(raw), set()).add(i)
    if len(stamps) == 1:
        doi, pages = next(iter(stamps.items()))
        if len(pages) >= 2:
            add("wiley_repeated_imprint", doi, sorted(pages))
    return proofs


def _strip_period_spacing(match):
    part = match[0]
    return re.sub(r"([./])\s+(?=[\w])", r"\1", re.sub(r"(?<=\d)\s+(?=/)", "", part))


def normalize_publication_text(text):
    """Repair typographic breaks within a labelled DOI, never concatenate arbitrary page text."""
    text = unicodedata.normalize("NFKC", text)
    text = re.sub(r"(?i)\b(https?://)www\.doi\.org/(?=10\.\d{4,9}/)",r"\1doi.org/",text)
    text = re.sub(r"(?im)^\s*Digital Object Identifier\s*:?\s*(?=10\.\d{4,9}/)", "DOI: ", text)
    # CNKI PDFs sometimes set each dot with spacing. Limit this transformation
    # to the DOI field on its own line (avoid consuming subsequent sentences).
    text = re.sub(r"(?im)^[ \t]*doi[ \t]*:[ \t]*10\.[ \t]*\d{4,9}[ \t]*/[ \t]*"
                  r"j\.[ \t]*cnki\.[^\r\n]{1,180}", _strip_period_spacing, text)
    text = re.sub(r"(?i)(\bdoi\s*:\s*10\.\d{4,9})[ \t]+(?=/)", r"\1", text)
    # Deliberately do not join end-of-line hyphens without a verifying link.
    return re.sub(r"(?i)((?:\bdoi\s*:|https?://(?:dx\.)?doi\.org/)\s*10\.\d{4,9}/"
                  r"(?:[a-z0-9._()-]{2,140}\.)?)[ \t]*\r?\n[ \t]*(?=(?:\d{5,}|[a-z]{2,18}\.\d{3,})(?:\s|[.,;]|$))", r"\1", text)


def printed_doi(value):
    value = value.rstrip(".,;]")
    while value.endswith(")") and value.count(")") > value.count("("):
        value = value[:-1]
    return value


def exact_title_layout(title, front):
    """Allow separated Chinese characters or typeset chemical subscripts in a title only."""
    if len(title) < 10 or not (re.search(r"[\u3400-\u9fff]", title) or re.search(r"\b[a-z]{1,2} \d \w", title)):
        return False
    return title.replace(" ", "") in front[:1900].replace(" ", "")


_SCI_ADV_FOOTER=re.compile(
    r"(?P<author>[\w'’\-‐‑. ]{2,45})\s+et\s+al\.,\s*Sci\.\s*Adv\.\s*"
    r"(?:(?P<vol>\d{1,2})\s*,\s*e(?P<article>[a-z]{3}\d{4})\s*\((?P<year>20\d{2})\)"
    r"|(?P<oldyear>20\d{2})\s*;\s*(?P<oldvol>\d{1,2})\s*:\s*e(?P<oldarticle>[a-z]{3}\d{4}))"
    r"\s+(?P<date>\d{1,2} [A-Za-z]{3,9} (?P<printyear>20\d{2}))"
    r"(?:\s+(?P<page>\d+) of (?P<total>\d+))?",re.I)


def science_advances_footer(path,paper,expected,info):
    """Verify the requested DOI by its article number on two or more real footers."""
    import pymupdf
    from .providers import norm_title
    from .repository_download import _author
    identity=re.fullmatch(r"10\.1126/sciadv\.([a-z]{3}\d{4})",expected)
    if (not identity or info.get("doi_candidates") or info.get("publication_dois") or info.get("arxiv_stamps")
            or info.get("page_count",0)<2 or not paper.get("authors") or not paper.get("year")):
        return None
    title=norm_title(paper.get("title") or "")
    if len(title)<20 or title not in norm_title(info.get("first_page_text","")):
        return None
    name=norm_title(_author(paper["authors"][0]))
    pages=[]
    signatures=set()
    with pymupdf.open(path) as pdf:
        for i in range(min(3,pdf.page_count)):
            page=pdf[i]
            for x0,y0,x1,y1,text,*_ in page.get_text("blocks",flags=0):
                if y0<page.rect.height*.9 or y1>page.rect.height or len(text)>210:
                    continue
                m=_SCI_ADV_FOOTER.fullmatch(" ".join(text.split()))
                if not m:
                    continue
                family=norm_title(m["author"])
                code=(m["article"] or m["oldarticle"]).lower()
                year=m["year"] or m["oldyear"]
                if (code!=identity[1] or year!=str(paper["year"]) or m["printyear"]!=year
                        or len(family)<2 or not (" "+name).endswith(" "+family)
                        or (m["page"] and (int(m["page"])!=i+1 or int(m["total"])!=pdf.page_count))):
                    return None
                signatures.add((family,code,m["vol"] or m["oldvol"],year,m["date"]))
                pages.append(i+1)
    if len(signatures)!=1 or not {1,2}.issubset(pages):
        return None
    return {"kind":"science_advances_repeated_footer","doi":expected,"article_number":"e"+identity[1],
            "pages":sorted(set(pages)),"year":paper["year"],"version_note":"已核对 Science Advances 连续页脚的文章编号、第一作者、年份和首页题名。"}


def article_title_page(path,paper,expected,info):
    """A cover plus a second, repeated article title page, never a citation."""
    import pymupdf
    from .providers import normalize_doi,norm_title
    from .repository_download import _author_match
    if (info.get("publication_dois") or info.get("doi_candidates") or info.get("arxiv_stamps")
            or info.get("page_count",0)<3 or len(paper.get("authors") or [])<2 or not paper.get("year")):
        return None
    title=norm_title(paper.get("title") or "")
    if len(title)<35 or title not in norm_title(info.get("first_page_text","")[:750]):
        return None
    with pymupdf.open(path) as pdf:
        cover=pdf[0].get_text(sort=True).strip()[:1100]
        body=normalize_publication_text(pdf[1].get_text(sort=True).strip()[:1500])
    header=re.split(r"(?i)\b(?:abstract|references|bibliography|cited by|related articles)\b",body)[0]
    if (title not in norm_title(header) or title not in norm_title(cover) or
            not all(str(paper["year"]) in text and all(_author_match(a,text) for a in paper["authors"][:2])
                    for text in (cover,header))):
        return None
    fields=re.findall(r"(?i)\bdoi\s*[:：]\s*(?:https?://(?:dx\.)?doi\.org/)?(10\.\d{4,9}/[^\s<>]+)",header)
    if len(fields)!=1 or normalize_doi(printed_doi(fields[0]))!=expected:
        return None
    if not re.search(r"(?is)\breceived\b.{0,90}\baccepted\b.{0,90}\bdoi\s*[:：]"," ".join(header.split())):
        return None
    return {"kind":"article_title_page","doi":expected,"pages":[1,2],
            "version_note":"封面与正文首页的题名、作者和年份相符，并已核对正文首页收稿与录用信息旁的 DOI。"}
