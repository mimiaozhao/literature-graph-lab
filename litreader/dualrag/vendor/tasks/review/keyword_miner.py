"""tasks.review.keyword_miner —— 检索种子词提炼（确定性）。

将原依赖 LLM reasoning 的「从回灌/命中文献提取检索种子」环节机械化：
按字段位置加权词频（标题×3 > 关键词×2 > 摘要×1 > 切片×1），
过滤停用词后输出 top_n 种子词，供 query_builder 构造补充查询。
"""
from __future__ import annotations

import re
from typing import Any

from ...engines.list.tokenize import tokenize
from ..common.helpers import as_hits, coercion_report

# 通用停用词（中英混排；不同主题可扩展）
_STOPWORDS: set[str] = {
    # 英文虚词/通用词
    "the", "and", "for", "with", "from", "that", "this", "are", "was", "were",
    "been", "have", "has", "had", "not", "but", "its", "into", "over", "under",
    "between", "during", "using", "based", "study", "studies", "paper", "results",
    "result", "effect", "effects", "analysis", "method", "approach", "work",
    "new", "two", "one", "single", "double", "different", "via", "due", "also",
    "can", "may", "however", "therefore", "figure", "table", "fig", "et", "al",
    "of", "on", "in", "to", "at", "by", "as", "an", "or", "is", "be", "we",
    "they", "their", "our", "these", "those", "which", "who", "whose", "when",
    "where", "what", "how", "all", "any", "both", "each", "few", "more", "most",
    "other", "some", "such", "no", "nor", "only", "own", "same", "so", "than",
    "too", "very", "just", "now", "then", "there", "here", "about", "after",
    "before", "above", "below", "up", "down", "out", "off", "again", "once",
    "through", "within", "without", "among", "along", "across", "upon",
    # 中文单字虚词/量词（二元组无此问题,但单字 token 需过滤）
    "的", "了", "与", "和", "在", "是", "及", "等", "对", "于", "中", "上", "下",
    "为", "由", "并", "或", "而", "其", "之", "个", "种", "次", "项", "种",
}

_FIELD_WEIGHTS = {"title": 3, "keywords": 2, "abstract": 1, "chunks": 1}


def _count(text: str, weight: int, counter: dict[str, int]) -> None:
    for tok in tokenize(text):
        if tok in _STOPWORDS:
            continue
        if len(tok) < 2 and not re.match(r"^[a-z]{1}$", tok):
            continue
        counter[tok] = counter.get(tok, 0) + weight


def mine_keywords(
    hits: Any,
    sources: list[str] | None = None,
    top_n: int = 12,
) -> dict[str, Any]:
    """从命中文献中提炼检索种子词。

    Args:
        hits: 命中文献列表（PaperHit 结构,可含重复——重复天然加权）。
              兼容扁平列表 / 字符串数组 / 容器 dict / 单个 PaperHit；
              字符串元素按标题参与词频统计（仍可用于提炼种子词）。
        sources: 参与统计的字段子集,默认 ["title","keywords","abstract","chunks"]。
        top_n: 返回种子词数量。

    Returns:
        {ok, seeds: [str...], weighted: [{token, score}...]}
    """
    srcs = sources or list(_FIELD_WEIGHTS.keys())
    counter: dict[str, int] = {}
    for h in as_hits(hits):
        if "title" in srcs:
            _count(str(h.get("title", "")), _FIELD_WEIGHTS["title"], counter)
        if "keywords" in srcs:
            for kw in h.get("keywords") or []:
                _count(str(kw), _FIELD_WEIGHTS["keywords"], counter)
        if "abstract" in srcs:
            _count(str(h.get("abstract", "")), _FIELD_WEIGHTS["abstract"], counter)
        if "chunks" in srcs:
            for ch in (h.get("chunks") or [])[:3]:
                _count(str(ch), _FIELD_WEIGHTS["chunks"], counter)

    ranked = sorted(counter.items(), key=lambda kv: kv[1], reverse=True)[:top_n]
    seeds = [tok for tok, _ in ranked]
    out: dict[str, Any] = {
        "ok": True,
        "seeds": seeds,
        "weighted": [{"token": t, "score": s} for t, s in ranked],
        "message": f"从 {len(as_hits(hits))} 条命中中提炼出 {len(seeds)} 个检索种子词。",
    }
    diag = coercion_report(as_hits(hits))
    if diag:
        out["input_diagnosis"] = diag
    return out
