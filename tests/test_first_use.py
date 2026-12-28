"""Fresh-install workflows with simulated Zotero and an isolated catalogue."""
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from litgraph.api import create_app
from litgraph.service import LiteratureLab
from litgraph.zotero_client import ZoteroClient
from litreader.platform_access import PLATFORMS, login_entry
from litreader.service import ReaderService
from test_zotero_import import SOURCE, make_pdf, zotero_attachment, zotero_item


@pytest.fixture
def library(tmp_path):
    root = tmp_path / "新电脑 书房"
    root.mkdir()
    (root / "config.local.json").write_text('{"reading":{"lexical_only":true}}', encoding="utf-8-sig")
    lab = LiteratureLab(root)
    lab._reader = ReaderService(lab, start_worker=False)
    with TestClient(create_app(lab=lab)) as api:
        yield lab, api


def test_link_personal_library_and_select_without_starting_generation(library, tmp_path):
    lab, api = library
    pdf = make_pdf(tmp_path / "正文 01.pdf")
    source = zotero_item("PAPER001", collections=["COLLECT1"])
    items = [source, zotero_attachment("ATTACH01", "PAPER001", pdf),
             zotero_item("PAPER002", doi="10.5555/missing")]
    folder = {"key":"COLLECT1", "data":{"key":"COLLECT1", "name":"力学"}}
    calls = []

    def transport(request):
        assert request.method == "GET"
        path = request.url.path
        calls.append(path)
        if path.endswith("/items/top"):
            assert request.url.params["limit"] == "1"
            return httpx.Response(200, json=[source])
        return httpx.Response(200, json=[folder] if path.endswith("/collections") else items)

    route = "/api/v1/imports/zotero"
    with httpx.Client(transport=httpx.MockTransport(transport)) as session:
        lab._zotero_client_factory = lambda: ZoteroClient(session=session)
        status = api.get(route + "/status").json()
        assert status["ready"] and not status["linked_count"] and status["source_id"] == SOURCE
        assert len(calls) == 1 and not lab.jobs()
        assert not lab.reader.knowledge.organization.catalogue()["papers"]
        preview = api.get(route + "/preview").json()
        assert preview["totals"]["local_pdf_files"] == 1 and not lab.store.list("zotero_items")
        for operation in ("created", "duplicates"):
            job = api.post(route, json={"source_id":preview["source_id"]}).json()
            result = lab.wait(job["id"], 15)
            assert result["status"] == "completed", result.get("error")
            assert result["result"]["summary"][operation] == 2
        status = api.get(route + "/status").json()
        assert status["linked_count"] == status["total_linked"] == 2
        assert status["latest_job"]["id"] == job["id"] and status["last_synced_at"]
        assert "state" not in status["latest_job"]
        data = lab.reader.knowledge.organization.catalogue()
        assert len(data["papers"]) == 2
        assert any(topic["title"] == "力学" for topic in data["topics"])
        selection = "/api/v1/reader/processing/selection"
        params = {"scope":"zotero", "source_id":SOURCE}
        result = api.get(selection, params=params).json()
        assert result["eligible"] == [SOURCE + ":PAPER001"]
        assert result["counts"]["missing_pdf"] == 1
        assert api.get(selection, params={"scope":"zotero"}).status_code == 422
        assert not api.get(selection, params={**params, "source_id":"other"}).json()["papers"]
        assert not lab.reader.batches() and not lab.reading.list()
        for row in items:
            row["library"] = {"type": "user", "id": 9999}
        switched = api.get(route + "/status").json()
        assert switched["linked_count"] == 0 and switched["last_synced_at"] is None
        job = api.post(route, json={"source_id":SOURCE}).json()
        rejected = lab.wait(job["id"], 15)
        assert rejected["status"] == "failed" and "重新预览" in rejected["error"]
        assert len(lab.store.list("zotero_items")) == 2


@pytest.mark.parametrize("failure,code", [(403,"api_disabled"), (404,"api_disabled"),
                                           (None,"offline"), (200,"unavailable")])
def test_status_gives_recovery_when_zotero_is_unavailable(library, failure, code):
    lab, api = library
    def transport(request):
        if failure is None:
            raise httpx.ConnectError("offline", request=request)
        return httpx.Response(failure, text="unrelated service")
    with httpx.Client(transport=httpx.MockTransport(transport)) as session:
        lab._zotero_client_factory = lambda: ZoteroClient(session=session)
        response = api.get("/api/v1/imports/zotero/status").json()
        assert not response["ready"] and response["code"] == code and response["message"]
        assert not lab.jobs()


def test_institution_settings_are_local_and_revision_checked(library):
    lab, api = library
    route = "/api/v1/reader/institution"
    current = api.get(route).json()
    assert not current["entity_id"] and not current["name"]
    lab.config["providers"]["openalex_api_key"] = "environment-only"
    settings = {"name":"示例大学", "entity_id":"https://sso.example.edu/idp/shibboleth",
                "expected_revision":current["revision"]}
    assert api.put(route, json={**settings, "entity_id":"https://test:secret@bad/idp/shibboleth"}).status_code == 422
    updated = api.put(route, json=settings).json()
    assert updated["entity_id"] == settings["entity_id"]
    assert login_entry(PLATFORMS["elsevier"], lab.config["institution"])["login_kind"] == "institution"
    assert api.put(route, json=settings).status_code == 422
    config = json.loads((lab.root / "config.local.json").read_text(encoding="utf-8-sig"))
    assert config["reading"]["lexical_only"] and "providers" not in config
    assert config["institution"]["name"] == settings["name"]
    assert api.put(route, json={"name":"", "entity_id":"", "expected_revision":updated["revision"]}).status_code == 200
