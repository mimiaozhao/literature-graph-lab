"""Offline repository fixtures. No private library or remote service is needed."""
import hashlib
from pathlib import Path

import pymupdf
import pytest
import requests
from fastapi.testclient import TestClient

from litgraph.api import create_app
from litgraph.downloads import DownloadAdapter, validate_pdf
from litgraph.repository_download import eprint_record_url, fetch_repository, parse_record
from litgraph.service import LiteratureLab
from litreader.service import ReaderService

HOST = "https://etheses.whiterose.ac.uk"
RECORD = HOST + "/id/eprint/13667/"
FILE = RECORD + "1/HBASHAR_Thesis_FinalCopy26072016.pdf"
OLD = FILE.replace("/id/eprint/", "/")
TITLE = "Meta-Modelling of Intensive Computational Models"
PAPER = {"id":"openalex:W2549705556", "ids":{"openalex":"W2549705556"},
         "doi":None, "title":TITLE, "authors":["Hasanain Bashar"], "year":2016,
         "type":"dissertation", "urls":{"landing":OLD.replace("https:", "http:"), "pdf":OLD}}
HTML = f"""
<html><head>
<meta name="eprints.eprintid" content="13667">
<meta name="eprints.type" content="thesis">
<meta name="eprints.creators_name" content="Bashar, Hasanain">
<meta name="eprints.title" content="{TITLE}">
<meta name="eprints.date" content="2016-02-01">
<meta name="eprints.institution" content="University of Sheffield">
<meta name="DC.identifier" content="{FILE}">
</head><body>
<a href="1/HBASHAR_Thesis_FinalCopy26072016.pdf">CLICK TO DOWNLOAD</a>
<a href="/id/eprint/98765/1/other.pdf">related</a>
<a href="2/appendix.pdf">Appendix</a>
<a href="https://external.invalid/file.pdf">external</a>
</body></html>
"""


def sample_pdf(*, author="H. A. Bashar", title=TITLE, year="2016", extra="", pages=3):
    with pymupdf.open() as doc:
        cover = doc.new_page()
        cover.insert_text((50, 90), "\n".join([author, title.replace(" Models", "\nModels"),
                          "A thesis submitted for the degree of Doctor of Philosophy", "February "+year, extra]))
        for n in range(pages - 1):
            doc.new_page().insert_text((50, 90), f"Example text from synthetic page {n+2}.")
        return doc.tobytes()


def mock_worker(monkeypatch, responses):
    calls = []
    def get(session, url, **kwargs):
        assert kwargs["stream"] and not session.trust_env
        calls.append(url)
        response = requests.Response()
        value = responses[url]
        response.status_code = value if isinstance(value, int) else 200
        response.url = url
        response._content = b"" if isinstance(value, int) else value.encode() if isinstance(value, str) else value
        response._content_consumed = True
        response.headers["content-type"] = "text/html" if isinstance(value, str) else "application/pdf"
        return response
    monkeypatch.setattr(requests.Session, "get", get)
    def run(self, paper, source, output, **kwargs):
        assert source in {"repository", "repository_record"}
        return fetch_repository(paper, output if source == "repository" else None,
                                {"read_timeout": 10, "max_pdf_bytes": 1000000}, [])
    monkeypatch.setattr(DownloadAdapter, "_worker", run)
    return calls


def test_legacy_eprint_file_is_bound_to_one_repository_record():
    for url in (RECORD, RECORD.rstrip("/"), FILE, OLD, HOST + "/13667/", OLD.replace("https:", "http:")):
        assert eprint_record_url(url) == RECORD
    for url in ("file:///id/eprint/13667/", "https://user:password@example.org/id/eprint/13667/",
                "https://other.example/13667/1/file.pdf", HOST + ":8443/id/eprint/13667/"):
        assert not eprint_record_url(url)
    metadata = parse_record(HTML, RECORD)
    assert metadata["urls"] == {"landing":RECORD, "pdf":FILE}
    assert metadata["authors"] == PAPER["authors"] and metadata["year"] == 2016
    with pytest.raises(ValueError, match="record_mismatch"):
        parse_record(HTML.replace('content="13667"', 'content="13668"'), RECORD)
    with pytest.raises(ValueError, match="multiple_files"):
        parse_record(HTML+'<a href="3/revised.pdf">Revised thesis</a>', RECORD)


def test_normal_entry_and_reuse_legacy_record_without_new_paper(tmp_path, monkeypatch):
    pdf = sample_pdf()
    calls = mock_worker(monkeypatch, {RECORD:HTML, FILE:pdf})
    lab = LiteratureLab(tmp_path)
    lab._reader = ReaderService(lab, start_worker=False)
    lab.store.upsert_paper(PAPER)
    with TestClient(create_app(lab=lab)) as api:
        matched = api.post("/api/v1/papers/resolve", json={"identifier":RECORD}).json()
        assert matched["paper"]["id"] == PAPER["id"] and not calls
        body = {"paper_ids":[PAPER["id"]],"enqueue_reading":False}
        job = api.post("/api/v1/downloads", json=body).json()
        done = lab.wait(job["id"], timeout=10)
        row = done["result"]["results"][0]
        assert row["status"] == "success" and row["identity_status"] == "verified"
        assert row["page_count"] == 3 and row["source_url"] == FILE
        assert row["identity_evidence"]["kind"] == "repository_cover"
        assert row["identity_evidence"]["verified_sha256"] == hashlib.sha256(pdf).hexdigest()
        assert api.get("/api/v1/files/"+row["file_id"]).content == pdf
        assert calls == [RECORD,FILE]
        assert not lab.reading.list()
        assert not lab.paper(PAPER["id"]).get("doi")
        assert lab.reader.selection_preview([PAPER["id"]])["eligible"] == [PAPER["id"]]


def test_paste_page_in_empty_library_and_resolve_metadata(tmp_path, monkeypatch):
    calls = mock_worker(monkeypatch, {RECORD:HTML, FILE:sample_pdf()})
    lab = LiteratureLab(tmp_path)
    try:
        p = lab.resolve(RECORD)["paper"]
        assert p["type"] == "dissertation" and p["title"] == TITLE and p["urls"]["pdf"] == FILE
        assert lab.resolve(OLD)["paper"]["id"] == p["id"]
        assert calls == [RECORD]
        result = lab.download([p["id"]], enqueue_reading=False, wait=True)
        assert result["result"]["downloaded"] == 1
        assert lab.primary_file(p["id"])["identity_status"] == "verified"
    finally:
        lab.close()


@pytest.mark.parametrize("change,reason", [
    ({"author":"A. J. Brown"}, "repository_author_mismatch"),
    ({"title":"A different PhD topic"}, "title_mismatch"),
    ({"year":"2015"}, "repository_year_mismatch"),
    ({"extra":"doi:10.5555/wrong"}, "repository_doi_conflict"),
    ({"pages":1}, "suspicious_pdf"),
])
def test_foreign_or_incomplete_cover_never_enters_verified_cache(tmp_path, monkeypatch, change, reason):
    mock_worker(monkeypatch, {RECORD:HTML, FILE:sample_pdf(**change)})
    adapter = DownloadAdapter(tmp_path/"state")
    result = adapter.download(PAPER, tmp_path/"downloads")
    assert result["error"] == reason
    assert result["identity_status"] != "verified"
    assert Path(result["path"]).parent.name == ".unverified"
    assert not adapter._cache_index()


@pytest.mark.parametrize("body,reason", [
    (403,"source_access_blocked"), (429,"rate_limited"), (404,"repository_http_error"),
    (b"%PDF-1.4\nincomplete", "partial_download"), ("<html>Sign in</html>", "repository_pdf_not_listed"),
])
def test_failures_report_the_actual_stage(tmp_path, monkeypatch, body, reason):
    mock_worker(monkeypatch, {RECORD:HTML, FILE:body})
    adapter = DownloadAdapter(tmp_path/"state", {"download":{"strategy":"campus_then_scihub"}})
    adapter._skill_worker = lambda *a:pytest.fail("A repository result may not be replaced by a title lookup")
    result = adapter.download(PAPER, tmp_path/"downloads")
    assert result["error"] == reason and not result["path"]
    assert not list((tmp_path/"downloads").rglob("*.part"))


def test_repository_conflict_stops_before_reading_unrelated_file(tmp_path, monkeypatch):
    calls = mock_worker(monkeypatch, {RECORD:HTML.replace(TITLE, "A Different Paper")})
    result = DownloadAdapter(tmp_path/"state").download(PAPER, tmp_path/"out")
    assert result["error"] == "repository_record_mismatch" and calls == [RECORD]


def test_retired_record_uses_only_the_declared_file_in_the_same_deposit(tmp_path, monkeypatch):
    calls = mock_worker(monkeypatch, {RECORD:404, OLD:sample_pdf()})
    adapter = DownloadAdapter(tmp_path/"state")
    assert adapter.download(PAPER, tmp_path/"downloads")["status"] == "success"
    assert calls == [RECORD, OLD]
    other = {**PAPER, "urls":{"landing":RECORD, "pdf":OLD.replace("13667", "99999")}}
    assert adapter.download(other, tmp_path/"other")["error"] == "repository_http_error"
    assert calls == [RECORD, OLD, RECORD]


def test_declared_openalex_pdf_checks_identity_and_isolates_same_title_cache(tmp_path, monkeypatch):
    url = "https://vtechworks.lib.vt.edu/bitstreams/123/download"
    calls = mock_worker(monkeypatch, {url:sample_pdf()})
    paper = {**PAPER, "urls":{"pdf":url}}
    adapter = DownloadAdapter(tmp_path/"state", {"download":{"sources":["direct_url"]}})
    out = tmp_path/"out"
    row = adapter.download(paper, out)
    assert row["status"] == "success"
    assert adapter.download(paper, out)["status"] == "cached"
    assert adapter.download({**paper, "authors":["Ana Other"]}, out)["error"] == "repository_author_mismatch"
    assert calls == [url,url]
    assert not validate_pdf(row["path"], paper)["valid"]
    assert adapter.import_pdf(row["path"],paper,out)["status"] == "identity_unverified"
    locked = DownloadAdapter(tmp_path/"locked", {"download":{"sources":["browser"]}})
    assert locked.download(paper, out)["error"] == "doi_required_for_verified_download"
    assert len(calls) == 2


def test_repository_metadata_alone_does_not_weaken_doi_rules(tmp_path, monkeypatch):
    path = tmp_path/"copy.pdf"
    path.write_bytes(sample_pdf())
    assert not validate_pdf(path,{**PAPER,"doi":"10.1234/other"},
                            repository={"source_url":FILE,"record_url":RECORD})["valid"]
    with pytest.raises(ValueError, match="pdf_not_listed"):
        parse_record(HTML.replace(FILE,"https://example.org/other.pdf").replace("1/HBASHAR_Thesis_FinalCopy26072016.pdf","/id/eprint/123/3/other.pdf"), RECORD)


def test_indexed_landing_only_follows_same_site_metadata(tmp_path, monkeypatch):
    record = "https://repository.example.edu/paper/19"
    pdf = "https://repository.example.edu/bitstreams/9/download"
    html = f"""<head>
      <meta name="citation_title" content="{TITLE}">
      <meta name="citation_author" content="Bashar, Hasanain">
      <meta name="citation_date" content="2016/07/26">
      <meta name="citation_pdf_url" content="/bitstreams/9/download">
      </head>"""
    calls = mock_worker(monkeypatch, {record:html, pdf:sample_pdf()})
    paper = {**PAPER, "urls":{"landing":record}}
    adapter = DownloadAdapter(tmp_path/"state")
    result = adapter.download(paper, tmp_path/"downloads")
    assert result["status"] == "success" and result["source_url"] == pdf
    assert calls == [record,pdf] and result["identity_evidence"]["record"] == record


def test_reject_cross_record_pdf_and_wrong_record_declaration(tmp_path):
    pdf = tmp_path/"copy.pdf"
    pdf.write_bytes(sample_pdf())
    evidence = {"record_url":RECORD, "source_url":FILE.replace("13667", "13668")}
    assert validate_pdf(pdf, PAPER, repository=evidence)["error"] == "repository_record_mismatch"
    evidence["source_url"] = FILE
    different = {**PAPER, "urls":{"landing":RECORD.replace("13667", "13456")}}
    assert validate_pdf(pdf, different, repository=evidence)["error"] == "repository_record_mismatch"


def test_no_partial_when_cancelled_or_oversized(tmp_path, monkeypatch):
    calls = mock_worker(monkeypatch, {RECORD:HTML, FILE:sample_pdf()})
    adapter = DownloadAdapter(tmp_path/"state")
    result = adapter.download(PAPER, tmp_path/"downloads", stop_requested=lambda:True)
    assert result["status"] == "interrupted" and not calls
    output = tmp_path/"test.pdf"
    result = fetch_repository(PAPER, output, {"read_timeout":10,"max_pdf_bytes":200}, [])
    assert result["error"] == "file_too_large"
    assert not output.exists() and not (tmp_path/"test.pdf.part").exists()
