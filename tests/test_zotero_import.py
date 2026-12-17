"""One-way Zotero ingestion exercised with real SQLite and parseable PDFs."""
import copy
import hashlib
import json
import sqlite3
from pathlib import Path

import fitz
import pytest

from litgraph.service import LiteratureLab


SOURCE = "zotero:users/12345"
TITLE = "A precise mechanical metamaterial study"


class NoNetworkProviders:
    request_count = 0

    def resolve(self, *args, **kwargs):
        raise AssertionError("Zotero import must not query external providers")

    def neighbors(self, *args, **kwargs):
        raise AssertionError("Zotero import must not expand citation graphs")


class FakeClient:
    def __init__(self, snapshot, paths=None):
        self.value = snapshot
        self.paths = paths or {}
        self.snapshot_calls = 0
        self.path_calls = []
        self.close_calls = 0

    def snapshot(self):
        self.snapshot_calls += 1
        return copy.deepcopy(self.value)

    def attachment_path(self, key):
        self.path_calls.append(key)
        return self.paths.get(key)

    def close(self):
        self.close_calls += 1


def make_snapshot(items, collections=None):
    return {"source_id": SOURCE, "library_id": "users/0", "version": 7,
            "captured_at": "2026-10-11T00:00:00+00:00", "totals": {},
            "items": items, "collections": collections or []}


def zotero_item(key, title=TITLE, doi="10.5555/main", **fields):
    return {"key": key, "version": 2,
            "library": {"id": 12345, "type": "user"},
            "data": {"key": key, "itemType": "journalArticle", "title": title,
                     "DOI": doi, "date": "2024-05-17", "creators": [],
                     "tags": [], "collections": [], **fields}}


def zotero_attachment(key, parent, path=None, title="Full Text PDF", **fields):
    raw = {"key": key, "version": 3,
           "data": {"key": key, "itemType": "attachment", "parentItem": parent,
                    "title": title, "filename": path.name if path else key + ".pdf",
                    "linkMode": "imported_file", "contentType": "application/pdf", **fields}}
    if path:
        raw["links"] = {"enclosure": {"href": path.as_uri(), "type": "application/pdf"}}
    return raw


def make_pdf(path, doi="10.5555/main", title=TITLE, variant=""):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((30, 45), title, fontsize=14)
    page.insert_text((30, 90), "https://doi.org/" + doi)
    page.insert_text((30, 125), "Results of the controlled fixture study. " + variant)
    doc.save(path)
    doc.close()
    return path


def setup_lab(tmp_path, snapshot, paths=None):
    lab = LiteratureLab(tmp_path / "destination", providers=NoNetworkProviders())
    client = FakeClient(snapshot, paths)
    lab._zotero_client_factory = lambda: client
    return lab, client


def imported(lab):
    result = lab.import_zotero(wait=True, timeout=10)
    assert result["status"] in {"completed", "partial"}, result
    return result


def attachment(lab, key):
    return lab.store.get("zotero_attachments", SOURCE + ":" + key)


def test_metadata_doi_aliases_notes_backup_and_repeat_are_preserved(tmp_path):
    path = make_pdf(tmp_path / "中文目录" / "正文 文献.pdf")
    original_bytes = path.read_bytes()
    collections = [
        {"key": "COLLECT1", "data": {"key": "COLLECT1", "name": "力学", "parentCollection": False}},
        {"key": "COLLECT2", "data": {"key": "COLLECT2", "name": "超材料", "parentCollection": "COLLECT1"}},
    ]
    paper = zotero_item("PAPER001", doi="HTTPS://DOI.ORG/10.5555/MAIN",
                        abstractNote="Source abstract fills an empty destination field.",
                        creators=[{"creatorType": "author", "firstName": "New", "lastName": "Author"}],
                        tags=[{"tag": "可重复"}], collections=["COLLECT2"],
                        publicationTitle="Journal of Source Metadata", url="https://example.org/source",
                        extra="Keep complete original metadata")
    note = {"key": "NOTE0001", "data": {"key": "NOTE0001", "itemType": "note",
                                        "parentItem": "PAPER001", "note": "<p>实验笔记</p>"}}
    items = [paper, zotero_item("PAPER002", doi="doi:10.5555/main"),
             zotero_item("PAPER003", title="A separate literature item", doi="10.5555/separate"),
             zotero_attachment("ATTACH01", "PAPER001", path),
             zotero_attachment("ATTACH02", "PAPER002", path), note]
    lab, client = setup_lab(tmp_path, make_snapshot(items, collections))
    try:
        old = lab.store.upsert_paper({"id": "legacy:main", "doi": "10.5555/main", "title": TITLE,
                                      "authors": ["Curated Author"], "year": None, "abstract": "",
                                      "metadata_status": "resolved", "urls": {"landing": "https://example.org/curated"},
                                      "sources": [{"provider": "curated"}], "metrics": {"fixture": {"citation_count": 12}}})
        graph = lab.create_graph(old["id"])
        before_nodes = lab.store.node_ids(graph["id"])
        first = imported(lab)
        assert first["result"]["summary"]["created"] == 1
        assert first["result"]["summary"]["linked"] == 2
        assert first["result"]["summary"]["copied_pdf"] == 1
        assert first["result"]["summary"]["reused_pdf"] == 1
        after = lab.store.paper(old["id"])
        assert after["title"] == TITLE and after["authors"] == ["Curated Author"]
        assert after["metadata_status"] == "resolved" and after["metrics"] == old["metrics"]
        assert after["year"] == 2024 and after["abstract"] == paper["data"]["abstractNote"]
        assert after["urls"]["landing"] == "https://example.org/curated"
        assert after["venue"] == "Journal of Source Metadata"
        assert lab.store.paper(SOURCE + ":PAPER001")["id"] == old["id"]
        assert lab.store.paper(SOURCE + ":PAPER002")["id"] == old["id"]
        source = lab.store.get("zotero_items", SOURCE + ":PAPER001")
        assert source["raw"] == paper and source["tags"] == ["可重复"] and source["collections"] == ["COLLECT2"]
        assert lab.store.get("zotero_collections", SOURCE + ":COLLECT2")["parentCollection"] == "COLLECT1"
        assert lab.store.get("zotero_notes", SOURCE + ":NOTE0001")["raw"] == note
        assert lab.store.node_ids(graph["id"]) == before_nodes
        assert lab.store.graph(graph["id"])["edges"] == []
        assert lab.primary_file(old["id"])["identity_status"] == "verified"
        backup = Path(first["result"]["backup_path"])
        with sqlite3.connect(backup) as db:
            assert db.execute("SELECT COUNT(*) FROM papers").fetchone()[0] == 1
        report = json.loads(Path(first["result"]["report_path"]).read_text(encoding="utf-8"))
        assert len(report["items"]) == 3 and len(report["attachments"]) == 2
        files_before = lab.store.list("files")
        second = imported(lab)
        assert second["result"]["summary"]["duplicates"] == 3
        assert second["result"]["summary"]["created"] == second["result"]["summary"]["copied_pdf"] == 0
        assert len(lab.store.list("files")) == len(files_before) == 1
        objects = list((lab.root / "downloads" / "zotero").glob("*.pdf"))
        assert len(objects) == 1 and objects[0].stem == hashlib.sha256(original_bytes).hexdigest()
        assert path.read_bytes() == original_bytes
        assert client.path_calls == [] and client.snapshot_calls == 2
    finally:
        lab.close()


def test_missing_linked_no_doi_wrong_and_corrupt_pdfs_remain_unverified(tmp_path):
    no_doi = make_pdf(tmp_path / "no-doi.pdf", doi="10.5555/incidental")
    wrong = make_pdf(tmp_path / "wrong.pdf", doi="10.5555/other")
    corrupt = tmp_path / "corrupt.pdf"
    corrupt.write_bytes(b"not a PDF")
    missing = tmp_path / "missing.pdf"
    items = [zotero_item("PAPER001", doi=""), zotero_item("PAPER002"), zotero_item("PAPER003"),
             zotero_item("PAPER004", doi="10.5555/missing"),
             zotero_attachment("ATTACH01", "PAPER001", no_doi),
             zotero_attachment("ATTACH02", "PAPER002", wrong),
             zotero_attachment("ATTACH03", "PAPER003", corrupt),
             zotero_attachment("ATTACH04", "PAPER004", missing),
             zotero_attachment("ATTACH05", "PAPER004", linkMode="linked_url", url="https://example.org/file.pdf"),
             zotero_attachment("ATTACH06", "PAPER004", contentType="text/html")]
    lab, client = setup_lab(tmp_path, make_snapshot(items))
    try:
        job = imported(lab)
        assert job["result"]["summary"]["local_pdf_files"] == 3
        assert job["result"]["summary"]["unverified_pdf"] == 3
        assert attachment(lab, "ATTACH01")["error"] == "expected_doi_required_for_automatic_verification"
        assert attachment(lab, "ATTACH02")["identity_status"] == "mismatch"
        assert attachment(lab, "ATTACH03")["error"] == "not_a_pdf"
        assert attachment(lab, "ATTACH04")["status"] == "missing_local_pdf"
        assert attachment(lab, "ATTACH05")["status"] == "url_only"
        assert attachment(lab, "ATTACH06")["status"] == "non_pdf"
        assert all(not lab.primary_file(SOURCE + ":PAPER00" + str(i)) for i in range(1, 5))
        assert client.path_calls == []
        assert len(lab.store.list("zotero_attachments")) == 6
    finally:
        lab.close()


def test_supplement_and_multiple_main_versions_cannot_become_default(tmp_path):
    main = make_pdf(tmp_path / "main.pdf")
    supplement = make_pdf(tmp_path / "supplement.pdf", variant="Supplemental tables")
    version = make_pdf(tmp_path / "revision.pdf", doi="10.5555/multi", variant="Revised typesetting")
    other = make_pdf(tmp_path / "original.pdf", doi="10.5555/multi", variant="Original typesetting")
    unknown = make_pdf(tmp_path / "unknown.pdf", doi="10.5555/unknown")
    items = [zotero_item("PAPER001"), zotero_item("PAPER002", doi="10.5555/multi"),
             zotero_item("PAPER003", doi="10.5555/unknown"),
             zotero_attachment("ATTACH01", "PAPER001", main),
             zotero_attachment("ATTACH02", "PAPER001", supplement, title="Supporting Information"),
             zotero_attachment("ATTACH03", "PAPER002", version),
             zotero_attachment("ATTACH04", "PAPER002", other),
             zotero_attachment("ATTACH05", "PAPER003", unknown, title="Unclassified document")]
    lab, _ = setup_lab(tmp_path, make_snapshot(items))
    try:
        imported(lab)
        first = lab.primary_file(SOURCE + ":PAPER001")
        assert first["id"] == attachment(lab, "ATTACH01")["file_id"]
        assert attachment(lab, "ATTACH02")["role"] == "supplement"
        assert attachment(lab, "ATTACH02")["identity_status"] == "verified"
        assert lab.primary_file(SOURCE + ":PAPER002") is None
        assert lab.primary_file(SOURCE + ":PAPER003") is None
        with pytest.raises(ValueError, match="补充"):
            lab.select_primary_pdf(SOURCE + ":PAPER001", attachment(lab, "ATTACH02")["file_id"])
    finally:
        lab.close()


def test_established_main_is_retained_and_never_overwritten(tmp_path):
    existing = make_pdf(tmp_path / "established.pdf", variant="Original local main text")
    new = make_pdf(tmp_path / "new-main.pdf", variant="Different source version")
    supplement = make_pdf(tmp_path / "supporting.pdf", variant="Supplementary data")
    items = [zotero_item("PAPER001"), zotero_attachment("ATTACH01", "PAPER001", new),
             zotero_attachment("ATTACH02", "PAPER001", supplement, title="Supplementary material")]
    lab, _ = setup_lab(tmp_path, make_snapshot(items))
    try:
        paper = lab.store.upsert_paper({"id": "doi:10.5555/main", "doi": "10.5555/main", "title": TITLE})
        saved = lab.import_pdf(existing, paper["id"])
        saved_path = Path(saved["path"])
        original_bytes = saved_path.read_bytes()
        imported(lab)
        assert lab.primary_file(paper["id"])["id"] == saved["id"]
        assert saved_path.read_bytes() == original_bytes
        assert len(lab.files(paper["id"])) == 3
    finally:
        lab.close()


def test_pause_resume_uses_snapshot_and_receipt_when_checkpoint_lags(tmp_path, monkeypatch):
    items = [zotero_item("PAPER001"), zotero_item("PAPER002", doi="10.5555/second")]
    lab, client = setup_lab(tmp_path, make_snapshot(items))
    original = lab._import_zotero_item
    seen = []

    def paused(raw, snapshot, jid):
        seen.append(raw["key"])
        result = original(raw, snapshot, jid)
        if raw["key"] == "PAPER001":
            lab.pause(jid)
        return result

    monkeypatch.setattr(lab, "_import_zotero_item", paused)
    try:
        job = lab.import_zotero(wait=True, timeout=10)
        assert job["status"] == "paused" and job["state"]["index"] == 1
        assert Path(job["state"]["snapshot_path"]).is_file()
        lab._futures[job["id"]].result(timeout=5)
        # Simulate a process interruption after durable receipt storage but
        # before the queue index checkpoint was written.
        job["state"]["index"] = 0
        lab.store.put("jobs", job)
        client.value = make_snapshot([zotero_item("UNSEEN01", doi="10.5555/changed-source")])
        lab.resume(job["id"])
        done = lab.wait(job["id"], 10)
        assert done["status"] == "completed" and done["state"]["index"] == 2
        assert seen == ["PAPER001", "PAPER002"]
        assert client.snapshot_calls == 1
        assert len(lab.store.list("zotero_import_results")) == 2
        assert done["result"]["summary"]["created"] == 2
        with pytest.raises(KeyError):
            lab.store.paper(SOURCE + ":UNSEEN01")
    finally:
        lab.close()


def test_source_key_changed_doi_does_not_reuse_cached_verified_attachment(tmp_path):
    path = make_pdf(tmp_path / "main.pdf")
    items = [zotero_item("PAPER001"), zotero_attachment("ATTACH01", "PAPER001", path)]
    lab, client = setup_lab(tmp_path, make_snapshot(items))
    try:
        imported(lab)
        assert attachment(lab, "ATTACH01")["identity_status"] == "verified"
        established = lab.primary_file(SOURCE + ":PAPER001")
        established_bytes = Path(established["path"]).read_bytes()
        client.value["items"][0]["data"]["DOI"] = "10.5555/different"
        second = imported(lab)
        assert second["status"] == "partial" and second["result"]["summary"]["conflicts"] == 1
        assert lab.store.paper(SOURCE + ":PAPER001")["doi"] == "10.5555/main"
        assert lab.store.get("zotero_items", SOURCE + ":PAPER001")["status"] == "identity_conflict"
        assert attachment(lab, "ATTACH01")["identity_status"] != "verified"
        assert attachment(lab, "ATTACH01")["paper_id"] is None
        assert lab.primary_file(SOURCE + ":PAPER001")["id"] == established["id"]
        assert lab.store.get("files", established["id"])["identity_status"] == "verified"
        assert Path(established["path"]).read_bytes() == established_bytes
        with pytest.raises(KeyError):
            lab.store.paper("doi:10.5555/different")
    finally:
        lab.close()


def test_partial_resume_retries_failed_attachment_and_keeps_successful_receipt(tmp_path, monkeypatch):
    path = make_pdf(tmp_path / "main.pdf")
    items = [zotero_item("PAPER001"), zotero_attachment("ATTACH01", "PAPER001", path)]
    lab, client = setup_lab(tmp_path, make_snapshot(items))
    real_copy = lab._copy_zotero_object
    copy_calls = 0

    def interrupted_copy(source, sha):
        nonlocal copy_calls
        copy_calls += 1
        if copy_calls == 1:
            raise OSError("temporary destination write error")
        return real_copy(source, sha)

    monkeypatch.setattr(lab, "_copy_zotero_object", interrupted_copy)
    try:
        partial = imported(lab)
        assert partial["status"] == "partial" and partial["result"]["summary"]["failed"] == 1
        item_receipt = lab.store.get("zotero_import_results", partial["id"] + ":item:PAPER001")
        lab._futures[partial["id"]].result(timeout=5)
        lab.resume(partial["id"])
        completed = lab.wait(partial["id"], 10)
        assert completed["status"] == "completed", completed
        assert completed["result"]["summary"]["failed"] == 0
        assert completed["result"]["summary"]["created"] == 1
        assert copy_calls == 2 and client.snapshot_calls == 1
        assert lab.store.get("zotero_import_results", partial["id"] + ":item:PAPER001") == item_receipt
        assert len(lab.store.list("files")) == 1
        assert lab.primary_file(SOURCE + ":PAPER001")["identity_status"] == "verified"
    finally:
        lab.close()


def test_partial_resume_reconnects_children_after_parent_retry(tmp_path, monkeypatch):
    path = make_pdf(tmp_path / "main.pdf")
    note = {"key": "NOTE0001", "data": {"key": "NOTE0001", "itemType": "note",
                                        "parentItem": "PAPER001", "note": "<p>Preserved note</p>"}}
    items = [zotero_item("PAPER001"), zotero_attachment("ATTACH01", "PAPER001", path), note]
    lab, client = setup_lab(tmp_path, make_snapshot(items))
    real_item = lab._import_zotero_item
    item_calls = 0

    def interrupted_item(raw, snapshot, jid):
        nonlocal item_calls
        item_calls += 1
        if item_calls == 1:
            raise OSError("temporary item write error")
        return real_item(raw, snapshot, jid)

    monkeypatch.setattr(lab, "_import_zotero_item", interrupted_item)
    try:
        partial = imported(lab)
        assert partial["status"] == "partial" and partial["result"]["summary"]["failed"] == 1
        assert attachment(lab, "ATTACH01")["paper_id"] is None
        lab._futures[partial["id"]].result(timeout=5)
        lab.resume(partial["id"])
        completed = lab.wait(partial["id"], 10)
        assert completed["status"] == "completed", completed
        canonical = lab.store.paper(SOURCE + ":PAPER001")["id"]
        assert attachment(lab, "ATTACH01")["paper_id"] == canonical
        assert attachment(lab, "ATTACH01")["identity_status"] == "verified"
        assert lab.store.get("zotero_notes", SOURCE + ":NOTE0001")["paper_id"] == canonical
        assert lab.primary_file(canonical)["identity_status"] == "verified"
        assert client.snapshot_calls == 1
    finally:
        lab.close()


def test_project_copy_remains_linked_when_zotero_original_disappears(tmp_path):
    path = make_pdf(tmp_path / "main.pdf")
    items = [zotero_item("PAPER001"), zotero_attachment("ATTACH01", "PAPER001", path)]
    lab, _ = setup_lab(tmp_path, make_snapshot(items))
    try:
        imported(lab)
        old = attachment(lab, "ATTACH01")
        archived_bytes = Path(old["path"]).read_bytes()
        path.unlink()
        second = imported(lab)
        current = attachment(lab, "ATTACH01")
        assert current["source_status"] == "missing_local_pdf"
        assert current["file_id"] == old["file_id"] and current["identity_status"] == "verified"
        assert Path(current["path"]).read_bytes() == archived_bytes
        assert lab.primary_file(SOURCE + ":PAPER001")["id"] == old["file_id"]
        assert second["result"]["source_totals"]["missing_local_pdf"] == 1
        assert second["result"]["summary"]["copied_pdf"] == 0
        assert len(lab.store.list("files")) == 1
    finally:
        lab.close()


def test_failed_inventory_path_is_rechecked_instead_of_freezing_failure(tmp_path, monkeypatch):
    path = make_pdf(tmp_path / "main.pdf")
    items = [zotero_item("PAPER001"), zotero_attachment("ATTACH01", "PAPER001", path)]
    lab, _ = setup_lab(tmp_path, make_snapshot(items))
    real_inventory = lab._zotero_inventory

    def temporary_inventory_failure(client, snapshot):
        totals, inventory = real_inventory(client, snapshot)
        inventory["ATTACH01"].update(status="failed", error="local_file_unreadable: temporary permission error")
        totals["failed"] += 1
        totals["local_pdf_files"] -= 1
        return totals, inventory

    monkeypatch.setattr(lab, "_zotero_inventory", temporary_inventory_failure)
    try:
        result = imported(lab)
        assert result["status"] == "completed", result
        assert result["result"]["source_totals"]["failed"] == 1
        assert result["result"]["summary"]["failed"] == 0
        assert attachment(lab, "ATTACH01")["identity_status"] == "verified"
        assert lab.primary_file(SOURCE + ":PAPER001")["id"] == attachment(lab, "ATTACH01")["file_id"]
    finally:
        lab.close()
