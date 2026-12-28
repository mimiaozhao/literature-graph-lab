"""Resumable, one-way ingestion of an existing local Zotero library.

The immutable source snapshot and per-item receipts make interruption recovery
independent of Zotero pagination. Zotero is only ever read through its local API.
"""
from __future__ import annotations

from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import shutil
import sqlite3
import uuid

from .downloads import validate_pdf
from .providers import norm_title
from .store import dumps, doi_normalize, now
from .zotero_client import ZoteroError
from .books import isbns, work_kind


CHILD_TYPES = {"attachment", "note", "annotation"}
SUPPLEMENT = re.compile(r"supplement|supporting|supp(?:ort)?[ _.-]|\b(?:esm|mmc\d*|si)\b|补充|附件|附录", re.I)


def digest(value):
    return hashlib.sha256(dumps(value).encode("utf-8")).hexdigest()


def item_data(raw):
    return raw.get("data", raw)


def item_key(raw):
    return raw.get("key") or item_data(raw)["key"]


def file_hash(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def attachment_role(data, parent=None):
    title = data.get("title", "")
    filename = data.get("filename", "")
    label = title + " " + filename
    if SUPPLEMENT.search(label):
        return "supplement"
    if re.fullmatch(r"(?:full[ -]?text[ -]?)?pdf|全文(?:\s*pdf)?|正文(?:\s*pdf)?", title.strip(), re.I):
        return "main"
    wanted = norm_title((parent or {}).get("title", ""))
    if len(wanted) > 12 and (wanted in norm_title(title) or wanted in norm_title(filename)):
        return "main"
    return "unknown"


def mapped_paper(raw, source_id):
    data = item_data(raw)
    key = item_key(raw)
    doi = doi_normalize(data.get("DOI"))
    if doi and not re.fullmatch(r"10\.\d{4,9}/\S+", doi):
        doi = ""
    date = re.search(r"\b(1[5-9]\d{2}|20\d{2}|21\d{2})\b", data.get("date", ""))
    creators = data.get("creators", [])
    authors = [c.get("name") or " ".join(filter(None, (c.get("firstName"), c.get("lastName"))))
               for c in creators if c.get("creatorType") in ("author", "bookAuthor", "inventor")]
    book = {}
    if work_kind(data) in {"book", "chapter", "thesis"}:
        book = {"isbns": isbns(data.get("ISBN")), "edition": data.get("edition"),
                "publisher": data.get("publisher") or data.get("university"),
                "book_title": data.get("bookTitle"), "pages": data.get("pages"),
                "editors": [c.get("name") or " ".join(filter(None, (c.get("firstName"), c.get("lastName"))))
                            for c in creators if c.get("creatorType") == "editor"]}
    return {**book, "id": source_id + ":" + key, "doi": doi or None,
            "title": data.get("title") or "未命名文献", "authors": authors,
            "year": int(date.group(0)) if date else None,
            "abstract": data.get("abstractNote", ""), "type": data.get("itemType"),
            "venue": data.get("publicationTitle") or data.get("proceedingsTitle") or data.get("bookTitle"),
            "metadata_status": "imported", "urls": {"landing": data.get("url", "")},
            "sources": [{"provider": "zotero", "source_id": source_id, "key": key}]}


class ZoteroImportMixin:
    def _new_zotero_client(self):
        from .zotero_client import ZoteroClient
        return self.__dict__.get("_zotero_client_factory", ZoteroClient)()

    def _zotero_inventory(self, client, snapshot):
        """Resolve existing local files, never an attachment download route."""
        from .zotero_client import local_path_from_url
        totals = Counter(items=len(snapshot["items"]), collections=len(snapshot["collections"]))
        inventory = {}
        for raw in snapshot["items"]:
            data = item_data(raw)
            kind = data.get("itemType")
            if kind not in CHILD_TYPES:
                totals["bibliographic_items"] += 1
                continue
            if kind != "attachment":
                totals["notes"] += 1
                continue
            key = item_key(raw)
            info = {"key": key, "source_path": None, "status": "non_pdf", "error": ""}
            totals["attachments"] += 1
            if data.get("contentType") != "application/pdf":
                totals["non_pdf"] += 1
            else:
                totals["pdf_attachments"] += 1
                if not data.get("parentItem"):
                    totals["standalone_pdf"] += 1
                if data.get("linkMode") == "linked_url":
                    info["status"] = "url_only"
                    totals["url_only"] += 1
                else:
                    try:
                        enclosure = raw.get("links", {}).get("enclosure", {}).get("href", "")
                        path = local_path_from_url(enclosure) if enclosure.startswith("file:") else client.attachment_path(key)
                        info["source_path"] = str(path) if path else None
                        if path and path.is_file():
                            info.update(status="local", size=path.stat().st_size)
                            totals["local_pdf_files"] += 1
                            totals["local_pdf_bytes"] += info["size"]
                        else:
                            info["status"] = "missing_local_pdf"
                            totals["missing_local_pdf"] += 1
                    except OSError as exc:
                        info.update(status="failed", error=f"local_file_unreadable: {exc}")
                        totals["failed"] += 1
                    # Client errors abort the snapshot instead of declaring an
                    # unavailable API to mean that hundreds of files are absent.
            inventory[key] = info
        for key in ("bibliographic_items", "pdf_attachments", "local_pdf_files", "missing_local_pdf",
                    "url_only", "local_pdf_bytes", "notes", "non_pdf", "standalone_pdf", "failed"):
            totals.setdefault(key, 0)
        return dict(totals), inventory

    def _zotero_links(self):
        # Old imports may point to paper IDs that have since merged by DOI.
        with self.store.tx() as db:
            return db.execute("""
                SELECT json_extract(z.data,'$.source_id') AS source_id, p.id AS paper_id
                FROM records z
                LEFT JOIN aliases a ON a.alias=json_extract(z.data,'$.paper_id')
                JOIN papers p ON p.id=coalesce(a.paper_id,json_extract(z.data,'$.paper_id'))
                WHERE z.kind='zotero_items' AND json_extract(z.data,'$.status')='imported'
                  AND json_extract(z.data,'$.library_id')='users/0'
                ORDER BY z.rowid DESC
            """).fetchall()

    def zotero_paper_ids(self, source_id):
        if not source_id:
            raise ValueError("请指定已关联的 Zotero 个人文库。")
        return list(dict.fromkeys(row["paper_id"] for row in self._zotero_links()
                                  if row["source_id"] == source_id))

    def zotero_status(self):
        client = self._new_zotero_client()
        try:
            status = {**client.probe(), "ready": True, "code": "ready", "message": "本机 Zotero 已连接。"}
        except ZoteroError as exc:
            status = {"ready": False, "code": exc.code, "message": str(exc),
                      "source_id": None, "source_label": None}
        finally:
            client.close()
        source_id = status["source_id"]
        links = self._zotero_links()
        imports = self.jobs(kind="zotero_import")
        latest = next((job for job in imports if job["status"] in {"queued", "running", "pausing"}),
                      imports[0] if imports else None)
        completed = next((job for job in imports if job["status"] == "completed"
                          and (job.get("result") or {}).get("source_id") == source_id), None)
        return {**status, "total_linked": len(links),
                "linked_count": sum(row["source_id"] == source_id for row in links) if source_id else 0,
                "last_synced_at": completed["updated_at"] if completed else None,
                "latest_job": self.public_job(latest) if latest else None}

    def zotero_preview(self):
        client = self._new_zotero_client()
        try:
            snapshot = client.snapshot()
            totals, inventory = self._zotero_inventory(client, snapshot)
            return {"status": "ready", "source_id": snapshot["source_id"], "version": snapshot["version"],
                    "totals": totals, "collections": [item_data(c) for c in snapshot["collections"]]}
        finally:
            if hasattr(client, "close"):
                client.close()

    def _backup_zotero_destination(self):
        path = self.state / "backups" / ("before_zotero_" + uuid.uuid4().hex + ".sqlite3")
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.store.lock:
            source = sqlite3.connect(self.store.path.as_uri() + "?mode=ro", uri=True)
            target = sqlite3.connect(path)
            try:
                source.backup(target)
            finally:
                target.close()
                source.close()
        return str(path)

    def import_zotero(self, *, wait=False, timeout=3600, source_id=None):
        with self._lock:
            active = next((j for j in self.jobs(kind="zotero_import")
                           if j["status"] in ("queued", "running", "pausing")), None)
            if active and source_id and active["params"].get("source_id") not in (None, source_id):
                raise ValueError("另一份 Zotero 文库正在导入，请等待完成后重新预览。")
            if active is None:
                backup = self._backup_zotero_destination()
                params = {"library": "personal", "copy_pdfs": True}
                if source_id:
                    params["source_id"] = source_id
                active = self._new_job("zotero_import", None, params,
                                       {"index": 0, "stage": "snapshot", "backup_path": backup})
        return self.wait(active["id"], timeout) if wait else active

    def _get_optional(self, kind, key):
        try:
            return self.store.get(kind, key)
        except KeyError:
            return None

    def _import_zotero_item(self, raw, snapshot, jid):
        source_id, key = snapshot["source_id"], item_key(raw)
        sid = source_id + ":" + key
        data = item_data(raw)
        prior = self._get_optional("zotero_items", sid)
        incoming = mapped_paper(raw, source_id)
        existing = []
        for alias in (prior.get("paper_id") if prior else None, sid,
                      "doi:" + incoming["doi"] if incoming.get("doi") else None):
            if alias:
                try:
                    candidate = self.store.paper(alias)
                    if candidate["id"] not in {p["id"] for p in existing}:
                        existing.append(candidate)
                except KeyError:
                    pass
        conflict = any(incoming.get("doi") and old.get("doi") and
                       doi_normalize(old["doi"]) != incoming["doi"] for old in existing)
        fingerprint = digest(data)
        record = {"id": sid, "source_id": source_id, "library_id": snapshot["library_id"], "key": key,
                  "version": raw.get("version", data.get("version")), "fingerprint": fingerprint,
                  "raw": raw, "collections": data.get("collections", []),
                  "tags": [t["tag"] for t in data.get("tags", []) if t.get("tag")], "updated_at": now()}
        if conflict:
            record.update(paper_id=existing[0]["id"], status="identity_conflict", error="source_doi_conflict")
            self.store.put("zotero_items", record)
            return {"key": key, "paper_id": record["paper_id"], "title": incoming["title"],
                    "action": "conflict", "error": "source_doi_conflict"}
        if prior and prior.get("fingerprint") == fingerprint and existing and prior.get("status") != "identity_conflict":
            paper = existing[0]
            # Reimporting an unchanged legacy record should still recover its
            # missing ISBN, edition and book/section context.
            missing = {field:incoming[field] for field in ("isbns","edition","book_title","publisher","editors","pages")
                       if incoming.get(field) and not paper.get(field)}
            if missing:
                paper = self.store.upsert_paper({"id":paper["id"], **missing})
            action = "created" if prior.get("created_by_job") == jid else "duplicate"
        else:
            if existing:
                old = existing[0]
                # Retain the incoming source alias and DOI identity bridge, but
                # never overwrite an existing canonical value with Zotero data.
                for field in list(incoming):
                    if field in ("id", "doi", "sources"):
                        continue
                    if isinstance(incoming[field], dict):
                        incoming[field] = {k: v for k, v in incoming[field].items() if not (old.get(field) or {}).get(k)}
                    elif old.get(field):
                        incoming.pop(field)
            paper = self.store.upsert_paper(incoming)
            action = "linked" if existing or paper["id"] != sid else "created"
        record.update(paper_id=paper["id"], status="imported",
                      created_by_job=(prior or {}).get("created_by_job") or (jid if action == "created" else None))
        self.store.put("zotero_items", record)
        return {"key": key, "paper_id": paper["id"], "title": paper["title"], "action": action}

    def _copy_zotero_object(self, source, sha):
        target = self.root / "downloads" / "zotero" / (sha + ".pdf")
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            if file_hash(target) != sha:
                raise ValueError("destination_hash_conflict: " + str(target))
            return target, False
        # Existing downloads may predate this importer. Reuse their bytes after
        # a fresh integrity check, without renaming or changing their records.
        with self.store.tx() as db:
            existing = [json.loads(row[0]) for row in db.execute(
                "SELECT data FROM records WHERE kind='files' AND json_extract(data,'$.sha256')=?", (sha,))]
        for record in existing:
            if not record.get("path"):
                continue
            candidate = Path(record["path"]).resolve()
            if candidate.is_relative_to((self.root / "downloads").resolve()) and candidate.is_file() and file_hash(candidate) == sha:
                return candidate, False
        temporary = target.with_name(sha + "." + uuid.uuid4().hex + ".tmp")
        try:
            shutil.copyfile(source, temporary)
            if file_hash(temporary) != sha:
                raise ValueError("source_file_changed_during_copy")
            # Worker lock serializes imports. Still never overwrite an object
            # if another writer supplied it while this source was being copied.
            if target.exists():
                if file_hash(target) != sha:
                    raise ValueError("destination_hash_conflict: " + str(target))
                return target, False
            temporary.replace(target)
            return target, True
        finally:
            temporary.unlink(missing_ok=True)

    def _import_zotero_attachment(self, raw, snapshot, jid):
        data, key, source_id = item_data(raw), item_key(raw), snapshot["source_id"]
        sid = source_id + ":" + key
        info = dict(snapshot["attachment_inventory"][key])
        if info["status"] == "failed" and info.get("source_path"):
            # An unreadable path is a retryable observation, not an immutable
            # property of the source snapshot.
            source = Path(info["source_path"])
            if source.is_file():
                info.update(status="local", size=source.stat().st_size, error="")
            else:
                info.update(status="missing_local_pdf", error="source_file_missing")
        parent = self._get_optional("zotero_items", source_id + ":" + str(data.get("parentItem", "")))
        source_conflict = bool(parent and parent.get("status") == "identity_conflict")
        # A conflicting source must not overwrite the established file record
        # (including the user's selected main text) of the former association.
        paper = self.store.paper(parent["paper_id"]) if parent and parent.get("paper_id") and not source_conflict else None
        record = {"id": sid, "source_id": source_id, "key": key, "parent_key": data.get("parentItem"),
                  "paper_id": paper["id"] if paper else None, "title": data.get("title", ""),
                  "filename": data.get("filename", ""), "role": attachment_role(data, item_data(parent["raw"]) if parent else None),
                  "status": info["status"], "source_path": info.get("source_path"), "error": info.get("error", ""),
                  "raw": raw, "file_id": None, "identity_status": "unverified", "updated_at": now()}
        record["source_status"] = info["status"]
        copied = False
        previous = self._get_optional("zotero_attachments", sid)
        # Losing the Zotero original must never disconnect an independently
        # preserved project copy. Keep source availability as a separate fact.
        if info["status"] != "local" and not source_conflict and previous and previous.get("file_id"):
            old_file = self._get_optional("files", previous["file_id"])
            if old_file and old_file.get("paper_id") == record["paper_id"] and old_file.get("path"):
                archived = Path(old_file["path"]).resolve()
                if (archived.is_relative_to((self.root / "downloads").resolve()) and archived.is_file()
                        and file_hash(archived) == old_file.get("sha256")):
                    record.update({k: old_file.get(k) for k in ("path", "sha256", "status", "identity_status", "error")})
                    record["file_id"] = old_file["id"]
        if info["status"] == "local":
            source = Path(info["source_path"])
            if not source.is_file():
                record.update(status="missing_local_pdf", source_status="missing_local_pdf", error="source_file_missing")
            else:
                sha = file_hash(source)
                target, copied = self._copy_zotero_object(source, sha)
                file_id = "zfile_" + digest([paper["id"] if paper else sid, sha])
                prior_file = self._get_optional("files", file_id)
                identity_fingerprint = digest([paper.get("doi"), paper.get("title")]) if paper else None
                if paper and work_kind(paper) in {"book", "chapter"}:
                    identity_fingerprint = digest([identity_fingerprint, paper.get("type"), paper.get("isbns"),
                                                   paper.get("edition"), paper.get("authors"), paper.get("editors")])
                if prior_file and prior_file.get("identity_fingerprint") == identity_fingerprint:
                    check = {"valid": prior_file.get("identity_status") == "verified",
                             "identity_status": prior_file["identity_status"], "error": prior_file.get("error", ""),
                             "page_count": prior_file.get("page_count", 0)}
                elif paper:
                    check = validate_pdf(target, paper)
                else:
                    check = {"valid": False, "identity_status": "unverified", "page_count": 0,
                             "error": "source_doi_conflict" if source_conflict else "attachment_parent_missing"}
                status = "success" if check["valid"] else ("identity_mismatch" if check["identity_status"] == "mismatch" else "identity_unverified")
                file_record = {"id": file_id, "paper_id": record["paper_id"], "provider": "zotero", "source_url": "",
                               "path": str(target), "sha256": sha, "status": status, "identity_status": check["identity_status"],
                               "identity_fingerprint": identity_fingerprint, "page_count": check.get("page_count", 0),
                               "error": check.get("error", ""), "retryable": False,
                               "primary_eligible": (prior_file or {}).get("primary_eligible", False),
                               "created_at": (prior_file or {}).get("created_at", now())}
                self.store.put("files", file_record)
                record.update(file_id=file_id, path=str(target), sha256=sha, status=status,
                              identity_status=check["identity_status"], error=check.get("error", ""))
        self.store.put("zotero_attachments", record)
        return {k: record.get(k) for k in ("key", "paper_id", "title", "filename", "role", "status", "source_status", "file_id", "path", "sha256", "identity_status", "error")} | {"copied": copied}

    def _run_zotero_import(self, jid):
        job = self.job(jid)
        state = job["state"]
        if not state.get("snapshot_path"):
            if not self._checkpoint(jid, state, message="正在读取 Zotero 完整个人库与本地附件清单", progress=1):
                return
            client = self._new_zotero_client()
            try:
                snapshot = client.snapshot()
                expected = job["params"].get("source_id")
                if expected and snapshot["source_id"] != expected:
                    raise ZoteroError("预览后切换了 Zotero 文库，请重新预览当前文库再导入。")
                totals, inventory = self._zotero_inventory(client, snapshot)
                snapshot.update(source_totals=totals, attachment_inventory=inventory)
            finally:
                if hasattr(client, "close"):
                    client.close()
            path = self.state / "zotero" / jid / "snapshot.json"
            atomic_json(path, snapshot)
            state.update(snapshot_path=str(path), stage="items", index=0)
            if not self._checkpoint(jid, state, message="来源快照已保存", progress=5):
                return
        else:
            path = Path(state["snapshot_path"]).resolve()
            if not path.is_relative_to((self.state / "zotero").resolve()):
                raise ValueError("invalid_zotero_snapshot_path")
            snapshot = json.loads(path.read_text(encoding="utf-8"))
        source_id = snapshot["source_id"]
        for raw in snapshot["collections"]:
            data = item_data(raw)
            self.store.put("zotero_collections", {"id": source_id + ":" + item_key(raw), "source_id": source_id,
                           "key": item_key(raw), "name": data.get("name", ""),
                           "parentCollection": data.get("parentCollection") or None, "raw": raw})
        bibliography = [r for r in snapshot["items"] if item_data(r).get("itemType") not in CHILD_TYPES]
        attachments = [r for r in snapshot["items"] if item_data(r).get("itemType") == "attachment"]
        notes = [r for r in snapshot["items"] if item_data(r).get("itemType") in ("note", "annotation")]
        queue = [("item", r) for r in bibliography] + [("attachment", r) for r in attachments] + [("note", r) for r in notes]
        if (job.get("result") or {}).get("summary", {}).get("failed"):
            state["index"] = 0
        retry_parents = set(state.get("retry_parent_keys", []))
        for index in range(state.get("index", 0), len(queue)):
            kind, raw = queue[index]
            key = item_key(raw)
            kind_label = {"item": "文献", "attachment": "附件", "note": "笔记"}[kind]
            if not self._checkpoint(jid, state, progress=5 + int(88 * index / max(1, len(queue))),
                                    message=f"已处理 {index}/{len(queue)} 条 · 正在导入{kind_label}"):
                return
            receipt_id = jid + ":" + kind + ":" + key
            receipt = self._get_optional("zotero_import_results", receipt_id)
            retry_failed = bool(receipt and (receipt.get("status") == "failed" or receipt.get("action") == "failed"))
            if kind == "item" and retry_failed:
                retry_parents.add(key)
                state["retry_parent_keys"] = sorted(retry_parents)
                # Persist dependency invalidation before replacing the failed
                # parent receipt, including interruption during this retry.
                if not self._checkpoint(jid, state):
                    return
            retry_child = kind != "item" and item_data(raw).get("parentItem") in retry_parents
            if receipt is None or retry_failed or retry_child:
                try:
                    if kind == "item":
                        result = self._import_zotero_item(raw, snapshot, jid)
                    elif kind == "attachment":
                        result = self._import_zotero_attachment(raw, snapshot, jid)
                    else:
                        data = item_data(raw)
                        parent = self._get_optional("zotero_items", source_id + ":" + str(data.get("parentItem", "")))
                        self.store.put("zotero_notes", {"id": source_id + ":" + key, "source_id": source_id,
                                       "key": key, "paper_id": parent.get("paper_id") if parent else None, "raw": raw})
                        result = {"key": key, "status": "preserved"}
                except Exception as exc:
                    result = {"key": key, "action": "failed", "status": "failed", "error": f"{type(exc).__name__}: {exc}"}
                    if kind == "attachment":
                        data = item_data(raw)
                        self.store.put("zotero_attachments", {"id": source_id + ":" + key, "source_id": source_id,
                                       "key": key, "parent_key": data.get("parentItem"), "raw": raw,
                                       "title": data.get("title", ""), "status": "failed", "error": result["error"]})
                if kind == "attachment" and receipt and receipt.get("copied"):
                    result["copied"] = True
                receipt = {"id": receipt_id, "job_id": jid, "kind": kind, **result}
                self.store.put("zotero_import_results", receipt)
            state["index"] = index + 1
        state["retry_parent_keys"] = []
        if not self._checkpoint(jid, state, progress=94, message="正在核对附件与默认正文"):
            return
        with self.store.tx() as db:
            receipts = [json.loads(row[0]) for row in db.execute(
                "SELECT data FROM records WHERE kind='zotero_import_results' AND id GLOB ? ORDER BY rowid DESC",
                (jid + ":*",))]
        papers = sorted({r["paper_id"] for r in receipts if r.get("paper_id")})
        def primary_checkpoint(number, total):
            return self._checkpoint(jid, state, progress=94 + int(5 * number / max(1, total)),
                                    message=f"核对默认正文 {number}/{total}")
        if self.finalize_zotero_primaries(papers, checkpoint=primary_checkpoint) is False:
            return
        if getattr(self, "_reader", None):
            self._reader.knowledge.sync_zotero()
        summary = Counter({"bibliographic_items": len(bibliography), "collections": len(snapshot["collections"]),
                           "notes": len(notes), "standalone_pdf": snapshot["source_totals"]["standalone_pdf"]})
        for receipt in receipts:
            if receipt["kind"] == "item":
                summary[{"created": "created", "linked": "linked", "duplicate": "duplicates",
                         "conflict": "conflicts", "failed": "failed"}[receipt["action"]]] += 1
            elif receipt["kind"] == "attachment":
                status = receipt["status"]
                source_status = receipt.get("source_status")
                if source_status in ("missing_local_pdf", "url_only", "non_pdf"):
                    summary[source_status] += 1
                if receipt.get("sha256"):
                    summary["local_pdf_files"] += 1
                    summary["copied_pdf" if receipt.get("copied") else "reused_pdf"] += 1
                    summary["verified_pdf" if receipt.get("identity_status") == "verified" else "unverified_pdf"] += 1
                elif status not in ("missing_local_pdf", "url_only", "non_pdf"):
                    summary[status] += 1
            elif receipt.get("status") == "failed":
                summary["failed"] += 1
        for key in ("created", "linked", "duplicates", "conflicts", "failed", "local_pdf_files", "copied_pdf",
                    "reused_pdf", "verified_pdf", "unverified_pdf", "missing_local_pdf", "url_only", "non_pdf"):
            summary.setdefault(key, 0)
        report_path = self.root / "reports" / ("zotero_import_" + jid + ".json")
        result = {"source_id": source_id, "summary": dict(summary), "source_totals": snapshot["source_totals"],
                  "report_path": str(report_path), "snapshot_path": state["snapshot_path"], "backup_path": state["backup_path"]}
        atomic_json(report_path, {**result, "job_id": jid, "generated_at": now(), "source_version": snapshot["version"],
                                  "items": [r for r in receipts if r["kind"] == "item"],
                                  "attachments": [r for r in receipts if r["kind"] == "attachment"]})
        self._checkpoint(jid, state, status="partial" if summary["failed"] or summary["conflicts"] else "completed",
                         progress=100, message=f"导入完成：新增 {summary['created']}，关联已有 {summary['linked']}，重复 {summary['duplicates']}；本地 PDF {summary['local_pdf_files']}",
                         result=result)
