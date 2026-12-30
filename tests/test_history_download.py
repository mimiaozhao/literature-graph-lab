"""Offline tests of the native history worker. Never request a real file."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from threading import Lock
import time

import pytest

from litgraph import history_download
from litgraph.service import LiteratureLab
from litreader.history_recheck import diverse_batch
from test_archive_check import prior
from test_open_version_recovery import PAPER,WORK
from test_sciencedirect_handoff import content


def data(tmp_path,count=6):
    (tmp_path/'config.local.json').write_text(json.dumps({"download":{"sources":[],"browser":{"enabled":False}}}),encoding='utf8')
    lab=LiteratureLab(tmp_path)
    keys=[]
    for i in range(count):
        doi="10.1234/test"+str(i)
        p={"id":"doi:"+doi,"doi":doi,"type":"article","title":"Mechanical research example "+str(i),
           "urls":{"pdf":"https://"+str(i//2)+".invalid/doc.pdf"}}
        lab.store.upsert_paper(p)
        keys.append(p["id"])
    return lab,keys


def run(lab,ids,marker,wait=True):
    return lab.download(ids,enqueue_reading=False,request_id="expansion-repair:test-"+marker,
                        wait=wait,timeout=20,repair={p:{"historical":True,"blocked_hosts":[]} for p in ids})


def test_spawned_processes_with_no_http_sources(tmp_path):
    lab,ids=data(tmp_path)
    try:
        assert lab.downloader.settings["sources"]==[]
        result=run(lab,ids,"a")
        assert result["status"]=='completed',result.get("error")
        assert len(result["state"]["results"])==len(ids)
        assert all(x["error"]=="no_verified_pdf_available" and not x["attempts"] for x in result["state"]["results"])
        assert not lab.reading.list()
        assert run(lab,ids,"a")['id']==result['id']
        assert len(lab.store.list('files'))==len(ids)
    finally:
        lab.close()


def threaded_fixture(monkeypatch,transfer):
    def pool(max_workers,**kwargs):
        return ThreadPoolExecutor(max_workers=max_workers)
    monkeypatch.setattr(history_download,"ProcessPoolExecutor",pool)
    monkeypatch.setattr(history_download,"_transfer",transfer)


def test_distinct_hosts_overlap_but_each_host_stays_serial(tmp_path,monkeypatch):
    lab,ids=data(tmp_path,8)
    lock=Lock()
    busy=set()
    peaks=[]
    def transfer(paper,plan):
        host=history_download.domain(paper)
        with lock:
            assert host not in busy
            busy.add(host)
            peaks.append(len(busy))
        time.sleep(.2)
        with lock:
            busy.remove(host)
        return {"status":"unavailable","error":"fixture"}
    threaded_fixture(monkeypatch,transfer)
    try:
        job=run(lab,ids,"b")
        assert job["status"]=="completed",job.get("error")
        assert {row["paper_id"] for row in job["state"]["results"]}==set(ids)
        assert 2<=max(peaks)<=3 and not busy
        assert not lab.reading.list()
    finally:
        lab.close()


def test_pause_and_resume_preserve_completed_out_of_order_entries(tmp_path,monkeypatch):
    lab,ids=data(tmp_path,8)
    calls=[]
    def transfer(paper,plan):
        pid=paper['id']
        calls.append(pid)
        time.sleep(.12 if pid==ids[2] else .8)
        return {"status":"unavailable","error":"fixture"}
    threaded_fixture(monkeypatch,transfer)
    try:
        job=run(lab,ids,"c",False)
        deadline=time.time()+6
        while not lab.job(job["id"])["state"]["results"] and time.time()<deadline:
            time.sleep(.04)
        lab.pause(job["id"])
        paused=lab.wait(job["id"],timeout=6)
        assert paused["status"]=="paused"
        assert paused["state"]["results"][0]["paper_id"]==ids[2]
        assert paused["state"]["index"]<len(ids)
        lab.resume(job["id"])
        final=lab.wait(job["id"],timeout=12)
        assert final["status"]=="completed",final.get("error")
        assert final["state"]["index"]==len(ids)
        assert sorted(calls)==sorted(ids)
    finally:
        lab.close()


def test_genuine_new_receipt_rechecked_without_another_request(tmp_path):
    lab=LiteratureLab(tmp_path)
    try:
        p={**PAPER,"open_version_catalog":WORK}
        lab.store.upsert_paper(p)
        r=prior(tmp_path)
        r.update(page_count=2,error="doi_not_found_in_front_matter")
        r.pop("id")
        verified,staged=history_download.save_verified_receipt(lab,{"params":{"repair":{p['id']:{}}}},p,r)
        assert verified['status']=='success' and not staged
        assert verified['identity_evidence']['download_receipt']==verified['rechecked_file_id']
        assert verified['verified_from_live_receipt']
        assert lab.store.get('files',verified['rechecked_file_id'])['status']=='identity_unverified'
    finally:
        lab.close()


def test_fixed_batch_mixes_distinct_origins_without_adding_papers(tmp_path):
    from types import SimpleNamespace
    lab,keys=data(tmp_path,28)
    try:
        selected=diverse_batch(SimpleNamespace(store=lab.store),keys,{})
        assert selected==keys[:20:2]
        assert len(set(selected))==10
    finally:
        lab.close()

def test_worker_corrupt_record_isolated_from_other_records(monkeypatch):
    class Broken:
        def download(self,*args,**kwargs):
            raise ValueError('private metadata and path')
    monkeypatch.setattr(history_download,'_adapter',Broken(),raising=False)
    monkeypatch.setattr(history_download,'_output',None,raising=False)
    monkeypatch.setattr(history_download,'_interrupted',lambda:False)
    result=history_download._transfer(PAPER,{})
    assert result['status']=='unavailable' and result['error']=='worker_error'
    assert 'private' not in str(result)


def test_active_campus_browser_or_default_downloads_keep_single_queue(tmp_path):
    lab,ids=data(tmp_path)
    try:
        job={"params":{"paper_ids":ids,"repair":{k:{"historical":True} for k in ids},"enqueue_reading":False}}
        assert history_download.supported(lab,job)
        assert not history_download.supported(lab,{"params":{}})
        lab.downloader._browser_client=object()
        assert not history_download.supported(lab,job)
        lab.downloader._browser_client=None
    finally:
        lab.close()
