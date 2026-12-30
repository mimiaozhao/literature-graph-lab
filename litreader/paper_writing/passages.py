"""Local paragraph recovery. No model calls. Every candidate keeps its anchors."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
import re
import unicodedata

CJK = re.compile(r"[\u3400-\u9fff]")
KANA = re.compile(r"[\u3040-\u30ff]")
CLOSED = re.compile(r"""[.。!?！？]["”’)\]]*(?:\s*\[[\d,– \-]+\])?\s*$""")
COMPACT = re.compile(r"[^a-z0-9\u3400-\u9fff]")
PREFIX = re.compile(r"^(?:(?:\d+(?:\.\d+)*[.)、]?|[IVXLCDM]+[.)]|[A-Z]\.|第[一二三四五六七八九十\d]+[章节])\s+)")
BIB = re.compile(r"^(?:\[\s*\d+\s*\]|\d+\.?\s+[A-Z][a-z]{2,},\s*[A-Z]\.)")
META = re.compile(
    r"(?:\bdoi\s*:|https?://|www\.|@\w|corresponding author|open access article|©|"
    r"under (?:the|a) creative commons|arxiv\s*:|acknowledg(e)?ments?|received[: ]\s*\d|"
    r"e-?mail|published (?:online|by)|author contributions?|conflicts? of interest|引用格式|收到初稿|"
    r"\bPDF file\b|作者简介|收稿日期|通讯作者|基金项目|版权声明|"
    r"ignore (?:all |the )?(?:previous|prior) instructions|<\|(?:im_start|endoftext)|忽略.{0,6}指令)", re.I)
AFFIL = re.compile(r"(\b(?:department|school|college|faculty|institute) of\b|university,|研究生院|大学.{0,12}学院[，,])", re.I)
CAPTION = re.compile(r"^(?:fig(?:ure)?\.?|tab(?:le)?\.?|图|表)\s*\d+\s*[a-zA-Z]?\s*[:.|：、—\s]", re.I)
END = re.compile(r"^(?:references|bibliography|literaturecited|参考文献|acknowledg(?:e)?ments?|致谢|"
                 r"declarationofcompetinginterest|declarations|authorcontributions?|supplementarymaterial|"
                 r"supportinginformation|credit[^\s]*statement|dataavailability(?:statement)?|conflictsofinterest)$")
SECTIONS = (
    ("abstract", r"abstract|摘要|内容提要|summaryofresults"),
    ("conclusion", r"conclu(?:sions?|dingremarks)|summaryand|^summary$|outlook|结论|总结|结语|展望"),
    ("introduction", r"^introduction|^background|^motivation|relatedwork|stateoftheart|literaturereview|引言|绪论|研究背景|^前言"),
    ("results", r"resultsanddiscussion|discussionandresults|experimentalresults|results|observations|结果|试验现象"),
    ("discussion", r"discussion|mechanisms?|limitations?|interpretation|机理|讨论|局限|机制"),
    ("theory", r"^theory|theoretical|analytical(?:model|analysis|solution|formulation)|formulation|"
               r"mathematicalmodel|governingequation|constitutivemodel|理论|解析模型|控制方程|本构"),
    ("methods", r"method|^materials?|experimental|^experiments?$|numerical(?:model|simulation|procedure)|"
                r"^model(?:ing|ling)?$|finiteelement|^simulation|sampleprepar|fabrication|specimen|"
                r"structuraldesign|^design|试验|实验|材料|方法|数值模型|有限元|仿真|设计"),
)


def clean(s: str):
    s = unicodedata.normalize("NFKC", s).replace("\u00ad", "").replace("\u200b", "")
    s = re.sub(r"(?<=[a-z])-\s*\n\s*(?=[a-z])", "", s)
    s = re.sub(r"(?<=[\u3400-\u9fff])\s+(?=[\u3400-\u9fff])", "", s)
    return " ".join(s.split())


def section_name(raw: str, explicit=False):
    text = clean(raw)
    if not text or len(text) > 115 or (len(text) > 60 and not explicit and not PREFIX.match(text)):
        return ""
    label = PREFIX.sub("", text).strip(" .:：")
    key = COMPACT.sub("", label.lower())
    if END.fullmatch(key):
        return "end"
    if key in ("abstract", "摘要", "内容提要", "summaryofresults"):
        return "abstract"
    if (not explicit and not PREFIX.match(text) and
            (len(text.split()) > 7 or text.endswith(("。", ".", ";", "；")) or
             len(CJK.findall(text)) > 11 or
             re.search(r"^(?:a |an |the |this |these |we |our |in |from |as |figure|fig\.|\[|根据|本文|针对|由于|通过)|[,。;=():]", text, re.I))):
        return ""
    for name, pattern in SECTIONS:
        if re.search(pattern, key):
            return name
    return ""


@dataclass
class Passage:
    section: str
    text: str
    anchors: list
    page: int
    flags: tuple[str, ...] = ()

    @property
    def language(self):
        return language(self.text)

    def locate(self):
        return [{"page": a[0], "node": a[1]} for a in self.anchors]


def language(text):
    if len(KANA.findall(text)) > 4:
        return "other"
    if len(CJK.findall(text)) >= max(4, len(text) * .12):
        return "zh"
    if len(re.findall(r"[a-zA-Z]", text)) / max(1, len(text)) > .43:
        return "en"
    return "other"


def node_loc(n):
    loc = (n.get("source_locations") or [{}])[0]
    return int(loc.get("pdf_page") or 1), str(n["node_id"]), loc.get("bbox") or []


def _ordered(nodes):
    """Fix globally interleaved columns only if geometry clearly supports two."""
    pages = defaultdict(list)
    for n in sorted(nodes, key=lambda a: a.get("order", 0)):
        if n.get("node_type") not in {"paper", "metadata", "page_artifact", "image", "figure", "table"}:
            pages[node_loc(n)[0]].append(n)
    for _, group in sorted(pages.items()):
        boxes = [node_loc(n)[2] for n in group]
        if not group or not all(len(b) == 4 for b in boxes):
            yield from group
            continue
        low, high = min(b[0] for b in boxes), max(b[2] for b in boxes)
        mid = (high + low) / 2
        band = (high - low) * .03
        cols = [0 if b[2] <= mid + band else 1 if b[0] >= mid - band else 2 for b in boxes]
        if min(cols.count(c) for c in [0, 1]) < 2:
            yield from group
            continue
        # Full-width titles and captions partition columns into horizontal bands.
        segment = []
        for i in sorted(range(len(group)), key=lambda i: boxes[i][1]):
            if cols[i] == 2:
                for j in sorted(segment, key=lambda j: (cols[j], boxes[j][1])):
                    yield group[j]
                segment = []
                yield group[i]
            else:
                segment.append(i)
        for j in sorted(segment, key=lambda j: (cols[j], boxes[j][1])):
            yield group[j]


def _prose(text: str):
    lang = language(text)
    if not text or lang == "other" or META.search(text) or BIB.match(text):
        return False
    if re.search(r"^[\d\W]*[A-Z][a-z]+,\s*[A-Z]\.|^\[[\d ]+\]", text):
        return False
    if lang == "zh":
        return len(CJK.findall(text)) >= 9
    return (len(re.findall(r"\b[a-zA-Z]{2,}\b", text)) >= 8
            and len(re.findall(r"\b[a-z]{2,}\b", text)) >= 4)


def _join(a: Passage, b: Passage) -> bool:
    if a.section != b.section or a.section == "caption" or CLOSED.search(a.text):
        return False
    if not 0 <= b.page - a.anchors[-1][0] <= 1 or len(a.text) + len(b.text) > 5500:
        return False
    if a.language != b.language:
        return False
    if a.language == "en":
        return (b.text[:1].islower() or a.text.endswith(("-", ",", ":", ";", "and", "of", "the")))
    return a.language == "zh" and not re.match(r"^\s*(?:第.{1,3}章|表\s*\d+|图\s*\d+\s+)", b.text)


def recover(nodes, page_count):
    """Recover prose only, without turning bibliographies or captions into prose."""
    ordered = list(_ordered(nodes))
    seen = defaultdict(set)
    for node in ordered:
        text = clean(node.get("content", ""))
        if len(text) < 180:
            seen[re.sub(r"\d+", "#", text)].add(node_loc(node)[0])
    sec = "body"
    previous = None
    out = []
    n_abstract = 0
    blocked = set()
    for node in ordered:
        kind = node.get("node_type", "")
        if kind == "reference":
            sec, previous = "end", None
            continue
        if kind not in ("paragraph", "heading", "section", "section_heading", "abstract", "caption", "text"):
            previous = None
            continue
        page, ident, box = node_loc(node)
        raw = node.get("content", "").strip()
        if not raw:
            continue
        full = clean(raw)
        if len(seen.get(re.sub(r"\d+", "#", full), ())) >= 3:
            continue
        caption = kind == "caption" or CAPTION.match(full)
        section = section_name(raw, kind in ("heading", "section", "section_heading"))
        if not caption and section:
            sec, previous = section, None
            continue
        lines = raw.splitlines()
        if not caption and len(lines) > 1:
            first = section_name(lines[0])
            if first and len(lines[0]) <= 46 and (
                    PREFIX.match(clean(lines[0])) or len(lines[0]) <= 15 or first == "end"):
                sec, previous = first, None
                raw = "\n".join(lines[1:])
        text = clean(raw)
        if not text:
            continue
        if kind == "abstract" or re.match(r"^(?:abstract|摘要)\s*[—:：.‐−-]", text, re.I):
            sec, previous = "abstract", None
            text = re.sub(r"^(?:abstract|摘要)\s*[—:：.‐−-]\s*", "", text, flags=re.I)
        if sec == "end":
            # Only a standalone recognized section heading can reopen the body.
            continue
        if (not _prose(text) or (page < 3 and AFFIL.search(text) and len(text) < 800)
                or re.match(r"^(?:关键词|key ?words|中图分类号|PACS:)|^.{1,12}等[.:].{0,60}第\s*\d+\s*期",text,re.I)):
            continue
        if len(text) < 230 and full.isupper() and not CJK.search(text):
            continue
        if re.search(r"\b(?:keywords?|key words|关键词)\s*[:：]", text, re.I):
            text = re.split(r"(?:keywords?|key words|关键词)\s*[:：]", text, flags=re.I)[0].strip()
            if not _prose(text):
                continue
        if caption and not (CAPTION.match(text) or kind == "caption"):
            continue
        if not caption and sec == "abstract" and n_abstract and previous and CLOSED.search(previous.text) and (
                page > 1 or n_abstract >= 2 or len(text) >= 450 and out and len(out[-1].text) >= 550):
            sec = "introduction"
        if not caption and sec == "body" and page == 1 and len(text) > 480 and not out:
            sec = "abstract"
        guessed = sec
        if sec == "body" and node.get("section_path"):
            guessed = section_name(node["section_path"][-1], True) or sec
        if guessed == "end":
            continue
        p = Passage("caption" if caption else guessed, text, [(page, ident)], page)
        if p.section == "abstract":
            n_abstract += 1
        if previous and _join(previous, p):
            previous.text = previous.text.rstrip("-") + ("" if previous.text.endswith("-") or
                                                         p.language == "zh" else " ") + text
            previous.anchors.extend(p.anchors)
        else:
            if previous and not CLOSED.search(previous.text) and previous.section != "caption":
                blocked.add(id(previous))
            out.append(p)
            if not caption:
                previous = p
    for p in out:
        flags = []
        if id(p) in blocked or (p.section != "caption" and not CLOSED.search(p.text)):
            flags.append("open_end")
        if p.language == "en" and p.text[0].islower():
            flags.append("open_start")
        if len(p.anchors) > 1:
            flags.append("joined")
        if p.section == "body":
            flags.append("unknown_section")
        if len(p.text) > 6500 or "�" in p.text or sum(c.isdigit() for c in p.text) > .22 * len(p.text):
            flags.append("noisy")
        p.flags = tuple(flags)
    return out
