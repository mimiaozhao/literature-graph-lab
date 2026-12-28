"""Read a complete, stable snapshot of Zotero Desktop's personal library.

Only the loopback, read-only API is used. Attachment URLs are resolved locally;
neither redirects nor publisher URLs are followed, and no file download is run.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from urllib.request import url2pathname

import httpx


class ZoteroError(RuntimeError):
    """An actionable error reading the local Zotero library."""

    def __init__(self, message: str, code: str = "unavailable"):
        super().__init__(message)
        self.code = code


def personal_source_id(rows):
    ids = set()
    for row in rows:
        library = row.get("library") or {}
        if not isinstance(library, dict) or library.get("type") not in {None, "user"}:
            raise ZoteroError("Zotero API 返回了非个人文库数据，已停止导入。")
        if library.get("id"):
            ids.add(str(library["id"]))
    if len(ids) > 1:
        raise ZoteroError("Zotero API 返回多个来源文库，已停止导入。")
    return "zotero:users/" + next(iter(ids)) if ids else "zotero:personal"


def local_path_from_url(value: str) -> Path:
    """Decode a local file URI without opening it or accessing the network.

    File existence is deliberately left to the importer so missing attachments
    retain their original location. Network shares and non-file URLs are refused.
    """
    try:
        parsed = urlsplit(str(value).strip())
        if (parsed.scheme.lower() != "file"
                or parsed.netloc.lower() not in {"", "localhost"}
                or parsed.query or parsed.fragment):
            raise ValueError("not a local file URI")
        decoded = url2pathname(parsed.path)
        if "\x00" in decoded or decoded.startswith(("\\\\", "//")):
            raise ValueError("not a local file path")
        path = Path(decoded)
        if not path.is_absolute():
            raise ValueError("not an absolute file path")
        return path
    except (TypeError, ValueError, OSError) as exc:
        raise ZoteroError("Zotero 附件没有有效的本机 file:// 路径；未访问远程链接。") from exc


class ZoteroClient:
    """Synchronous, injectable client for Zotero Desktop on port 23119.

    A supplied session is owned by the caller (typically an httpx MockTransport
    session in tests). Production sessions disable environment proxy settings.
    """

    def __init__(self, *, session: httpx.Client | None = None,
                 base_url: str = "http://127.0.0.1:23119",
                 page_size: int = 100, timeout: float = 30):
        parsed = urlsplit(base_url)
        if (parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}
                or parsed.port != 23119 or parsed.username or parsed.password
                or parsed.path not in {"", "/"} or parsed.query or parsed.fragment):
            raise ValueError("Zotero API must be a loopback HTTP address on port 23119")
        if not isinstance(page_size, int) or not 1 <= page_size <= 100:
            raise ValueError("Zotero page_size must be between 1 and 100")
        self.base_url = base_url.rstrip("/")
        self.page_size = page_size
        self.timeout = timeout
        self._owns_session = session is None
        self.session = session or httpx.Client(trust_env=False, follow_redirects=False, timeout=timeout)

    def close(self) -> None:
        if self._owns_session:
            self.session.close()

    def __enter__(self) -> ZoteroClient:
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()

    def _get(self, route: str, *, params: dict | None = None,
             allow_missing: bool = False, timeout: float | None = None) -> httpx.Response | None:
        try:
            response = self.session.get(
                self.base_url + "/api/users/0/" + route,
                params=params, headers={"Zotero-API-Version": "3"},
                follow_redirects=False, timeout=self.timeout if timeout is None else timeout,
            )
        except httpx.TimeoutException as exc:
            raise ZoteroError("Zotero 本地 API 超时，请等待 Zotero 完成启动或同步后重试。", "timeout") from exc
        except httpx.HTTPError as exc:
            raise ZoteroError("无法连接本机 Zotero（23119），请启动 Zotero 并确认已启用本地 API。", "offline") from exc
        if response.status_code == 404 and allow_missing:
            return None
        if response.status_code in {401, 403, 404}:
            raise ZoteroError("Zotero 本地 API 不可用或未启用，请在“设置 → 高级”中允许本机应用访问，再重新检测。", "api_disabled")
        if 300 <= response.status_code < 400:
            raise ZoteroError("Zotero API 返回重定向；为保持本地只读导入，未跟随链接。")
        if response.status_code != 200:
            raise ZoteroError(f"Zotero 本地 API 返回 HTTP {response.status_code}；请检查 Zotero 后重试。")
        return response

    def probe(self):
        """Identify the personal library without walking the collection or attachments."""
        response = self._get("items/top", params={"limit": 1, "format": "json", "includeTrashed": 0}, timeout=4)
        try:
            rows = response.json()
        except ValueError as exc:
            raise ZoteroError("本地接口未返回 Zotero 题录，请核对端口 23119。") from exc
        if not isinstance(rows, list) or any(
            not isinstance(r, dict) or not r.get("key") or not isinstance(r.get("data"), dict) for r in rows
        ):
            raise ZoteroError("无法识别本机 Zotero 题录，请检查本地 API 设置。")
        source_id = personal_source_id(rows)
        library = (rows[0].get("library") or {}) if rows else {}
        return {"source_id": source_id, "source_label": library.get("name") or "个人文库"}

    @staticmethod
    def _number_header(response: httpx.Response, name: str) -> int | None:
        value = response.headers.get(name)
        if value is None:
            return None
        try:
            return int(value)
        except ValueError as exc:
            raise ZoteroError(f"Zotero API 的 {name} 标头无效；无法确认完整导入。") from exc

    def _pages(self, route: str, expected_version: int | None) -> tuple[list[dict], int | None]:
        rows: list[dict] = []
        keys: set[str] = set()
        total = None
        while True:
            response = self._get(route, params={
                "format": "json", "include": "data", "limit": self.page_size,
                "start": len(rows), "sort": "dateAdded", "direction": "asc",
                "includeTrashed": 0,
            })
            assert response is not None
            version = self._number_header(response, "Last-Modified-Version")
            if expected_version is not None and version != expected_version:
                raise ZoteroError("Zotero 文库版本在读取期间改变；请暂停编辑或同步后重新导入。")
            if expected_version is None:
                expected_version = version
            page_total = self._number_header(response, "Total-Results")
            if page_total is not None and page_total < 0:
                raise ZoteroError("Zotero API 返回无效的条目总数。")
            if total is not None and page_total != total:
                raise ZoteroError("Zotero 条目总数在分页期间改变；请重新导入。")
            if total is None:
                total = page_total
            try:
                page = response.json()
            except (ValueError, UnicodeDecodeError) as exc:
                raise ZoteroError("Zotero API 未返回有效 JSON；请检查 Zotero 后重试。") from exc
            if not isinstance(page, list):
                raise ZoteroError("Zotero API 返回了无效的条目列表。")
            for row in page:
                if not isinstance(row, dict) or not isinstance(row.get("data"), dict) or not row.get("key"):
                    raise ZoteroError("Zotero API 返回了缺少来源键或元数据的条目。")
                if row["key"] in keys:
                    raise ZoteroError("Zotero 分页出现重复来源键；无法确认完整快照，请重新导入。")
                keys.add(row["key"])
                rows.append(row)
            if total is not None:
                if len(rows) > total or (not page and len(rows) < total):
                    raise ZoteroError("Zotero 分页数量与源库总数不符；请重新导入。")
                if len(rows) == total:
                    return rows, expected_version
            elif len(page) < self.page_size:
                return rows, expected_version

    @staticmethod
    def _fingerprint(rows: list[dict]) -> str:
        # Local edits may not increment the synced library version. Compare full
        # records in a second pass, including membership and attachment links.
        payload = json.dumps(sorted(rows, key=lambda row: row["key"]),
                             sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def snapshot(self) -> dict:
        """Return two matching complete scans, or fail before any import write.

        ``items`` includes bibliographic records, notes, attachments and
        annotations. Trash is excluded. ``source_id`` includes the real personal
        user ID when exposed by Zotero; ``library_id`` is the local route alias.
        """
        items, version = self._pages("items", None)
        collections, version = self._pages("collections", version)
        verified_items, version = self._pages("items", version)
        verified_collections, version = self._pages("collections", version)
        if (self._fingerprint(items) != self._fingerprint(verified_items)
                or self._fingerprint(collections) != self._fingerprint(verified_collections)):
            raise ZoteroError("Zotero 文库在读取期间发生变化；请暂停编辑或同步后重新导入。")
        source_id = personal_source_id(items + collections)
        items = [row for row in items if not row["data"].get("deleted")]
        collections = [row for row in collections if not row["data"].get("deleted")]
        counts = {name: sum(row["data"].get("itemType") == typ for row in items)
                  for name, typ in (("attachments", "attachment"), ("notes", "note"), ("annotations", "annotation"))}
        counts.update(items=len(items), collections=len(collections),
                      literature=len(items) - sum(counts.values()))
        return {"source_id": source_id, "library_id": "users/0", "items": items,
                "collections": collections, "version": version,
                "captured_at": datetime.now(timezone.utc).isoformat(), "totals": counts}

    def attachment_path(self, key: str) -> Path | None:
        """Return an existing local attachment path; never download a file."""
        if not re.fullmatch(r"[A-Z0-9]{8}", str(key)):
            raise ValueError("Invalid Zotero attachment key")
        response = self._get(f"items/{key}/file/view/url", allow_missing=True)
        if response is None or not response.text.strip():
            return None
        path = local_path_from_url(response.text)
        try:
            return path if path.is_file() else None
        except OSError as exc:
            raise ZoteroError("无法读取 Zotero 附件路径；请检查文件权限。") from exc
