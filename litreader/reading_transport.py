"""Let the model select source nodes; restore their immutable exact quotations.

This changes only wire representation, not the reading evidence contract. The
existing source/span/page validator still validates every restored citation.
"""
from __future__ import annotations
import copy
import json


def compact_long_source(model):
    """Keep every source text, page, section and wire reference for long PDFs."""
    source = model['source_content']
    if len(json.dumps(source['nodes'], ensure_ascii=False).encode('utf-8')) < 600_000:
        return model
    sections, rows = {}, []
    for node in source['nodes']:
        section = tuple(node.get('section_path') or [])
        sections.setdefault(section, len(sections))
        pages = list(dict.fromkeys(loc['pdf_page'] for loc in node.get('source_locations') or []))
        rows.append([node.get('wire_node_ref'), pages, node.get('node_type'), sections[section], node.get('content')])
    compact = {**source, 'nodes':rows, 'section_paths':list(sections),
               'node_columns':['wire_node_ref','pdf_pages','node_type','section_path_index','original_content']}
    return {**model, 'source_content':compact}


def prepare_cards(bundle, schema):
    source = bundle.get("source_content")
    if not isinstance(source, dict) or not isinstance(source.get("nodes"), list):
        raise ValueError("READING_SOURCE_REQUIRED")
    model_bundle = copy.deepcopy(bundle)
    node_map = {}
    for node in model_bundle["source_content"]["nodes"]:
        if not isinstance(node.get("content"), str) or not node["content"]:
            continue
        locations = node.get("source_locations") or []
        if not locations or not isinstance(locations[0].get("pdf_page"), int):
            continue
        ref = len(node_map) + 1
        node["wire_node_ref"] = ref
        node_map[ref] = {"node_id": node["node_id"], "content": node["content"],
                         "page": locations[0]["pdf_page"]}
    if not node_map:
        raise ValueError("READING_SOURCE_EMPTY")
    wire = copy.deepcopy(schema)
    cards = wire["properties"]["cards"]
    pages = len(bundle.get("page_images", []))
    minimum = 8 if pages >= 9 else 6 if pages >= 5 else 1
    cards["minItems"] = max(cards.get("minItems", 1), minimum)
    cards["items"]["properties"]["evidence"]["items"] = {
        "type": "object", "properties": {"node_ref": {"type": "integer", "minimum": 1, "maximum": len(node_map)}},
        "required": ["node_ref"], "additionalProperties": False,
    }
    model_bundle["output_schema"] = wire
    model_bundle["reading_evidence_transport"] = {
        "mode": "whole_original_node", "minimum_cards": cards["minItems"],
        "instruction": "Select wire_node_ref from the original node that actually supports each claim. The application copies that entire original node, exact character span and PDF page; no scientific claim or node choice is inferred by the application."
    }
    return model_bundle, wire, node_map


def restore_cards(value, node_map):
    result = copy.deepcopy(value)
    for card in result.get("cards", []):
        restored = []
        for entry in card.get("evidence", []):
            if not isinstance(entry, dict) or set(entry) != {"node_ref"}:
                raise ValueError("READING_NODE_REFERENCE_INVALID")
            ref = entry["node_ref"]
            if type(ref) is not int or ref not in node_map:
                raise ValueError("READING_NODE_REFERENCE_UNKNOWN")
            node = node_map[ref]
            restored.append({"node_id": node["node_id"], "node_char_span": [0, len(node["content"])],
                             "source_exact_span": node["content"], "page": node["page"]})
        card["evidence"] = restored
    return result


def validate_coverage(value, page_count):
    if page_count < 5:
        return
    cards = value.get("cards", [])
    pages = {entry.get("page") for card in cards for entry in card.get("evidence", [])
             if type(entry.get("page")) is int}
    minimum = 8 if page_count >= 9 else 6
    if len(cards) < minimum or len(pages) < 3 or max(pages or {0}) < page_count // 2:
        raise ValueError("READING_COVERAGE_INCOMPLETE: cover the actual methods, validation, results and limitations across the complete paper with substantive, nonduplicated cards and supporting source nodes; abstract-only coverage is insufficient")
