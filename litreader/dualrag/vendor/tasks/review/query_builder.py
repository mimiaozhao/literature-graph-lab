"""tasks.review.query_builder —— 多角度补充查询构造（确定性模板）。

将原依赖 LLM reasoning 的「角度切分 + 查询构造」环节机械化：
输入检索种子词与目标角度词，按四种模式（概念堆叠/作者定向/中文概念式/树库适配）
生成查询列表，供 LLM 直接投喂 list_rag_search / tree_rag_search。
"""
from __future__ import annotations

import re
from typing import Any

from ..common.helpers import as_hits, coercion_report

_AUTHOR_RE = re.compile(
    r"\b([A-Z][a-z]{2,}(?:[- ](?:[A-Z][a-z]{2,}|van|von|de|der|den)){1,3})\b")

# 模式配置：每种模式对应一个检索目标与默认查询模板
_QUERY_MODES = {
    "concept_stack": {
        "label": "概念堆叠（铺面）",
        "engine": "list",
        "desc": "核心概念+方法+对象+机制的英文词组串联,用于扩大命中面",
    },
    "chinese_stack": {
        "label": "中文概念式（铺面）",
        "engine": "list",
        "desc": "中文学术关键词空格堆叠,用于中文标题文献",
    },
    "author_target": {
        "label": "作者定向（精验）",
        "engine": "list",
        "desc": "作者姓氏+篇名/主题关键词,用于核验特定经典工作是否在库",
    },
    "tree_adapt": {
        "label": "树库适配（经典结构）",
        "engine": "tree",
        "desc": "面向书籍章节结构的机制概念组合,用于定位经典综述章节",
    },
}


def _pick_authors(seeds: list[str], hits: list[dict[str, Any]]) -> list[str]:
    """从种子词/命中文本中机械提取作者名模式（大写开头多词人名）。"""
    found: list[str] = []
    texts: list[str] = []
    for h in hits[:10]:
        chunks = h.get("chunks") or []
        texts.append(str(h.get("abstract", "")))
        texts.extend(str(c) for c in chunks[:2])
        if not h.get("abstract") and not chunks:
            # 兜底：非文献对象（字符串）也参与作者名提取
            texts.append(str(h.get("title", "")) + " " + str(h.get("doc_id", "")))
    blob = " ".join(texts)
    for m in _AUTHOR_RE.finditer(blob):
        name = m.group(1)
        if name not in found and not name.isupper() and len(name) > 3:
            found.append(name)
    return found[:4]


def build_queries(
    seeds: list[str],
    hits: Any = None,
    angles: list[str] | None = None,
    modes: list[str] | None = None,
) -> dict[str, Any]:
    """按四模式构造多角度补充查询。

    Args:
        seeds: 检索种子词（来自 keyword_miner）。
        hits: 命中文献（用于作者名提取,可选；兼容字符串数组/容器 dict）。
        angles: 额外角度词（如 ["measurement","model","environment"],可选）。
        modes: 启用的模式子集,默认全部四种。

    Returns:
        {ok, queries: [{mode, label, engine, query, why}]}
    """
    hits = as_hits(hits)
    seeds = [str(s) for s in (seeds or []) if str(s).strip()]
    angles = [str(a) for a in (angles or []) if str(a).strip()]
    enabled = modes or list(_QUERY_MODES.keys())
    pool = seeds + angles

    queries: list[dict[str, Any]] = []
    for mode in enabled:
        cfg = _QUERY_MODES.get(mode)
        if not cfg:
            continue
        if mode == "concept_stack" and len(pool) >= 3:
            q = " ".join(pool[:8])
            queries.append({"mode": mode, "label": cfg["label"], "engine": cfg["engine"],
                            "query": q, "why": cfg["desc"]})
        elif mode == "chinese_stack" and len(pool) >= 2:
            zh = [s for s in pool if re.search(r"[\u4e00-\u9fff]", s)]
            if zh:
                queries.append({"mode": mode, "label": cfg["label"],
                                "engine": cfg["engine"],
                                "query": " ".join(zh[:8]), "why": cfg["desc"]})
        elif mode == "author_target":
            authors = _pick_authors(seeds, hits)
            if authors:
                topic = " ".join(seeds[:4])
                for a in authors:
                    queries.append({
                        "mode": mode, "label": cfg["label"], "engine": cfg["engine"],
                        "query": f"{a} {topic}".strip(), "why": cfg["desc"],
                    })
        elif mode == "tree_adapt" and len(pool) >= 2:
            queries.append({"mode": mode, "label": cfg["label"], "engine": cfg["engine"],
                            "query": " ".join(pool[:6]), "why": cfg["desc"]})

    if not queries:
        return {"ok": False, "queries": [],
                "message": "种子词不足,无法构造查询;请先调用 review_keyword_miner 提炼种子词。"}
    out: dict[str, Any] = {
        "ok": True, "queries": queries,
        "message": f"已按 {len(set(q['mode'] for q in queries))} 种模式构造 "
                   f"{len(queries)} 条补充查询。"}
    diag = coercion_report(hits)
    if diag:
        out["input_diagnosis"] = diag
    return out
