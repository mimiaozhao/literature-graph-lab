"""Review-owned state, immutable artifacts, and transaction helpers."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import uuid


def now():
    return datetime.now(timezone.utc).isoformat()


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value):
    return hashlib.sha256(encode(value).encode("utf-8")).hexdigest()


def identifier(prefix):
    return prefix + "_" + uuid.uuid4().hex[:24]


class ReviewStore:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.path = self.root / ".state" / "review_writing.sqlite3"
        self.runs = self.root / "review_runs"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.runs.mkdir(exist_ok=True)
        with self.tx() as db:
            db.execute("CREATE TABLE IF NOT EXISTS records(kind TEXT NOT NULL,id TEXT NOT NULL,data TEXT NOT NULL,PRIMARY KEY(kind,id))")
            db.execute("PRAGMA user_version=1")

    @contextmanager
    def tx(self):
        db = sqlite3.connect(str(self.path), timeout=30)
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("BEGIN IMMEDIATE")
        try:
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def read(db, kind, key):
        row = db.execute("SELECT data FROM records WHERE kind=? AND id=?", (kind, key)).fetchone()
        if row is None:
            raise KeyError(key)
        return json.loads(row[0])

    @staticmethod
    def write(db, kind, value):
        db.execute("INSERT OR REPLACE INTO records VALUES(?,?,?)", (kind, value["id"], encode(value)))
        return value

    @staticmethod
    def rows(db, kind):
        return [json.loads(row[0]) for row in db.execute("SELECT data FROM records WHERE kind=? ORDER BY rowid", (kind,))]

    def get(self, kind, key):
        with self.tx() as db:
            return self.read(db, kind, key)

    def list(self, kind):
        with self.tx() as db:
            return self.rows(db, kind)

    def artifact(self, project_id, version, kind, value):
        payload = encode(value).encode("utf-8")
        sha = hashlib.sha256(payload).hexdigest()
        directory = self.runs / project_id / "versions" / str(version) / kind
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / (sha + ".json")
        if not path.exists():
            temporary = directory / (uuid.uuid4().hex + ".tmp")
            temporary.write_bytes(payload)
            temporary.replace(path)
        elif path.read_bytes() != payload:
            raise ValueError("ARTIFACT_CORRUPTED: immutable artifact differs from its hash")
        return {"sha256": sha, "path": str(path.relative_to(self.root)), "kind": kind}

    def load(self, reference):
        path = (self.root / reference["path"]).resolve()
        if not path.is_relative_to(self.runs):
            raise ValueError("UNSAFE_ARTIFACT_PATH: artifact outside managed review directory")
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != reference["sha256"]:
            raise ValueError("ARTIFACT_CORRUPTED: snapshot hash mismatch")
        return json.loads(raw)

    def event(self, db, project, action, **details):
        return self.write(db, "events", {"id": identifier("event"), "project_id": project["id"],
                                          "version": project["version"], "action": action,
                                          "at": now(), **details})
