"""Versioned, editable prose; task snapshots never read live defaults."""
from __future__ import annotations

from copy import deepcopy
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import sqlite3


def _encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def profile_hash(profile):
    return hashlib.sha256(_encode(profile).encode("utf-8")).hexdigest()


@lru_cache(maxsize=1)
def _preset():
    return json.loads(Path(__file__).with_name("default_profile.json").read_text(encoding="utf-8"))


def default_profile():
    return deepcopy(_preset())


def validate_profile(profile):
    """Validate presentation choices without exposing evidence or approval rules."""
    from review_writing.templates import import_templates
    version = profile.get("schema_version") if isinstance(profile, dict) else None
    sections = {"schema_version", "reading", "review", "templates", "defaults"} | ({"planning"} if version in {"reader-profile-1.1","reader-profile-1.2","reader-profile-1.3"} else set()) | ({'novelty'} if version in {'reader-profile-1.2','reader-profile-1.3'} else set()) | ({'quality'} if version=='reader-profile-1.3' else set())
    if not isinstance(profile, dict) or set(profile) != sections:
        raise ValueError("PROFILE_INVALID: expected schema_version, reading, review, templates and defaults")
    if version not in {"reader-profile-1.0", "reader-profile-1.1", "reader-profile-1.2", "reader-profile-1.3"}:
        raise ValueError("PROFILE_INVALID: unsupported profile schema")
    result = deepcopy(profile)
    groups = [("reading", {"common", "cards", "layers"}), ("review", {"common", "plan", "draft", "audit", "repair"})]
    if version in {"reader-profile-1.1","reader-profile-1.2","reader-profile-1.3"}:
        groups.append(("planning", {"common", "outline", "section_screen", "candidate_screen"}))
    if version in {'reader-profile-1.2','reader-profile-1.3'}:
        from .novelty.configuration import validate_novelty
        result['novelty'] = validate_novelty(result['novelty'])
    if version=='reader-profile-1.3' and result['quality']!={'contract_version':'review-quality-1','max_no_progress_attempts':2}:
        raise ValueError('PROFILE_INVALID: unsupported quality contract')
    for section, stages in groups:
        values = result[section]
        if not isinstance(values, dict) or set(values) != stages:
            raise ValueError(f"PROFILE_INVALID: {section} stages do not match")
        if any(not isinstance(value, str) or not value.strip() or len(value) > 100000 for value in values.values()):
            raise ValueError(f"PROFILE_INVALID: {section} prompts must be nonempty text up to 100000 characters")
    result["templates"] = import_templates(result["templates"])
    values = result["defaults"]
    if not isinstance(values, dict) or set(values) != set(_preset()["defaults"]):
        raise ValueError("PROFILE_INVALID: default fields do not match")
    bounds = {"min_chars": (1, 100000), "max_chars": (1, 100000), "target_papers": (1, 200),
              "max_downloads": (1, 100), "max_replenish_rounds": (0, 10), "concurrency": (1, 3)}
    for name, (low, high) in bounds.items():
        if type(values[name]) is not int or not low <= values[name] <= high:
            raise ValueError(f"PROFILE_INVALID: {name} must be {low}–{high}")
    if values["min_chars"] > values["max_chars"]:
        raise ValueError("PROFILE_INVALID: min_chars exceeds max_chars")
    if values["language"] not in {"zh", "en"} or type(values["auto_download"]) is not bool:
        raise ValueError("PROFILE_INVALID: language or automatic-download setting")
    if values["model"] != "gpt-6-luna" or values["reasoning_effort"] not in {"low", "medium", "high", "xhigh", "max"}:
        raise ValueError("PROFILE_INVALID: unsupported Codex model or reasoning effort")
    return result


def freeze_profile(snapshot=None, root=None):
    """Accept a full store envelope or a raw profile and return a detached snapshot."""
    if snapshot is None:
        return ProfileStore(root).get() if root is not None else ProfileStore.defaults()
    envelope = snapshot if isinstance(snapshot, dict) and "profile" in snapshot else {"revision": 0, "profile": snapshot}
    profile = validate_profile(envelope["profile"])
    fingerprint = profile_hash(profile)
    if envelope.get("hash", fingerprint) != fingerprint:
        raise ValueError("PROFILE_HASH_MISMATCH: supplied profile snapshot has changed")
    revision = envelope.get("revision", 0)
    if type(revision) is not int or revision < 0:
        raise ValueError("PROFILE_INVALID: revision must be a nonnegative integer")
    return {"revision": revision, "hash": fingerprint, "profile": profile}


def prompt_profile(section, snapshot=None):
    profile = freeze_profile(snapshot)["profile"] if snapshot is not None else default_profile()
    return profile[section]


class ProfileStore:
    """Transactional compare-and-swap settings shared by desktop and local API."""
    def __init__(self, root):
        self.path = Path(root).resolve() / ".state" / "reader_profiles.sqlite3"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.path, timeout=30) as db:
            db.execute("CREATE TABLE IF NOT EXISTS profiles(revision INTEGER PRIMARY KEY,hash TEXT NOT NULL,profile TEXT NOT NULL)")
            values = self.defaults()
            db.execute("INSERT OR IGNORE INTO profiles VALUES(?,?,?)", (1, values["hash"], _encode(values["profile"])))

    @staticmethod
    def defaults():
        profile = default_profile()
        return {"revision": 0, "hash": profile_hash(profile), "profile": profile}

    @staticmethod
    def _current(db):
        revision, fingerprint, raw = db.execute("SELECT revision,hash,profile FROM profiles ORDER BY revision DESC LIMIT 1").fetchone()
        profile = json.loads(raw)
        if profile_hash(profile) != fingerprint:
            raise ValueError("PROFILE_CORRUPTED: saved profile hash does not match")
        return {"revision": revision, "hash": fingerprint, "profile": profile}

    def get(self):
        with sqlite3.connect(self.path, timeout=30) as db:
            return self._current(db)

    def update(self, profile, expected_revision):
        profile = validate_profile(profile)
        with sqlite3.connect(self.path, timeout=30) as db:
            db.execute("BEGIN IMMEDIATE")
            previous = self._current(db)
            if type(expected_revision) is not int or expected_revision != previous["revision"]:
                raise ValueError("PROFILE_REVISION_CONFLICT: reload settings before saving")
            fingerprint = profile_hash(profile)
            result = {"revision": previous["revision"] + 1, "hash": fingerprint, "profile": profile}
            db.execute("INSERT INTO profiles VALUES(?,?,?)", (result["revision"], fingerprint, _encode(profile)))
        return result

    def reset(self, expected_revision):
        return self.update(default_profile(), expected_revision)

    def planning_snapshot(self):
        """Upgrade only live defaults; immutable 1.0 snapshots retain their hash."""
        current = self.get()
        if current["profile"]["schema_version"] in {"reader-profile-1.1","reader-profile-1.2","reader-profile-1.3"}:
            return current
        profile = deepcopy(current["profile"])
        profile.update(schema_version="reader-profile-1.1", planning=default_profile()["planning"])
        return self.update(profile, current["revision"])

    def export(self):
        return self.get()
