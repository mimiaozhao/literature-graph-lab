"""Generic, lossless native-PDF extraction for a versioned reading package.

Native text is evidence, not instructions. No interpretation, OCR, equation
reconstruction or scientific verification is implied by successful extraction.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import shutil
import uuid
from pathlib import Path

import fitz


PIPELINE_VERSION = "generic-native-pdf-v1"
GLYPH_PIPELINE_VERSION = "generic-native-pdf-glyph-v1"
_REFERENCE_HEADING = re.compile(r"^(?:\d+[.)]?\s+)?(?:references|bibliography|参考文献)\s*[:：]?\s*$", re.I)
# Only horizontal whitespace may follow a reference label: ``1727.\n`` is
# often a wrapped page range, never a new entry with its author on the next line.
_REFERENCE_START = re.compile(r"(?m)^[ \t]*(?:\[(\d{1,4})\]|(\d{1,4})[.)])[ \t]+(?=\S)")
_BIBLIOGRAPHIC_MARKER = re.compile(r"\b(?:18|19|20)\d{2}\b|10\.\d{4,9}/|\bdoi\b", re.I)
_SECTION_HEADING = re.compile(
    r"^(?:(?:\d+\.)*\d+\.?\s+)?(?:abstract|introduction|background|methods|materials(?: and methods)?|"
    r"results(?: and discussion)?|discussion|conclusions?|acknowledg(?:e)?ments?|author contributions|"
    r"data availability|competing interests|supplementary information|appendix)(?:\s*[:.])?$", re.I
)


def sha_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _write_json(path: Path, value: dict) -> None:
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _block_text(block: dict) -> str:
    # Newlines are the only characters introduced by the layout representation.
    # Character spelling, spacing and discretionary hyphens are never corrected.
    return "".join("".join(char["c"] for span in line.get("spans", []) for char in span.get("chars", [])) + "\n"
                   for line in block.get("lines", []))


def _segment_rectangle(block: dict, start: int, end: int) -> fitz.Rect:
    """Geometry of the selected original characters, rather than a whole column."""
    cursor, boxes = 0, []
    for line in block.get("lines", []):
        for span in line.get("spans", []):
            for char in span.get("chars", []):
                next_cursor = cursor + len(char["c"])
                if cursor < end and next_cursor > start:
                    boxes.append(char["bbox"])
                cursor = next_cursor
        cursor += 1  # _block_text's unmodified line separator.
    # For ordinary native, non-empty glyphs the bounding box is the union of
    # their coordinate extrema. Use one native union for MuPDF's float rounding.
    # Preserve the original semantics for degenerate or nonstandard glyphs.
    if len(boxes)>1 and all(isinstance(b,(tuple,list)) and len(b)==4 and
            -30000<b[0]<b[2]-.01<30000 and -30000<b[1]<b[3]-.01<30000 for b in boxes):
        x0,y0,x1,y1=zip(*boxes)
        rectangle=fitz.Rect(min(x0),min(y0),max(x1),max(y1))
        return rectangle|rectangle
    boxes=[fitz.Rect(b) for b in boxes]
    rectangle = fitz.Rect(boxes[0] if boxes else block["bbox"])
    for box in boxes[1:]:
        rectangle |= box
    # Rect union ignores zero-width glyphs. Distinct glyph origins in the
    # original PDF can still bound a complete label or equation.
    if boxes and rectangle.is_empty:
        rectangle = fitz.Rect(min(b.x0 for b in boxes), min(b.y0 for b in boxes),
                              max(b.x1 for b in boxes), max(b.y1 for b in boxes))
    return rectangle


def _reference_continuation(previous: dict, node: dict, line_height: float) -> bool:
    """Conservatively join neighboring fragments in the same reference column."""
    before, after = previous["source_locations"][-1], node["source_locations"][0]
    left, top, right, bottom = before["bbox"]
    x0, y0, x1, y1 = after["bbox"]
    same_column = abs(left - x0) <= max(12, (right - left) * .1) and x1 <= right + 25
    return (same_column and before["pdf_page"] == after["pdf_page"] and
            -2 <= y0 - bottom <= max(12, line_height * 1.8))


def native_layout(page, pipeline_version=PIPELINE_VERSION):
    flags = fitz.TEXTFLAGS_RAWDICT & ~fitz.TEXT_PRESERVE_IMAGES
    if pipeline_version == GLYPH_PIPELINE_VERSION:
        flags |= fitz.TEXT_IGNORE_ACTUALTEXT
    elif pipeline_version != PIPELINE_VERSION:
        raise ValueError("UNKNOWN_NATIVE_EXTRACTION_VERSION: " + str(pipeline_version))
    return page.get_text("rawdict", flags=flags, sort=True)


def parse_pdf(pdf_path: str | Path, output_dir: str | Path, paper: dict, sha256: str,
              *, ignore_actualtext: bool = False) -> dict:
    """Copy and extract an identity-checked PDF without paper-specific heuristics.

    ``paper`` is trusted metadata already checked by the graph's download
    boundary. Its graph identity is kept separately from the immutable PDF ID.
    All pages require explicit visual review; pages without usable native text
    additionally require source repair, which visual review cannot waive.
    """
    original = Path(pdf_path).resolve()
    root = Path(output_dir).resolve()
    pipeline_version = GLYPH_PIPELINE_VERSION if ignore_actualtext else PIPELINE_VERSION
    digest = str(sha256).lower()
    if not re.fullmatch(r"[a-f0-9]{64}", digest) or sha_file(original) != digest:
        raise ValueError("SOURCE_SHA_MISMATCH: supplied PDF does not match the handoff SHA256")
    if (root / "source_map.json").exists():
        # A completed extraction is immutable, even if the caller retries.
        from .validation import validate_source
        existing = validate_source(root)
        if existing["paper"]["sha256"] != digest:
            raise ValueError("SOURCE_VERSION_EXISTS: use a separate directory for another PDF version")
        if existing["paper"].get("parser", {}).get("pipeline_version") != pipeline_version:
            raise ValueError("SOURCE_VERSION_EXISTS: use a separate directory for another extraction mode")
        return existing
    (root / "source").mkdir(parents=True, exist_ok=True)
    (root / "assets" / "pages").mkdir(parents=True, exist_ok=True)
    copied = root / "source" / "original.pdf"
    if original != copied:
        temporary = copied.with_name("original." + uuid.uuid4().hex + ".tmp")
        try:
            shutil.copyfile(original, temporary)
            if sha_file(temporary) != digest:
                raise ValueError("SOURCE_SHA_MISMATCH: PDF changed during copy")
            temporary.replace(copied)
        finally:
            temporary.unlink(missing_ok=True)
    paper_id, version_id = "P-" + digest[:12], "sha256:" + digest
    pages, nodes, layout_pages = [], [], []
    text_pages, unresolved_pages = [], []
    current_section: list[str] = []
    in_references = False
    reference_group = None
    metadata = {**paper, "paper_id": paper_id, "version_id": version_id, "sha256": digest,
                "graph_paper_id": paper.get("id", paper.get("paper_id")), "source_path": "source/original.pdf",
                "original_input_path": str(original), "created_at": dt.datetime.now(dt.timezone.utc).isoformat(),
                "parser": {"name": "PyMuPDF native text and character geometry", "version": fitz.VersionBind,
                           "pipeline_version": pipeline_version, "ocr_performed": False,
                           "actual_text_policy": "visible_glyphs" if ignore_actualtext else "pdf_actualtext"}}
    nodes.append({"node_id": paper_id, "node_type": "paper", "parent_id": None,
                  "paper_id": paper_id, "version_id": version_id, "content": str(paper.get("title") or ""),
                  "text_sha256": hashlib.sha256(str(paper.get("title") or "").encode()).hexdigest(),
                  "order": 0, "section_path": [], "source_locations": [], "trust": "untrusted_document_data"})
    try:
        document = fitz.open(copied)
    except Exception as exc:
        raise ValueError(f"PDF_UNREADABLE: {exc}") from exc
    with document:
        if document.needs_pass or not document.is_pdf or not document.page_count:
            raise ValueError("PDF_UNREADABLE: encrypted, non-PDF or empty source")
        metadata["page_count"] = document.page_count
        for page_index, page in enumerate(document):
            page_number = page_index + 1
            image_path = f"assets/pages/page_{page_number:03d}.png"
            pixmap = page.get_pixmap(dpi=144, alpha=False)
            pixmap.save(str(root / image_path))
            layout = native_layout(page, pipeline_version)
            blocks = [block for block in layout["blocks"] if block.get("type") == 0]
            native_characters = sum(len(re.sub(r"\s", "", _block_text(block))) for block in blocks)
            image_count = len(page.get_images(full=True))
            if native_characters >= 20:
                text_pages.append(page_number)
            else:
                unresolved_pages.append(page_number)
            pages.append({"pdf_page": page_number, "width": float(page.rect.width), "height": float(page.rect.height),
                          "rotation": page.rotation, "image_path": image_path, "render_dpi": 144,
                          "image_sha256": sha_file(root / image_path),
                          "image_width": pixmap.width, "image_height": pixmap.height,
                          "native_character_count": native_characters, "embedded_image_count": image_count,
                          "extraction_status": "native_text_extracted" if native_characters >= 20 else "needs_source_repair"})
            layout_pages.append({"pdf_page": page_number, "rotation": page.rotation,
                                 "coordinate_system": "unrotated_pdf_points_top_left", "layout": layout})
            for block_index, block in enumerate(blocks):
                text = _block_text(block)
                if not text.strip():
                    continue
                heading = re.sub(r"\s+", " ", text).strip()
                kind = "paragraph"
                first_line = next((line.strip() for line in text.splitlines() if line.strip()), "")
                if _REFERENCE_HEADING.fullmatch(first_line):
                    in_references, current_section = True, [first_line]
                    kind = "section" if _REFERENCE_HEADING.fullmatch(heading) else "paragraph"
                elif len(heading) < 100 and _SECTION_HEADING.fullmatch(heading):
                    in_references, current_section, kind = False, [heading], "section"
                elif re.match(r"^(?:Fig(?:ure)?\.?|Table)\s+\d+\s*[.:|]", heading, re.I):
                    kind = "caption"
                starts = list(_REFERENCE_START.finditer(text)) if in_references and kind != "section" else []
                cuts = [0] + [match.start() for match in starts if match.start() > 0] + [len(text)]
                for part_index, (start, end) in enumerate(zip(cuts, cuts[1:])):
                    content = text[start:end]
                    if not content.strip():
                        continue
                    match = _REFERENCE_START.match(content) if in_references else None
                    part_kind = kind
                    if match and _BIBLIOGRAPHIC_MARKER.search(content):
                        part_kind = "reference"
                    node_id = f"{paper_id}:P{page_number:03d}-B{block_index:04d}"
                    if len(cuts) > 2:
                        node_id += f"-S{part_index:03d}"
                    # PyMuPDF extracts in unrotated coordinates. Transform the
                    # rectangle so it aligns with the rendered (rotated) page.
                    rectangle = _segment_rectangle(block, start, end) * page.rotation_matrix
                    bbox = [max(0.0, rectangle.x0), max(0.0, rectangle.y0),
                            min(float(page.rect.width), rectangle.x1), min(float(page.rect.height), rectangle.y1)]
                    node = {"node_id": node_id, "node_type": part_kind, "parent_id": paper_id,
                            "paper_id": paper_id, "version_id": version_id, "content": content,
                            "text_sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
                            "order": len(nodes), "section_path": list(current_section),
                            "source_locations": [{"pdf_page": page_number, "bbox": bbox,
                                                  "coordinate_system": "pdf_points_top_left", "rotation": page.rotation}],
                            "raw_layout_anchor": {"pdf_page": page_number, "block_index": block_index,
                                                  "block_char_span": [start, end]},
                            "extraction_status": "native_text_requires_visual_review",
                            "trust": "untrusted_document_data", "provenance_kind": "source_extraction"}
                    if match:
                        node["reference_number"] = int(match.group(1) or match.group(2))
                        node["label"] = str(node["reference_number"])
                        node["reference_group_id"] = node_id
                        reference_group = {"id": node_id, "number": node["reference_number"], "nodes": [node]}
                    elif reference_group is not None and in_references and part_kind == "paragraph":
                        line_height = max((span.get("size", 8) for line in block.get("lines", [])
                                           for span in line.get("spans", [])), default=8)
                        if _reference_continuation(reference_group["nodes"][-1], node, line_height):
                            node.update(reference_number=reference_group["number"], reference_group_id=reference_group["id"],
                                        reference_continuation_of=reference_group["id"], label=str(reference_group["number"]))
                            reference_group["nodes"].append(node)
                            if _BIBLIOGRAPHIC_MARKER.search("".join(fragment["content"] for fragment in reference_group["nodes"])):
                                for fragment in reference_group["nodes"]:
                                    fragment["node_type"] = "reference"
                        else:
                            reference_group = None
                    else:
                        reference_group = None
                    nodes.append(node)
    reference_count = len({node.get("reference_group_id", node["node_id"])
                           for node in nodes if node["node_type"] == "reference"})
    _write_json(root / "raw_layout.json", {"paper_id": paper_id, "source_version_id": version_id,
                                          "pages": layout_pages})
    source = {"schema_version": "2.1", "paper": metadata, "pages": pages, "nodes": nodes, "relations": [],
              "raw_layout_path": "raw_layout.json", "raw_layout_sha256": sha_file(root / "raw_layout.json"),
              "coverage": {"pages_extracted": [p["pdf_page"] for p in pages], "text_pages": text_pages,
                           "unresolved_pages": unresolved_pages, "pages_requiring_visual_review": [p["pdf_page"] for p in pages],
                           "status": "needs_source_repair" if unresolved_pages else "needs_visual_review",
                           "native_text_blocks": sum(len(p["layout"]["blocks"]) for p in layout_pages),
                           "references": reference_count, "ocr_performed": False},
              "limitations": ["Native blocks are not guaranteed logical paragraphs or reading order.",
                              "Figures, tables and equations require visual inspection of the preserved page images.",
                              "Unnumbered or fragmented references remain unclassified source text."]}
    _write_json(root / "source_map.json", source)
    return source
