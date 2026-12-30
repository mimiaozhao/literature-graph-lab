"""Corpus-wide measurements and stratified sampling for focused close reading."""
from __future__ import annotations

from collections import Counter, defaultdict
from itertools import groupby
import math
import random
import re
from statistics import mean

from .passages import META, Passage, language

ANALYZER = 5
TOPICS = {
    "title": "标题如何限定研究对象、条件和主要贡献",
    "abstract": "摘要如何压缩问题、方法、发现与适用范围",
    "introduction": "引言如何引出科学问题并组织相关工作",
    "gap": "如何从已有证据过渡到未解决的问题并引出本文",
    "theory": "理论部分怎样交代假设、定义与推导边界",
    "methods": "方法部分如何说明选择、可复现条件与比较基准",
    "validation": "如何比较试验、理论或仿真并诚实处理偏差",
    "results": "如何报告图表、定量变化与有效对比，区分观察和推断",
    "discussion": "讨论怎样由现象转入有证据支持的机理解释",
    "limits": "如何界定解释的适用范围、替代机制及实际意义",
    "conclusion": "结论如何回应研究问题、概括贡献并避免泛化",
    "caption": "图表说明如何让读者识别变量、对象和工况",
    "narrative": "同一篇论文怎样从研究问题、方法和结果衔接到结论",
}
CUES = {
    "contrast": r"\b(?:whereas|while|however|despite|unlike|although|in contrast|rather than|in comparison|nonetheless)\b|相比|然而|尽管|而在|反之|相反",
    "condition": r"\b(?:under|at a|fixed|within|when|unless|assuming|at the same|if |subject to|given)\b|条件|当.{1,15}时|范围|相同|在.{1,16}下",
    "cause": r"\b(?:because|attributed to|due to|arises? from|results? from|explained by|as a result|caused by|originates? from|responsible for|mechanism|reason for)\b|归因于|原因|是由于|机制|机理|这是因为",
    "caution": r"\b(?:might|likely|suggests?|may|potentially|plausible|apparently|presumably|could|seems?|possibly|hypothesiz\w*)\b|可能|推测|提示|有待|尚需",
    "limit": r"\b(?:limited to|limitation|beyond the scope|cannot|does not account|restricted to|remains? unclear|only valid|not considered|applicable to|further work|future work|uncertaint\w+)\b|仅适用于|无法|尚未|局限|有待|进一步研究",
    "gap": r"\b(?:remains?|little is known|lack|still|scarce|no studies|not yet|poorly understood|few studies|unexplored|challenge|limited attention|has not|unresolved)\b|尚未|不足|仍|缺乏|鲜有|问题在于|有待",
    "comparison": r"\b(?:comparing|compared|higher|lower|larger|smaller|relative to|against|baseline|reference|decreased|increased|increase|decrease|exceeds?)\b|相比|提高|降低|增大|差异|减小|对照",
    "figure": r"\b(?:fig(?:ure)?s?\.?|tables?)\s*\d+|[图表]\s*\d+",
    "math": r"\b(?:equations?|eqs?\.|derived|yields?|expression for|assum\w+|governing|formulat\w*|defined as|boundary conditions)\b|推导|假设|定义为|由式|边界条件|控制方程",
    "verification": r"\b(?:agreement|discrepanc\w+|deviat\w+|error|validated|overestimat\w*|underestimat\w*|mesh convergence|predictions|predicted|reasonably well)\b|吻合|验证|偏差|误差|预测|收敛性",
    "test": r"\b(?:experimen\w+|measured|observed|simulation\w*|predicted|analytical|finite element|numerical|tested)\b|模拟|预测|仿真|试验|实验|理论|测得",
    "citation": r"\[\s*\d+(?:[\d ,–-]*)\]|et al\.|\((?:19|20)\d{2}\)",
    "purpose": r"\b(?:we (?:propose|present|investigate|examine|develop|study|introduce)|in (?:the present|this) (?:work|study|paper)|here we|to address|aims? to)\b|本文|本研究|为此|针对",
    "hype": r"\b(?:revolutionary|groundbreaking|unprecedented|world.first|proves? beyond|paradigm.shift|game.changing|paves? the way)\b|颠覆性|完全解决|充分证明|意义重大",
}
CUES = {k: re.compile(v, re.I) for k, v in CUES.items()}
NUM = re.compile(r"(?<![a-zA-Z])\d+(?:\.\d+)?\s*(?:%|mm|μm|nm|MPa|GPa|Pa|kN|N|mm/s|°C|kJ|J|s\b|倍|毫米|千牛)")
STOP = re.compile(r"(?<=[。！？])|(?<=[.!?])\s+(?=[A-Z])")
BAD = re.compile(r"(?:\b(?:ORCID|All rights reserved|downloaded from|journal homepage|et al\.,?\s+(?:19|20)\d\d\.)|"
                 r"\S+@\S+|https?://|作者简介|收稿日期|参考文献|主编|分类号|(?:[。,.]\s*){4}|"
                 r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffd])", re.I)
SPECIAL = re.compile(r"review|dissertation|report|book|reference-entry|abstract|thesis", re.I)


def cues(text):
    found = {k for k, pattern in CUES.items() if pattern.search(text)}
    if NUM.search(text):
        found.add("measure")
    return sorted(found)


def qualifies(p: Passage):
    if set(p.flags) & {"noisy", "open_end", "open_start"}:
        return False
    if p.language not in {"zh", "en"} or META.search(p.text) or BAD.search(p.text):
        return False
    if re.search(r"^\d{1,2}\s+[A-Za-z]|^\d+(?:\.\d+){1,3}\s+[A-Z]|^\d+[:：]|^[a-z]?\s*\([^)]{0,8}=\s*[\d.]+",p.text):
        return False
    if p.section == "caption":
        return 40 <= len(p.text) <= 1550 and not re.search(r"(?:copyright|reprinted|adapted from|permission)", p.text, re.I)
    if p.section == "body" and p.page == 1:
        return False
    if not (64 if p.language == "zh" else 184) <= len(p.text) <= 4000:
        return False
    if p.language == "en" and len(re.findall(r"\b(?:a|of|in|the|for|is|are|to|and|on|was|were|with|this)\b", p.text, re.I)) < 3:
        return False
    return len(re.findall(r"\b(?:19|20)\d\d\b", p.text)) < 8


def roles(p, signals):
    s = set(signals)
    kind = p.section
    if kind == "caption":
        return [kind]
    result = set()
    if kind in TOPICS:
        result.add(kind)
    if kind == "introduction" and s & {"gap", "purpose"}:
        result.add("gap")
    if kind not in ("abstract", "introduction", "conclusion"):
        if "verification" in s and "test" in s:
            result.add("validation")
        # A diagram and some dimensions can just describe how to set up the test.
        measured_change = bool(re.search(r"\b(?:peaks?|rose|fell|decreas\w+|increas\w+|remained|reached|dominates?|exhibit\w*|observed|similar|higher|lower|larger|smaller)\b|下降|上升|较大|显著|降低|提高|增大|减小|保持|相比|呈现|屈曲|峰值", p.text, re.I))
        if "figure" in s and measured_change and s & {"measure", "comparison"}:
            result.add("results")
        if "cause" in s and s & {"test", "comparison", "measure", "figure", "caution"}:
            result.add("discussion")
        if "math" in s and re.search(r"derived|equation|governing|推导|本构关系|控制方程", p.text, re.I):
            result.add("theory")
    if "limit" in s and kind not in ("abstract", "introduction"):
        result.add("limits")
    if kind == "body" and "purpose" in s and p.page <= 3:
        result.add("gap")
    if "results" in result and not s & {"figure", "measure", "comparison", "test", "verification"}:
        result.discard("results")
    return sorted(result)


def quality(p, features, sentences):
    """Ranking for sampling, not an automatic verdict or a filter on rare language."""
    features = set(features)
    evidence = bool(features & {"figure", "citation", "test", "measure", "math"})
    links = bool(features & {"cause", "condition", "comparison", "contrast", "purpose", "limit"})
    sc = .28 + .10 * evidence + .1 * links
    sc += .06 * (len(sentences) in range(2, 10))
    sc += .08 * ("condition" in features and ("measure" in features or "comparison" in features))
    sc += .06 * (p.section != "body")
    sc += .05 * ("caution" in features and ("cause" in features or "limit" in features))
    sc += .06 * (p.section == "caption" or len(set(features)) > 2)
    sc -= .13 * ("hype" in features)
    sc -= .08 * any(len(x) > (105 if p.language == "zh" else 350) for x in sentences)
    return round(min(.95, max(.05, sc)), 4)


def candidate_windows(parts):
    """Indices are local to a versioned extraction, never file names."""
    for i, part in enumerate(parts):
        if not qualifies(part):
            continue
        signals = cues(part.text)
        sentences = [s for s in STOP.split(part.text) if s.strip()]
        q = quality(part, signals, sentences)
        for topic in roles(part, signals):
            local = q + .05 * (topic == part.section)
            if topic == "discussion":
                local += .06 * ("cause" in signals)
            if topic == "results":
                local += .06 * ("figure" in signals or "measure" in signals)
            yield {"index": i, "task": topic, "section": part.section, "lang": part.language,
                   "page": part.page, "cues": signals, "local": round(local, 4),
                   "sentences": len(sentences), "characters": len(part.text)}


def analyze(source, parts, page_count):
    meta = source.meta
    comparative = bool(SPECIAL.search(meta["type"]) or re.search(
        r"\b(?:a (?:comprehensive |systematic )?review|perspective on|correction to|editorial|a survey of)\b|综述|进展$", meta["title"], re.I))
    # Full paper structure is counted from the original sequence, not sampled passages.
    sections, tags, positions, languages = Counter(), Counter(), Counter(), Counter()
    words, sentences, uncertain = 0, 0, 0
    ordered = []
    for p in parts:
        sections[p.section] += 1
        lang = p.language
        languages[lang] += len(p.text)
        if p.section not in {"body", "caption"}:
            ordered.append(p.section)
        if qualifies(p):
            spans = [s for s in STOP.split(p.text) if s.strip()]
            sentences += len(spans)
            words += len(p.text)
            tags.update(cues(p.text))
            for label, span in (("first", spans[0]), ("last", spans[-1])):
                positions.update(f"{label}/{cue}" for cue in cues(span))
        else:
            uncertain += 1
    spine = [key for key, _ in groupby(ordered)]
    candidates = list(candidate_windows(parts))
    by_section = defaultdict(list)
    by_task = defaultdict(list)
    for win in candidates:
        by_section[win["section"]].append(win["local"])
        by_task[win["task"]].append(win)
    section_scores = {k: round(mean(v), 4) for k, v in by_section.items()}
    coverage = len(set(spine) & {"introduction", "methods", "theory", "results", "discussion", "conclusion"})
    full = coverage >= 3 and "conclusion" in spine and len(parts) - uncertain >= 6
    structure = min(1., coverage / 4)
    # No score for a missing level. A weak article can still offer excellent local examples.
    whole = round(.7 * mean(section_scores.values()) + .3 * structure, 4) if full and section_scores else None
    keep = []
    for task, windows in by_task.items():
        for w in windows:
            local = w["local"]
            weighted = (.74 * local + .16 * section_scores[w["section"]]
                        + .10 * (whole if whole is not None else local))
            w["weight"] = round(weighted + source.bonus, 4)
        ranked = sorted(windows, key=lambda w: (-w["weight"], w["index"]))
        # Retain high, contrasting, rare and random candidates for later stratification.
        rare = min(windows, key=lambda w: (sum(tags[c] for c in w["cues"]) / max(1, len(w["cues"]))
                                          if w["cues"] else math.inf))
        rnd = random.Random(source.version + task).choice(windows)
        keep.extend({w["index"]: w for w in [*ranked[:2], ranked[-1], rare, rnd]}.values())
    lang = languages.most_common(1)[0][0] if languages else "unknown"
    if candidates and language(meta["title"]) != "other" and 8 < len(meta["title"]) < 260 and not META.search(meta["title"]):
        keep.append({"index": -1, "task": "title", "section": "title", "lang": language(meta["title"]),
                     "weight": round((whole or .5) + source.bonus, 4), "page": 1, "cues": []})
    if full and by_task.get("introduction") and by_task.get("conclusion") and (by_task.get("results") or by_task.get("discussion")):
        keep.append({"index": -2, "task": "narrative", "section": "narrative", "lang": lang,
                     "weight": round(whole + source.bonus, 4), "page": 1, "cues": []})
    return {"paper_id": source.pid, "pdf_sha256": source.version, "reading_id": source.reading,
            "source_map_sha256": source.mapping_sha, "pages": page_count, "language": lang,
            "type": meta["type"], "comparative": comparative, "paragraphs": len(parts),
            "usable": len(parts) - uncertain, "sentences": sentences, "characters": words,
            "sections": dict(sections), "sequence": spine, "counts": dict(tags),
            "positions": dict(positions), "quality_proxy": {"document": whole, "sections": section_scores,
                                                         "secondary": source.bonus},
            "candidates": keep, "status": "usable" if candidates else "no_reliable_prose"}


def summary(rows):
    summary = {k: Counter() for k in ("counts", "positions", "sections", "transitions", "languages", "tasks", "status")}
    overall = Counter()
    for x in rows:
        summary["status"][x["status"]] += 1
        if "sections" not in x:
            continue
        for k in ("sections", "counts", "positions"):
            summary[k].update(x[k])
        summary["languages"][x["language"]] += 1
        seq = x["sequence"]
        summary["transitions"].update(f"{a}>{b}" for a, b in zip(seq, seq[1:]))
        summary["tasks"].update(set(w["task"] for w in x["candidates"]))
        overall.update({k: x[k] for k in ("pages", "sentences", "characters", "paragraphs", "usable")})
        overall["structural_evidence"] += x["quality_proxy"]["document"] is not None
    return {**{k: dict(v) for k, v in summary.items()}, "totals": dict(overall)}
