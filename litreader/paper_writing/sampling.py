"""Keep representative contexts local until a particular learning pass is run."""
from __future__ import annotations

from collections import Counter
import random
import re

from . import digest, load, save
from .analysis import ANALYZER, TOPICS, STOP, analyze, qualifies
from .passages import clean, recover


def inspect_paper(state, src):
    """Store counts and local pointers only. Never persist an extracted manuscript."""
    signature = digest([ANALYZER, src.stamp()])
    path = state / "measurements" / (signature + ".json")
    if path.is_file():
        try:
            row = load(path)
            if row["paper_id"] == src.pid and row["pdf_sha256"] == src.version:
                return row
        except (ValueError, KeyError, TypeError):
            pass
    nodes, pages = src.open_nodes()
    row = analyze(src, recover(nodes, pages), pages)
    if signature != digest([ANALYZER, src.stamp()]):
        raise ValueError("source_changed_during_scan")
    save(path, row)
    return row


def scan(state, sources, progress=None):
    rows = []
    for i, src in enumerate(sources.values(), 1):
        try:
            row = inspect_paper(state, src)
        except (OSError, ValueError, TypeError, KeyError, IndexError, RuntimeError) as exc:
            reason = str(exc) if isinstance(exc, ValueError) and re.fullmatch("[a-z_]{3,64}", str(exc)) else type(exc).__name__
            row = {"paper_id": src.pid, "pdf_sha256": src.version, "status": "unavailable",
                   "error": reason, "candidates": []}
        rows.append(row)
        if progress and (i % 25 == 0 or i == len(sources)):
            progress(i, len(sources), row["status"])
    return rows


def select(rows, task, limit):
    """Blind to venue at model time. Rank for diversity within each writing task."""
    if task not in TOPICS:
        raise ValueError("unknown_task")
    pool = []
    for row in rows:
        for c in row["candidates"]:
            if c["task"] == task:
                pool.append({**c, "pid": row["paper_id"], "version": row["pdf_sha256"],
                             "contrast_only": row["comparative"]})
    pool.sort(key=lambda w: (-w["weight"], w["version"], w["index"]))
    freq = Counter(k for w in pool for k in w["cues"])
    selected = []
    used = set()

    def take(seq, why, n):
        for win in seq:
            if n <= 0 or len(selected) >= limit:
                return
            if win["version"] not in used:
                used.add(win["version"])
                selected.append({**win, "stratum": why})
                n -= 1

    originals = [x for x in pool if not x["contrast_only"]]
    take((x for x in originals if x["lang"] == "zh"), "chinese", 1)
    take(originals, "text_quality", max(1, limit // 3))
    rare = sorted(originals, key=lambda x: -sum((1 / freq[k]) for k in x["cues"]))
    take(rare, "rare_combination", max(1, limit // 6))
    # Include context-dependent ordinary writing; frequency and prestige never
    # imply that a construction is either good or bad.
    contrast = sorted(originals, key=lambda x: (x["weight"], x["version"]))
    take(contrast, "contrast", max(1, limit // 8))
    uniform = list(originals)
    random.Random("writing/" + task).shuffle(uniform)
    take(uniform, "random", limit)
    take(pool, "other_genre", limit)
    return selected


def _window(s, chars, tail=False):
    if len(s) <= chars:
        return s
    fragments = [v for v in STOP.split(s) if v]
    if tail:
        fragments.reverse()
    chosen = []
    for f in fragments:
        if sum(len(v) + 1 for v in chosen) + len(f) > chars:
            break
        chosen.append(f)
    if not chosen:
        return ("…" + s[-chars:]) if tail else (s[:chars] + "…")
    return ("… " + " ".join(reversed(chosen))) if tail else (" ".join(chosen) + " …")


def _passage_record(p, max_length, tail=False):
    return {"section": p.section, "pages": sorted({anchor[0] for anchor in p.anchors}),
            "text": _window(p.text, max_length, tail)}


def nearby(parts, i, step):
    for j in range(i + step, i + step * 5, step):
        if not 0 <= j < len(parts):
            break
        p = parts[j]
        if abs(p.page - parts[i].page) > 1:
            break
        if p.section != "caption" and qualifies(p) and p.language == parts[i].language:
            return j
    return None


def packet(samples, rows, sources, task):
    """The model sees opaque aliases and prose, not identifiers, ranks or citations."""
    payload, anchors = [], {}
    summaries = {x["paper_id"]: x for x in rows}
    for sample in samples:
        src = sources[sample["pid"]]
        if sample["version"] != src.version:
            raise ValueError("stale_sample")
        nodes, count = src.open_nodes()
        parts = recover(nodes, count)
        row, index = summaries[src.pid], sample["index"]
        ident = f"S{len(payload)+1:02d}"
        item = {"id": ident, "genre": "other" if sample["contrast_only"] else "research",
                "layout": row["sequence"][:20], "language": sample["lang"]}
        used = []
        if task == "title":
            item["title"] = clean(src.meta["title"])
            context = next((p for p in parts if p.section == "abstract" and qualifies(p)), None)
            if context:
                item["abstract_start"] = _passage_record(context, 240)
                used.append(context)
        elif task == "narrative":
            item["parts"] = []
            for stage in ("introduction", "methods", "theory", "results", "discussion", "conclusion"):
                group = [p for p in parts if p.section == stage and qualifies(p)]
                if group:
                    p = group[-1] if stage == "introduction" else group[0]
                    used.append(p)
                    item["parts"].append(_passage_record(p, 400, stage == "introduction"))
            if len(used) < 3:
                continue
        else:
            focus = parts[index]
            if not qualifies(focus) or focus.section != sample["section"]:
                raise ValueError("candidate_alignment_failure")
            used.append(focus)
            item["passage"] = _passage_record(focus, 1400)
            if len(focus.text) > 1400:
                item["ending"] = _window(focus.text, 350, tail=True)
            for direction, key in ((-1, "previous"), (1, "next")):
                j = nearby(parts, index, direction)
                if j is not None:
                    used.append(parts[j])
                    item[key] = _passage_record(parts[j], 280, direction == -1)
        anchor = {"paper": src.pid, "pdf_sha256": src.version, "reading": src.reading,
                  "source_map": src.mapping_sha, "local_weight": sample["weight"],
                  "stratum": sample["stratum"], "section": sample["section"],
                  "anchors": [p.locate() for p in used], "item_digest": digest(item)}
        if task == "title":
            anchor["title_field"] = True
        anchors[ident] = anchor
        payload.append(item)
    return payload, anchors
