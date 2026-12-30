"""Shared state for the research writing skill, reader and local MCP service."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
import hashlib
import json
import os
import re
import tempfile

ROOT = Path(__file__).resolve().parents[2]
VERSION = "1.0.3"
SCHEMA = 1


def utc():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def canonical(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False,
                      separators=(",", ":")).encode("utf-8")


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def file_hash(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def load(path: Path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return default


def save(path: Path, value):
    """A concurrent reader sees either the previous complete file or the new one."""
    data = canonical(value) + b"\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="." + path.name + ".", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


class Busy(RuntimeError):
    pass


@contextmanager
def exclusive(path: Path):
    """One writer, OS releases its lock on process exit, including crashes."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as f:
        if not f.tell():
            f.write(b"0")
            f.flush()
        f.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise Busy("另一批写作学习任务仍在运行") from exc
        try:
            yield
        finally:
            if os.name == "nt":
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(f, fcntl.LOCK_UN)


def state_dir(root: Path = ROOT) -> Path:
    return root / ".state" / "paper_writing"


def local_path(parent: Path, value: str | Path) -> Path:
    path = Path(value).resolve()
    if not path.is_relative_to(parent.resolve()):
        raise ValueError("outside_managed_directory")
    return path


def valid_hash(value):
    return bool(re.fullmatch("[a-f0-9]{64}", str(value or "")))


def settings(state: Path):
    value = load(state / "settings.json", {})
    defaults = {"enabled": False, "threshold": 20, "poll_seconds": 1800, "revision_limit": 2,
                "preferred_papers": [], "blocked_papers": [], "model": "", "sample_size": 12}
    if not isinstance(value, dict) or set(value) - set(defaults):
        raise ValueError("invalid_paper_writing_settings")
    out = {**defaults, **value}
    for key, low, high in (("threshold", 1, 10000), ("poll_seconds", 60, 604800),
                           ("revision_limit", 1, 5), ("sample_size", 4, 24)):
        if type(out[key]) is not int or not low <= out[key] <= high:
            raise ValueError(f"invalid_{key}")
    for key in ("preferred_papers", "blocked_papers"):
        if not isinstance(out[key], list) or any(not isinstance(p, str) or not p.strip() for p in out[key]):
            raise ValueError(f"invalid_{key}")
    if type(out["enabled"]) is not bool or not re.fullmatch(r"[a-zA-Z0-9._-]{0,80}", out["model"]):
        raise ValueError("invalid_paper_writing_settings")
    return out
