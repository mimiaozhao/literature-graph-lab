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
