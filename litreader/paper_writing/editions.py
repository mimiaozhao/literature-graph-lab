"""Versioned, locally published style guidance. No original passages in releases."""
from __future__ import annotations

from pathlib import Path
import re

from . import digest, load, save, utc, valid_hash, SCHEMA
from .analysis import TOPICS
from .close_reading import FIELDS, LearningFailure, safe_field


def rules_from(reading):
    """The text judgment dominates. The small local bonus only affects tie breaks."""
    scores = {v["id"]: v["score"] for v in reading["result"]["assessments"]}
    src = reading["sources"]
    for lesson in reading["result"]["lessons"]:
        ids = list(dict.fromkeys(lesson["references"]))
        if (len({src[i]["pdf_sha256"] for i in ids}) < 2 or min(scores[i] for i in ids) < 2
                or not all(safe_field(lesson[f]) for f in FIELDS)):
            continue
        model_score = sum(scores[i] / 4 for i in ids) / len(ids)
        local_score = sum(min(1, src[i]["local_weight"]) for i in ids) / len(ids)
        if model_score < .56:
            continue
        yield {**{k: lesson[k] for k in FIELDS}, "weight": round(.8 * model_score + .2 * local_score, 4),
               "support": sorted({src[i]["pdf_sha256"] for i in ids}),
               "record": reading["key"], "examples": ids}


def _similarity(a, b):
    def features(x):
        text = re.sub(r"\W+", "", x["situation"] + x["practice"])
        return set(zip(text, text[1:]))
    x, y = features(a), features(b)
    return len(x & y) / (len(x | y) or 1)


def consolidate(records, previous=None, versions=None):
    """Keep different contexts, remove obsolete sources and redundant wording."""
    index = {}
    by_task = {}
    for record in records:
        by_task.setdefault(record["task"], []).extend(rules_from(record))
    for key in TOPICS:
        fresh = by_task.get(key, [])
        old = previous.get("topics", {}).get(key, []) if previous else []
        if versions is not None:
            old = [r for r in old if set(r["support"]) <= versions]
        candidates = sorted(fresh + old, key=lambda r: (-r["weight"], -len(r["support"])))
        selected = []
        for r in candidates:
            if all(_similarity(r, other) < .50 for other in selected):
                selected.append(r)
                if len(selected) == 6:
                    break
        if selected:
            index[key] = selected
    return index


def read_edition(state: Path, edition=""):
    if edition == "base":
        return {"id": "base", "topics": {}, "scope": "base"}
    if not edition:
        edition = load(state / "active.json", {}).get("edition")
        if not edition:
            return read_edition(state, "base")
    if not valid_hash(edition):
        raise ValueError("invalid_edition_id")
    content = load(state / "editions" / (edition + ".json"))
    if not content or content.get("schema") != SCHEMA or digest(content) != edition:
        raise ValueError("edition_missing_or_changed")
    return {**content, "id": edition}


def validate_publication(state, topics, *, minimum):
    """Recompute every rule from its saved judgments before activating an edition."""
    if not set(minimum) <= topics.keys() or not topics or not set(topics) <= TOPICS.keys():
        raise LearningFailure("INCOMPLETE_COVERAGE", ",".join(sorted(set(minimum) - topics.keys())))
    for topic, rules in topics.items():
        if not 1 <= len(rules) <= 6:
            raise LearningFailure("BAD_RULE_COUNT", topic)
        for rule in rules:
            if not valid_hash(rule.get("record")):
                raise LearningFailure("INVALID_RECORD")
            record = load(state / "readings" / (rule["record"] + ".json"))
            if not record or record["task"] != topic or rule not in list(rules_from(record)):
                raise LearningFailure("UNGROUNDED_RULE", topic)
    return True


def publish(state, *, topics, papers, counts, scope, quality_checks, minimum):
    """Caller owns the learning lock. One atomic switch, preserving the last release."""
    validate_publication(state, topics, minimum=minimum)
    if not papers or not all(valid_hash(v) for v in papers.values()):
        raise LearningFailure("NO_SOURCE_VERSIONS")
    allowed = set(papers.values())
    for group in topics.values():
        if any(not set(rule["support"]) <= allowed for rule in group):
            raise LearningFailure("STALE_SUPPORT")
    manifest = {"schema": SCHEMA, "scope": scope, "topics": topics, "papers": papers,
                "counts": counts, "created": utc()}
    checks = quality_checks(manifest)
    if not checks or any(x is not True for x in checks.values()):
        raise LearningFailure("PUBLICATION_CHECK_FAILED", str(checks))
    manifest["checks"] = checks
    version = digest(manifest)
    save(state / "editions" / (version + ".json"), manifest)
    read_edition(state, version)
    prior = load(state / "active.json", {})
    save(state / "active.json", {"edition": version, "previous": prior.get("edition"), "updated": utc()})
    return version


def rollback(state):
    active = load(state / "active.json", {})
    old = active.get("previous")
    if not old:
        raise ValueError("没有可回退的上一版")
    version = read_edition(state, old)
    validate_publication(state, version["topics"], minimum=version["topics"])
    save(state / "active.json", {"edition": old, "previous": active["edition"], "updated": utc()})
    return old
