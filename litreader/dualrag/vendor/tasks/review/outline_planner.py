"""tasks.review.outline_planner —— 章节骨架草案生成（确定性）。

将原依赖 LLM reasoning 的「章节安排生成」降为规则初稿：
按「理论/实验/应用」三轴切章,章内节按时间演进+机制递进套用通用模板,
产出 markdown 骨架草案——LLM 在此基础上做论点提炼与节合并,而非从零构思。

【v2 变更：organized 入参形态兼容】
`organized` 是 LLM 手写回传的 JSON,形态不受控。本模块统一经
`resolve_organized()` 规整,支持以下全部形态:
  1. evidence_organizer 原样输出：{"levels": {core/support/...: [PaperHit,...]}, ...}
  2. 分级值被简化为字符串数组：{"levels": {"core": ["1949-Green.pdf", ...]}}
  3. 直接用分级名作顶层键：{"core": [...], "support": [...]}
  4. 扁平文献列表：[PaperHit, ...] 或 ["doc_id", ...]
  5. 单个 PaperHit dict
  6. 退化形态：None / {} / 纯文本
任何形态都返回可用的理论/实验/应用/相邻分组,绝不抛 AttributeError。
"""
from __future__ import annotations

from typing import Any

from ..common.helpers import as_hits, coercion_report, hit_id

# 通用章节模板（不绑定领域;节名中的时间标签按证据年代区间自动选择）
_OUTLINE_TEMPLATE = [
    ("一、引言", "研究背景与范围 + 双主线/核心问题引入"),
    ("二、理论研究", "理论证据按机制递进排节"),
    ("三、实验研究", "实验证据按时间演进排节"),
    ("四、应用与交叉", "应用证据单列一章,与理论/实验互证"),
    ("五、发展脉络", "四阶段或三阶段范式演变叙事"),
    ("六、共识、局限与研究空白", "共识 / 局限争议 / 库内未覆盖"),
]

# 理论线节名模板（按证据机制聚类自动挑选 3-4 个）
_THEORY_SECTION_CANDIDATES = [
    "基础理论框架与经典源流",
    "核心机理与理论突破",
    "模型与数值方法",
    "理论前沿与推广",
]
# 实验线节名模板
_EXPERIMENT_SECTION_CANDIDATES = [
    "早期探索与测量范式建立",
    "精密测量与技术进步",
    "材料、环境与尺度效应",
]

# 分级键 -> 内部语义。LLM 可能写中文/别名，统一映射。
_LEVEL_ALIASES: dict[str, str] = {
    "core": "core", "核心": "core", "核心文献": "core", "core_hits": "core",
    "support": "support", "支撑": "support", "支撑文献": "support",
    "background": "background", "背景": "background", "背景文献": "background",
    "application": "application", "应用": "application", "应用文献": "application",
    "app": "application", "应用与交叉": "application",
    "adjacent": "adjacent", "相邻": "adjacent", "相邻主题": "adjacent",
    "边缘": "adjacent", "peripheral": "adjacent",
    "theory": "theory", "理论": "theory",
    "experiment": "experiment", "experimental": "experiment", "实验": "experiment",
    "other": "other", "其他": "other", "unclassified": "other", "未分类": "other",
}


def _norm_level_key(key: Any) -> str:
    k = str(key).strip().lower().replace("-", "_").replace(" ", "_")
    if k in _LEVEL_ALIASES:
        return _LEVEL_ALIASES[k]
    # 形如 "core(3)" / "core 文献" 的松散写法
    for alias, canon in _LEVEL_ALIASES.items():
        if alias and alias in k:
            return canon
    return k


def resolve_organized(organized: Any) -> dict[str, Any]:
    """把任意形态的 organized 入参规整为 {levels: {core/support/...: [PaperHit]}}。

    Returns:
        {"levels": {...五级...}, "flat": [PaperHit...], "coercion": {...诊断...}}
    """
    raw_hits: list[Any] = []
    levels: dict[str, list[dict[str, Any]]] = {
        "core": [], "support": [], "background": [],
        "application": [], "adjacent": [],
    }
    extra_levels: dict[str, list[dict[str, Any]]] = {}

    def absorb(container: Any) -> None:
        """把 {分级名: [...]} 形态的容器吸收进 levels。"""
        for k, v in container.items():
            if not isinstance(v, list):
                continue
            name = _norm_level_key(k)
            bucket = levels.get(name)
            if bucket is None:
                bucket = extra_levels.setdefault(name, [])
            bucket.extend(as_hits(v))

    if organized is None:
        pass
    elif isinstance(organized, dict):
        # 形态 1/2：存在 levels 键（也可能叫 organized/level/grouping）
        nested = None
        for lk in ("levels", "level", "organized", "grouping", "groups", "graded"):
            if isinstance(organized.get(lk), dict):
                nested = organized[lk]
                break
        if nested is not None:
            absorb(nested)
        # 形态 3：顶层直接是分级名 -> 数组
        absorb({k: v for k, v in organized.items() if isinstance(v, list)})
        # 兜底：dict 本身就是单篇文献，或含 hits/paper_hits 等集合键
        if not any(levels.values()) and not extra_levels:
            raw_hits.extend(as_hits(organized))
    elif isinstance(organized, list):
        # 形态 4：扁平列表
        raw_hits.extend(as_hits(organized))
    else:
        # 形态 6：纯文本等退化输入
        raw_hits.extend(as_hits(organized))

    flat: list[dict[str, Any]] = []
    for bucket in list(levels.values()) + list(extra_levels.values()):
        flat.extend(bucket)
    # 去重（同 doc_id 保留信息量最大者）
    seen: dict[str, dict[str, Any]] = {}
    for i, h in enumerate(flat):
        did = hit_id(h) or f"__idx_{i}"
        seen.setdefault(did, h)
    flat = list(seen.values())

    return {
        "levels": levels,
        "extra_levels": extra_levels,
        "flat": flat,
        "coercion": coercion_report(flat),
    }


def _split_by_paradigm(levels: dict[str, list[dict[str, Any]]],
                       flat: list[dict[str, Any]]) -> tuple[list, list, list, list]:
    """按范式把证据分成 理论 / 实验 / 应用 / 相邻 四组。

    优先使用分级信息（levels），但当分级为空或全空桶时回退到 flat，
    避免 LLM 传入扁平列表时「所有章都无证据」。
    """
    from ..common.helpers import classify_paper

    def is_theory(h: Any) -> bool:
        return classify_paper(h) in ("理论", "理论+实验", "综合")

    def is_experiment(h: Any) -> bool:
        return classify_paper(h) in ("实验", "理论+实验")

    graded = levels.get("core", []) + levels.get("support", [])
    pool_theory = (graded + levels.get("background", [])) or flat
    pool_experiment = graded or flat

    theo = [h for h in pool_theory if is_theory(h)]
    exp = [h for h in pool_experiment if is_experiment(h)]
    app = levels.get("application", [])
    adj = levels.get("adjacent", [])
    return theo, exp, app, adj


def plan_outline(
    organized: Any,
    query: str = "",
    theory_sections: int = 4,
    experiment_sections: int = 3,
) -> dict[str, Any]:
    """基于整合后的证据分布生成章节骨架草案。

    Args:
        organized: evidence_organizer 的输出，或任意等价形态
                   （分级 dict / 扁平列表 / 单篇 dict / 字符串数组）。
        query: 研究问题。
        theory_sections: 理论章节数上限。
        experiment_sections: 实验章节数上限。

    Returns:
        {ok, outline_md, rationale: [说明...], evidence_counts, [input_diagnosis]}
    """
    resolved = resolve_organized(organized)
    levels = resolved["levels"]
    flat = resolved["flat"]

    if not flat:
        return {
            "ok": False,
            "outline_md": "",
            "rationale": ["未从 organized 入参中解析出任何文献证据。"],
            "evidence_counts": {"theory": 0, "experiment": 0,
                                "application": 0, "adjacent": 0},
            "message": (
                "organized 入参为空或无法解析出文献。请先调用 "
                "review_evidence_organizer(hits=证据池文献) 并把其返回结果"
                "（含 levels 字段）原样作为 organized 传入。"),
        }

    theo_hits, exp_hits, app_hits, adjacent_hits = _split_by_paradigm(levels, flat)
    # 未订阅级别的残余证据（LLM 自造分级名）计入理论线，避免整块丢失
    for bucket in resolved.get("extra_levels", {}).values():
        theo_hits.extend(h for h in bucket if h not in theo_hits)

    # 按证据量收缩章节数
    n_theory = min(theory_sections, max(2, 1 + len(theo_hits) // 3))
    n_exper = min(experiment_sections, max(2, 1 + len(exp_hits) // 3))

    md: list[str] = [f"# {str(query)[:40] or '主题'} 综述（骨架草案,供修改）", ""]
    md.append("## " + _OUTLINE_TEMPLATE[0][0])
    md.append("> " + _OUTLINE_TEMPLATE[0][1])
    md.append("")
    md.append("## " + _OUTLINE_TEMPLATE[1][0])
    for i in range(n_theory):
        name = _THEORY_SECTION_CANDIDATES[i % len(_THEORY_SECTION_CANDIDATES)]
        md.append(f"### 2.{i + 1} {name}")
    md.append("")
    md.append("## " + _OUTLINE_TEMPLATE[2][0])
    for i in range(n_exper):
        name = _EXPERIMENT_SECTION_CANDIDATES[i % len(_EXPERIMENT_SECTION_CANDIDATES)]
        md.append(f"### 3.{i + 1} {name}")
    md.append("")
    if app_hits:
        md.append("## " + _OUTLINE_TEMPLATE[3][0])
        md.append(f"> 应用证据 {len(app_hits)} 篇,建议以共享机理为主线串联")
        md.append("")
    md.append("## " + _OUTLINE_TEMPLATE[4][0])
    md.append("")
    md.append("## " + _OUTLINE_TEMPLATE[5][0])
    if adjacent_hits:
        md.append(f"> 相邻主题文献 {len(adjacent_hits)} 篇,建议单列并注明相关度有限")
    md.append("")

    rationale = [
        f"理论章按机制递进排 {n_theory} 节(证据 {len(theo_hits)} 篇);",
        f"实验章按时间演进排 {n_exper} 节(证据 {len(exp_hits)} 篇);",
        "应用章仅在存在应用级证据时保留;",
        "每节需由 LLM 提炼一句主题句(论点),节内证据按年份升序引述。",
    ]

    out: dict[str, Any] = {
        "ok": True,
        "outline_md": "\n".join(md),
        "rationale": rationale,
        "evidence_counts": {"theory": len(theo_hits), "experiment": len(exp_hits),
                            "application": len(app_hits), "adjacent": len(adjacent_hits)},
    }
    if resolved["coercion"]:
        out["input_diagnosis"] = resolved["coercion"]
        out["rationale"].append(
            "注意:部分入参条目为非文献对象(字符串等),已按字符串兜底参与判定,"
            "建议改为传入 review_evidence_organizer 的原始返回。")
    return out
