"""Page-review diagnostics and audited, bounded repair inputs.

This module never declares a page reviewed or removes an unresolved issue. The
model must inspect the supplied images again and explicitly account for every
previous issue; scientific caveats must survive verbatim in a referenced card.
The original package, source text and publication validator remain unchanged.
"""
from __future__ import annotations

import copy
import hashlib
import re
from pathlib import Path

REPAIR_VERSION = "visual-review-repair-1"
MAX_DETAIL_PAGES = 4


def diagnostics(pages, review):
    expected = {p for p in pages if type(p) is int}
    review = review if isinstance(review, dict) else {}
    checked = review.get("reviewed_pages")
    valid = isinstance(checked, list) and all(type(p) is int for p in checked)
    checked_set = set(checked) if valid else set()
    issues = review.get("unresolved")
    return {"expected_pages": sorted(expected), "missing_pages": sorted(expected - checked_set),
            "unexpected_pages": sorted(checked_set - expected), "invalid_page_list": not valid,
            "unresolved": issues if isinstance(issues, list) else [],
            "invalid_issue_list": not isinstance(issues, list)}


def failure_message(pages, review):
    d = diagnostics(pages, review)
    detail = []
    if d["missing_pages"]:
        detail.append("未检查页面：" + "、".join(map(str, d["missing_pages"])))
    if d["unexpected_pages"]:
        detail.append("无效页码：" + "、".join(map(str, d["unexpected_pages"])))
    if d["invalid_page_list"] or d["invalid_issue_list"]:
        detail.append("页面检查记录格式不完整")
    if d["unresolved"]:
        detail.append("待核查：" + "；".join(str(x)[:220] for x in d["unresolved"][:3]))
        if len(d["unresolved"]) > 3:
            detail.append(f"另有 {len(d['unresolved']) - 3} 项，详见单篇诊断")
    return "VISUAL_REVIEW_INCOMPLETE: " + "；".join(detail or ["页面检查未完成"])


def mentioned_pages(text, expected):
    """Only explicit page references select detail renders, never arbitrary numbers."""
    result = set()
    for match in re.finditer(r"(?:第|页面?|\bpages?\.?\s*|\bpp?\.\s*)([\d\s,，、–—\-至到]+)页?", text, re.I):
        for span in re.split(r"[,，、]", match.group(1)):
            numbers = [int(n) for n in re.findall(r"\d+", span)]
            if len(numbers) == 1:
                result.add(numbers[0])
            elif len(numbers) == 2 and numbers[0] <= numbers[1] <= numbers[0] + 100:
                result.update(range(numbers[0], numbers[1] + 1))
    return sorted(result & set(expected))


def requires_visual_resolution(text):
    """Conservatively prevent re-labelling explicit supplied-image defects.

    This can require further visual work; it never infers that an issue is safe.
    Native-text fragmentation alone does not trigger this additional guard.
    """
    return bool(re.search(
        r"(?:图像|图例|图中|页面|page\s*image|image|legend).{0,65}"
        r"(?:无法可靠辨认|无法辨认|无法读|不清晰|模糊|不可读|unreadable|illegible|blurred|truncat)"
        r"|(?:段落|正文|页面|supplied\s+(?:page|document)).{0,24}(?:截断|缺页|truncat)"
        r"|(?:无法|不能)(?:可靠)?(?:辨认|辨识|看清|识别|读出)|(?:小字|字符|公式).{0,12}(?:模糊|不清晰)"
        r"|(?:原页|原始页面|所给页面)(?:缺失|丢失)|\b(?:unreadable|illegible|blurred)\b",
        text, re.I))


def render_details(bundle, directory, pages):
    """Render bounded, overlapping PDF regions to new run files, never edit assets."""
    if not pages:
        return []
    import fitz
    package = Path(bundle["package_path"]).resolve()
    pdf = Path(bundle["pdf_path"]).resolve()
    if not pdf.is_relative_to(package) or not pdf.is_file():
        raise ValueError("VISUAL_REPAIR_SOURCE_INVALID")
    expected_hash = bundle.get("pdf_sha256") or bundle["source_content"]["paper"].get("sha256")
    if not expected_hash or hashlib.sha256(pdf.read_bytes()).hexdigest() != expected_hash:
        raise ValueError("VISUAL_REPAIR_SOURCE_CHANGED")
    images = []
    with fitz.open(pdf) as document:
        for number in pages[:MAX_DETAIL_PAGES]:
            if not 1 <= number <= len(document):
                raise ValueError("VISUAL_REPAIR_PAGE_INVALID")
            page = document[number - 1]
            area = page.rect
            for row in range(3):
                for column in range(2):
                    # Six regions keep tiny formula/table characters large after
                    # model image resizing; overlap avoids splitting a glyph.
                    box = fitz.Rect(max(area.x0, area.x0 + area.width * column / 2 - 12),
                                    max(area.y0, area.y0 + area.height * row / 3 - 12),
                                    min(area.x1, area.x0 + area.width * (column + 1) / 2 + 12),
                                    min(area.y1, area.y0 + area.height * (row + 1) / 3 + 12))
                    scale = min(3, 1500 / max(box.width, box.height))
                    pixmap = page.get_pixmap(matrix=fitz.Matrix(scale, scale), clip=box, alpha=False)
                    path = directory / f"review-page-{number:03d}-{row}-{column}.png"
                    pixmap.save(str(path))
                    images.append({"page": number, "path": str(path), "region_pdf_points": list(box),
                                   "width": pixmap.width, "height": pixmap.height,
                                   "sha256": hashlib.sha256(path.read_bytes()).hexdigest()})
    return images


def prepare(bundle, schema, directory):
    previous = (bundle.get("validation_feedback") or {}).get("previous_result", {})
    review = previous.get("visual_review") if isinstance(previous, dict) else None
    pending = previous.get("_visual_repair_context") if isinstance(previous, dict) else None
    if isinstance(pending, dict) and pending.get("version") == REPAIR_VERSION:
        # A rejected wire proposal may already have emitted unresolved=[];
        # that must never erase the original obligations on the next attempt.
        review = {**(review if isinstance(review, dict) else {}),
                  "unresolved": [i["original"] for i in pending.get("issues", [])
                                 if isinstance(i, dict) and isinstance(i.get("original"), str)]}
    pages = [p.get("page") for p in bundle.get("page_images", [])]
    if not isinstance(review, dict) or not pages:
        return bundle, schema, None
    d = diagnostics(pages, review)
    if not (d["missing_pages"] or d["unresolved"] or d["invalid_page_list"] or d["unexpected_pages"]):
        return bundle, schema, None
    issues = [{"id": f"issue_{i + 1}", "original": issue,
               "reported_pages": mentioned_pages(issue, d["expected_pages"]),
               "requires_visual_resolution": requires_visual_resolution(issue)}
              for i, issue in enumerate(d["unresolved"]) if isinstance(issue, str) and issue.strip()]
    # Spend the limited detail-image budget on explicit unreadability first,
    # ahead of readable-text caveats such as missing external supplements.
    priority = sorted(issues, key=lambda issue: not issue["requires_visual_resolution"])
    detail_pages = list(dict.fromkeys([*d["missing_pages"], *[n for issue in priority for n in issue["reported_pages"]]]))
    rendered = render_details(bundle, directory, detail_pages[:MAX_DETAIL_PAGES]) if detail_pages else []
    plan = {"version": REPAIR_VERSION, **d, "issues": issues, "detail_images": rendered,
            "detail_page_limit": MAX_DETAIL_PAGES,
            "instruction": "Inspect every original page and the supplied detail images. Account for every issue separately. Never declare a genuinely unreadable, truncated or unreviewed supplied page resolved merely because its content was omitted from cards. Issues marked requires_visual_resolution cannot be classified as scientific_limitation or outside_document: resolve them through an actual image check or keep unresolved. Readable native-text extraction fragmentation is not an unreadable page: check the image. Missing external supplements, printed contradictions and scientific uncertainty belong in explicit card limitations, not unresolved visual defects. To classify an issue as scientific_limitation or outside_document, copy its complete original text verbatim into the conditions of every selected relevant card, and name those card IDs. Do not silently remove an issue or invent a resolution. Keep unresolved issues in visual_review.unresolved. For resolved_visual explain exactly what was read and identify checked pages. Reference-only pages still need checking but do not require a research finding or formula transcription."}
    model = copy.deepcopy(bundle)
    plan['instruction'] += (
        " A verified white page or a readable references-only page is a completed visual inspection: "
        "report resolved_visual, with its page number and what you actually saw. For any scientific_limitation "
        "or outside_document select at least one relevant card (use the scope/limitations card for a document-wide "
        "qualification). Set copy_original_to_conditions=true to bind that exact recorded caveat to those cards. "
        "The application will restore its verbatim text. False leaves the strict verbatim check in force.")
    model["visual_review_repair"] = plan
    wire = copy.deepcopy(schema)
    item = {"type": "object", "additionalProperties": False, "required": ["disposition", "explanation", "checked_pages", "card_ids", "copy_original_to_conditions"],
            "properties": {"disposition": {"type": "string", "enum": ["unresolved", "resolved_visual", "scientific_limitation", "outside_document"]},
                           "copy_original_to_conditions": {"type":"boolean"},
                           "explanation": {"type": "string", "minLength": 8},
                           "checked_pages": {"type": "array", "items": {"type": "integer", "enum": d["expected_pages"]}},
                           "card_ids": {"type": "array", "items": {"type": "string"}}}}
    wire["properties"]["visual_issue_resolutions"] = {"type": "object", "additionalProperties": False,
        "properties": {issue["id"]: copy.deepcopy(item) for issue in issues}, "required": [issue["id"] for issue in issues]}
    wire["required"] = [*wire["required"], "visual_issue_resolutions"]
    model["output_schema"] = wire
    return model, wire, plan


def rejected_with_context(value, plan):
    """Keep repair obligations in rejected-only diagnostics across bounded retries."""
    result = copy.deepcopy(value) if isinstance(value, dict) else {}
    result["_visual_repair_context"] = {"version": REPAIR_VERSION, "issues": copy.deepcopy(plan["issues"])}
    return result


def restore(value, plan):
    """Require an explicit disposition and preserved caveat; infer neither."""
    if plan is None:
        return value, None
    result = copy.deepcopy(value)
    resolutions = result.pop("visual_issue_resolutions", None)
    if not isinstance(resolutions, dict) or set(resolutions) != {i["id"] for i in plan["issues"]}:
        raise ValueError("VISUAL_REPAIR_DISPOSITION_MISSING: account for each prior issue")
    cards = {c.get("id"): c for c in result.get("cards", [])}
    review = result.get("visual_review", {})
    actual_checked = review.get("reviewed_pages", [])
    unresolved = review.get("unresolved", [])
    for issue in plan["issues"]:
        resolution = resolutions[issue["id"]]
        status = resolution["disposition"]
        checked = resolution["checked_pages"]
        card_ids = resolution["card_ids"]
        # Structured Outputs does not permit uniqueItems. Enforce it here,
        # before any disposition can affect the canonical stage result.
        if (not isinstance(checked, list) or any(type(page) is not int for page in checked)
                or len(set(checked)) != len(checked)
                or not isinstance(card_ids, list) or any(not isinstance(cid, str) for cid in card_ids)
                or len(set(card_ids)) != len(card_ids)):
            raise ValueError("VISUAL_REPAIR_CHECK_LIST_INVALID: page and card references must be unique and correctly typed")
        if not set(checked) <= set(actual_checked):
            raise ValueError("VISUAL_REPAIR_PAGE_NOT_REVIEWED")
        if status == "unresolved":
            if issue["original"] not in unresolved:
                raise ValueError("VISUAL_REPAIR_UNRESOLVED_REMOVED: retain the exact unresolved issue")
        elif status in {"scientific_limitation", "outside_document"}:
            if issue.get("requires_visual_resolution"):
                raise ValueError("VISUAL_REPAIR_UNREADABLE_RECLASSIFIED: inspect the supplied image again or retain the unresolved issue")
            ids = resolution["card_ids"]
            if resolution.get('copy_original_to_conditions') is True and ids and all(cid in cards for cid in ids):
                for cid in ids:
                    conditions=cards[cid].get('conditions')
                    if isinstance(conditions,list) and issue['original'] not in conditions:
                        conditions.append(issue['original'])
            if not ids or any(cid not in cards or issue["original"] not in cards[cid].get("conditions", []) for cid in ids):
                raise ValueError("VISUAL_REPAIR_LIMITATION_LOST: retain the exact original issue in each selected card condition")
            if issue["reported_pages"] and not set(issue["reported_pages"]) <= set(checked):
                raise ValueError("VISUAL_REPAIR_ISSUE_NOT_CHECKED")
        elif status == "resolved_visual":
            if not checked or not set(issue["reported_pages"]) <= set(checked):
                raise ValueError("VISUAL_REPAIR_ISSUE_NOT_CHECKED")
        else:
            raise ValueError("VISUAL_REPAIR_DISPOSITION_INVALID")
    return result, {"version": REPAIR_VERSION, "issues": plan["issues"], "resolutions": resolutions,
                    "missing_pages_after": diagnostics(plan["expected_pages"], review)["missing_pages"],
                    "unresolved_after": unresolved}
