"""Offline history checks run ordinary download jobs against synthetic documents."""
import hashlib
from copy import deepcopy

from fastapi.testclient import TestClient
import pytest
from litgraph.api import create_app
from litgraph.service import LiteratureLab
from litreader.service import ReaderService
from litreader.history_recheck import start
from test_sciencedirect_handoff import content, step_until


def fixture(tmp_path,count=14):
    lab=LiteratureLab(tmp_path)
    lab._reader=ReaderService(lab,start_worker=False)
    flow=lab._reader.expansion
    ids=[]
    for i in range(count):
        doi=f"10.1234/history{i}"
        pid="doi:"+doi
        ids.append(pid)
        lab.store.upsert_paper({"id":pid,"title":f"Research concerning open publications number {i}",
                                "doi":doi,"type":"article","year":2024,"urls":{}})
    source=flow.create('10.1234/history0',access_review=True)
    old=flow.get(source['id'])
    old.update(phase="completed",execution_status="completed",round=2,confirmed_revision=1,stop_reason="target_reached",
               access_selection={"platform_ids":["test"]},candidates={},ledger={},
               receipts=[dict(request_id='test',job_id='example',paper_ids=ids,done=True)])
    for i,pid in enumerate(ids):
        old['candidates'][pid]=dict(paper_id=pid,score=1,classification="direct",platform_id="test",title='example')
        old['ledger'][pid]=dict(job_id="example",paper_id=pid,status="failed",error="source_access_blocked",
                              attempts=[dict(provider="scansci-pdf:direct_url",events=[dict(url="https://example.edu/article",status_code=403)])])
    old['candidates'][ids[-1]]['platform_id']='excluded'
    old['ledger'][ids[-2]]['status']='existing'
    flow.store.put("reader_expansions",old)
    return flow,old,ids


def test_history_frozen_scope_partial_and_idempotent_restart(tmp_path,monkeypatch):
    flow,source,ids=fixture(tmp_path)
    second={**deepcopy(source),"id":"expansion_other","phase":"round_strategy_review","execution_status":"waiting_user",
            "revision":2}
    flow.store.put("reader_expansions",second)
    calls=[]
    def download(p,out,*,repair,stop_requested):
        assert repair['historical'] and repair['blocked_hosts']==['example.edu']
        calls.append(p['id'])
        if len(calls)%2:
            return {'status':'unavailable','error':'not_found','attempts':[]}
        path=out/(p['doi'].split('/')[-1]+'.pdf')
        path.write_bytes(content(p['doi'],p['title']))
        return flow.lab.downloader.import_pdf(path,p,out)
    monkeypatch.setattr(flow.lab.downloader,"download",download)
    monkeypatch.setattr(flow,"discover",lambda *a:pytest.fail("no new search"))
    monkeypatch.setattr(flow,"generate",lambda *a:pytest.fail("no model"))
    payload=dict(source_ids=[source['id'],second['id']],request_id='demo',expected_count=12)
    with TestClient(create_app(lab=flow.lab)) as client:
        endpoint='/api/v1/reader/expansions/history-recheck'
        preview=client.post(endpoint,json={**payload,'preview':True}).json()
        assert preview["unique"]==12 and preview['source_failures']==24 and len(flow.list())==2
        assert client.post(endpoint,json={**payload,'expected_count':1}).status_code==422
        assert client.post(endpoint,json={**payload,'extra_paper_ids':[ids[0]]}).status_code==422
        response=client.post(endpoint,json=payload)
        assert response.status_code==200,response.text
        sid=response.json()['id']
        assert client.post(endpoint,json=payload).json()['id']==sid
        flow.step(flow.get(sid))
        flow.control(sid,"pause",1)
        assert flow.get(sid)['phase']=='paused' and not calls
        flow.control(sid,"resume",1)
        flow.recover(flow.service.scheduler)
        assert flow.get(sid)['phase']=='paused' and flow.get(sid)['restart_prompt']
        flow.control(sid,'resume',flow.get(sid)['revision'])
        final=step_until(flow,sid,['partial'])
        assert final['counts']==dict(success=6,existing=0,failed=6,reserved=0,waiting_user=0)
        assert len(calls)==12 and set(calls)==set(ids[:-2])
        assert len(flow.get(sid)['receipts'])==2
        assert all(len(j['params']['paper_ids'])<=10 and not j['params']['enqueue_reading'] for j in flow.owned_jobs(flow.get(sid)))
        assert not flow.lab.reading.list()
        assert not final["scihub_fallback"]
        assert flow.get(source["id"])==source and flow.get(second['id'])==second
        assert client.post(endpoint,json=payload).json()['id']==sid
        assert client.post(endpoint,json={**payload,'source_ids':[source['id']]}).status_code==422
        assert client.post('/api/v1/reader/expansions/'+sid+'/control/continue',json={'expected_revision':1}).status_code==422


def test_independent_failed_job_requires_real_attempt_keeps_pending_original(tmp_path,monkeypatch):
    flow,old,ids=fixture(tmp_path,4)
    original={"id":"job_fixture","kind":"download","status":"waiting_user","params":{"paper_ids":ids[:2]},
              "state":{"index":0,"results":[{"paper_id":ids[0],"status":"waiting_user","error":"browser_connection_required"}]}}
    flow.store.put("jobs",original)
    with pytest.raises(ValueError):
        start(flow,[],'none',ids[:2])
    preview=start(flow,[],'new',[ids[0]],preview=True)
    assert preview["unique"]==1
    assert flow.lab.job(original['id'])==original
    flow.save(old["id"],phase="cancelled")
    with pytest.raises(ValueError):
        start(flow,[old['id']],'cancelled')

def test_history_reads_only_matching_selected_work_from_legacy_keys(tmp_path,monkeypatch):
    import json
    from litreader.history_recheck import supplement
    from test_open_version_recovery import PAPER, WORK
    lab=LiteratureLab(tmp_path)
    lab._reader=ReaderService(lab,start_worker=False)
    try:
        flow=lab.reader.expansion
        lab.store.upsert_paper(PAPER)
        other={**PAPER,"id":"doi:10.1234/unchecked","doi":"10.1234/unchecked","ids":{"openalex":"W198765"}}
        lab.store.upsert_paper(other)
        second={**WORK,"doi":other["doi"],"id":"https://openalex.org/W198765"}
        with flow.providers._db() as cache:
            cache.execute("INSERT INTO cache VALUES(?,?,?,?,?)",
                          ("outdated-page-key","openalex",json.dumps({"results":[WORK,second]}),1,2))
        monkeypatch.setattr(flow.providers,"_request",lambda *a:pytest.fail("no new query"))
        s={"id":"local","candidates":{PAPER["id"]:{"original_tasks":[]}}}
        supplement(flow,s,[PAPER["id"]])
        assert lab.store.paper(PAPER['id'])['open_version_catalog']['doi']==PAPER['doi']
        assert 'open_version_catalog' not in lab.store.paper(other['id'])
    finally:
        lab.close()

def test_large_paused_history_never_reopens_completed_job_files(tmp_path,monkeypatch):
    flow,old,ids=fixture(tmp_path,4)
    body=start(flow,[old['id']],"many")
    s=flow.get(body["id"])
    rows=[dict(paper_ids=[],job_id=f"old_{i}",done=True,request_id=f"receipt_{i}") for i in range(150)]
    rows.append(dict(paper_ids=[ids[0]],job_id="active",done=False,request_id="latest"))
    s=flow.save(s["id"],receipts=rows,ledger={ids[0]:dict(paper_id=ids[0],status="reserved")})
    seen=[]
    def job(jid):
        seen.append(jid)
        assert jid=="active"
        return dict(id=jid,status="paused",state={"results":[]})
    monkeypatch.setattr(flow.lab,'job',job)
    monkeypatch.setattr(flow.lab,'pause',lambda jid:None)
    monkeypatch.setattr(flow.lab,'resume',lambda jid:None)
    assert flow.control(s["id"],'pause',1)['phase']=='paused'
    assert flow.control(s["id"],'resume',1)['phase']=='downloading'
    assert seen and set(seen)=={"active"}
    flow.lab.close()

def test_one_pdf_for_publisher_and_preprint_keeps_two_evidence_rows_but_one_success():
    from litreader.history_recheck import distinct_documents
    v="10.48550/arxiv.2502.11111"
    pub="doi:10.1234/publication"
    ax="doi:"+v
    first={"paper_id":pub,"file_id":"download1","identity_status":"verified","status":"success",
           "sha256":"1"*64,"identity_evidence":{"kind":"indexed_arxiv_preprint","version_doi":v}}
    second={**first,"paper_id":ax,"file_id":"download2","identity_evidence":{"kind":"arxiv_id_equivalence"}}
    results={pub:first,ax:second}
    compact=distinct_documents(results)
    assert compact[pub]["status"]=="existing" and compact[pub]["shared_pdf_with"]==ax
    assert compact[ax]["status"]=="success"
    assert compact==distinct_documents(compact)==distinct_documents({ax:second,pub:first})
    assert results[pub]["status"]=="success" and compact[pub]["file_id"]=="download1"
    assert compact[pub]["identity_evidence"]==first["identity_evidence"]
    another={**second,"sha256":"2"*64}
    assert distinct_documents({pub:compact[pub],ax:another})[pub]==first
    earlier=distinct_documents({pub:{**first,"status":"existing"},ax:second})
    assert earlier[ax]["shared_pdf_with"]==pub and earlier[ax]["status"]=="existing"
    other=distinct_documents({pub:first,ax:{**second,"status":"failed"}})
    assert other[pub]["status"]=="success" and other[ax]["status"]=="failed"
