"""tasks.review.consistency_guard —— 综述一致性检查（确定性）。

将原依赖 LLM reasoning 的「覆盖度/准确性/连贯性自检」降为机械检查：
  - 覆盖度：草稿中出现的引用 vs 证据池（未覆盖引用=幻觉候选;未引用证据=遗漏）;
  - 准确性：内部痕迹泄漏（A#/B#/【】/树路径）、标注缺失检查;
  - 连贯性：章节数与主题句检查（每节是否有论点句、是否有过渡词）。
LLM 根据报告修订,而非自行逐项核对。
"""
from __future__ import annotations

import re
from typing import Any

from ..common.helpers import as_hits, coercion_report, hit_id

# 内部痕迹泄漏模式（素材包结构外显即违规）
_LEAK_PATTERNS = [
    (r"\b[AB]\d+\b", "A#/B# 编号外显"),
    (r"【[^】]{2,20}】", "模板标题外显"),
    (r"book:[^\s→]+(?:\s*→\s*[^。\n]+){1,}", "树路径原文外显"),
    (r"\[主证据\]|\[依赖段落\]|\[理论\]|\[实验\]|\[综合\]", "内部标签外显"),
    (r"嵌入本(节点|区块)", "系统措辞外显"),
]
# 引用模式：作者(年份) / 作者 等(年份)
_CITE_RE = re.compile(r"([A-Z][a-zA-Z\-]+(?:\s+(?:&|and|与|等)\s+[A-Z][a-zA-Z\-]+)*)"
                      r"(?:\s+等)?\s*[（(]\s*(19|20)\d{2}[a-b]?\s*[)）]")
# 证据作者池:从 doc_id/title 中提取的首词(近似)
_AUTHOR_POOL_RE = re.compile(r"^[a-z]*\d*[-_]?([A-Z][A-Za-z\-]{2,})")


def guard_consistency(
    draft: str,
    evidence_hits: Any,
    check_leaks: bool = True,
) -> dict[str, Any]:
    """对综述草稿做一致性检查。

    Args:
        draft: 综述草稿全文（非字符串会被安全转字符串）。
        evidence_hits: 证据池文献列表（用于覆盖度对照）。
                       兼容扁平列表 / 字符串数组 / 容器 dict / 单个 PaperHit。
        check_leaks: 是否检查素材包痕迹泄漏。

    Returns:
        {ok, coverage, accuracy, coherence, message}
    """
    draft = "" if draft is None else str(draft)
    evidence_hits = as_hits(evidence_hits)

    # ---- 覆盖度 ----
    cited = [(m.group(1), m.group(2)) for m in _CITE_RE.finditer(draft)]
    cited_names = {c[0].split()[0].lower() for c in cited}
    pool_names: set[str] = set()
    for h in evidence_hits:
        did = hit_id(h)
        title = str(h.get("title", ""))
        m = _AUTHOR_POOL_RE.match(did)
        if m:
            pool_names.add(m.group(1).lower())
        if title:
            pool_names.add(title.split()[0].lower())
    uncovered_cites = sorted({c[0] for c in cited if c[0].lower() not in pool_names})[:10]
    cited_docs = len(set(c[0].lower() for c in cited))
    coverage = {
        "cited_pairs": len(cited),
        "cited_unique_authors": cited_docs,
        "uncovered_cites": uncovered_cites,
        "hint": ("未覆盖引用可能为幻觉引用或库外文献,需逐一核对;"
                 "若确为库内文献引述,请标注「经由库内文献引述」。"),
    }

    # ---- 准确性（泄漏检查） ----
    leaks: list[str] = []
    if check_leaks:
        for pat, name in _LEAK_PATTERNS:
            if re.search(pat, draft):
                leaks.append(name)
    accuracy = {
        "leaks": leaks,
        "has_boundary_note": ("库内文献未覆盖" in draft) or ("经由库内文献引述" in draft),
        "hint": "内部痕迹外显即违反输出纪律;证据边界声明缺失时应补充。",
    }

    # ---- 连贯性 ----
    sections = re.findall(r"^#{2,3}\s+(.+)$", draft, flags=re.M)
    paras = [p for p in draft.split("\n\n") if len(p.strip()) > 40]
    transitional = len(re.findall(
        r"然而|此外|值得注意的是|与此同时|在此基础上|总体而言|总的来看|综上",
        draft))
    coherence = {
        "section_count": len(sections),
        "paragraph_count": len(paras),
        "transitional_markers": transitional,
        "hint": ("每节应有明确主题句;段落间需过渡衔接;"
                 "发展脉络章节应以叙事呈现而非年表列表。"),
    }

    issues = sum(len(x) for x in (uncovered_cites, leaks))
    out: dict[str, Any] = {
        "ok": True,
        "coverage": coverage,
        "accuracy": accuracy,
        "coherence": coherence,
        "issues_found": issues,
        "message": (f"一致性检查完成:引用 {coverage['cited_pairs']} 处,"
                    f"未覆盖引用 {len(uncovered_cites)} 条,"
                    f"痕迹泄漏 {len(leaks)} 类,章节 {len(sections)} 个。"),
    }
    diag = coercion_report(evidence_hits)
    if diag:
        out["input_diagnosis"] = diag
    return out
