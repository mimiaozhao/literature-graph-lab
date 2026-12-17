from pathlib import Path

import httpx
import pytest

from litgraph.zotero_client import ZoteroClient, ZoteroError, local_path_from_url


def record(index, kind="journalArticle"):
    key = f"K{index:07d}"
    return {"key": key, "version": 1, "library": {"id": 12345, "type": "user"},
            "data": {"key": key, "itemType": kind, "title": f"Paper {index}"}}


def fixture_client(handler, **kwargs):
    session = httpx.Client(transport=httpx.MockTransport(handler), trust_env=False)
    return ZoteroClient(session=session, **kwargs)


def test_snapshot_paginates_entire_library_and_collections_without_external_calls():
    items = [record(i) for i in range(237)] + [record(500, "attachment"), record(501, "note")]
    collections = [{**record(i), "data": {"key": record(i)["key"], "name": f"Collection {i}",
                                           "parentCollection": "K0000000" if i else False}}
                   for i in range(123)]
    calls = []

    def handler(request):
        assert request.method == "GET"
        assert request.url.host == "127.0.0.1" and request.url.port == 23119
        assert request.headers["Zotero-API-Version"] == "3"
        assert request.url.params["includeTrashed"] == "0"
        rows = collections if request.url.path.endswith("collections") else items
        offset = int(request.url.params["start"])
        limit = int(request.url.params["limit"])
        calls.append((request.url.path, offset))
        return httpx.Response(200, json=rows[offset:offset + limit], headers={
            "Total-Results": str(len(rows)), "Last-Modified-Version": "42",
            "Link": '<https://www.zotero.org/users/12345/items>; rel="alternate"',
        })

    result = fixture_client(handler).snapshot()
    assert result["source_id"] == "zotero:users/12345"
    assert result["library_id"] == "users/0"
    assert result["version"] == 42
    assert result["totals"] == {"items": 239, "collections": 123, "literature": 237,
                                "attachments": 1, "notes": 1, "annotations": 0}
    assert result["items"] == items and result["collections"] == collections
    assert len(calls) == 10  # Both collections and items have two complete passes.
    assert result["captured_at"].endswith("+00:00")


def test_api_unavailable_is_actionable():
    def handler(request):
        raise httpx.ConnectError("connection refused", request=request)

    with pytest.raises(ZoteroError, match="23119"):
        fixture_client(handler).snapshot()


@pytest.mark.parametrize("status", [401, 403, 404, 500])
def test_api_status_errors_are_actionable(status):
    with pytest.raises(ZoteroError, match="Zotero"):
        fixture_client(lambda request: httpx.Response(status)).snapshot()


def test_redirect_does_not_trigger_remote_request():
    seen = []

    def handler(request):
        seen.append(request.url)
        return httpx.Response(302, headers={"location": "https://example.org/private.pdf"})

    with pytest.raises(ZoteroError, match="重定向"):
        fixture_client(handler).attachment_path("ABCDEFGH")
    assert len(seen) == 1


def test_unicode_file_url_and_missing_file(tmp_path):
    path = tmp_path / "中文文献 #1 (测试).pdf"
    path.write_bytes(b"fixture")
    assert local_path_from_url(path.as_uri()) == path
    client = fixture_client(lambda request: httpx.Response(200, text=path.as_uri()))
    assert client.attachment_path("ABCDEFGH") == path
    path.unlink()
    assert client.attachment_path("ABCDEFGH") is None
    assert fixture_client(lambda request: httpx.Response(404)).attachment_path("ABCDEFGH") is None


@pytest.mark.parametrize("url", ["https://example.org/a.pdf", "file://server/share/a.pdf",
                                "file:relative.pdf", "file:///a.pdf?download=true", "file:////server/share/a.pdf"])
def test_remote_and_invalid_file_urls_are_refused(url):
    with pytest.raises(ZoteroError):
        local_path_from_url(url)


def test_version_change_during_pagination_rejects_incomplete_snapshot():
    def handler(request):
        offset = int(request.url.params["start"])
        return httpx.Response(200, json=[record(offset)], headers={
            "Total-Results": "2", "Last-Modified-Version": str(3 + offset),
        })

    with pytest.raises(ZoteroError, match="版本"):
        fixture_client(handler, page_size=1).snapshot()


def test_unsynced_edit_with_same_library_version_rejects_snapshot():
    item_scans = 0

    def handler(request):
        nonlocal item_scans
        rows = []
        if request.url.path.endswith("items"):
            item_scans += 1
            item = record(0)
            item["data"]["title"] = "before" if item_scans == 1 else "after"
            rows = [item]
        return httpx.Response(200, json=rows, headers={"Total-Results": str(len(rows)), "Last-Modified-Version": "42"})

    with pytest.raises(ZoteroError, match="发生变化"):
        fixture_client(handler).snapshot()


def test_missing_pagination_row_is_rejected():
    def handler(request):
        offset = int(request.url.params["start"])
        return httpx.Response(200, json=[record(0)] if offset == 0 else [],
                              headers={"Total-Results": "2", "Last-Modified-Version": "1"})

    with pytest.raises(ZoteroError, match="数量"):
        fixture_client(handler).snapshot()


def test_duplicate_key_in_pages_is_rejected():
    def handler(request):
        return httpx.Response(200, json=[record(0)],
                              headers={"Total-Results": "2", "Last-Modified-Version": "1"})

    with pytest.raises(ZoteroError, match="重复"):
        fixture_client(handler, page_size=1).snapshot()


def test_non_loopback_api_and_path_injection_are_rejected():
    with pytest.raises(ValueError, match="loopback"):
        ZoteroClient(base_url="http://example.org:23119")
    with pytest.raises(ValueError, match="attachment key"):
        fixture_client(lambda request: pytest.fail("Must not request")).attachment_path("../anything")


def test_snapshot_without_headers_still_checks_all_pages_and_two_passes():
    def handler(request):
        rows = [record(0), record(1)] if request.url.path.endswith("items") else []
        offset = int(request.url.params["start"])
        return httpx.Response(200, json=rows[offset:offset + 1])

    result = fixture_client(handler, page_size=1).snapshot()
    assert result["version"] is None
    assert result["totals"]["items"] == 2
