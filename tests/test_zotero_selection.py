"""A generated PDF, real importer/SQLite and reader queue, simulated Zotero transport."""
import httpx
from fastapi.testclient import TestClient

from litgraph.api import create_app
from litgraph.service import LiteratureLab
from litgraph.zotero_client import ZoteroClient
from litreader.service import ReaderService
from test_zotero_import import make_pdf, zotero_attachment, zotero_item


def test_search_selection_and_repeat(tmp_path):
    records = [zotero_item("PAPER001", creators=[{"creatorType":"author", "name":"Sample Author"}]),
               zotero_item("PAPER002", doi="10.5555/absent"),
               zotero_item("PAPER003", doi="10.5555/other")]
    pdf = make_pdf(tmp_path / "中文 空格.pdf")
    attachment = zotero_attachment("ATTACH01", "PAPER001", pdf)

    def transport(req):
        route = req.url.path.split("/api/users/0/")[1]
        assert req.method == "GET"
        if route == "items/top":
            data = records
        elif route.endswith("/children"):
            data = [attachment] if route == "items/PAPER001/children" else []
        else:
            data = next((r for r in records if route == "items/"+r["key"]), None)
        headers = {"Last-Modified-Version": "1219" if isinstance(data, list) else "0"}
        return httpx.Response(404 if data is None else 200, json=data, headers=headers)

    lab = LiteratureLab(tmp_path / "项目")
    lab._reader = ReaderService(lab, start_worker=False)
    lab._zotero_client_factory = lambda: ZoteroClient(session=httpx.Client(transport=httpx.MockTransport(transport)))
    with TestClient(create_app(lab=lab)) as api:
        def search(q, offset=0, limit=25):
            return api.get("/api/v1/reader/zotero/search", params=dict(q=q, offset=offset, limit=limit)).json()
        assert search("mechanical", 1, 1)["papers"][0]["key"] == "PAPER002"
        assert search("Sample Author")["total"] == 1
        assert search("https://doi.org/10.5555/absent")["papers"][0]["year"] == 2024
        assert search("DOI: 10.5555/absent")["total"] == 1
        first=search("mechanical",0,1)
        create=lab._zotero_client_factory
        lab._zotero_client_factory=lambda: (_ for _ in ()).throw(AssertionError('re-read all Zotero metadata'))
        params={'q':'mechanical','snapshot_id':first['snapshot_id'],'offset':1,'limit':1}
        page=api.get('/api/v1/reader/zotero/search',params=params)
        assert page.json()['papers'][0]['key']=='PAPER002'
        params['q']='different'
        assert api.get('/api/v1/reader/zotero/search',params=params).status_code==422
        lab._zotero_client_factory=create
        assert not lab.store.list("zotero_items")
        def submit(keys):
            response = api.post("/api/v1/reader/zotero/read", json={"keys":keys})
            assert response.status_code == 202, response.text
            jid = response.json()["id"]
            lab.wait(jid, 20)
            return api.get("/api/v1/jobs/"+jid).json()
        result = submit(["PAPER002","PAPER001","PAPER001"])
        assert result["status"] == "partial", result
        good, missing = result["papers"]
        assert good["status"] == "queued" and missing["status"] == "needs_pdf"
        again = submit(["PAPER001"])["papers"][0]
        assert again["status"] == "busy" and again["batch_id"] == good["batch_id"]
        assert len(lab.reader.batches()) == 1
        assert len(lab.store.list("zotero_items")) == 2
        assert api.post("/api/v1/reader/zotero/read", json={"keys":["../items"]}).status_code == 422

