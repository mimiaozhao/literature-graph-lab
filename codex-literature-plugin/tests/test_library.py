import hashlib
import json
from pathlib import Path
import sqlite3
import sys

import pymupdf
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugins/local-literature/server"))
from library import Library, digest


def write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


def publish(root, rid="r1", created="2026-01-01", status="ready", claim="蜂窝可以恢复并重复吸能", paper="p1"):
    package = root / "readings" / rid
    (package / "source").mkdir(parents=True)
    pdf = pymupdf.open()
    for i in range(3):
        page = pdf.new_page()
        page.insert_text((50, 60), f"Page {i+1}: Reusable honeycomb energy absorption.")
    pdf.save(package / "source/original.pdf")
    pdf.close()
    sha = digest(package / "source/original.pdf")
    text = "Reusable honeycomb energy absorption under compression."
    source = {"paper": {"paper_id": paper, "version_id": "sha256:"+sha, "page_count": 3},
              "pages": [{"pdf_page": i+1} for i in range(3)],
              "nodes": [{"node_id": "n1", "content": text, "node_type": "paragraph", "source_locations": [{"pdf_page": 2, "bbox": [1, 2, 3, 4]}]}]}
    card = {"id": "c1", "title": "可重复吸能", "claim": claim, "conditions": ["compression"],
            "evidence": [{"node_id": "n1", "node_char_span": [0, len(text)], "source_exact_span": text, "page": 2}], "evidence_node_ids": ["n1"]}
    knowledge = {"paper_id": paper, "source_version_id": "sha256:"+sha, "cards": [card], "layers": {"L0": {"overview": "已有解读"}}}
    write(package / "source_map.json", source)
    write(package / "knowledge.json", knowledge)
    r = {"id": rid, "paper_id": paper, "reading_paper_id": paper, "package_path": str(package),
         "status": status, "validation": {"ok": True}, "pdf_sha256": sha, "source_version_id": "sha256:"+sha,
         "source_map_sha256": digest(package / "source_map.json"), "knowledge_sha256": digest(package / "knowledge.json"),
         "created_at": created, "updated_at": created}
    with sqlite3.connect(root / ".state/literature.sqlite3") as db:
        db.execute("INSERT OR REPLACE INTO papers VALUES(?,?)", (paper, json.dumps({"title": "Honeycomb research", "authors": ["A Author"], "year": 2026, "doi": "10.1234/test"})))
        db.execute("INSERT OR REPLACE INTO records VALUES('readings',?,?)", (rid, json.dumps(r)))
    return r


@pytest.fixture
def library(tmp_path):
    (tmp_path / ".state").mkdir()
    with sqlite3.connect(tmp_path / ".state/literature.sqlite3") as db:
        db.executescript("CREATE TABLE papers(id TEXT PRIMARY KEY,data TEXT); CREATE TABLE aliases(alias TEXT PRIMARY KEY,paper_id TEXT); CREATE TABLE records(kind TEXT,id TEXT,data TEXT,PRIMARY KEY(kind,id));")
    publish(tmp_path)
    lib = Library(tmp_path)
    yield lib
    lib.close()


def test_search_card_evidence_citation(library):
    result = library.search("蜂窝 重复吸能", semantic=False)
    assert result["results"][0]["card_id"] == "c1"
    card = library.card("r1", "c1")
    assert card["evidence"][0]["quote"].startswith("Reusable")
    assert card["citation"]["pdf_pages"] == [2]
    assert "10.1234/test" in library.citation("r1", "c1")["bibtex"]


def test_latest_published_only_and_incremental(library):
    assert library.status()["knowledge_cards"] == 1
    publish(library.root, "r2", "2026-02-01", claim="新版本蜂窝吸能")
    publish(library.root, "r3", "2026-03-01", status="pending")
    results = library.search("蜂窝", semantic=False)["results"]
    assert [r["reading_id"] for r in results] == ["r2"]
    assert library.card("r1", "c1")["card"]["claim"] == "蜂窝可以恢复并重复吸能"


def test_changed_knowledge_excluded_without_old_version_fallback(library):
    publish(library.root, "r2", "2026-02-01")
    library.status()
    path = library.root / "readings/r2/knowledge.json"
    path.write_text(path.read_text(encoding="utf-8") + " ", encoding="utf-8")
    result = library.search("蜂窝", semantic=False)
    assert not result["results"]
    assert "r2" in result["excluded_readings"]


def test_pdf_tamper_invalidates_cached_package(library):
    library.card("r1", "c1")
    path = library.root / "readings/r1/source/original.pdf"
    with path.open("ab") as stream:
        stream.write(b"tampered")
    with pytest.raises(ValueError, match="PUBLICATION_CHANGED"):
        library.card("r1", "c1")


def test_wrong_card_or_reading_rejected(library):
    with pytest.raises(ValueError, match="CARD_NOT_FOUND"):
        library.card("r1", "c2")
    with pytest.raises(ValueError, match="READING_NOT_PUBLISHED"):
        library.card("../../somewhere", "c1")


def test_page_and_source_node_reading(library):
    full = library.fulltext("r1", start_page=2, page_count=1)
    assert "Page 2:" in full["content"]
    assert full["next_page"] == 3
    search = library.fulltext("r1", query="compression")
    assert "n1" in search["content"]
    assert library.overview("r1")["kind"] == "machine_generated_synthesis"
    with pytest.raises(ValueError, match="PAGE_OUT_OF_RANGE"):
        library.fulltext("r1", start_page=4)


def test_read_operations_leave_sources_identical(library):
    files = list(library.root.rglob("*"))
    before = {p: digest(p) for p in files if p.is_file()}
    library.status()
    library.search("honeycomb", semantic=False)
    library.card("r1", "c1")
    library.overview("r1")
    library.fulltext("r1")
    library.citation("r1")
    assert before == {p: digest(p) for p in before}


def test_semantic_failure_is_visible(library, monkeypatch):
    def unavailable(query):
        raise ValueError("test missing model")
    monkeypatch.setattr(library, "_semantic", unavailable)
    result = library.search("蜂窝")
    assert result["results"] and result["warnings"] and not result["semantic_used"]


def test_single_paper_search_filters_before_ranking(library, monkeypatch):
    distracting = publish(library.root, "popular", paper="elsewhere", claim="recovery")
    path = Path(distracting["package_path"]) / "knowledge.json"
    knowledge = json.loads(path.read_text(encoding="utf-8"))
    knowledge["cards"] = [dict(knowledge["cards"][0], id=f"c{i}", title="recovery recovery") for i in range(501)]
    write(path, knowledge)
    distracting["knowledge_sha256"] = digest(path)
    with sqlite3.connect(library.database) as db:
        db.execute("UPDATE records SET data=? WHERE id=?", (json.dumps(distracting),"popular"))
    publish(library.root, "target", paper="target-paper", claim="recovery")
    seen = []
    def semantic(query, reading_ids):
        seen.extend(reading_ids)
        return []
    monkeypatch.setattr(library, "_semantic", semantic)
    hits = library.search("recovery", paper_id="target-paper")
    assert [r["reading_id"] for r in hits["results"]] == ["target"]
    assert seen == ["target"]


def test_invalid_evidence_span_rejected(library):
    path = library.root / "readings/r1/knowledge.json"
    value = json.loads(path.read_text(encoding="utf-8"))
    value["cards"][0]["evidence"][0]["source_exact_span"] = "Invented quotation"
    write(path, value)
    with sqlite3.connect(library.database) as db:
        value = json.loads(db.execute("SELECT data FROM records WHERE id='r1'").fetchone()[0])
        value["knowledge_sha256"] = digest(path)
        db.execute("UPDATE records SET data=? WHERE id='r1'", (json.dumps(value),))
    with pytest.raises(ValueError, match="EVIDENCE_SPAN_MISMATCH"):
        library.card("r1", "c1")


def test_explicit_long_output_continuation(library):
    path = library.root / "readings/r1/knowledge.json"
    value = json.loads(path.read_text(encoding="utf-8"))
    value["layers"]["L0"]["overview"] = "long content " * 500
    write(path, value)
    with sqlite3.connect(library.database) as db:
        row = json.loads(db.execute("SELECT data FROM records WHERE id='r1'").fetchone()[0])
        row["knowledge_sha256"] = digest(path)
        db.execute("UPDATE records SET data=? WHERE id='r1'", (json.dumps(row),))
    pieces = []
    offset = 0
    while offset is not None:
        result = library.overview("r1", offset=offset, max_chars=1000)
        pieces.append(result["content"])
        offset = result["next_offset"]
    assert json.loads("".join(pieces)) == value["layers"]["L0"]
