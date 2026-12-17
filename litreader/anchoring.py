"""Align proposed quotations mechanically, without changing scientific prose."""
from __future__ import annotations

import copy
import json
from pathlib import Path

from litreading.validation import _matches, _whitespace_map


_LIGATURES = {"ﬀ": "ff", "ﬁ": "fi", "ﬂ": "fl", "ﬃ": "ffi", "ﬄ": "ffl", "ﬅ": "st", "ﬆ": "st"}


def _pdf_type_map(text):
    """Map only Latin print ligatures and discretionary soft hyphen wraps.

    This is not Unicode/NFKC or fuzzy matching: mathematical symbols, digits,
    ordinary hyphens, punctuation and the source bytes remain unchanged.
    """
    chars, positions, index = [], [], 0
    latin = lambda c: c in _LIGATURES or (c.isascii() and c.isalpha())
    while index < len(text):
        char = text[index]
        if char == "\u00ad" and index and latin(text[index - 1]):
            end = index + 1
            while end < len(text) and text[end] in "\r\n \t":
                end += 1
            skipped = text[index + 1:end]
            if end < len(text) and latin(text[end]) and (not skipped or "\n" in skipped or "\r" in skipped):
                index = end
                continue
        for expanded in _LIGATURES.get(char, char):
            chars.append(expanded)
            positions.append((index, index + 1))
        index += 1
    normalized, compact = _whitespace_map("".join(chars))
    return normalized, [(positions[start][0], positions[end - 1][1]) for start, end in compact]


def _pdf_type_matches(text, quote):
    haystack, offsets = _pdf_type_map(text)
    needle, _ = _pdf_type_map(quote)
    needle = needle.strip()
    if not needle:
        return []
    matches, cursor = [], 0
    while (start := haystack.find(needle, cursor)) >= 0:
        end = start + len(needle)
        # Never match just one of the expanded letters in a source ligature.
        begins_inside = start > 0 and offsets[start - 1] == offsets[start]
        ends_inside = end < len(offsets) and offsets[end - 1] == offsets[end]
        if not begins_inside and not ends_inside:
            matches.append((offsets[start][0], offsets[end - 1][1]))
        cursor = start + 1
    return matches


def align_card_quotes(bundle, result):
    """Repair offsets only for a unique quotation in the already selected node.

    The published quotation is always the exact original character slice.
    Unknown, ambiguous or paraphrased quotations stay invalid for the existing
    validator; neither node selection nor scientific claims are inferred here.
    """
    path = bundle.get("source_map")
    if bundle.get("stage") != "cards" or not path:
        return result, []
    source = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    nodes = {node["node_id"]: node for node in source["nodes"]}
    anchored, repairs = copy.deepcopy(result), []
    for card in anchored.get("cards", []):
        for entry in card.get("evidence", []):
            node = nodes.get(entry.get("node_id"))
            quote = entry.get("source_exact_span")
            if node is None or not isinstance(quote, str):
                continue
            text, span = node["content"], entry.get("node_char_span")
            if isinstance(span, list) and len(span) == 2 and all(type(i) is int for i in span) and 0 <= span[0] < span[1] <= len(text) and text[span[0]:span[1]] == quote:
                continue
            found = _matches(text, quote)
            mode = "exact_quote"
            if not found:
                # JSON proposals occasionally double-escape PDF line breaks.
                candidate = quote.replace("\\n", "\n").replace("\\r", "\r")
                found = _matches(text, candidate, whitespace=True)
                mode = "whitespace_alignment"
            if not found:
                found = _pdf_type_matches(text, candidate)
                mode = "pdf_typography_alignment"
            if len(found) != 1:
                continue
            start, end = found[0]
            repairs.append({"card_id": card.get("id"), "node_id": entry["node_id"], "before": span,
                            "after": [start, end], "method": mode})
            entry["node_char_span"] = [start, end]
            entry["source_exact_span"] = text[start:end]
    return anchored, repairs

