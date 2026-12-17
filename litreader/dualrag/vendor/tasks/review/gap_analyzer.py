"""tasks.review.gap_analyzer —— 命中质量评估与证据缺口识别（确定性）。

将原依赖 LLM reasoning 的「命中质量评估 → 识别证据缺口」环节机械化：
对检索命中做维度覆盖矩阵统计，输出各维度命中数与缺口清单，
并附带每个缺口的建议查询角度，供 LLM 直接据以发起补充检索。
"""
from __future__ import annotations

import re
from typing import Any

from ..common.helpers import as_hits, coercion_report, hit_id, paper_text
from ...engines.list.tokenize import tokenize

# 通用维度词表（中英混合，跨学科通用：机理/模型/基础/方法/对象/环境/应用）。
#
# 这是**领域无关**的默认表，不含任何特定课题组的研究内容。要让它贴合你自己的
# 方向，二选一：
#   1. 在仓库根放 DOMAIN_KEYWORDS.json（推荐，不改代码），结构示例：
#        { "theory_basis": { "label": "理论·基础框架",
#                            "terms": ["thermodynamics", "热力学", "..."] } }
#      只写你想覆盖的维度即可，未覆盖的沿用下表；
#   2. 直接编辑本表（整体替换，逻辑不变）。
DIMENSIONS: dict[str, dict[str, list[str]]] = {
    "theory_mechanism": {
        "label": "理论·核心机理",
        "terms": ["mechanism", "机理", "机制", "interaction", "相互作用",
                  "kinetics", "动力学", "driving force", "驱动力",
                  "dissipation", "耗散", "energy", "能量"],
    },
    "theory_model": {
        "label": "理论·模型与求解",
        "terms": ["model", "模型", "equation", "方程", "numerical", "数值",
                  "analytical", "解析", "simulation", "模拟", "theory", "理论"],
    },
    "theory_basis": {
        "label": "理论·基础框架",
        "terms": ["basic principle", "基本原理", "conservation", "守恒",
                  "equilibrium", "平衡", "constitutive", "本构",
                  "boundary condition", "边界条件", "asymptotic", "渐近"],
    },
    "experiment_method": {
        "label": "实验·测量方法",
        "terms": ["measurement", "测量", "characteriz", "表征", "spectroscop", "光谱",
                  "imaging", "成像", "calibrat", "标定", "sample preparation", "样品制备",
                  "error analysis", "误差分析"],
    },
    "experiment_object": {
        "label": "实验·测量对象",
        "terms": ["sample", "样品", "signal", "信号", "response", "响应",
                  "parameter", "参数", "coefficient", "系数",
                  "resolution", "分辨率", "sensitivity", "灵敏度"],
    },
    "environment": {
        "label": "环境与尺度效应",
        "terms": ["temperature", "温度", "pressure", "压力", "humidity", "湿度",
                  "ambient", "环境", "scale", "尺度", "size effect", "尺寸效应",
                  "interface", "界面"],
    },
    "application": {
        "label": "应用与工程场景",
        "terms": ["application", "应用", "engineering", "工程", "device", "器件",
                  "process", "工艺", "performance", "性能", "reliability", "可靠性",
                  "scalability", "可扩展性"],
    },
}


def _apply_domain_keywords() -> None:
    """用仓库根 DOMAIN_KEYWORDS.json 覆盖/补充维度词表(可选)。

    这是"让工具贴合自己研究方向"的**不改代码**入口:用户把自己的术语写进
    该文件即可,发布仓库因而保持领域无关。文件缺失或格式不对时静默沿用默认表
    (可选配置文件不应让检索工具失败)。
    """
    try:
        import json
        from pathlib import Path as _P

        from ... import config as _cfg
        path = _P(_cfg.PROJECT_DIR) / "DOMAIN_KEYWORDS.json"
        if not path.exists():
            return
        data = json.loads(path.read_text(encoding="utf-8-sig", errors="replace"))
        if not isinstance(data, dict):
            return
        for dim, spec in data.items():
            if dim not in DIMENSIONS or not isinstance(spec, dict):
                continue
            terms = spec.get("terms")
            if isinstance(terms, list) and terms:
                DIMENSIONS[dim]["terms"] = [str(t) for t in terms]
            label = spec.get("label")
            if isinstance(label, str) and label:
                DIMENSIONS[dim]["label"] = label
    except Exception:  # noqa: BLE001 —— 可选配置,失败不影响主流程
        return


_apply_domain_keywords()


def _dim_tokens(terms: list[str]) -> set[str]:
    toks: set[str] = set()
    for t in terms:
        for tok in tokenize(t):
            if len(tok) > 1 or _is_ascii(tok):
                toks.add(tok)
    return toks


def _is_ascii(s: str) -> bool:
    return bool(re.match(r"^[a-z0-9]+$", s))


def analyze_gaps(
    paper_hits: Any,
    tree_hits: Any = None,
    query: str = "",
    min_docs: int = 2,
) -> dict[str, Any]:
    """评估命中覆盖并输出证据缺口。

    Args:
        paper_hits: 列表RAG 命中（含首轮+回灌+补充检索的合并结果）。
                    兼容扁平列表 / 字符串数组 / 容器 dict / 单个 PaperHit。
        tree_hits: 树状RAG 命中（可选，计入机制类覆盖）。同样容错。
        query: 研究问题（用于缺口建议文案）。
        min_docs: 维度至少命中的文献数，低于此值视为缺口。

    Returns:
        {ok, coverage: {dim: {label, hits, doc_ids}}, gaps: [{dim, label, hits, advice}]}
    """
    papers = as_hits(paper_hits)
    trees = [t for t in as_hits(tree_hits) if isinstance(t, dict)]

    coverage: dict[str, dict[str, Any]] = {}
    gaps: list[dict[str, Any]] = []
    for dim, cfg in DIMENSIONS.items():
        dtoks = _dim_tokens(cfg["terms"])
        matched: list[str] = []
        for h in papers:
            text = paper_text(h)
            if dtoks & set(tokenize(text)):
                matched.append(hit_id(h)[:40])
        # 树命中计入机制类覆盖（段落文本）
        if dtoks:
            for t in trees:
                text = " ".join(str(p.get("text", "")) for p in t.get("paragraphs", []))
                if dtoks & set(tokenize(text)) and (t.get("path") or "") not in matched:
                    matched.append(str(t.get("path", ""))[:60])
        coverage[dim] = {"label": cfg["label"], "hits": len(matched),
                         "doc_ids": matched[:8]}
        if len(matched) < min_docs:
            gaps.append({
                "dim": dim, "label": cfg["label"], "hits": len(matched),
                "advice": _gap_advice(dim, cfg, query),
            })

    gaps.sort(key=lambda g: g["hits"])
    out: dict[str, Any] = {
        "ok": True,
        "coverage": coverage,
        "gaps": gaps,
        "gap_dims": [g["dim"] for g in gaps],
        "message": (f"共 {len(coverage)} 个评估维度,发现 {len(gaps)} 个证据缺口"
                    f"(阈值:每维度 ≥{min_docs} 篇)。"),
    }
    diag = coercion_report(papers)
    if diag:
        out["input_diagnosis"] = diag
        out["message"] += " 注意:入参含非文献对象(字符串等),已按字符串兜底匹配。"
    return out


def _gap_advice(dim: str, cfg: dict[str, Any], query: str) -> str:
    """缺口 → 建议查询角度（通用模板,不绑定领域）。"""
    samples = cfg["terms"][:4]
    topic = query[:40] or "研究主题"
    return (f"维度「{cfg['label']}」证据不足:建议以主题词「{topic}」与"
            f"「{' / '.join(samples)}」组合构造补充查询(中英各一组),"
            f"或从已命中文献的参考文献列表中反查该方向经典工作。")
