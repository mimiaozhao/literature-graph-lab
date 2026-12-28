"""Local literature catalogue and explicit selection of a paper's main PDF."""
from __future__ import annotations

from collections import defaultdict
import json
import unicodedata

from .store import now


def _search_text(value):
    if isinstance(value, list):
        value = " ".join(_search_text(part) for part in value)
    elif isinstance(value, dict):
        value = " ".join(_search_text(part) for part in value.values())
    return unicodedata.normalize("NFKC", str(value or "")).casefold()


class LibraryMixin:
    def _paper_records(self, kind, paper_id):
        with self.store.tx() as db:
            return [json.loads(row[0]) for row in db.execute(
                "SELECT data FROM records WHERE kind=? AND json_extract(data,'$.paper_id')=? ORDER BY rowid DESC",
                (kind, paper_id))]

    def _primary_from_records(self, paper_id, records, selection=None, *, force_hash=False):
        """Choose a default without hiding separately viewable attachments."""
        if selection:
            selected = next((row for row in records if row["id"] == selection.get("file_id")), None)
            if selected and self.verified_file_path(selected, force_hash=force_hash):
                return selected
        return next((row for row in records
                     if row.get("primary_eligible") is not False
                     and self.verified_file_path(row, force_hash=force_hash)), None)

    def primary_file(self, paper_id, *, force_hash=False):
        paper_id = self.store.canonical(paper_id)
        try:
            selected = self.store.get("primary_pdfs", paper_id)
        except KeyError:
            selected = None
        return self._primary_from_records(paper_id, self._paper_records("files", paper_id), selected, force_hash=force_hash)

    def _chapter_from_library(self, paper):
        from .books import book_isbns, work_kind
        from .providers import norm_title, normalize_doi
        if (work_kind(paper) != "chapter" or not paper.get("pages") or not normalize_doi(paper.get("doi"))
                or not callable(getattr(type(self.downloader), "recover_chapter", None))):
            return None
        title = norm_title(paper.get("book_title") or "")
        numbers = book_isbns(paper)
        if not title or not numbers:
            return None
        aliases = ["book-isbn:" + number + ":" + title for number in numbers]
        with self.store.tx() as db:
            ids = [row[0] for row in db.execute(
                "SELECT DISTINCT paper_id FROM aliases WHERE alias IN (SELECT value FROM json_each(?))",
                (json.dumps(aliases),))]
        # An ambiguous parent must never be chosen automatically.
        if len(ids) != 1:
            return None
        book = self.store.paper(ids[0])
        if norm_title(book.get("title") or "") != title:
            return None
        file = self.primary_file(ids[0])
        path = self.verified_file_path(file) if file else None
        if path:
            return self.downloader.recover_chapter(paper, self.root / "downloads", book, file, path)
        return None

    def is_primary_eligible(self, record):
        """Reading handoffs may not promote an unselected Zotero attachment."""
        if record.get("primary_eligible") is not False:
            return True
        paper_id = self.store.canonical(record["paper_id"])
        try:
            return self.store.get("primary_pdfs", paper_id).get("file_id") == record["id"]
        except KeyError:
            return False

    def _save_primary(self, paper_id, file_id, reason):
        return self.store.put("primary_pdfs", {"id": paper_id, "paper_id": paper_id,
                              "file_id": file_id, "reason": reason, "updated_at": now()})

    def _ensure_primary_evidence(self, record):
        try:
            text = self.store.get("texts", record["paper_id"])
        except KeyError:
            text = None
        if text and (text.get("file_id"), text.get("sha256")) == (record["id"], record["sha256"]):
            return text
        return self._extract_evidence(record)

    def _finalize_zotero_primary(self, paper_id, files, attachments, selected):
        existing = self._primary_from_records(paper_id, files, selected, force_hash=True)
        if existing:
            if not selected or selected.get("file_id") != existing["id"]:
                self._save_primary(paper_id, existing["id"], "existing_default")
            self._ensure_primary_evidence(existing)
            return existing
        files_by_id = {row["id"]: row for row in files}
        candidates = {}
        eligible_hashes = set()
        checked = {}
        for attachment in attachments:
            if attachment.get("role") == "supplement":
                continue
            record = files_by_id.get(attachment.get("file_id"))
            if not record:
                continue
            if record["id"] not in checked:
                checked[record["id"]] = bool(self.verified_file_path(record, force_hash=True))
            if checked[record["id"]]:
                eligible_hashes.add(record["sha256"])
                if attachment.get("role") == "main":
                    candidates.setdefault(record["sha256"], record)
        if len(candidates) == 1 and len(eligible_hashes) == 1:
            record = next(iter(candidates.values()))
            self._save_primary(paper_id, record["id"], "zotero_single_main")
            self._ensure_primary_evidence(record)
            return record
        return None

    def finalize_zotero_primary(self, paper_id):
        """Retain an established main text, or accept one unambiguous main PDF."""
        paper_id = self.store.paper(paper_id)["id"]
        with self._lock:
            try:
                selected = self.store.get("primary_pdfs", paper_id)
            except KeyError:
                selected = None
            return self._finalize_zotero_primary(paper_id, self._paper_records("files", paper_id),
                                                 self._paper_records("zotero_attachments", paper_id), selected)

    def finalize_zotero_primaries(self, paper_ids, checkpoint=None):
        """Finalize a whole import without loading every attachment for each paper."""
        paper_ids = set(paper_ids)
        with self._lock:
            files, attachments = defaultdict(list), defaultdict(list)
            for row in self.store.list("files"):
                if row.get("paper_id") in paper_ids:
                    files[row["paper_id"]].append(row)
            for row in self.store.list("zotero_attachments"):
                if row.get("paper_id") in paper_ids:
                    attachments[row["paper_id"]].append(row)
            selected = {row["paper_id"]: row for row in self.store.list("primary_pdfs")}
        results = {}
        for index, pid in enumerate(sorted(paper_ids)):
            if checkpoint and index % 20 == 0 and checkpoint(index, len(paper_ids)) is False:
                return False
            with self._lock:
                results[pid] = self._finalize_zotero_primary(pid, files[pid], attachments[pid], selected.get(pid))
        if checkpoint and checkpoint(len(paper_ids), len(paper_ids)) is False:
            return False
        return results

    def select_primary_pdf(self, paper_id, file_id):
        paper_id = self.store.paper(paper_id)["id"]
        with self._lock:
            record = self.store.get("files", file_id)
            if self.store.canonical(record.get("paper_id", "")) != paper_id:
                raise ValueError("所选 PDF 不属于这篇文献")
            if not self.verified_file_path(record, force_hash=True):
                raise ValueError("所选 PDF 的身份或文件完整性尚未通过核验")
            roles = [row.get("role") for row in self._paper_records("zotero_attachments", paper_id)
                     if row.get("file_id") == file_id]
            if roles and all(role == "supplement" for role in roles):
                raise ValueError("补充材料不能设为论文主文")
            self._save_primary(paper_id, file_id, "user_selected")
            self._ensure_primary_evidence(record)
        return self.library_paper(paper_id)

    def library_facets(self):
        collections = [{field: row.get(field) for field in ("key", "name", "parentCollection", "source_id")}
                       for row in self.store.list("zotero_collections")]
        collections.sort(key=lambda row: (_search_text(row.get("name")), row.get("source_id") or "", row.get("key") or ""))
        tags = sorted({tag for row in self.store.list("zotero_items") for tag in row.get("tags", [])
                       if isinstance(tag, str) and tag}, key=_search_text)
        return {"collections": collections, "tags": tags}

    def _library_sources(self):
        sources = defaultdict(list)
        for row in self.store.list("zotero_items"):
            if row.get("paper_id"):
                sources[row["paper_id"]].append(row)
        return sources

    def _decorate_library(self, papers, sources):
        graph = self.attach_downloads({"nodes": papers})
        file_views = {row["id"]: row for row in graph["files"]}
        paper_ids = {paper["id"] for paper in papers}
        attachments = defaultdict(list)
        for row in self.store.list("zotero_attachments"):
            if row.get("paper_id") in paper_ids:
                attachments[row["paper_id"]].append(row)
        collections = {row["id"]: row for row in self.store.list("zotero_collections")}
        for paper in papers:
            pid = paper["id"]
            paper["zotero_sources"] = [{field: row.get(field) for field in
                                        ("id", "source_id", "library_id", "key", "version", "collections", "tags")}
                                       for row in sources.get(pid, [])]
            paper["tags"] = sorted({tag for row in sources.get(pid, []) for tag in row.get("tags", [])
                                    if isinstance(tag, str)}, key=_search_text)
            member_ids = {str(row["source_id"]) + ":" + key for row in sources.get(pid, [])
                          for key in row.get("collections", [])}
            paper["collections"] = [{field: row.get(field) for field in
                                     ("id", "key", "name", "source_id", "parentCollection")}
                                    for key, row in collections.items() if key in member_ids]
            paper["attachments"] = []
            roles = defaultdict(list)
            for row in attachments[pid]:
                roles[row.get("file_id")].append(row.get("role"))
            for row in attachments[pid]:
                view = file_views.get(row.get("file_id"), {})
                available = bool(view.get("available"))
                item = {field: row.get(field) for field in
                        ("id", "key", "source_id", "parent_key", "title", "filename", "role", "status", "source_status",
                         "identity_status", "file_id", "sha256", "error")}
                item.update(available=available, pdf_url=view.get("pdf_url"),
                            is_primary=bool(available and row.get("file_id") == paper["download"].get("file_id")),
                            can_select_primary=bool(available and not all(role == "supplement"
                                                                        for role in roles[row.get("file_id")])))
                paper["attachments"].append(item)
        return papers

    def library_papers(self, q="", collection="", tag="", fulltext="", offset=0, limit=50):
        offset, limit = int(offset), int(limit)
        if offset < 0 or not 1 <= limit <= 200:
            raise ValueError("分页须满足 offset ≥ 0 且 1 ≤ limit ≤ 200")
        fulltext = {"downloaded": "available", "not_downloaded": "missing", "attention": "unverified"}.get(fulltext, fulltext)
        if fulltext not in ("", "all", "available", "missing", "unverified"):
            raise ValueError("全文筛选无效")
        with self.store.tx() as db:
            papers = [json.loads(row[0]) for row in db.execute("SELECT data FROM papers ORDER BY rowid DESC")]
        sources = self._library_sources()
        query = _search_text(q).strip()
        filtered = []
        for paper in papers:
            rows = sources.get(paper["id"], [])
            if query and query not in _search_text([paper.get("title"), paper.get("authors"), paper.get("doi")]):
                continue
            if collection and not any(collection in row.get("collections", []) or
                                      collection in [str(row["source_id"]) + ":" + key for key in row.get("collections", [])]
                                      for row in rows):
                continue
            if tag and not any(tag in row.get("tags", []) for row in rows):
                continue
            filtered.append(paper)
        if fulltext not in ("", "all"):
            filtered = self.attach_downloads({"nodes": filtered})["nodes"]
            filtered = [paper for paper in filtered if
                        (fulltext == "available" and paper["download"]["status"] == "downloaded") or
                        (fulltext == "missing" and paper["download"]["status"] != "downloaded") or
                        (fulltext == "unverified" and paper["download"]["status"] == "unverified")]
        return {"papers": self._decorate_library(filtered[offset:offset + limit], sources),
                "total": len(filtered), "offset": offset, "limit": limit}

    def library_paper(self, paper_id):
        paper = self.store.paper(paper_id)
        return self._decorate_library([paper], self._library_sources())[0]
