#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""review_extract_figures.py —— 文献综述环节 6「图例抽取」（确定性脚本）。

用途：从综述**实际引用**的文献 PDF（data/papers、data/books）中定位图注
（FIG./Figure/Fig./图 N 等样式），按图注邻接的图形区域高分辨率渲染 PNG
（矢量图一并覆盖，避免只取嵌入位图而漏掉线条图），输出 figures_manifest.json
供智能体做语义筛选、插图与 LaTeX 交付包（review_latex/）生成。

用法（工程目录下，server venv 的 Python 执行）：
    server\\.venv\\Scripts\\python.exe scripts\\review_extract_figures.py ^
        --refs workspace\\figures\\<主题slug>\\refs.json ^
        --out  workspace\\figures\\<主题slug> [--manifest 路径] ^
        [--data-dir data] [--dpi 220] [--max-per-doc 25] [--min-px 200] [--loose]

refs.json 形态（见 review.md §2.6；数组，对象或纯字符串均可）：
    [{"doc_id": "Grover-O2internalEnergyRelaxDissociationDMS-PoF19.pdf",
      "label": "Grover（2019）", "path": "（可选）显式 PDF 路径"},
     "Bird-DSMCmethod-Bird13.pdf"]

判定规则（确定性）：
  - 严格模式（默认）：块首行匹配图注样式，且首 span 字号小于正文主流字号
    （≥0.6pt）或字体族与正文不同（FIG. 1 等 AIP 样式、书籍 Fig. 2.1 样式）；
  - 宽松模式（--loose，或某文献严格模式零候选时自动重扫）：块首行匹配图注
    样式，且数字后非「小写字母」续文（排除正文提及 "Figure 5 shows ..."）；
  - 区域：与图注同栏、位于图注上方（或下方）的图形元素（drawings + images）
    联合包围盒，按 --dpi 渲染为 PNG；找不到图形元素时按窗口兜底并对该条
    标注 region_approx=true。

输出：<out>/ 下若干 PNG（fig<序号>-<文献slug>-p<页>.png 命名，ASCII）
      与 figures_manifest.json（默认 <out>/figures_manifest.json）。

不调用 LLM、不联网；单文件异常不阻断整体（记入 docs[].error / failures）。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from collections import Counter
from pathlib import Path

try:  # Python 3.7+ 控制台 UTF-8（Windows GBK 终端兼容）
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # noqa: BLE001
    pass

try:
    import pymupdf  # noqa: E402  （venv 内 pymupdf ≥1.24；fitz 旧名已废弃）
except ImportError:  # pragma: no cover - 取决于所装档位
    sys.stderr.write(
        "错误:未安装 pymupdf。图例抽取需要 PDF 图形解析能力。\n"
        "  安装:pip install pymupdf\n"
        "  (完整功能请安装 requirements-full.txt;本脚本不属任何必装档)\n")
    raise SystemExit(2)

# ---------------------------------------------------------------------------
# 常量与正则
# ---------------------------------------------------------------------------
CAP_HEAD = re.compile(
    r"^\s*(fig(?:ure)?|图)\s*\.?\s*(\d+(?:[.\-]\d+)?)", re.IGNORECASE)
LOWER_ASCII = re.compile(r"^[a-z]")
HEADER_BAND = 60.0          # 页眉/页脚带宽度（pt）
MIN_GRAPHIC_AREA = 120.0    # 单个图形元素最小面积（pt²）
MIN_REGION_W = 90.0         # 图区最小宽高（pt）
MIN_REGION_H = 70.0
MAX_PAGE_FRACTION = 0.92    # 图区接近整页则视为可疑（扫描页等）
ABOVE_GAP_FRACTION = 0.55   # 图注上方搜索窗口（占页高比例）
BELOW_GAP_FRACTION = 0.45   # 图注下方搜索窗口
FALLBACK_UP = 0.42          # 兜底窗口高度（占页高比例）


def slugify(text: str, maxlen: int = 26) -> str:
    """把文献名压成 ASCII slug（用于图片文件名）。"""
    s = re.sub(r"[^A-Za-z0-9]+", "-", str(text)).strip("-").lower()
    s = s[:maxlen].rstrip("-")
    return s or "doc"


def collapse(text: str) -> str:
    return re.sub(r"\s+", " ", str(text)).strip()


def fam_base(font: str) -> str:
    return str(font).split("-")[0].split("+")[-1].lower()


def span_bold(flags: int) -> bool:
    return bool(flags & 2 ** 4)  # PyMuPDF flags: 16 = bold


# ---------------------------------------------------------------------------
# 文档扫描：正文主流字号/字体 + 图注候选
# ---------------------------------------------------------------------------
def scan_doc(doc: "pymupdf.Document") -> dict:
    """第一遍：统计正文主流字号/字体族；收集块首行图注候选。"""
    size_w: Counter = Counter()
    fam_w: Counter = Counter()
    cands: list[dict] = []
    rejected_lower = 0

    for pno in range(doc.page_count):
        page = doc[pno]
        data = page.get_text("dict")
        for blk in data.get("blocks", []):
            if blk.get("type") != 0:
                continue
            lines = blk.get("lines", [])
            if not lines:
                continue
            # 正文统计（全部 span 按字数加权）
            for ln in lines:
                for sp in ln.get("spans", []):
                    t = sp.get("text", "")
                    n = len(t.strip())
                    if n >= 4:
                        size_w[round(float(sp.get("size", 0)), 1)] += n
                        fam_w[fam_base(sp.get("font", ""))] += n
            # 块首行匹配图注样式
            first = lines[0]
            spans = first.get("spans", [])
            if not spans:
                continue
            line_text = collapse("".join(s.get("text", "") for s in spans))
            m = CAP_HEAD.match(line_text)
            if not m:
                continue
            tail = line_text[m.end():].lstrip()
            if not tail:
                # 图注标题行可能只含 "FIG. 1"，后续行是正文——放行
                pass
            elif LOWER_ASCII.match(tail):
                rejected_lower += 1  # 形如 "Figure 5 shows ..." 的正文提及
                continue
            sp0 = spans[0]
            caption = collapse(" ".join(
                "".join(s.get("text", "") for s in ln.get("spans", []))
                for ln in lines))[:600]
            x0, y0, x1, y1 = first["bbox"]
            bx0, by0, bx1, by1 = blk["bbox"]
            cands.append({
                "page": pno + 1,
                "fig_label": collapse(m.group(0).replace("  ", " ")),
                "fig_num": m.group(2),
                "caption": caption,
                "size": round(float(sp0.get("size", 0)), 1),
                "font": str(sp0.get("font", "")),
                "bold": span_bold(int(sp0.get("flags", 0))),
                "line_bbox": [x0, y0, x1, y1],
                "block_bbox": [bx0, by0, bx1, by1],
            })

    body_size = size_w.most_common(1)[0][0] if size_w else 0.0
    body_fam = fam_w.most_common(1)[0][0] if fam_w else ""
    return {"body_size": body_size, "body_fam": body_fam,
            "cands": cands, "rejected_lower": rejected_lower}


def is_strict_caption(cand: dict, body_size: float, body_fam: str) -> bool:
    """严格模式：字号差 ≥0.6pt 或字体族不同（正文提及通常与正文同字体）。"""
    size_diff = abs(float(cand["size"]) - float(body_size))
    fam_diff = fam_base(cand["font"]) != body_fam
    return (size_diff >= 0.6) or fam_diff


# ---------------------------------------------------------------------------
# 图区定位与渲染
# ---------------------------------------------------------------------------
def graphic_elements(page: "pymupdf.Page") -> list[list[float]]:
    """收集页内图形元素包围盒（drawings + images，过滤页眉脚与细线）。"""
    pw, ph = page.rect.width, page.rect.height
    boxes: list[list[float]] = []
    seen: set[tuple[int, int, int, int]] = set()
    try:
        drawings = page.get_drawings()
    except Exception:  # noqa: BLE001
        drawings = []
    for d in drawings:
        r = d.get("rect")
        if r is None:
            continue
        x0, y0, x1, y1 = r.x0, r.y0, r.x1, r.y1
        w, h = x1 - x0, y1 - y0
        if w * h < MIN_GRAPHIC_AREA or w < 16.0 or h < 16.0:
            continue  # 细线/页分隔线等非图形主体
        if y1 < HEADER_BAND or y0 > ph - HEADER_BAND:
            continue
        if w > pw * 0.96 and h > ph * 0.96:
            continue
        key = (int(x0), int(y0), int(x1), int(y1))
        if key in seen:
            continue
        seen.add(key)
        boxes.append([x0, y0, x1, y1])
    try:
        infos = page.get_image_info()
    except Exception:  # noqa: BLE001
        infos = []
    for inf in infos:
        b = inf.get("bbox")
        if not b:
            continue
        x0, y0, x1, y1 = b
        w, h = x1 - x0, y1 - y0
        if w * h < MIN_GRAPHIC_AREA or w < 16.0 or h < 16.0:
            continue
        if y1 < HEADER_BAND or y0 > ph - HEADER_BAND:
            continue
        if w > pw * 0.96 and h > ph * 0.96:
            continue
        key = (int(x0), int(y0), int(x1), int(y1))
        if key in seen:
            continue
        seen.add(key)
        boxes.append([x0, y0, x1, y1])
    return boxes


def _x_overlap(a: list[float], x0: float, x1: float) -> float:
    """a 与 [x0,x1] 的横向重叠占 a 宽度的比例。"""
    ov = min(a[2], x1) - max(a[0], x0)
    width = max(a[2] - a[0], 1e-6)
    return max(ov, 0.0) / width


def locate_region(page: "pymupdf.Page", cand: dict,
                  prev_bottom: float, next_top: float) -> dict | None:
    """按图注邻接图形元素定位图区；返回 {rect, approx, sources} 或 None。"""
    pw, ph = page.rect.width, page.rect.height
    lx0, ly0, lx1, ly1 = cand["line_bbox"]
    bx0, by0, bx1, by1 = cand["block_bbox"]
    sx0, sx1 = min(lx0, bx0) - 8.0, max(lx1, bx1) + 8.0
    boxes = graphic_elements(page)

    def members(side: str) -> list[list[float]]:
        out = []
        for b in boxes:
            if _x_overlap(b, sx0, sx1) < 0.5 and not (sx0 - 20 <= (b[0] + b[2]) / 2 <= sx1 + 20):
                continue
            if side == "above":
                if b[3] <= by0 + 4 and b[1] >= prev_bottom - 2 \
                        and (by0 - b[3]) <= ABOVE_GAP_FRACTION * ph:
                    out.append(b)
            else:
                if b[1] >= by1 - 4 and b[3] <= next_top + 2 \
                        and (b[1] - by1) <= BELOW_GAP_FRACTION * ph:
                    out.append(b)
        return out

    above, below = members("above"), members("below")
    area = lambda bs: sum((b[2] - b[0]) * (b[3] - b[1]) for b in bs)
    chosen, sources = [], []
    if area(above) >= area(below) and above:
        chosen, sources = above, ["above"]
    elif below:
        chosen, sources = below, ["below"]

    if chosen:
        ux0 = min(b[0] for b in chosen); uy0 = min(b[1] for b in chosen)
        ux1 = max(b[2] for b in chosen); uy1 = max(b[3] for b in chosen)
        area_frac = (ux1 - ux0) * (uy1 - uy0) / max(pw * ph, 1.0)
        if area_frac > MAX_PAGE_FRACTION:
            chosen = []  # 近似整页 → 兜底窗口
    if not chosen:
        # 兜底：图注上方窗口（扫描类页面无矢量图形信息时）
        top = max(HEADER_BAND, by0 - FALLBACK_UP * ph, prev_bottom)
        chosen = [[sx0, top, sx1, by0 - 4.0]]
        sources = ["window"]
        approx = True
    else:
        approx = False

    ux0 = min(min(b[0] for b in chosen), sx0)
    uy0 = min(b[1] for b in chosen)
    ux1 = max(max(b[2] for b in chosen), sx1)
    uy1 = max(b[3] for b in chosen)
    pad = 6.0
    rect = [max(0.0, ux0 - pad), max(0.0, uy0 - pad),
            min(pw, ux1 + pad), min(ph, uy1 + pad)]
    # 与图注文本保持 ≥2pt 间距（防止裁剪带入图注文字）
    if sources and sources[0] == "below":
        rect[1] = max(rect[1], by1 + 2.0)
    else:
        rect[3] = min(rect[3], by0 - 2.0)
    if rect[2] - rect[0] < MIN_REGION_W or rect[3] - rect[1] < MIN_REGION_H:
        return None
    return {"rect": rect, "approx": approx, "sources": sources}


def render_png(doc: "pymupdf.Document", page_no: int, rect: list[float],
               dpi: int, min_px: int, out_path: Path) -> dict | None:
    """按 rect 渲染 PNG；返回像素信息或 None（过小）。"""
    page = doc[page_no - 1]
    zoom_rect = pymupdf.Rect(*rect)
    pix = page.get_pixmap(clip=zoom_rect, dpi=dpi)
    if pix.width > 2600:  # 超宽降采样（控制体积）
        scale = 2600.0 / pix.width
        pix = page.get_pixmap(clip=zoom_rect, dpi=max(int(dpi * scale), 72))
    if pix.width < min_px or pix.height < min_px:
        return None
    pix.save(str(out_path))
    return {"px": [pix.width, pix.height], "bytes": out_path.stat().st_size}


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------
def load_refs(refs_path: Path) -> list[dict]:
    raw = json.loads(refs_path.read_text(encoding="utf-8-sig"))
    if not isinstance(raw, list):
        raise ValueError("refs.json 必须是数组（见 review.md §2.6）")
    refs: list[dict] = []
    for item in raw:
        if isinstance(item, str):
            refs.append({"doc_id": item, "label": item, "path": ""})
        elif isinstance(item, dict):
            doc_id = str(item.get("doc_id") or item.get("id") or "").strip()
            if not doc_id:
                continue
            refs.append({"doc_id": doc_id,
                         "label": str(item.get("label") or doc_id),
                         "path": str(item.get("path") or "")})
    return refs


def resolve_pdf(ref: dict, data_dir: Path) -> Path | None:
    if ref["path"]:
        p = Path(ref["path"])
        return p if p.is_file() else None
    cands = [data_dir / "papers" / ref["doc_id"],
             data_dir / "books" / ref["doc_id"],
             Path(ref["doc_id"])]
    for p in cands:
        if p.is_file():
            return p
    return None


def main() -> int:
    ap = argparse.ArgumentParser(
        description="review 环节 6：从引用文献 PDF 抽取图注与图片（确定性）")
    ap.add_argument("--refs", required=True, help="refs.json 路径")
    ap.add_argument("--out", required=True, help="图片输出目录（UTF-8 路径）")
    ap.add_argument("--manifest", default="",
                    help="清单输出路径（默认 <out>/figures_manifest.json）")
    ap.add_argument("--data-dir", default="",
                    help="知识库 data 目录（默认 <工程根>/data）")
    ap.add_argument("--dpi", type=int, default=220, help="渲染分辨率（默认 220）")
    ap.add_argument("--max-per-doc", type=int, default=25,
                    help="单文献候选上限（默认 25；0 = 不限制）")
    ap.add_argument("--min-px", type=int, default=200,
                    help="图片最小边像素（默认 200，低于则丢弃）")
    ap.add_argument("--loose", action="store_true",
                    help="全部文献使用宽松判定（严格零候选的文献会自动宽松重扫）")
    args = ap.parse_args()

    root = Path(__file__).resolve().parent.parent
    data_dir = Path(args.data_dir) if args.data_dir else root / "data"
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = Path(args.manifest) if args.manifest \
        else out_dir / "figures_manifest.json"

    refs = load_refs(Path(args.refs))
    if not refs:
        print("refs.json 为空或无法解析，未执行任何抽取。", flush=True)
        return 2

    t0 = time.time()
    entries: list[dict] = []
    docs: list[dict] = []
    failures: list[dict] = []
    idx = 0

    print(f"[review_extract_figures] 文献 {len(refs)} 篇；输出 {out_dir}", flush=True)

    for i, ref in enumerate(refs, 1):
        pdf = resolve_pdf(ref, data_dir)
        rec = {"doc_id": ref["doc_id"], "label": ref["label"],
               "path": str(pdf) if pdf else "", "status": "", "mode": "",
               "candidates_total": 0, "extracted": 0,
               "truncated": False, "error": ""}
        if pdf is None:
            rec["status"] = "failed"
            rec["error"] = "PDF 未找到（data/papers、data/books 均无，且未提供 path）"
            failures.append({"doc_id": ref["doc_id"], "reason": rec["error"]})
            docs.append(rec)
            print(f"  [{i}/{len(refs)}] {ref['doc_id']}: 未找到 PDF，跳过", flush=True)
            continue
        try:
            doc = pymupdf.open(str(pdf))
        except Exception as e:  # noqa: BLE001
            rec["status"] = "failed"
            rec["error"] = f"打开失败：{e}"
            failures.append({"doc_id": ref["doc_id"], "reason": rec["error"]})
            docs.append(rec)
            print(f"  [{i}/{len(refs)}] {ref['doc_id']}: 打开失败 {e}", flush=True)
            continue
        try:
            scan = scan_doc(doc)
            strict = [c for c in scan["cands"]
                      if is_strict_caption(c, scan["body_size"], scan["body_fam"])]
            if args.loose or not strict:
                mode = "loose"
                cand_list = scan["cands"]
            else:
                mode = "strict"
                cand_list = strict
            rec["mode"] = mode
            rec["candidates_total"] = len(cand_list)
            body_size, body_fam = scan["body_size"], scan["body_fam"]

            if args.max_per_doc and len(cand_list) > args.max_per_doc:
                cand_list = cand_list[: args.max_per_doc]
                rec["truncated"] = True

            # 按页分组，用于图注间边界（上/下一条图注；仅同栏图注构成边界）
            cand_list.sort(key=lambda c: (c["page"],
                                          c["block_bbox"][1], c["block_bbox"][0]))

            def _same_column(o_blk: list[float]) -> bool:
                a0, a1 = cand["block_bbox"][0], cand["block_bbox"][2]
                b0, b1 = o_blk[0], o_blk[2]
                ov = min(a1, b1) - max(a0, b0)
                narrow = max(min(a1 - a0, b1 - b0), 1e-6)
                return ov / narrow >= 0.25

            for j, cand in enumerate(cand_list):
                prev_bottom = 0.0
                next_top = doc[cand["page"] - 1].rect.height
                for other in cand_list:
                    if other is cand or other["page"] != cand["page"]:
                        continue
                    if not _same_column(other["block_bbox"]):
                        continue  # 分栏版面：他栏图注不构成边界
                    if other["block_bbox"][3] <= cand["block_bbox"][1]:
                        prev_bottom = max(prev_bottom, other["block_bbox"][3])
                    if other["block_bbox"][1] >= cand["block_bbox"][3]:
                        next_top = min(next_top, other["block_bbox"][1])
                page = doc[cand["page"] - 1]
                loc = locate_region(page, cand, prev_bottom, next_top)
                if loc is None:
                    failures.append({
                        "doc_id": ref["doc_id"],
                        "reason": f"图区过小（p{cand['page']} {cand['fig_label']}）"})
                    continue
                idx += 1
                fname = f"fig{idx:03d}-{slugify(ref['doc_id'].rsplit('.', 1)[0])}" \
                        f"-p{cand['page']}.png"
                fpath = out_dir / fname
                k = 1
                while fpath.exists():  # 同页多图冲突
                    k += 1
                    fname = fname[:-4] + f"-{k}.png"
                    fpath = out_dir / fname
                info = render_png(doc, cand["page"], loc["rect"],
                                  args.dpi, args.min_px, fpath)
                if info is None:
                    failures.append({
                        "doc_id": ref["doc_id"],
                        "reason": f"渲染结果过小（p{cand['page']} {cand['fig_label']}）"})
                    idx -= 1
                    continue
                entries.append({
                    "idx": idx, "doc_id": ref["doc_id"], "label": ref["label"],
                    "page": cand["page"], "fig_num": cand["fig_num"],
                    "fig_label": cand["fig_label"], "caption": cand["caption"],
                    "confidence": ("high" if mode == "strict" else "low"),
                    "mode": mode,
                    "font": cand["font"], "size": cand["size"],
                    "body_size": body_size, "body_font": body_fam,
                    "region_approx": loc["approx"],
                    "region": [round(v, 1) for v in loc["rect"]],
                    "file": fname, "px": info["px"], "bytes": info["bytes"],
                })
                rec["extracted"] += 1

            rec["status"] = "ok" if rec["extracted"] else "no_candidate"
            if rec["status"] == "no_candidate":
                failures.append({"doc_id": ref["doc_id"],
                                 "reason": "未定位到可用图注/图区"})
            print(f"  [{i}/{len(refs)}] {ref['doc_id']}: "
                  f"候选 {rec['candidates_total']}（{mode}）、出图 {rec['extracted']}"
                  f"{'（已截断）' if rec['truncated'] else ''}", flush=True)
        except Exception as e:  # noqa: BLE001
            rec["status"] = "failed"
            rec["error"] = f"扫描异常：{e}"
            failures.append({"doc_id": ref["doc_id"], "reason": rec["error"]})
            print(f"  [{i}/{len(refs)}] {ref['doc_id']}: 扫描异常 {e}", flush=True)
        finally:
            doc.close()
        docs.append(rec)

    manifest = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "out_dir": str(out_dir),
        "refs_count": len(refs),
        "docs_ok": sum(1 for d in docs if d["status"] == "ok"),
        "images": len(entries),
        "entries": entries,
        "docs": docs,
        "failures": failures,
        "params": {"dpi": args.dpi, "max_per_doc": args.max_per_doc,
                   "min_px": args.min_px, "loose": bool(args.loose)},
    }
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")

    ok = manifest["docs_ok"]
    print(f"[review_extract_figures] 完成：{ok}/{len(refs)} 篇有出图，"
          f"图片 {len(entries)} 张，耗时 {time.time() - t0:.1f}s", flush=True)
    print(f"[review_extract_figures] 清单：{manifest_path}", flush=True)
    if failures:
        print(f"[review_extract_figures] 失败/跳过 {len(failures)} 条（详见清单"
              f" failures 字段），可在候选不足时对零候选文献加 --loose 重扫。",
              flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
