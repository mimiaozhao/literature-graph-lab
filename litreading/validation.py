"""Fail-closed source, evidence and five-layer validation.

This establishes document provenance and structural integrity, never scientific
truth. All comparisons of character spans use original text, not display fixes.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
import re
from pathlib import Path

import fitz

from .parser import PIPELINE_VERSION, GLYPH_PIPELINE_VERSION, native_layout, sha_file, _block_text, _segment_rectangle


LEVELS = ("L0", "L1", "L2", "L3", "L4")
NODE_LINKS = {"node_ids", "source_node_ids", "evidence_node_ids", "figure_ids", "formula_ids", "table_ids", "related_asset_ids"}
_EMPTY_PROSE = {"todo", "tbd", "pending", "placeholder", "待处理", "待补充", "待生成", "待撰写", "暂无", "...", "…"}


def _read(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"PACKAGE_FILE_INVALID: {path.name}: {exc}") from exc
    if not isinstance(value, dict):
        raise ValueError(f"PACKAGE_FILE_INVALID: {path.name} must be an object")
    return value


def _path(root: Path, value: str) -> Path:
    if not isinstance(value, str) or not value:
        raise ValueError("PACKAGE_PATH_INVALID: missing file path")
    path = (root / value).resolve()
    if not path.is_relative_to(root.resolve()) or not path.is_file():
        raise ValueError(f"PACKAGE_PATH_INVALID: missing or outside package: {value}")
    return path


def _integer(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _identity(value: dict, source: dict, label: str, *, required: bool = False) -> None:
    for key, expected in (("paper_id", source["paper"]["paper_id"]), ("source_version_id", source["paper"]["version_id"])):
        if (required or key in value) and value.get(key) != expected:
            raise ValueError(f"SOURCE_VERSION_MISMATCH: {label}.{key}")


def _location(location: dict, pages: dict, label: str) -> None:
    if not isinstance(location, dict):
        raise ValueError(f"SOURCE_LOCATION_INVALID: {label}")
    page = location.get("pdf_page")
    if not _integer(page) or page not in pages:
        raise ValueError(f"SOURCE_PAGE_INVALID: {label}: {page}")
    box = location.get("bbox")
    if (not isinstance(box, (list, tuple)) or len(box) != 4 or
            any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in box) or
            not box[0] < box[2] or not box[1] < box[3] or
            box[0] < -1 or box[1] < -1 or box[2] > pages[page]["width"] + 1 or box[3] > pages[page]["height"] + 1):
        raise ValueError(f"SOURCE_BBOX_INVALID: {label}: {box}")


def validate_source(root: str | Path) -> dict:
    """Validate immutable files and geometry; unresolved coverage is allowed."""
    root = Path(root).resolve()
    return _validate_source(root, _read(root / "source_map.json"))


def repair_collapsed_boxes(root):
    """Repair only pre-card, degenerate native anchors against the unchanged PDF."""
    from .parser import _write_json
    root = Path(root).resolve()
    source = _read(root / 'source_map.json')
    if any((root / name).exists() for name in ('cards.json','knowledge.json','layers.json')):
        raise ValueError('SOURCE_REPAIR_REQUIRED: 已生成的证据包需要独立修复原文定位')
    pipeline = source['paper'].get('parser', {}).get('pipeline_version')
    if pipeline not in {PIPELINE_VERSION, GLYPH_PIPELINE_VERSION}:
        raise ValueError('SOURCE_REPAIR_REQUIRED: 需要核对原文定位')
    changed = False
    with fitz.open(_path(root, source['paper']['source_path'])) as doc:
        layouts = {}
        for node in source['nodes']:
            for loc in node.get('source_locations', []):
                if not fitz.Rect(loc['bbox']).is_empty:
                    continue
                anchor = node['raw_layout_anchor']
                n = anchor['pdf_page']
                page = doc[n-1]
                if n not in layouts:
                    layouts[n] = [b for b in native_layout(page, pipeline)['blocks'] if b.get('type') == 0]
                block = layouts[n][anchor['block_index']]
                rect = (_segment_rectangle(block, *anchor['block_char_span']) * page.rotation_matrix) & page.rect
                if not rect.is_empty:
                    loc['bbox'] = list(rect)
                    changed = True
    validated = _validate_source(root, source)
    if changed:
        _write_json(root / 'source_map.json', source)
    return validated


def _running_header_only(doc, index):
    page = doc[index]
    words = page.get_text('words')
    numbers = [w for w in words if w[4].isascii() and w[4].isdigit()]
    if page.rotation or len(numbers) != 1 or len(words) < 2:
        return False
    area = page.rect
    top = min(w[1] for w in words) - 4
    bottom = max(w[3] for w in words) + 6
    if top <= 0 or bottom > area.height * .25 or bottom - top > 35:
        return False
    def render(p, rect):
        return p.get_pixmap(dpi=144, clip=rect, colorspace=fitz.csRGB, alpha=False)
    for clip in (fitz.Rect(0, 0, area.width, top), fitz.Rect(0, bottom, area.width, area.height)):
        pix = render(page, clip)
        if not (pix.is_unicolor and pix.pixel(0, 0) == (255, 255, 255)):
            return False
    numeric = numbers[0]
    labels = [w[4] for w in words if w != numeric]
    for adjacent in (index-2, index+2):
        if not 0 <= adjacent < len(doc):
            continue
        other = doc[adjacent]
        if other.rect != area or other.rotation:
            continue
        band = fitz.Rect(0, top, area.width, bottom)
        peer = other.get_text('words', clip=band)
        peer_number = [w for w in peer if w[4] == str(int(numeric[4]) + adjacent-index)]
        if len(peer_number) != 1 or [w[4] for w in peer if w != peer_number[0]] != labels:
            continue
        if abs(peer_number[0][0]-numeric[0]) > 12 or abs(peer_number[0][1]-numeric[1]) > 1:
            continue
        left,right = min(numeric[0],peer_number[0][0])-1,max(numeric[2],peer_number[0][2])+1
        clips = [fitz.Rect(0, top, left, bottom), fitz.Rect(right, top, area.width, bottom)]
        if all(render(page,clip).samples == render(other,clip).samples for clip in clips if not clip.is_empty):
            return True
        # Some typesetters shift a repeated running head by a fraction of a
        # point. Its visible operators must still be precisely the extracted
        # header text and at most one hairline rule, with no body or graphics.
        ops = page.get_bboxlog()
        graphical = [(kind,fitz.Rect(box)) for kind,box in ops if kind != 'fill-text']
        if (len(graphical) <= 1 and all(kind in {'fill-imgmask','stroke-path'} and
                0 < box.height <= 1 and box.width > 20 and box.y0 >= max(w[3] for w in words)
                for kind,box in graphical)):
            visible = ''.join(chr(ch[0]) for span in page.get_texttrace() if span['type'] == 0 for ch in span['chars'])
            if ''.join(visible.split()) == ''.join(w[4] for w in words):
                return True
    return False


def blocking_source_pages(root, source):
    coverage = source.get('coverage', {})
    mandatory = set(coverage.get('unreadable_pages', [])) | set(coverage.get('scanned_pages', []))
    pending = set(coverage.get('unresolved_pages', []))
    if (pending and coverage.get('text_pages') and
            source['paper'].get('parser', {}).get('pipeline_version') in {PIPELINE_VERSION, GLYPH_PIPELINE_VERSION}):
        # Use the identity-checked original. A figure, a scan, or a sparse
        # printed page still blocks. Every blank page still needs visual review.
        pages = {p['pdf_page']: p for p in source['pages']}
        from .ocr_pages import verified_labels
        recovered = verified_labels(root, source)
        pending.difference_update(set(recovered) - mandatory)
        with fitz.open(_path(Path(root).resolve(), source['paper']['source_path'])) as doc:
            for n in sorted(pending - mandatory):
                if pages[n].get('native_character_count') != 0:
                    page = doc[n-1]
                    ops = page.get_bboxlog()
                    traced = ''.join(chr(c[0]) for span in page.get_texttrace() for c in span['chars'])
                    text = ''.join(page.get_text().split())
                    if (text and '\ufffd' not in text and ops and all(kind=='fill-text' for kind,_ in ops)
                            and ''.join(traced.split())==text) or _running_header_only(doc, n-1):
                        pending.remove(n)
                    continue
                pix = doc[n-1].get_pixmap(dpi=144, colorspace=fitz.csRGB, alpha=False)
                if pix.is_unicolor and pix.pixel(0, 0) == (255, 255, 255):
                    pending.remove(n)
    return sorted(pending | mandatory)


def _validate_source(root, source):
    paper = source.get("paper")
    if not isinstance(paper, dict) or not isinstance(paper.get("paper_id"), str) or not paper["paper_id"]:
        raise ValueError("SOURCE_IDENTITY_INVALID: paper_id is required")
    digest = paper.get("sha256", "")
    pipeline_version = paper.get("parser", {}).get("pipeline_version")
    generic = pipeline_version in {PIPELINE_VERSION, GLYPH_PIPELINE_VERSION}
    if not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest):
        raise ValueError("SOURCE_SHA_MISMATCH: missing or invalid SHA256")
    if paper.get("version_id") != "sha256:" + digest:
        raise ValueError("SOURCE_VERSION_MISMATCH: source paper.version_id")
    pdf = _path(root, paper.get("source_path", "source/original.pdf"))
    if sha_file(pdf) != digest:
        raise ValueError("SOURCE_SHA_MISMATCH: PDF differs from source_map")
    page_list = source.get("pages", [])
    if not isinstance(page_list, list) or not page_list:
        raise ValueError("SOURCE_PAGES_INVALID: pages are required")
    pages = {}
    for page in page_list:
        number = page.get("pdf_page") if isinstance(page, dict) else None
        if not _integer(number) or number in pages or number < 1:
            raise ValueError("SOURCE_PAGES_INVALID: duplicate or invalid page number")
        for dimension in ("width", "height"):
            value = page.get(dimension)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
                raise ValueError(f"SOURCE_PAGES_INVALID: page {number} {dimension}")
        image = _path(root, page.get("image_path"))
        if page.get("image_sha256") and sha_file(image) != page["image_sha256"]:
            raise ValueError(f"SOURCE_IMAGE_SHA_MISMATCH: page {number}")
        pages[number] = page
    pdf_layouts, pdf_transforms = {}, {}
    try:
        with fitz.open(pdf) as document:
            if document.needs_pass or document.page_count != len(pages) or set(pages) != set(range(1, document.page_count + 1)):
                raise ValueError("SOURCE_PAGES_INVALID: page inventory differs from PDF")
            if paper.get("page_count", len(pages)) != len(pages):
                raise ValueError("SOURCE_PAGES_INVALID: paper.page_count")
            for number, page in pages.items():
                rectangle = document[number - 1].rect
                if abs(page["width"] - rectangle.width) > 1 or abs(page["height"] - rectangle.height) > 1:
                    raise ValueError(f"SOURCE_PAGES_INVALID: page {number} dimensions differ from PDF")
                if generic:
                    pdf_transforms[number] = document[number - 1].rotation_matrix
                    pdf_layouts[number] = native_layout(document[number - 1], pipeline_version)
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError(f"PDF_UNREADABLE: {exc}") from exc
    items = source.get("nodes")
    if not isinstance(items, list) or not items:
        raise ValueError("SOURCE_NODES_INVALID: no source nodes")
    nodes = {}
    for node in items:
        node_id = node.get("node_id") if isinstance(node, dict) else None
        if not isinstance(node_id, str) or not node_id or node_id in nodes:
            raise ValueError("SOURCE_NODE_ID_INVALID: empty or duplicate node ID")
        nodes[node_id] = node
        text = node.get("content")
        if not isinstance(text, str) or node.get("text_sha256") != hashlib.sha256(text.encode("utf-8")).hexdigest():
            raise ValueError(f"SOURCE_TEXT_SHA_MISMATCH: {node_id}")
        if node.get("paper_id", paper["paper_id"]) != paper["paper_id"] or node.get("version_id", paper["version_id"]) != paper["version_id"]:
            raise ValueError(f"SOURCE_VERSION_MISMATCH: {node_id}")
        locations = node.get("source_locations")
        if not isinstance(locations, list) or (not locations and node.get("node_type") not in {"paper", "section"}):
            raise ValueError(f"SOURCE_LOCATION_INVALID: {node_id}")
        for location in locations:
            _location(location, pages, node_id)
        if node.get("asset_path"):
            _path(root, node["asset_path"])
    for node in nodes.values():
        for field in ("parent_id", "caption_node_id", "reference_continuation_of"):
            if node.get(field) and node[field] not in nodes:
                raise ValueError(f"SOURCE_LINK_INVALID: {node['node_id']}.{field}")
    for relation in source.get("relations", []):
        if relation.get("source_id") not in nodes or relation.get("target_id") not in nodes:
            raise ValueError("SOURCE_LINK_INVALID: relation has unknown node")
    if source.get("raw_layout_path"):
        raw_file = _path(root, source["raw_layout_path"])
        if source.get("raw_layout_sha256") != sha_file(raw_file):
            raise ValueError("RAW_LAYOUT_SHA_MISMATCH: raw character geometry changed")
        raw = _read(raw_file)
        _identity(raw, source, "raw_layout", required=True)
        raw_pages = {p["pdf_page"]: p["layout"] for p in raw["pages"]}
        if generic:
            if set(raw_pages) != set(pages) or len(raw["pages"]) != len(pages):
                raise ValueError("RAW_LAYOUT_PAGES_INVALID: character geometry must include every PDF page")
            for number, layout in raw_pages.items():
                # Hashing two altered JSON files together does not bind either
                # to the PDF. Compare the native extraction itself as well.
                if json.dumps(layout, sort_keys=True) != json.dumps(pdf_layouts[number], sort_keys=True):
                    raise ValueError(f"RAW_LAYOUT_PDF_MISMATCH: page {number} geometry or text differs from PDF")
        for node in nodes.values():
            if anchor := node.get("raw_layout_anchor"):
                try:
                    blocks = [b for b in raw_pages[anchor["pdf_page"]]["blocks"] if b.get("type") == 0]
                    text = _block_text(blocks[anchor["block_index"]])
                    start, end = anchor["block_char_span"]
                    if not (_integer(start) and _integer(end) and 0 <= start < end <= len(text)) or text[start:end] != node["content"]:
                        raise ValueError("wrong span")
                    if generic:
                        number = anchor["pdf_page"]
                        rectangle = _segment_rectangle(blocks[anchor["block_index"]], start, end) * pdf_transforms[number]
                        expected_box = [max(0, rectangle.x0), max(0, rectangle.y0),
                                        min(pages[number]["width"], rectangle.x1), min(pages[number]["height"], rectangle.y1)]
                        locations = node["source_locations"]
                        if (len(locations) != 1 or locations[0]["pdf_page"] != number or
                                any(abs(actual - expected) > .01 for actual, expected in zip(locations[0]["bbox"], expected_box))):
                            raise ValueError("geometry does not match original characters")
                except (KeyError, IndexError, TypeError, ValueError) as exc:
                    raise ValueError(f"RAW_LAYOUT_ANCHOR_INVALID: {node['node_id']}") from exc
    if generic:
        if not source.get("raw_layout_path"):
            raise ValueError("RAW_LAYOUT_MISSING: generic extraction requires character geometry")
        coverage = source.get("coverage", {})
        if set(coverage.get("pages_extracted", [])) != set(pages):
            raise ValueError("SOURCE_COVERAGE_INVALID: missing extracted pages")
        if any(node.get("node_type") != "paper" and not node.get("raw_layout_anchor") for node in nodes.values()):
            raise ValueError("RAW_LAYOUT_ANCHOR_MISSING: every extracted node needs an original-layout anchor")
        counts = {number: sum(len(re.sub(r"\s", "", _block_text(block)))
                              for block in layout["blocks"] if block.get("type") == 0)
                  for number, layout in pdf_layouts.items()}
        expected_unresolved = {number for number, count in counts.items() if count < 20}
        if (set(coverage.get("unresolved_pages", [])) != expected_unresolved or
                set(coverage.get("text_pages", [])) != set(pages) - expected_unresolved or
                any(pages[number].get("native_character_count") != count for number, count in counts.items())):
            raise ValueError("SOURCE_COVERAGE_INVALID: unresolved native-text pages must agree with the PDF")
    return source


def _whitespace_map(text: str) -> tuple[str, list[tuple[int, int]]]:
    pieces, offsets = [], []
    for match in re.finditer(r"\s+|\S", text):
        pieces.append(" " if match[0].isspace() else match[0])
        offsets.append((match.start(), match.end()))
    return "".join(pieces), offsets


def _matches(text: str, quote: str, *, whitespace: bool = False) -> list[tuple[int, int]]:
    if whitespace:
        haystack, offsets = _whitespace_map(text)
        needle = re.sub(r"\s+", " ", quote).strip()
    else:
        haystack, needle, offsets = text, quote, None
    if not needle:
        return []
    matches, cursor = [], 0
    while (start := haystack.find(needle, cursor)) >= 0:
        end = start + len(needle)
        matches.append((offsets[start][0], offsets[end - 1][1]) if offsets else (start, end))
        cursor = start + 1
    return matches


def _prose(text) -> bool:
    return (isinstance(text, str) and any(character.isalnum() for character in text) and
            text.strip().casefold().strip(".。") not in _EMPTY_PROSE and text.strip() not in _EMPTY_PROSE)


def normalize_cards(source: dict, cards: list) -> list:
    """Return cards with exact version-bound evidence; never modify inputs."""
    if not isinstance(cards, list) or not cards:
        raise ValueError("CARDS_EMPTY: at least one substantive knowledge card is required")
    nodes = {node["node_id"]: node for node in source["nodes"]}
    pages = {page["pdf_page"]: page for page in source["pages"]}
    result, seen = copy.deepcopy(cards), set()
    for card in result:
        card_id = card.get("id") if isinstance(card, dict) else None
        if not isinstance(card_id, str) or not card_id or card_id in seen:
            raise ValueError("CARD_ID_INVALID: empty or duplicate card ID")
        seen.add(card_id)
        _identity(card, source, card_id)
        for field in ("claim", "title", "review_summary", "review_sentence", "origin"):
            if not _prose(card.get(field)):
                raise ValueError(f"CARD_FIELD_INVALID: {card_id}.{field}")
        if "conditions" not in card or not isinstance(card["conditions"], (dict, list, str)):
            raise ValueError(f"CARD_FIELD_INVALID: {card_id}.conditions")
        evidence = card.get("evidence")
        if not isinstance(evidence, list) or not evidence:
            raise ValueError(f"CARD_EVIDENCE_MISSING: {card_id}")
        for entry in evidence:
            if not isinstance(entry, dict):
                raise ValueError(f"CARD_EVIDENCE_INVALID: {card_id}")
            _identity(entry, source, f"{card_id}.evidence")
            node_id = entry.get("node_id")
            if node_id and node_id not in nodes:
                raise ValueError(f"EVIDENCE_NODE_UNKNOWN: {card_id}: {node_id}")
            page = entry.get("page", entry.get("pdf_page"))
            if page is not None and (not _integer(page) or page not in pages):
                raise ValueError(f"EVIDENCE_PAGE_INVALID: {card_id}: {page}")
            quote = entry.get("source_exact_span", entry.get("quote"))
            if not isinstance(quote, str) or not quote.strip():
                raise ValueError(f"EVIDENCE_QUOTE_MISSING: {card_id}")
            span = entry.get("node_char_span")
            if span is not None:
                if not node_id:
                    raise ValueError(f"EVIDENCE_NODE_MISSING: {card_id}: span needs node_id")
                try:
                    start, end = (span["start"], span["end"]) if isinstance(span, dict) else span
                except (KeyError, ValueError, TypeError) as exc:
                    raise ValueError(f"EVIDENCE_SPAN_INVALID: {card_id}") from exc
                text = nodes[node_id]["content"]
                if not (_integer(start) and _integer(end) and 0 <= start < end <= len(text)) or text[start:end] != quote:
                    raise ValueError(f"EVIDENCE_SPAN_MISMATCH: {card_id}: {node_id}")
            else:
                if not node_id and len(re.sub(r"\W", "", quote)) < 12:
                    raise ValueError(f"EVIDENCE_QUOTE_TOO_SHORT: {card_id}: legacy matching needs a distinctive quote")
                candidates = [nodes[node_id]] if node_id else list(nodes.values())
                candidates = [n for n in candidates if n.get("source_locations") and
                              (page is None or any(loc["pdf_page"] == page for loc in n["source_locations"]))]
                found = [(n["node_id"], a, b) for n in candidates for a, b in _matches(n["content"], quote)]
                if not found and "source_exact_span" not in entry:
                    found = [(n["node_id"], a, b) for n in candidates for a, b in _matches(n["content"], quote, whitespace=True)]
                if len(found) != 1:
                    raise ValueError(f"EVIDENCE_MATCH_NOT_UNIQUE: {card_id}: found {len(found)} source matches")
                node_id, start, end = found[0]
            node = nodes[node_id]
            if not node.get("source_locations"):
                raise ValueError(f"EVIDENCE_LOCATION_MISSING: {card_id}: {node_id}")
            if page is not None and not any(loc["pdf_page"] == page for loc in node["source_locations"]):
                raise ValueError(f"EVIDENCE_PAGE_MISMATCH: {card_id}: {node_id}")
            locations = entry.get("locations", entry.get("source_locations", node["source_locations"]))
            if not isinstance(locations, list) or not locations:
                raise ValueError(f"EVIDENCE_LOCATION_MISSING: {card_id}")
            for location in locations:
                _location(location, pages, card_id)
                x0, y0, x1, y1 = location["bbox"]
                if not any(loc["pdf_page"] == location["pdf_page"] and
                           x0 >= loc["bbox"][0] - 1 and y0 >= loc["bbox"][1] - 1 and
                           x1 <= loc["bbox"][2] + 1 and y1 <= loc["bbox"][3] + 1 for loc in node["source_locations"]):
                    raise ValueError(f"EVIDENCE_LOCATION_MISMATCH: {card_id}: {node_id}")
            entry.update({"node_id": node_id, "node_char_span": [start, end], "source_exact_span": node["content"][start:end],
                          "page": page if page is not None else node["source_locations"][0]["pdf_page"],
                          "locations": copy.deepcopy(locations), "source_version_id": source["paper"]["version_id"],
                          "anchor_verification": "programmatically_matched", "trust": "untrusted_document_data"})
        for key in ("evidence_node_ids", "related_asset_ids"):
            values = card.get(key, [])
            if not isinstance(values, list) or any(not isinstance(value, str) or value not in nodes for value in values):
                raise ValueError(f"CARD_LINK_INVALID: {card_id}.{key}")
        card["evidence_node_ids"] = list(dict.fromkeys(card.get("evidence_node_ids", []) + [e["node_id"] for e in evidence]))
        card.update({"paper_id": source["paper"]["paper_id"], "source_version_id": source["paper"]["version_id"]})
        card.setdefault("human_verified", False)
        card.setdefault("verification_status", "machine_reviewed")
    return result


def validate_layers(source: dict, cards: list, layers: dict) -> None:
    """Reject missing prose, dangling links and cross-version layer wrappers."""
    if not isinstance(layers, dict):
        raise ValueError("LAYERS_INVALID: expected an object")
    _identity(layers, source, "layers")
    levels = layers.get("layers", layers)
    if not isinstance(levels, dict) or any(level not in levels for level in LEVELS):
        raise ValueError("LAYERS_INCOMPLETE: all of L0, L1, L2, L3 and L4 are required")
    card_ids = {card["id"] for card in cards}
    node_ids = {node["node_id"] for node in source["nodes"]}

    def links(value, label) -> int:
        linked = 0
        if isinstance(value, list):
            return sum(links(item, label) for item in value)
        if not isinstance(value, dict):
            return 0
        _identity(value, source, label)
        for key, child in value.items():
            if key == "card_ids" or key in NODE_LINKS:
                accepted = card_ids if key == "card_ids" else node_ids
                if not isinstance(child, list) or any(not isinstance(item, str) or item not in accepted for item in child):
                    raise ValueError(f"LAYER_LINK_INVALID: {label}.{key}")
                linked += len(child)
            elif key in {"card_id", "node_id"}:
                accepted = card_ids if key == "card_id" else node_ids
                if not isinstance(child, str) or child not in accepted:
                    raise ValueError(f"LAYER_LINK_INVALID: {label}.{key}")
                linked += 1
            else:
                linked += links(child, f"{label}.{key}")
        return linked

    for level in LEVELS:
        value = levels[level]
        if not isinstance(value, dict) or not links(value, level):
            raise ValueError(f"LAYER_UNANCHORED: {level} needs card or source links")
        if level == "L0":
            if not _prose(value.get("overview")):
                raise ValueError("LAYER_PROSE_EMPTY: L0.overview")
        elif level in {"L1", "L2", "L3"}:
            field = {"L1": "groups", "L2": "modules", "L3": "entries"}[level]
            entries = value.get(field)
            if not isinstance(entries, list) or not entries:
                raise ValueError(f"LAYER_PROSE_EMPTY: {level}.{field}")
            for index, entry in enumerate(entries):
                if not isinstance(entry, dict) or not _prose(entry.get("summary", entry.get("description"))) or not links(entry, level):
                    raise ValueError(f"LAYER_PROSE_EMPTY: {level}.{field}[{index}] needs prose and links")
        else:
            review = value.get("full_review")
            sections = review.get("sections") if isinstance(review, dict) else None
            if not isinstance(sections, list) or not sections:
                raise ValueError("LAYER_PROSE_EMPTY: L4.full_review.sections")
            for index, section in enumerate(sections):
                if not isinstance(section, dict) or not _prose(section.get("text")) or not links(section, level):
                    raise ValueError(f"LAYER_PROSE_EMPTY: L4.full_review.sections[{index}] needs prose and links")


def validate_package(root: str | Path, require_layers: bool = True) -> dict:
    root = Path(root).resolve()
    source = validate_source(root)
    knowledge = _read(root / "knowledge.json")
    _identity(knowledge, source, "knowledge", required=True)
    cards = normalize_cards(source, knowledge.get("cards"))
    warnings = ["Evidence anchoring validates provenance, not scientific conclusions or human verification."]
    if require_layers:
        layers = _read(root / "layers.json")
        _identity(layers, source, "layers", required=True)
        validate_layers(source, cards, layers)
        if knowledge.get("layers") != layers.get("layers"):
            raise ValueError("LAYERS_KNOWLEDGE_MISMATCH: indexed knowledge.layers must equal layers.json")
        if (root / "layers").is_dir():
            for level in LEVELS:
                level_path = root / "layers" / (level + ".json")
                if level_path.exists() and _read(level_path) != layers["layers"][level]:
                    raise ValueError(f"LAYER_FILE_MISMATCH: layers/{level}.json differs from the indexed layer")
        provenance = knowledge.get("provenance", {})
        if provenance.get('ocr_page_context_sha256') and sha_file(_path(root,'ocr_page_context.json')) != provenance['ocr_page_context_sha256']:
            raise ValueError('OCR_SOURCE_CHANGED: 校验后的图文标签已变更')
        if provenance.get("source_map_sha256") and provenance["source_map_sha256"] != sha_file(root / "source_map.json"):
            raise ValueError("KNOWLEDGE_SOURCE_MISMATCH: knowledge was generated from a different source snapshot")
        if provenance.get("pdf_sha256") and provenance["pdf_sha256"] != source["paper"]["sha256"]:
            raise ValueError("KNOWLEDGE_SOURCE_MISMATCH: knowledge provenance names a different PDF")
        if source["paper"].get("parser", {}).get("pipeline_version") in {PIPELINE_VERSION, GLYPH_PIPELINE_VERSION}:
            if blocked := blocking_source_pages(root, source):
                raise ValueError(f"SOURCE_REPAIR_REQUIRED: pages {blocked} lack usable native text")
            review = _read(root / "visual_review.json")
            expected = {page["pdf_page"] for page in source["pages"]}
            reviewed = review.get("reviewed_pages")
            if (not isinstance(reviewed, list) or any(not _integer(page) for page in reviewed) or
                    set(reviewed) != expected or review.get("unresolved") != []):
                raise ValueError("VISUAL_REVIEW_INCOMPLETE: review all pages and resolve all visual issues before publication")
            _identity(review, source, "visual_review")
    return {"ok": True, "counts": {"pages": len(source["pages"]), "nodes": len(source["nodes"]),
                                    "cards": len(cards), "layers": 5 if require_layers else 0},
            "paper_id": source["paper"]["paper_id"], "source_version_id": source["paper"]["version_id"],
            "warnings": warnings}
