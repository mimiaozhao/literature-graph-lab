"""tasks.common.helpers —— 公共纯函数（不依赖 LLM、不依赖 engines）。

从 main.py 迁入的共享逻辑 + 补充去重/排序工具，四类任务复用。

【v2 变更：输入形态规整层】
review 工具链的入参由 LLM 生成，LLM 常把「文献列表」简化成 doc_id/标题的字符串数组
（如 levels={"core": ["1949-Green.pdf", ...]}），导致下游 `h.get(...)` 抛
`AttributeError: 'str' object has no attribute 'get'`。
本模块新增 `normalize_hit` / `as_hits` / `as_hit_dict` 规整层：
任何非 dict 元素（str / int / None / list / 嵌套 dict）都被装箱为最小 PaperHit 字典，
使所有下游函数天然容错，无需各自判类型。
"""
from __future__ import annotations

import re
from typing import Any, Iterable

# ---------------------------------------------------------------------------
# 输入形态规整（PaperHit 容错装箱）
# ---------------------------------------------------------------------------

# 嵌套 dict 中可能的「文献集合」字段名（LLM 常把原 PaperHit 再包一层）
_HIT_CONTAINER_KEYS = (
    "hits", "hit", "papers", "paper", "paper_hits", "items", "item",
    "docs", "documents", "results", "records", "entries", "literatures",
    "refs", "references", "list", "data", "value", "values",
)


def _coerce_year(v: Any) -> str:
    """把各种年份写法规整为 4 位数字字符串；无法识别返回 ""。"""
    if v is None:
        return ""
    if isinstance(v, int):
        return str(v)
    if isinstance(v, (list, tuple)):
        return _coerce_year(v[0]) if v else ""
    s = str(v).strip()
    m = re.search(r"(1[5-9]\d{2}|20\d{2})", s)
    return m.group(1) if m else ""


def _coerce_keywords(v: Any) -> list[str]:
    if v is None:
        return []
    if isinstance(v, str):
        # 支持 "a; b, c" / "a；b、c" 等分隔
        parts = re.split(r"[;,、；|/]+", v)
        return [p.strip() for p in parts if p.strip()]
    if isinstance(v, (list, tuple, set)):
        return [str(x).strip() for x in v if str(x).strip()]
    return [str(v).strip()] if str(v).strip() else []


def _coerce_chunks(h: dict[str, Any]) -> list[str]:
    """归一 chunks / chunk 两种写法（原实现两处都在用）。"""
    raw = h.get("chunks")
    if raw is None:
        raw = h.get("chunk")
    if raw is None:
        return []
    if isinstance(raw, str):
        return [raw] if raw.strip() else []
    if isinstance(raw, (list, tuple)):
        out: list[str] = []
        for c in raw:
            if isinstance(c, dict):
                # 切片可能是 {text: ...} / {content: ...} 结构
                t = c.get("text") or c.get("content") or c.get("chunk") or ""
                if str(t).strip():
                    out.append(str(t))
            elif str(c).strip():
                out.append(str(c))
        return out
    return [str(raw)]


def _unwrap_container(h: dict[str, Any]) -> dict[str, Any]:
    """若 dict 是「容器」而非「文献」，取出其内的文献对象。

    识别依据：没有 title/abstract/doc_id 等文献字段，但恰好有一个
    已知容器键（hits/papers/...）且其值为 dict 或 list。
    """
    if any(k in h for k in ("title", "abstract", "doc_id", "paper_id", "chunk")):
        return h
    for key in _HIT_CONTAINER_KEYS:
        v = h.get(key)
        if isinstance(v, dict):
            return v
        if isinstance(v, list) and v and isinstance(v[0], dict):
            return v[0]
    return h


def normalize_hit(h: Any, index: int = 0) -> dict[str, Any]:
    """把任意形态的「条目」装箱为最小 PaperHit 字典。

    支持：dict（含嵌套容器 dict）/ str（doc_id、标题或路径）/ int / None /
    list（取首个 dict，否则拼接文本）。

    Returns:
        至少含 {"doc_id", "title", "abstract", "keywords", "chunks", "year"} 的 dict；
        非字典输入会被标记 `_coerced=True` 并保留 `_raw` 原始值，便于上层提示模型
        「该字段已按字符串兜底处理」。
    """
    if isinstance(h, dict):
        h = _unwrap_container(h)
        out = dict(h)
        out["title"] = str(out.get("title") or "")
        out.setdefault("abstract", "")
        out["abstract"] = str(out.get("abstract") or "")
        out["keywords"] = _coerce_keywords(out.get("keywords"))
        out["chunks"] = _coerce_chunks(out)
        out["year"] = _coerce_year(out.get("year"))
        out["doc_id"] = str(out.get("doc_id") or out.get("paper_id") or
                             out.get("_raw") or "") or ""
        return out

    # ---- 非 dict：装箱 ----
    if isinstance(h, list):
        for item in h:
            if isinstance(item, dict):
                got = normalize_hit(item, index)
                got["_coerced"] = True
                got["_raw"] = h
                return got
        text = " ".join(str(x) for x in h if x is not None)
        ident = ""
    elif isinstance(h, str):
        text, ident = h.strip(), h.strip()
    else:
        text = "" if h is None else str(h)
        ident = text

    return {
        "doc_id": ident or f"__item_{index}",
        "paper_id": ident,
        "title": text,
        "abstract": "",
        "keywords": [],
        "chunks": [],
        "year": _coerce_year(text),
        "_coerced": True,
        "_raw": h,
    }


def as_hits(value: Any) -> list[dict[str, Any]]:
    """把任意「文献集合」入参规整为 list[PaperHit]。

    支持：None → []；list[str|dict] → list[PaperHit]；单个 dict →
    （若是容器 dict 且值为 list，则展开）否则 [PaperHit]。
    """
    if value is None:
        return []
    if isinstance(value, dict):
        # 容器 dict（{"core": [...]} / {"hits": [...]}）→ 展开为扁平列表
        for key in _HIT_CONTAINER_KEYS:
            v = value.get(key)
            if isinstance(v, list):
                return [normalize_hit(x, i) for i, x in enumerate(v)]
        if not any(k in value for k in ("title", "abstract", "doc_id", "paper_id")):
            # 形如 {"core": [...], "support": [...]} 的分级 dict：合并所有 list 值
            merged: list[Any] = []
            for v in value.values():
                if isinstance(v, list):
                    merged.extend(v)
            if merged:
                return [normalize_hit(x, i) for i, x in enumerate(merged)]
        return [normalize_hit(value, 0)]
    if isinstance(value, (str, bytes, int, float)):
        return [normalize_hit(value, 0)]
    if isinstance(value, Iterable):
        return [normalize_hit(x, i) for i, x in enumerate(value)]
    return []


def as_hit_dict(value: Any) -> dict[str, Any]:
    """把任意「单篇文献」入参规整为 PaperHit dict。"""
    hits = as_hits(value)
    return hits[0] if hits else normalize_hit({}, 0)


def coerce_result(res: Any) -> Any:
    """把工具返回值（可能含 list[PaperHit]）逐层规整，供 LLM 复用时形状稳定。"""
    if isinstance(res, dict):
        return {k: coerce_result(v) for k, v in res.items()}
    if isinstance(res, list):
        if res and isinstance(res[0], dict) and any(
                k in res[0] for k in ("doc_id", "title", "abstract", "year")):
            return [normalize_hit(x, i) for i, x in enumerate(res)]
        return [coerce_result(x) for x in res]
    return res


# ---------------------------------------------------------------------------
# 范式分类（理论/实验）—— 关键词计数启发式，与主服务原有行为一致
# 词表来源: tasks/common/domain_terms.py（跨学科通用 + 可用仓库根
# DOMAIN_KEYWORDS.json 覆盖,见该模块文档）。
# ---------------------------------------------------------------------------
from .domain_terms import experiment_re as _experiment_re_build  # noqa: E402
from .domain_terms import theory_re as _theory_re_build  # noqa: E402

_THEORY_RE = _theory_re_build()
_EXPERIMENT_RE = _experiment_re_build()


def classify_paper(h: Any) -> str:
    """文献范式标签：理论 / 实验 / 理论+实验 / 综合。

    v2：入参可为 dict / str / None，内部自动规整（修复 'str' has no attribute 'get'）。
    """
    hit = normalize_hit(h)
    text = " ".join([hit.get("title", ""), hit.get("abstract", ""),
                     "; ".join(hit.get("keywords") or [])])
    t = len(_THEORY_RE.findall(text))
    e = len(_EXPERIMENT_RE.findall(text))
    if t == 0 and e == 0:
        return "综合"
    if t == e:
        return "理论+实验"
    return "实验" if e > t else "理论"


def year_key(h: Any) -> tuple[int, int]:
    """年份排序键：(0, year) 使未知年份排在最后。v2：容忍非 dict 入参。"""
    y = normalize_hit(h).get("year") or ""
    y = str(y).strip()
    return (0, int(y)) if y.isdigit() else (1, 0)


def paper_text(h: Any) -> str:
    """文献全部文本（标题+摘要+关键词+切片），供分词/打分。v2：容忍非 dict 入参。"""
    hit = normalize_hit(h)
    chunks = hit.get("chunks") or []
    parts = [hit.get("title", ""), hit.get("abstract", ""),
             "; ".join(hit.get("keywords") or []), " ".join(chunks)]
    return " ".join(x for x in parts if x)


def hit_id(h: Any) -> str:
    """文献稳定标识：doc_id > paper_id > 标题。v2：容忍非 dict 入参。"""
    hit = normalize_hit(h)
    return str(hit.get("doc_id") or hit.get("paper_id") or hit.get("title") or "")


def dedup_hits(hits: list[Any]) -> list[dict[str, Any]]:
    """按 doc_id 去重：保留信息量最大的一份（chunks 更长者优先）。"""
    seen: dict[str, dict[str, Any]] = {}
    for i, raw in enumerate(hits or []):
        h = normalize_hit(raw, i)
        did = hit_id(h)
        if not did:
            continue
        if did not in seen or _info_len(h) > _info_len(seen[did]):
            seen[did] = h
    return list(seen.values())


def _info_len(h: dict[str, Any]) -> int:
    return len(paper_text(h))


def sort_by_year(hits: list[Any]) -> list[dict[str, Any]]:
    """按年份升序排序（未知年份最后）。"""
    return sorted((normalize_hit(h, i) for i, h in enumerate(hits or [])),
                  key=year_key)


def safe_title(h: Any, max_len: int = 110) -> str:
    """安全截断标题。v2：容忍非 dict 入参。"""
    return str(normalize_hit(h).get("title") or "")[:max_len]


def coercion_report(hits: list[dict[str, Any]]) -> dict[str, Any]:
    """统计本次入参中有多少条目被「字符串兜底」装箱，供工具返回诊断信息。

    LLM 看到该诊断后会意识到自己的入参形态不对，从而在下一次调用中修正。
    """
    coerced = [h for h in (hits or []) if isinstance(h, dict) and h.get("_coerced")]
    if not coerced:
        return {}
    samples = [str(h.get("_raw"))[:60] for h in coerced[:3]]
    return {
        "coerced_count": len(coerced),
        "coerced_samples": samples,
        "coerced_hint": (
            "检测到入参中包含非文献对象(字符串/数字等),已按字符串兜底装箱:"
            "此类条目仅有标题参与判定,摘要/关键词/年份均缺失,分级与范式判定"
            "准确度下降。请改为传入检索工具原样返回的 PaperHit 字典"
            "(至少含 doc_id/title/abstract/keywords/year),或传 doc_id 后"
            "在正文中自行核对。"
        ),
    }
