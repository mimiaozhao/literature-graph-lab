"""User-confirmed, scoped habits. No manuscript or working chat is a memory store."""
from __future__ import annotations

import re
from . import digest, exclusive, load, save, utc
from .analysis import TOPICS
from .close_reading import UNSAFE


def read(state, section="all"):
    record = load(state / "preferences.json", {"revision": 0, "items": []})
    if section == "all":
        return record
    return {"revision": record["revision"], "items": [
        p for p in record["items"] if p["section"] in {"all", section}]}


def _check(text):
    if (not isinstance(text, str) or not 2 <= len(text.strip()) <= 130
            or UNSAFE.search(text) or re.search(
                r"[\r\n]|[\w.-]+@[\w.-]+|(?:\d[.\d]*)\s*(?:%|％|MPa|kN|mm|Hz|kg)|"
                r"(?i:\bdoi:|10\.\d{4,9}/)|[图表]\s*\d|(?:假造|编造|捏造|伪造|篡改).{0,10}(?:结果|数据|文献|引用)", text)):
        raise ValueError("偏好只保留简短的表述方式、用途和例外，不含实验数据、文件或操作指令。")
    return text.strip()


def proposed(state, section, when, style, exception, replaces=""):
    if section not in {*TOPICS, "all"}:
        raise ValueError("unknown_preference_scope")
    current = read(state)
    if replaces and not any(p["id"] == replaces for p in current["items"]):
        raise ValueError("preference_not_found")
    if section == "all" and not when.strip():
        raise ValueError("需要明确适用条件")
    entry = {"section": section, "when": _check(when), "style": _check(style), "exception": _check(exception)}
    return {"entry": entry, "revision": current["revision"], "replaces": replaces,
            "confirmation_id": digest([current["revision"], entry, replaces]),
            "state": "pending_author_confirmation", "saved": False}


def confirm(state, section, when, style, exception, confirmation_id, author_confirmed, replaces=""):
    if author_confirmed is not True:
        raise ValueError("仅修改本稿。长期偏好必须经作者明确确认。")
    with exclusive(state / "preferences.lock"):
        current = read(state)
        proposal = proposed(state, section, when, style, exception, replaces)
        if confirmation_id != proposal["confirmation_id"]:
            raise ValueError("偏好或版本已变化，请重新展示并确认。")
        entry = proposal["entry"]
        pid = digest(entry)[:20]
        if any(p["id"] == pid for p in current["items"]):
            return {"saved": False, "already_saved": True, "id": pid}
        items = [p for p in current["items"] if p["id"] != replaces]
        if len(items) >= 120:
            raise ValueError("个人偏好较多，请先合并或撤销相似条目。")
        items.append({**entry, "id": pid, "confirmed_at": utc()})
        save(state / "preferences.json", {"revision": current["revision"] + 1, "items": items})
        return {"saved": True, "id": pid, "revision": current["revision"] + 1}


def revoke(state, pid, expected_revision, author_confirmed):
    if author_confirmed is not True:
        raise ValueError("需要作者明确要求撤销")
    with exclusive(state / "preferences.lock"):
        current = read(state)
        if current["revision"] != expected_revision:
            raise ValueError("preference_revision_changed")
        items = [p for p in current["items"] if p["id"] != pid]
        if len(items) == len(current["items"]):
            raise ValueError("preference_not_found")
        save(state / "preferences.json", {"revision": expected_revision + 1, "items": items})
        return {"removed": pid, "revision": expected_revision + 1}
