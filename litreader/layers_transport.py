"""Select layer source links by frozen integer references, then restore exact IDs.

The published stage contract and scientific validator stay unchanged. No source
ID is guessed or repaired. Integer references avoid Structured Outputs enum-size
and regex-engine limits for long papers with thousands of source nodes.
"""
from __future__ import annotations

import copy
import json


def prepare_layers(bundle, schema):
    source = bundle.get("source_content")
    cards = bundle.get("validated_cards")
    if not isinstance(source, dict) or not isinstance(source.get("nodes"), list):
        raise ValueError("LAYER_SOURCE_REQUIRED")
    if not isinstance(cards, list):
        raise ValueError("LAYER_VALIDATED_CARDS_REQUIRED")
    model = copy.deepcopy(bundle)
    node_map, by_id = {}, {}
    for node in model["source_content"]["nodes"]:
        if not isinstance(node, dict) or not isinstance(node.get("node_id"), str):
            continue
        node_id = node["node_id"]
        if node_id not in by_id:
            ref = len(node_map) + 1
            by_id[node_id] = ref
            node_map[ref] = node_id
        node["wire_node_ref"] = by_id[node_id]
    card_ids = sorted({card["id"] for card in cards
                       if isinstance(card, dict) and isinstance(card.get("id"), str)})
    if not node_map or not card_ids:
        raise ValueError("LAYER_FROZEN_LINKS_EMPTY")
    # The compact stage schema deliberately shares strings-array objects for
    # card_ids and node_ids. Detach JSON aliases before changing either field.
    wire = json.loads(json.dumps(schema))
    wire.setdefault("$defs", {})["layer_validated_card_id"] = {"type": "string", "enum": card_ids}

    def bind(value):
        if isinstance(value, list):
            for entry in value:
                bind(entry)
        elif isinstance(value, dict):
            properties = value.get("properties", {})
            if "node_ids" in properties:
                field = properties.pop("node_ids")
                field["items"] = {"type": "integer", "minimum": 1, "maximum": len(node_map)}
                properties["node_refs"] = field
                if "required" in value:
                    value["required"] = ["node_refs" if name == "node_ids" else name for name in value["required"]]
            if "card_ids" in properties:
                properties["card_ids"]["items"] = {"$ref": "#/$defs/layer_validated_card_id"}
            for child in value.values():
                bind(child)

    bind(wire)
    model["output_schema"] = wire
    model["layer_link_transport"] = {"version": "frozen-layer-node-refs-1", "node_count": len(node_map),
        "card_count": len(card_ids), "instruction": "Return node_refs arrays of integer wire_node_ref values selected from the supporting original source nodes. Do not type node_ids or truncated identifiers. The application restores each selected complete source-node ID exactly, then runs the unchanged layer validator. card_ids must be exact validated card IDs permitted by the schema. Empty node_refs is allowed when the relevant card_ids already provide substantive evidence; never select an unrelated permitted reference merely to pass validation."}
    return model, wire, node_map


def restore_layers(value, node_map):
    result = copy.deepcopy(value)

    def restore(item):
        if isinstance(item, list):
            for child in item:
                restore(child)
        elif isinstance(item, dict):
            if "node_ids" in item:
                raise ValueError("LAYER_NODE_REFERENCE_REQUIRED: use node_refs in wire output")
            if "node_refs" in item:
                refs = item.pop("node_refs")
                if not isinstance(refs, list) or any(type(ref) is not int or ref not in node_map for ref in refs):
                    raise ValueError("LAYER_NODE_REFERENCE_UNKNOWN")
                item["node_ids"] = [node_map[ref] for ref in refs]
            for child in item.values():
                restore(child)

    restore(result)
    return result
