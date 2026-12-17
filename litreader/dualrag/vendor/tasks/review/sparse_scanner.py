"""tasks.review.sparse_scanner —— 稀疏关键词识别与库扩充/清理建议（确定性）。

检索过程中识别「库内证据稀少」的种子词：
  - 覆盖度统计：每个关键词在证据池（paper_hits + tree_hits）中的去重命中文献数;
  - 稀疏判定：覆盖度 < threshold 即触发（0 = 库内空白,1 = 库内稀少）;
  - 衍生关键词：英文词形变体（规则）+ 中文相邻二元组（从命中文本提取）;
  - 低相关清理候选：与全部评估维度均无匹配的命中文献,供用户核对后处理。
不调用 LLM、不直接删除任何文献;删除/扩充决策一律由用户确认。
"""
from __future__ import annotations

import re
from typing import Any

from ...engines.list.tokenize import tokenize
from ..common.helpers import as_hits, coercion_report, hit_id, paper_text
from .gap_analyzer import DIMENSIONS

# 英文词形变体规则（有限、保守;同义/上位概念衍生由 LLM 补充）
def _en_variants(kw: str) -> list[str]:
    out: list[str] = []
    if kw.endswith("ing") and len(kw) > 5:
        out.append(kw[:-3])          # e.g. dimensionless -> dimension
        out.append(kw[:-3] + "e")    # moving -> move
    if kw.endswith("s") and not kw.endswith("ss") and len(kw) > 4:
        out.append(kw[:-1])          # frictions -> friction
    if kw.endswith("al") and len(kw) > 5:
        out.append(kw[:-2])          # frictional -> friction
    if kw.endswith("ion") and len(kw) > 6:
        out.append(kw[:-3])          # e.g. motion -> mot (保守,供参考)
    return [v for v in dict.fromkeys(out) if v and v != kw]


def _zh_neighbors(kw: str, texts: list[str], limit: int = 4) -> list[str]:
    """中文衍生:从命中文本中提取包含该词的相邻二元组(如 滚动→该主题)。"""
    found: list[str] = []
    for text in texts:
        cjk = re.findall(r"[\u4e00-\u9fff]", text)
        for i in range(len(cjk) - 1):
            pair = cjk[i] + cjk[i + 1]
            if kw in pair and pair != kw and pair not in found:
                found.append(pair)
                if len(found) >= limit:
                    return found
    return found


def _dim_token_sets() -> list[set[str]]:
    sets: list[set[str]] = []
    for cfg in DIMENSIONS.values():
        toks: set[str] = set()
        for t in cfg["terms"]:
            toks.update(x for x in tokenize(t) if len(x) > 1)
        sets.append(toks)
    return sets


def scan_sparse_keywords(
    keywords: Any,
    paper_hits: Any,
    tree_hits: Any = None,
    threshold: int = 2,
) -> dict[str, Any]:
    """识别库内证据稀少的种子词,并给出扩充/清理建议。

    Args:
        keywords: 检索过程中使用的种子词/关键词列表（来自 keyword_miner 或手动补充）。
                  字符串元素亦兼容（逗号/分号分隔会被拆分）。
        paper_hits: 全部检索轮次合并后的命中文献（证据池）。
                    兼容扁平列表 / 字符串数组 / 容器 dict / 单个 PaperHit。
        tree_hits: 树状RAG 命中（可选,计入覆盖度）。
        threshold: 触发阈值——某关键词在证据池中的去重命中文献数低于此值即视为稀疏。

    Returns:
        {ok, threshold, sparse_keywords: [{keyword, coverage, derived, suggestion}],
         prune_candidates: [{doc_id, title, reason}], message}
    """
    papers = as_hits(paper_hits)
    trees = [t for t in as_hits(tree_hits) if isinstance(t, dict)]

    # 预计算每篇文献的 token 集与文本
    paper_records: list[tuple[dict[str, Any], set[str], str]] = []
    for h in papers:
        text = paper_text(h)
        paper_records.append((h, set(tokenize(text)), text))
    tree_texts: list[str] = []
    for t in trees:
        tree_texts.append(" ".join(str(p.get("text", "")) for p in t.get("paragraphs", [])))

    all_texts = [r[2] for r in paper_records] + tree_texts
    if isinstance(keywords, str):
        import re as _re
        kws = [k.strip() for k in _re.split(r"[;,、；|\s]+", keywords) if k.strip()]
    else:
        kws = [str(k).strip() for k in (keywords or []) if str(k).strip()]

    sparse: list[dict[str, Any]] = []
    for kw in kws:
        coverage = 0
        for _, toks, _ in paper_records:
            if kw in toks or any(kw in t for t in toks):
                coverage += 1
        if not coverage:
            for text in tree_texts:
                if kw in tokenize(text):
                    coverage += 1
        if coverage >= threshold:
            continue
        derived: list[str] = []
        if re.search(r"[a-z]", kw):
            derived.extend(_en_variants(kw))
        if re.search(r"[\u4e00-\u9fff]", kw):
            derived.extend(_zh_neighbors(kw, all_texts))
        sparse.append({
            "keyword": kw,
            "coverage": coverage,
            "derived": derived[:5],
            "suggestion": ("库内空白,强烈建议扩充" if coverage == 0
                           else "库内稀少,建议扩充或核查"),
        })

    # 低相关清理候选:与全部评估维度均无匹配的命中文献
    dim_sets = _dim_token_sets()
    prune: list[dict[str, Any]] = []
    for h, toks, _ in paper_records:
        if not any(toks & ds for ds in dim_sets):
            prune.append({
                "doc_id": h.get("doc_id") or h.get("paper_id", ""),
                "title": str(h.get("title", ""))[:80],
                "reason": "与当前主题的全部评估维度均无匹配,疑似低相关",
            })

    return {
        "ok": True,
        "threshold": threshold,
        "sparse_keywords": sparse,
        "prune_candidates": prune,
        "message": (f"阈值 {threshold}:识别稀疏关键词 {len(sparse)} 个"
                    f"(空白 {sum(1 for s in sparse if s['coverage'] == 0)} 个),"
                    f"低相关清理候选 {len(prune)} 篇。"
                    "以上仅为建议,扩充与删除均需用户确认后执行。"),
    }
