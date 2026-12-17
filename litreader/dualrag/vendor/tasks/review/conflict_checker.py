"""tasks.review.conflict_checker —— 冲突候选识别（确定性规则）。

将原依赖 LLM reasoning 的「冲突发现」降为机械初筛：
  1) 理论-实验配对：同一主题簇内范式不同的文献对,提示 LLM 核查矛盾;
  2) 矛盾词扫描：命中文档文本中出现"数量级差异/低估/偏差"等词时标注为冲突候选。
语义裁决仍归 LLM,本模块只负责把候选对找出来。
"""
from __future__ import annotations

import re
from typing import Any

from ..common.helpers import as_hits, classify_paper, hit_id, paper_text
from ...engines.list.tokenize import tokenize

# 矛盾信号词（中英;命中即标记冲突候选）
_CONFLICT_HINTS = re.compile(
    r"orders of magnitude|magnitude (larger|smaller)|discrepan|underestimat|"
    r"overestimat|contradict|conflict|debate|remain|unresolved|beyond.*predict|"
    r"数量级|矛盾|冲突|偏差|低估|高估|争议|分歧|难以解释|不符|相差",
    re.I)


def check_conflicts(
    hits: Any,
    clusters: dict[str, list[str]] | None = None,
) -> dict[str, Any]:
    """识别冲突候选（理论-实验配对 + 矛盾词扫描）。

    Args:
        hits: 去重后的文献列表（可用 evidence_organizer 输出的各 level 合并）。
              兼容扁平列表 / 字符串数组 / 容器 dict / 单个 PaperHit。
        clusters: evidence_organizer 输出的主题簇（可选,用于配对约束）。

    Returns:
        {ok, candidates: [{a, b, kind, hint}], flagged: [doc_ids], [input_diagnosis]}
    """
    hits = as_hits(hits)
    by_id = {hit_id(h) or str(i): h for i, h in enumerate(hits)}

    # 1) 矛盾词扫描
    flagged: list[str] = []
    for h in hits:
        text = paper_text(h)[:4000]
        if _CONFLICT_HINTS.search(text):
            flagged.append(hit_id(h)[:60])

    # 2) 理论-实验配对（同簇内）
    pairs: list[dict[str, Any]] = []
    theo = [h for h in hits if classify_paper(h) in ("理论", "理论+实验")]
    exp = [h for h in hits if classify_paper(h) in ("实验", "理论+实验")]
    if clusters:
        for _key, doc_ids in clusters.items():
            if not isinstance(doc_ids, list):
                continue
            c_theo = [did for did in doc_ids
                      if did in by_id and classify_paper(by_id[did]) in ("理论", "理论+实验")]
            c_exp = [did for did in doc_ids
                     if did in by_id and classify_paper(by_id[did]) in ("实验", "理论+实验")]
            for t in c_theo[:2]:
                for e in c_exp[:2]:
                    if t != e:
                        pairs.append({
                            "a": t, "b": e, "kind": "theory_vs_experiment",
                            "hint": "同一主题簇内的理论文献与实验文献,请核查两者对"
                                    "同一物理量的表述是否一致(数值/趋势/结论)。",
                        })
    if not pairs and theo and exp:
        for t in theo[:2]:
            for e in exp[:2]:
                pairs.append({
                    "a": hit_id(t)[:60],
                    "b": hit_id(e)[:60],
                    "kind": "theory_vs_experiment",
                    "hint": "全局理论文献与实验文献配对,请核查矛盾点。",
                })

    out: dict[str, Any] = {
        "ok": True,
        "candidates": pairs[:10],
        "flagged": flagged,
        "message": f"发现 {len(pairs)} 对理论-实验候选对与 {len(flagged)} 条矛盾信号文献;"
                   "请结合原文切片核实后如实写入综述。",
    }
    from ..common.helpers import coercion_report
    diag = coercion_report(hits)
    if diag:
        out["input_diagnosis"] = diag
    return out

