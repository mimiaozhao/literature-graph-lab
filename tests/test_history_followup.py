"""The foreground recheck touches only approved failures and uses the normal download job."""
from copy import deepcopy
import hashlib
from pathlib import Path
import json
import pytest

from litgraph.service import LiteratureLab
from litreader.service import ReaderService
from litreader.history_followup import follow,classify
from litreader.history_recheck import start
from test_sciencedirect_handoff import content, step_until


def history(tmp_path):
    (tmp_path/"config.local.json").write_text(json.dumps({"download":{"sources":[]}}),encoding="utf8")
    lab=LiteratureLab(tmp_path,recover_background=False)
    lab._reader=ReaderService(lab,start_worker=False)
    flow=lab.reader.expansion
    papers=[]
    for i in range(6):
        doi=f"10.1234/foreground-{i}"
        p={"id":"doi:"+doi,"doi":doi,"title":"A synthetic article for verified recovery "+str(i),"type":"article"}
        papers.append(lab.store.upsert_paper(p))
    ids=[p["id"] for p in papers]
    old=flow.create('10.1234/foreground-0')
    old=flow.get(old["id"])
    old.update(phase="completed",execution_status="completed",confirmed_revision=1,round=1,
               ledger={k:dict(status="failed",paper_id=k,job_id="source") for k in ids},
               candidates={k:dict(paper_id=k,classification="direct") for k in ids},
               receipts=[dict(request_id="origin",job_id="source",paper_ids=ids,done=True)])
    lab.store.put('reader_expansions',old)
    sid=start(flow,[old["id"]],"new-task")["id"]
    return lab,flow,sid,old,papers


def test_separate_foreground_followup_and_replay(tmp_path,monkeypatch):
    lab,flow,sid,original,papers=history(tmp_path)
    try:
        with pytest.raises(ValueError):
            follow(flow,sid,"follow-up",preview=False)
        first=step_until(flow,sid,["partial"])
        assert first["counts"]["failed"]==6
        s=flow.get(sid)
        for paper in papers[:2]:
            stage=tmp_path/"downloads"/".unverified"
            stage.mkdir(exist_ok=True)
            f=stage/(str(paper["title"][-1])+".pdf")
            f.write_bytes(content(paper["doi"],paper["title"]))
            lab.store.put("files",dict(id="old"+str(paper["title"][-1]),paper_id=paper["id"],status="identity_unverified",
                   path=str(f),provider="scansci-pdf:direct_url",sha256=hashlib.sha256(f.read_bytes()).hexdigest()))
        for p in papers[2:4]:
            s["ledger"][p["id"]]["error"]="timeout"
        s["ledger"][papers[-1]["id"]].update(error="timeout",attempts=[dict(provider='repository',events=[dict(status_code=403)])])
        flow.store.put("reader_expansions",s)
        before=flow.get(sid)
        plan=follow(flow,sid,"follow-up")
        assert plan['groups']=={"local":2,"transient":2}
        assert flow.get(sid)==before
        with pytest.raises(ValueError):
            follow(flow,original["id"],"wrong-task",preview=False)
        states=[]
        real_collect=flow.collect
        def collect(s):
            states.append(s["execution_status"])
            assert not any(x['id']==sid for x in flow.runnable())
            return real_collect(s)
        monkeypatch.setattr(flow,"collect",collect)
        flow.store.put("reader_batches",dict(id="unrelated",status="queued",items=[],kind="process",created_at="2026-01-01"))
        plan=follow(flow,sid,"follow-up",preview=False)
        final=flow.get(sid)
        assert final["phase"]=="partial" and final["round"]==1
        assert flow.counts(final)["success"]==2 and flow.counts(final)["failed"]==4
        assert set(states)=={"foreground"}
        assert flow.get(original['id'])==original
        assert len(final['receipts'])==len(before['receipts'])+2
        assert flow.store.get("reader_batches","unrelated")["status"]=="queued"
        assert not lab.reading.list()
        assert all(job["params"]["enqueue_reading"] is False for job in flow.owned_jobs(final))
        follow(flow,sid,"follow-up",preview=False)
        assert flow.get(sid)==final
    finally:
        lab.close()


def test_separate_engine_never_recovers_foreign_jobs(tmp_path,monkeypatch):
    lab=LiteratureLab(tmp_path,recover_background=False)
    item={"id":"job_other","status":"running","kind":"download","owner_pid":0,"owner_started":-1}
    lab.store.put("jobs",item)
    lab.store.put("reading_tasks",{"id":"unrelated","status":"queued"})
    lab.close()
    from litgraph.reading_bridge import ReadingService
    monkeypatch.setattr(ReadingService,"_schedule",lambda *a:pytest.fail("must not start unrelated work"))
    other=LiteratureLab(tmp_path,recover_background=False)
    try:
        assert other.job(item["id"])==item
        assert other.store.get("reading_tasks","unrelated")["status"]=="queued"
    finally:
        other.close()

def test_download_only_session_does_not_start_a_review_or_scheduler(tmp_path,monkeypatch):
    from litreader.history_followup import ForegroundService
    lab,flow,sid,source,papers=history(tmp_path)
    try:
        s=step_until(flow,sid,["partial"])
        s=flow.get(sid)
        s['ledger'][papers[0]['id']]['error']='timeout'
        flow.store.put('reader_expansions',s)
    finally:
        lab.close()
    import review_writing.service
    monkeypatch.setattr(review_writing.service,'ReviewService',lambda *a:pytest.fail("no review database"))
    engine=LiteratureLab(tmp_path,download_only=True)
    controller=ForegroundService(engine)
    try:
        assert engine.reading is None and engine.review is None and controller.scheduler is None
        with pytest.raises(ValueError):
            engine.download([papers[0]['id']])
        plan=follow(controller.expansion,sid,"nobackground",preview=False)
        assert plan['groups']=={'transient':1}
        assert controller.expansion.get(sid)['phase']=='partial'
        assert controller.expansion.get(source['id'])==source
    finally:
        controller.expansion.close()
        engine.close()

def test_followup_modes_skip_irrelevant_network_failures(tmp_path,monkeypatch):
    from litreader import history_followup
    lab,flow,sid,old,papers=history(tmp_path)
    try:
        step_until(flow,sid,["partial"])
        s=flow.get(sid);pids=[p['id'] for p in papers]
        s["ledger"][pids[2]].update(error='partial_download',attempts=[{'events':[
            {'repository_lookup':'range_check','reason':'range_or_version_conflict'}]}])
        s["ledger"][pids[3]].update(error='https_public_url_required')
        flow.store.put('reader_expansions',s)
        def groups(flow,s):
            return {'local':pids[:1],'resume':pids[1:2],'transport':pids[2:4],'transient':pids[4:]}
        monkeypatch.setattr(history_followup,'classify',groups)
        local=follow(flow,sid,'test',local_only=True)
        resumes=follow(flow,sid,'test',resume_only=True)
        assert local["groups"]=={"local":1}
        assert resumes["groups"]=={"resume":1,"transport":1}
        assert local['id']!=resumes['id']
        assert {pid for batch in resumes["batches"] for pid in batch['ids']}==set(pids[1:3])
        with pytest.raises(ValueError):
            follow(flow,sid,'test',local_only=True,resume_only=True)
    finally:
        lab.close()
