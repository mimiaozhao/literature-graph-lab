"""Deterministic, local review exports. This module never accesses a database."""
from __future__ import annotations

import json
import html
from pathlib import Path


def _records(value):
    if isinstance(value, list):
        return value
    if isinstance(value, dict):
        return value.get("records", list(value.values()))
    return []


def _inline(value):
    return " ".join(str(value or "").split())


def _authors(value):
    return [_inline(item.get("name") or item.get("display_name")) if isinstance(item, dict)
            else _inline(item) for item in (value or [])]


def _bib(value):
    escapes = {"\\": r"\textbackslash{}", "{": r"\{", "}": r"\}", "%": r"\%",
               "&": r"\&", "_": r"\_", "#": r"\#", "$": r"\$"}
    return "".join(escapes.get(c, c) for c in _inline(value))


def _cell(value):
    """Keep source titles and rationales inside one literal Markdown table cell."""
    text = html.escape(_inline(value), quote=False)
    for character in ("\\", "|", "[", "]", "*", "_", "`", "~"):
        text = text.replace(character, "\\" + character)
    return text


def _score_cell(score):
    value = (score or {}).get("value")
    label = "未评分" if value is None else str(value) + "/4"
    reason = (score or {}).get("reason") or "未记录理由"
    return _cell(label + "；" + reason)


def _roles_markdown(plan, readings):
    paragraphs = {p["id"]: p for p in plan.get("paragraphs", [])}
    names = {"background": "背景", "theory": "理论", "core": "核心", "example": "示例",
             "comparator": "对照", "counterexample": "反例"}
    inclusions = {"included": "纳入", "excluded": "排除", "needs_evidence": "待补证据"}
    availability = {"available": "证据可用", "partial": "证据部分可用", "missing": "证据缺失"}
    lines = ["# 论文角色与篇幅分配", "",
             "评分范围为 0–4，缺失评分单独标记；各项理由针对当前段落的写作分配。完整字段见 [roles.json](roles.json)，论证计划见 [plan.json](plan.json)。", "",
             "| 论文与阅读版本 | 段落 | 角色 | 相关性 | 贡献 | 互补性 | 纳入与证据情况 | 篇幅 |",
             "| --- | --- | --- | --- | --- | --- | --- | --- |"]
    for role in plan.get("paper_roles", []):
        rid = role.get("reading_id")
        if rid not in readings:
            raise ValueError(f"导出角色不属于冻结语料：{rid}")
        reading = readings[rid]
        title = reading.get("title") or (reading.get("metadata") or {}).get("title") or "题名未记录"
        pid = role.get("paragraph_id")
        paragraph = paragraphs.get(pid, {})
        paragraph_label = (str(pid) + "：" + _inline(paragraph.get("question") or paragraph.get("intent"))) if pid else "未关联段落"
        scores = role.get("scores") or {}
        minimum, maximum = role.get("min_chars"), role.get("max_chars")
        budget = (f"{minimum}–{maximum} 字" if minimum is not None and maximum is not None else
                  f"最多 {maximum} 字" if maximum is not None else f"至少 {minimum} 字" if minimum is not None else "未设置")
        inclusion = inclusions.get(role.get("inclusion"), role.get("inclusion") or "未记录")
        state = availability.get(role.get("evidence_status"), role.get("evidence_status") or "证据状态未记录")
        cells = [_cell(title + "；" + rid), _cell(paragraph_label), _cell(names.get(role.get("role"), role.get("role"))),
                 *[_score_cell(scores.get(key)) for key in ("relevance", "contribution", "complementarity")],
                 _cell(inclusion + "；" + state), _cell(budget)]
        lines.append("| " + " | ".join(cells) + " |")
    if not plan.get("paper_roles"):
        lines += ["", "尚无已保存的论文角色分配。"]
    return "\n".join(lines) + "\n"


def render_export(output_dir, contract, corpus, evidence, plan, draft, audit, decisions, status):
    """Render frozen artifacts; a status label never implies human approval.

    Number references by first sentence occurrence, grouping versions of the same
    paper while retaining each exact reading/evidence version in the ledger.
    Unknown identifiers are errors, not silently dropped citations.
    """
    readings = {row["reading_id"]: row for row in corpus.get("readings", [])}
    records = {row["id"]: row for row in _records(evidence)}
    sentences = draft.get("sentences", []) if draft else []
    by_id = {row["id"]: row for row in sentences}
    if len(by_id) != len(sentences):
        raise ValueError("导出中出现重复 sentence id")
    plans = (plan or {}).get("paragraphs", [])
    claims = (plan or {}).get("claims", [])
    claim_by_id = {row["id"]: row for row in claims}
    if len(claim_by_id) != len(claims):
        raise ValueError("导出中出现重复 claim id")
    relations = (plan or {}).get("relations", [])
    relation_by_id = {row["id"]: row for row in relations}
    if len(relation_by_id) != len(relations):
        raise ValueError("导出中出现重复 relation id")
    sentence_plans = {item["id"]: (paragraph, item) for paragraph in plans for item in paragraph.get("sentences", [])}
    planned_ids = [item["id"] for paragraph in plans for item in paragraph.get("sentences", [])]
    # Preserve the approved paragraph order even if the submitted array differs.
    ordered = [by_id[sid] for sid in planned_ids if sid in by_id]
    ordered.extend(row for row in sentences if row["id"] not in planned_ids)
    numbers, references, ledger, rendered = {}, [], [], {}
    audit_by_id = {row["sentence_id"]: row for row in (audit or {}).get("sentences", [])}
    for sentence in ordered:
        paragraph, sentence_plan = sentence_plans.get(sentence["id"], ({}, {}))
        claim_ids = sentence.get("claim_ids", [])
        for cid in claim_ids:
            if cid not in claim_by_id:
                raise ValueError(f"导出引用了未知论断：{cid}")
        relation_ids = sentence_plan.get("relation_ids", [])
        for rid in relation_ids:
            if rid not in relation_by_id:
                raise ValueError(f"导出引用了未知关系：{rid}")
        ids = list(dict.fromkeys(sentence.get("evidence_ids", [])))
        citations, anchors = [], []
        for eid in ids:
            if eid not in records:
                raise ValueError(f"导出引用了未知证据：{eid}")
            record = records[eid]
            rid = record.get("reading_id")
            if rid not in readings:
                raise ValueError(f"导出证据不属于冻结语料：{eid}")
            reading = readings[rid]
            pid = reading["paper_id"]
            if record.get("paper_id", pid) != pid:
                raise ValueError(f"导出证据论文身份不一致：{eid}")
            if pid not in numbers:
                number = len(numbers) + 1
                numbers[pid] = number
                frozen_metadata = reading.get("metadata") or {}
                metadata = {key: reading.get(key) if reading.get(key) is not None else frozen_metadata.get(key) for key in (
                    "title", "authors", "year", "doi", "journal", "volume", "issue", "pages", "url")}
                missing = [key for key in ("title", "authors", "year", "journal", "volume", "issue", "pages")
                           if not metadata.get(key)]
                references.append({"number": number, "bibtex_key": f"ref{number}", "paper_id": pid,
                                   "reading_ids": [], "metadata": metadata, "missing_metadata": missing})
            reference = references[numbers[pid] - 1]
            if rid not in reference["reading_ids"]:
                reference["reading_ids"].append(rid)
            if numbers[pid] not in citations:
                citations.append(numbers[pid])
            anchors.append({"evidence_id": eid, "citation_number": numbers[pid],
                            "reading": reading, "record": record})
        suffix = "[" + ", ".join(map(str, citations)) + "]" if citations else ""
        rendered[sentence["id"]] = str(sentence["text"]) + suffix
        ledger.append({"sentence_id": sentence["id"], "text": sentence["text"],
                       "paragraph_id": paragraph.get("id"), "paragraph_question": paragraph.get("question"),
                       "template_id": paragraph.get("template_id"), "function": sentence_plan.get("function"),
                       "required_conditions": sentence_plan.get("required_conditions", {}),
                       "relation_ids": relation_ids, "claims": [claim_by_id[cid] for cid in claim_ids],
                       "plan_file": "plan.json", "claims_file": "claims.json", "relations_file": "relations.json",
                       "claim_ids": claim_ids, "evidence_ids": ids,
                       "citation_numbers": citations, "citation_intents": sentence.get("citation_intents", {}),
                       "evidence": anchors, "audit": audit_by_id.get(sentence["id"])})

    title = _inline(contract.get("title") or contract.get("topic") or contract.get("question") or "研究文献综述")
    lines = [f"# {title}", "", f"> **状态：{_inline(status)}。此文件保留当前草稿与审核状态。**",
             "> 原文定位通过程序校验不等于科学结论或人工审核通过；人工确认仅以 decisions.json 为准。", ""]
    approved = [row for row in decisions if row.get("verdict") == "confirmed"]
    lines += [f"独立确认记录：{len(approved)} 条；全部确认与驳回记录见 decisions.json。", ""]
    quality=(plan or {}).get('quality_contract_version')=='review-quality-1'
    if quality:
        lines=[f'# {title}','']
        if status!='completed':lines+=['> 草稿：审核尚未完成。','']
    emitted = set()
    from .outline import numbered_outline
    by_paragraph = {p["id"]: p for p in plans}
    for node in numbered_outline(plan or {}):
        heading = _inline(node["title"])
        prefix = node["label"] + " " if (plan or {}).get("outline") else ""
        lines += ["#" * (node["level"] + 1) + " " + prefix + heading, ""]
        if node.get("evidence_gap") and not quality:
            lines += ["> 证据缺口：" + _inline(node["evidence_gap"]), ""]
        if not ordered:
            lines += [_inline(node["summary"]), ""]
        for pid in node["paragraph_ids"]:
            selected = [item["id"] for item in by_paragraph[pid].get("sentences", []) if item["id"] in rendered]
            if selected:
                lines += [" ".join(rendered[sid] for sid in selected), ""]
                emitted.update(selected)
    if extra := [row for row in ordered if row["id"] not in emitted]:
        lines += ["## 正文", "", "\n\n".join(rendered[row["id"]] for row in extra), ""]
    if not ordered:
        lines += ["尚无已保存正文。", ""]
    lines += ["## 参考文献", ""]
    bib_entries = []
    for reference in references:
        meta = reference["metadata"]
        parts = ["; ".join(_authors(meta["authors"])), _inline(meta["title"]),
                 _inline(meta["journal"]), _inline(meta["year"])]
        if meta["volume"]:
            parts.append(str(meta["volume"]) + (f"({meta['issue']})" if meta["issue"] else ""))
        if meta["pages"]:
            parts.append(str(meta["pages"]))
        if meta["doi"]:
            parts.append("DOI: " + str(meta["doi"]))
        text = ". ".join(part for part in parts if part)
        if reference["missing_metadata"] and not quality:
            text += " [元数据待补：" + ", ".join(reference["missing_metadata"]) + "]"
        lines.append(f"[{reference['number']}] {text}")
        lines.append("")
        fields = {"author": " and ".join(_authors(meta["authors"])), **{key: meta[key] for key in (
            "title", "year", "journal", "volume", "pages", "doi", "url")}, "number": meta["issue"]}
        body = ",\n".join(f"  {key} = {{{_bib(value)}}}" for key, value in fields.items() if value)
        entry_type = "article" if meta["journal"] else "misc"
        bib_entries.append(f"@{entry_type}{{{reference['bibtex_key']},\n{body}\n}}")

    validation = {"status": status, "sentence_count": len(ledger), "reference_count": len(references),
                  "missing_metadata": [{"paper_id": row["paper_id"], "fields": row["missing_metadata"]}
                                       for row in references if row["missing_metadata"]],
                  "audit": audit, "decisions": decisions,
                  "scientific_validity": "not_established_by_exporter",
                  "confirmation_source": "independent_decisions_only"}
    contents = {"markdown": ("review.md", "\n".join(lines)),
                "ledger": ("citation_ledger.json", ledger),
                "roles": ("roles.json", (plan or {}).get("paper_roles", [])),
                "roles_markdown": ("roles.md", _roles_markdown(plan or {}, readings)),
                "claims": ("claims.json", claims), "plan": ("plan.json", plan or {}),
                "relations": ("relations.json", relations),
                "references_json": ("references.json", references),
                "references_bib": ("references.bib", "\n\n".join(bib_entries) + "\n"),
                "validation": ("validation.json", validation), "corpus": ("corpus.json", corpus),
                "decisions": ("decisions.json", decisions)}
    target = Path(output_dir).resolve()
    target.mkdir(parents=True, exist_ok=True)
    paths = {}
    for key, (name, content) in contents.items():
        path = target / name
        if path.is_symlink():
            raise ValueError("导出路径不能是符号链接")
        path.write_text(content if isinstance(content, str) else json.dumps(
            content, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        paths[key] = str(path)
    return paths
