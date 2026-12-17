"""Read-only card enumeration without changing the indexed retrieval implementation."""
from __future__ import annotations

import contextlib
from pathlib import Path
import sqlite3

from . import rag_engine
from .trace_reader import check_source_index


def cards(root, card_ids=None, offset=0, limit=50):
    if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 200:
        raise ValueError("INVALID_PARAMETERS: offset must be nonnegative and limit an integer in 1..200")
    if card_ids is not None and (not isinstance(card_ids, list) or len(card_ids) > 200
                                or any(not isinstance(item, str) or not item.strip() for item in card_ids)):
        raise ValueError("INVALID_PARAMETERS: card_ids must be a list of at most 200 nonempty identifiers")
    root = Path(root).resolve()
    path = root / "index/rag.sqlite3"
    if not path.is_file():
        raise ValueError("INDEX_NOT_FOUND: build the reading index before enumerating cards")
    # This operation imports no model runtime, changes no index, and writes no audit/cache.
    with contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        manifest = check_source_index(root, db)
        source, knowledge = rag_engine.load_inputs(root)
        all_cards = knowledge.get("cards", [])
        by_id = {item["id"]: item for item in all_cards}
        requested = list(dict.fromkeys(card_ids)) if card_ids is not None else None
        selected = all_cards if requested is None else [by_id[key] for key in requested if key in by_id]
        total = len(selected)
        return {
            "paper": source["paper"],
            "metadata": {**source["paper"], **knowledge.get("metadata", {})},
            "knowledge_metadata": knowledge.get("metadata", {}),
            "cards": selected[offset:offset + limit],
            "total": total, "offset": offset, "limit": limit,
            "next_offset": offset + limit if offset + limit < total else None,
            "missing_card_ids": [] if requested is None else [key for key in requested if key not in by_id],
            "fingerprint": manifest["fingerprint"],
            "source_map_sha256": manifest["inputs"]["source_map_sha256"],
            "knowledge_sha256": manifest["inputs"]["knowledge_sha256"],
        }
