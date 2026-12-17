"""Explainable topic screening after retrieval; never a scientific entailment verdict."""
import json
from functools import lru_cache
from pathlib import Path
import re


@lru_cache(maxsize=1)
def rules():
    return json.loads(Path(__file__).with_name("relevance_terms.json").read_text(encoding="utf-8"))


def _normalize(text):
    return re.sub(r"[\s\-‐‑–—]+", " ", str(text or "").casefold())


def _hits(text, terms):
    text = _normalize(text)
    return [term for term in terms if (term in text if re.search(r"[\u3400-\u9fff]", term) else
            re.search(r"(?<![a-z])" + re.escape(_normalize(term)) + r"(?:s)?(?![a-z])", text))]


def screen_paper(topic, paper, passages=()):
    config = rules()
    requested = {key: group for key, group in config["objectives"].items() if _hits(topic, group["terms"])}
    applicable = bool(_hits(topic, config["architecture"]) and requested)
    result = {"version": config["version"], "status": "retrieved", "recommended": True,
              "reason": "检索命中；相关性仍需结合原文核读。", "basis": "retrieval", "matched_objectives": [], "missing_objectives": []}
    if not applicable:
        return result
    metadata = "\n".join(str(paper.get(k) or "") for k in ("title", "abstract"))
    architecture = _hits(metadata, config["architecture"])
    objectives = [group["label"] for group in requested.values() if _hits(metadata, group["terms"])]
    mechanical = _hits(metadata, config["mechanical"])
    body = "\n".join(str(p) for p in passages)
    body_objectives = [group["label"] for group in requested.values() if _hits(body, group["terms"])]
    result.update(basis="title_abstract", architecture_terms=architecture, matched_objectives=objectives,
                  missing_objectives=[g["label"] for g in requested.values() if g["label"] not in objectives])
    if architecture and objectives and mechanical:
        status, reason = "direct", "题名/摘要包含结构对象与目标性能：" + "、".join(objectives) + "。"
    elif architecture and mechanical:
        status, reason = "background", "研究对象与机械超材料相关，但题名/摘要未直接说明所需性能；可作为方法或背景，需核读。"
        if body_objectives:
            result["passage_objectives"] = body_objectives
    elif architecture:
        status, reason = "needs_review", "只确认了结构对象，尚未确认本主题的力学性能证据。"
    elif not paper.get("abstract"):
        status, reason = "needs_review", "题名未建立与机械超材料的联系，且摘要缺失，不能仅凭相似词判为相关。"
    else:
        status, reason = "out_of_scope", "题名/摘要未建立与本主题结构对象的联系；强度、能量或损伤等通用词不足以纳入。"
    result.update(status=status, recommended=status == "direct", reason=reason)
    return result


def screen_results(topic, rows, *, include_uncertain=False):
    accepted, held = [], []
    for row in rows:
        value = {**row, "relevance": screen_paper(topic, row.get("paper", row), [m.get("text", "") for m in row.get("matches", [])])}
        # Metadata screening annotates recall; it cannot erase a verified body
        # hit or turn absence of an abstract into absence of scientific evidence.
        if value['relevance']['status'] not in {'direct','background','retrieved'}:
            held.append(value)
        if include_uncertain or value['relevance']['status'] in {'direct','background','retrieved'}:accepted.append(value)
    rank = {"direct": 0, "retrieved": 0, "background": 1}
    accepted.sort(key=lambda row: (rank.get(row["relevance"]["status"],2), -row.get("score", 0)))
    return accepted, held


def audit_corpus(topic, corpus, records):
    passages = {}
    for record in records:
        if record.get("source_type") != "reference":
            passages.setdefault(record["reading_id"], []).append(record.get("source_exact_span", ""))
    rows = []
    for reading in corpus["readings"]:
        paper = {**reading.get("metadata", {}), **{k: reading[k] for k in ("title", "doi", "year") if reading.get(k)}}
        rows.append({"reading_id": reading["reading_id"], "title": paper.get("title"),
                     "relevance": screen_paper(topic, paper, passages.get(reading["reading_id"], []))})
    return {"version": rules()["version"], "method": "题名/摘要与已冻结原文的规则初筛；不是人工确认或科学支持判定。",
            "total": len(rows), "counts": {key: sum(r["relevance"]["status"] == key for r in rows)
                    for key in ("direct", "background", "needs_review", "out_of_scope", "retrieved")}, "papers": rows}
