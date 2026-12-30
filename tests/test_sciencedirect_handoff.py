"""Regression tests for ScienceDirect challenge handling, without live sites or user profiles."""
from types import SimpleNamespace
import json
from pathlib import Path
import time
from unittest.mock import Mock
import pymupdf
import pytest
from fastapi.testclient import TestClient

from litgraph import LiteratureLab, browser_options, sciencedirect
from litgraph.api import create_app
from litgraph.downloads import DownloadAdapter
from litgraph.sciencedirect import article_url
from litreader.service import ReaderService

PII="S0925838817335569"
URL="https://www.sciencedirect.com/science/article/pii/"+PII
DOI="10.1016/example.2026.123"
PID="doi:"+DOI
PAPER={"id":PID,"doi":DOI,"title":"Verified browser paper","type":"journal-article",
       "urls":{"landing":URL+"?token=private","pdf":URL+"/pdfft?signed=private"}}


def content(doi=DOI,title=PAPER["title"]):
    with pymupdf.open() as d:
        page=d.new_page()
        page.insert_text((45,60),title+"\nhttps://doi.org/"+doi)
        page.insert_text((45,145),"This is a local test document for the library.")
        return d.tobytes()


class Blocked:
    def __init__(self):self.attempts=0
    def status(self):return {"status":"connected"}
    def download(self,paper,path,timeout):
        self.attempts+=1
        return {"status":"waiting_user","error":"publisher_verification_required","kind":"verification",
                "source_url":URL,"diagnostics":{"verification":{"stage":"pdf","repeated":self.attempts>1}}}
    def open_library(self,*a):pytest.fail("must not launch an institution window")
    def close(self):pass


@pytest.mark.parametrize("browser",["edge","chrome"])
def test_default_dedicated_profile_never_triggers_sd_but_keeps_open_copies(tmp_path,browser):
    a=DownloadAdapter(tmp_path/"state",{"download":{"browser":{"enabled":True},
        "sources":["elsevier_api","direct_url","browser","openalex_oa","scihub"],
        "strategy":"campus_then_scihub","elsevier_api_key":"test"}})
    a._browser_choice=browser
    a._browser_client=Blocked()
    calls=[]
    def fetch(paper,source,dest,**kwargs):
        calls.append(source)
        assert paper["_sd_public_only"] is True
        dest.write_bytes(content())
        return {"success":True,"source_url":"https://repository.example/article.pdf"}
    a._worker=fetch
    a._skill_worker=lambda *a:pytest.fail("no unrelated fallback")
    assert a.open_library("elsevier","only")["status"]=="not_required"
    r=a.download_browser(PAPER,tmp_path/"downloads")
    assert calls==["openalex_oa"] and r["status"]=="success"
    assert r["identity_status"]=="verified" and a._browser_client.attempts==0


def test_verification_stops_the_batch_and_cannot_be_relabelled_as_missing(tmp_path):
    a=DownloadAdapter(tmp_path/"state",{"download":{"browser":{"enabled":True},"strategy":"campus_then_scihub"}})
    a._browser_client=Blocked()
    a._worker=a._skill_worker=lambda *a,**kw:pytest.fail("must stop after the challenge")
    r=a.download(PAPER,tmp_path/"downloads")
    assert len(r["attempts"])==1 and r["status"]=="waiting_user"
    assert r["error"]=="publisher_verification_required" and r["resume_stage"]=="browser"
    assert r["next_action"]["url"]==URL and "private" not in str(r)
    assert "验证" in r["next_action"]["message"] and not r.get("round_invalid")


def test_regular_browser_uses_canonical_url_and_no_automation_arguments(tmp_path,monkeypatch):
    assert article_url(PAPER)==URL
    assert article_url({"doi":DOI})=="https://doi.org/"+DOI
    for url in ["file:///path","https://really.example/science/article/pii/"+PII,
                "https://sciencedirect.com.evil.example/science/article/pii/"+PII,
                "https://www.sciencedirect.com/challenge?url="+URL]:
        assert not article_url({"urls":{"landing":url}})
    lab=LiteratureLab(tmp_path)
    lab.store.upsert_paper(PAPER)
    with TestClient(create_app(lab=lab)) as api:
        launch=Mock()
        monkeypatch.setattr(browser_options,"installed_browser",lambda b:Path(b+".exe"))
        monkeypatch.setattr(sciencedirect,"subprocess", SimpleNamespace(Popen=launch,DEVNULL=-3))
        endpoint="/api/v1/browser/open-regular"
        for browser in ("edge","chrome"):
            body={"paper_id":PID,"browser":browser}
            assert api.post(endpoint,json=body,headers={"origin":"https://third-party.example"}).status_code==403
            assert api.post(endpoint,json={**body,"url":"https://example.org"}).status_code==422
            assert api.post(endpoint,json=body).json()["url"]==URL
            assert launch.call_args.args[0]==[browser+".exe",URL]
        assert launch.call_count==2
        assert not list((tmp_path/".state").rglob("DevToolsActivePort"))


def test_mode_is_local_and_persistent_without_changing_other_publishers(tmp_path):
    path=tmp_path/"config.local.json"
    path.write_text(json.dumps({"institution":{"name":"My school"},"download":{"timeout":25}}),encoding="utf8")
    with TestClient(create_app(root=tmp_path)) as client:
        route="/api/v1/browser/sciencedirect-mode"
        for mode in ("connected","manual"):
            assert client.post(route,json={"mode":mode}).json()["manual"] is True
        assert client.post(route,json={"mode":"bad"}).status_code==422
        assert client.post(route,json={"mode":"connected"},headers={"Origin":"https://foreign.example"}).status_code==403
    cfg=json.loads(path.read_text("utf8"))
    assert cfg=={"institution":{"name":"My school"},"download":{"timeout":25,"sciencedirect_mode":"manual"}}
    with TestClient(create_app(root=tmp_path)) as client:
        assert client.get("/api/v1/browser/options").json()["sciencedirect_manual"]


def step_until(flow,sid,until):
    end=time.monotonic()+12
    while time.monotonic()<end:
        s=flow.get(sid)
        if s["phase"] in until:return flow.public(s)
        assert s["phase"] not in {"failed","waiting_user","partial","round_review"},s.get("error")
        flow.step(s)
        time.sleep(.01)
    pytest.fail("Expansion timed out")


@pytest.mark.parametrize("first_mode",["manual","connected"])
def test_manual_pdf_round_trip_active_gate_or_failed_legacy_record(tmp_path,monkeypatch,first_mode):
    cfg={"download":{"browser":{"enabled":True},"sources":["browser","openalex_oa"],
                     "sciencedirect_mode":first_mode}}
    (tmp_path/"config.local.json").write_text(json.dumps(cfg),encoding="utf8")
    # Historical SDK state still supports manual attachment without changing desktop defaults.
    from litgraph.downloads import DownloadAdapter
    lab=LiteratureLab(tmp_path,downloader=DownloadAdapter(tmp_path/'legacy-adapter',cfg))
    lab._reader=ReaderService(lab,start_worker=False)
    flow=lab.reader.expansion
    monkeypatch.setattr(flow.providers,"resolve",lambda doi:{"paper":PAPER})
    monkeypatch.setattr(flow,"generate",lambda *a:pytest.fail("No model required"))
    lab.downloader._browser_client=Blocked()
    calls=[]
    def no_oa(paper,source,dest,**kwargs):
        calls.append(source)
        return {"success":False,"error":"not_found"}
    lab.downloader._worker=no_oa
    with TestClient(create_app(lab=lab)) as api:
        begin=api.post("/api/v1/reader/expansions",json={"prompt":DOI}).json()
        sid=begin["id"]
        route="/api/v1/reader/expansions/"+sid
        flow.confirm(sid,begin["revision"])
        s=step_until(flow,sid,["access_review"])
        assert s["platforms"][0]["id"]=="elsevier"
        if first_mode=="manual":
            assert s["platforms"][0]["login_kind"]=="manual" and not s["platform_openings"]
        response=api.post(route+"/platforms/select",json={"expected_revision":s["revision"],
            "platform_ids":["elsevier"],"access_snapshot":s["access_snapshot"],"request_id":"selected"})
        assert response.status_code==200
        s=step_until(flow,sid,["waiting_user","round_review"])
        r=s["results"][0]
        assert r["regular_url"]==URL and r["manual_pdf"]
        if first_mode=="connected":
            assert s["phase"]=="waiting_user" and not calls
            assert api.post("/api/v1/browser/sciencedirect-mode",json={"mode":"manual"}).status_code==200
        else:
            assert calls==["openalex_oa"] and s["phase"]=="round_review"
        def attach(data,**changes):
            return api.post(route+"/manual-pdf",data={"paper_id":PID,"expected_revision":s["revision"],**changes},
                            files={"file":("local.pdf",data,"application/pdf")})
        assert attach(content(),expected_revision=999).status_code==422
        assert attach(content(),paper_id="unknown").status_code==422
        for bad in [b"<html>verification required</html>",content("10.1016/wrong"),content(title="An unrelated paper title")]:
            assert attach(bad).status_code==422
            assert not lab.primary_file(PID)
        response=attach(content())
        assert response.status_code==200,response.text
        result=response.json()
        assert result["counts"]["success"]==1
        assert result["results"][0]["provider"]=="manual_pdf"
        assert api.get(result["results"][0]["pdf_url"]).content.startswith(b"%PDF-")
        assert attach(content()).json()["counts"]["success"]==1
        if first_mode=="connected":
            flow.control(sid,"resume",s["revision"])
            result=step_until(flow,sid,["completed"])
            assert lab.downloader._browser_client.attempts==1 and not calls
        assert result["phase"]=="completed" and result["counts"]["success"]==1
        assert result["results"][0]["manual_imported"]
        assert not lab.reading.list() and not list((lab.root/"uploads").iterdir())
        assert len([f for f in lab.files(PID) if f["identity_status"]=="verified"])==1
