"""tasks.review.evidence_organizer —— 证据筛选与整合（确定性）。

将原依赖 LLM reasoning 的「相关性分级 / 收录状态分级 / 去重聚合 / 主题聚类」
四环节机械化：
  - 去重：按 doc_id 合并,统计每篇的命中次数（命中次数是相关性代理指标）;
  - 分级：核心/支撑/背景/应用/相邻 五级（命中次数+范式+维度词+年份启发式）;
  - 聚类：按范式标签×维度词给每篇文献贴上主题簇建议;
  - 时间线：年份排序输出,供发展脉络叙事。

【v2 变更：hits 入参形态容错】
hits 由 LLM 回传,可能是扁平 PaperHit 列表、字符串数组，或形如
`{"hits": [...]}` / `{"core": [...], "support": [...]}` 的容器 dict；
统一经 `as_hits()` 规整，并在返回值中附带 `input_diagnosis` 提示模型修正入参。
第 4 处：英文复数/派生词形不做归一（已修复）
  `tokenize()` 返回的是原文小写 token（bearings ≠ bearing），而 `_APPLICATION_TERMS`
  与 `DIMENSIONS` 词表用的是单数原形，导致"bearings/simulations"类命中漏判。
  `_en_normalize()` 在两侧做保守词干归一再比对，只增不减、不会引入误判。
"""
from __future__ import annotations

from typing import Any

from ..common.helpers import (
    as_hits, classify_paper, coercion_report, dedup_hits, hit_id, sort_by_year,
    year_key,
)
from ...engines.list.tokenize import tokenize
from .gap_analyzer import DIMENSIONS
from ..common.domain_terms import APPLICATION_TERMS as _APPLICATION_TERMS_LIST

# 应用场景词（独立于 DIMENSIONS,用于应用级判定）
# 来源: tasks/common/domain_terms.py（跨学科通用，可用仓库根
# DOMAIN_KEYWORDS.json 的 applications 键叠加自己的应用词，无需改代码）。
_APPLICATION_TERMS = set(_APPLICATION_TERMS_LIST)


def _en_normalize(tok: str) -> str:
    """英文 token 的保守词干归一（复数/常见派生）。

    `tokenize()` 输出原文小写（bearings/particles），而业务词表用的是单数原形
    （bearing/particle）。仅做后缀剥离，不引入词形替换，误合并风险极低。
    """
    t = tok
    for suf in ("ings", "ing", "ions", "ion", "es", "s"):
        if len(t) > len(suf) + 2 and t.endswith(suf):
            t = t[: -len(suf)]
            break
    return t


def _norm_token_set(tokens: Any) -> set[str]:
    """token 集 → 归一化 token 集（原形与词干同时保留，避免过度剥离丢匹配）。"""
    out: set[str] = set()
    for tok in tokens:
        out.add(tok)
        n = _en_normalize(tok)
        if n:
            out.add(n)
    return out


def _norm_terms(terms: Any) -> set[str]:
    return _norm_token_set(terms)



def organize_evidence(
    hits: Any,
    query: str = "",
    background_before: int = 1990,
) -> dict[str, Any]:
    """对多轮检索命中做筛选与整合。

    Args:
        hits: 多轮检索命中的合并列表（doc_id 重复即视为多次命中）。
              兼容扁平列表 / 字符串数组 / 容器 dict / 单个 PaperHit。
        query: 研究问题。
        background_before: 年份早于此值的视为背景级经典工作。

    Returns:
        {ok, deduped, levels: {core/support/background/application/adjacent: [...]},
         timeline: [...], clusters: [...], stats, [input_diagnosis]}
    """
    hits = as_hits(hits)
    if not hits:
        return {"ok": False, "message": "无命中文献可整合。"}

    # 1) 命中次数统计 + 去重
    hit_count: dict[str, int] = {}
    for h in hits:
        did = hit_id(h)
        if did:
            hit_count[did] = hit_count.get(did, 0) + 1
    uniq = dedup_hits(hits)
    for h in uniq:
        did = hit_id(h)
        h["_hit_count"] = hit_count.get(did, 1)

    # 2) 五级分级
    levels: dict[str, list[dict[str, Any]]] = {
        "core": [], "support": [], "background": [], "application": [], "adjacent": [],
    }
    for h in uniq:
        cnt = h.get("_hit_count", 1)
        yr = year_key(h)[1]
        text = " ".join([str(h.get("title", "")), str(h.get("abstract", ""))])
        toks = _norm_token_set(tokenize(text))
        is_app = bool(toks & _norm_terms(_APPLICATION_TERMS))
        if yr and yr < background_before:
            levels["background"].append(h)
        elif is_app:
            levels["application"].append(h)
        elif cnt >= 2 or _fields_rich(h):
            levels["core"].append(h)
        else:
            levels["support"].append(h)

    # 未明确级别的文献中,与主题词几乎无关的归入 adjacent（基于维度词匹配）
    for key in ("core", "support"):
        keep, move = [], []
        for h in levels[key]:
            toks = _norm_token_set(tokenize(" ".join([
                str(h.get("title", "")), str(h.get("abstract", ""))])))
            if _matches_any_dimension(toks):
                keep.append(h)
            else:
                move.append(h)
        levels[key] = keep
        levels["adjacent"].extend(move)

    # 3) 各分级内按年份排序
    for key in levels:
        levels[key] = sort_by_year(levels[key])

    # 4) 主题簇建议（范式 × 维度）
    clusters: dict[str, list[str]] = {}
    for h in uniq:
        toks = _norm_token_set(tokenize(" ".join([
            str(h.get("title", "")), str(h.get("abstract", ""))])))
        tag = classify_paper(h)
        dims = [dim for dim, cfg in DIMENSIONS.items()
                if toks & _norm_terms(_dim_token_set(cfg["terms"]))]
        key = f"{tag}|{'+'.join(dims[:2]) or '未分类'}"
        clusters.setdefault(key, []).append(hit_id(h)[:40])

    timeline = [{"year": str(year_key(h)[1]) if year_key(h)[1] else "未知",
                 "tag": classify_paper(h),
                 "doc_id": hit_id(h)[:60]}
                for h in sort_by_year(uniq)]

    stats = {k: len(v) for k, v in levels.items()}
    out: dict[str, Any] = {
        "ok": True,
        "deduped": len(uniq),
        "levels": levels,
        "timeline": timeline,
        "clusters": {k: v for k, v in list(clusters.items())[:20]},
        "stats": stats,
        "message": (f"共整合 {len(uniq)} 篇去重文献:核心 {stats['core']} / "
                    f"支撑 {stats['support']} / 背景 {stats['background']} / "
                    f"应用 {stats['application']} / 相邻 {stats['adjacent']}。"),
    }
    diag = coercion_report(hits)
    if diag:
        out["input_diagnosis"] = diag
        out["message"] += (" 注意:入参含非文献对象(字符串等),已按字符串兜底,"
                           "分级精度受限;建议传入检索工具原样返回的 PaperHit 字典。")
    return out


def _fields_rich(h: dict[str, Any]) -> bool:
    return bool(h.get("abstract")) and bool(h.get("keywords"))


def _matches_any_dimension(toks: set[str]) -> bool:
    return any(toks & _dim_token_set(cfg["terms"]) for cfg in DIMENSIONS.values())


def _dim_token_set(terms: list[str]) -> set[str]:
    out: set[str] = set()
    for t in terms:
        out.update(tok for tok in tokenize(t) if len(tok) > 1)
    return out
