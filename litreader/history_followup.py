"""Run one bounded, foreground follow-up through the library's native download queue.

Useful while an older UI process is serving reading jobs. No local reading worker,
browser connection, new search or scheduled background operation is started.
"""
from __future__ import annotations

import argparse
from collections import Counter,defaultdict
import hashlib
import json
import re
import time
import threading

from litgraph.archive_check import receipt_url
from litgraph.arxiv_editions import prior_version
from litgraph.osti_metadata import identity as osti_id
from litgraph.providers import normalize_doi
from litgraph.public_pdf import partial_dir
from litgraph.reading_bridge import owner_alive,package_lock
from litgraph.repository_download import repository_urls
from litgraph.service import LiteratureLab
from litgraph.store import now
from review_writing.store import digest
from .history_recheck import distinct_documents,diverse_batch,publication_evidence
from .expansion import ExpansionService


class ForegroundService:
    """No reading scheduler, profile database or review service in this process."""
    def __init__(self,lab):
        self.lab=lab
        self.lock=threading.RLock()
        self.scheduler=None
        self.expansion=ExpansionService(self)

KIND="reader_history_followups"


def classify(flow,s):
    """Identify newly verifiable local files and retriable public routes only."""
    claims=publication_evidence(flow,s)
    files=defaultdict(list)
    for f in flow.store.list("files"):
        if f.get("paper_id") in s["candidates"] and f.get("path") and f.get("status") in {"identity_mismatch","identity_unverified"}:
            files[f["paper_id"]].append(f)
    lab=flow.lab
    categories=defaultdict(list)
    with flow.store.tx() as db:
        papers={pid:json.loads(raw) for pid,raw in db.execute("SELECT id,data FROM papers WHERE id IN (SELECT value FROM json_each(?))",
                    (json.dumps(list(s["candidates"])),))}
    for pid,row in s["ledger"].items():
        if row["status"]!="failed" or pid not in s["candidates"] or pid not in papers:
            continue
        p=papers[pid]
        oid=str((p.get("ids") or {}).get("openalex","")).rsplit("/",1)[-1]
        version=getattr(flow,"_version_records",{}).get((normalize_doi(p.get("doi")),oid))
        if version:
            p={**p,"open_version_catalog":version}
        prior=files[pid]
        error=row.get("error")
        events=[e for a in row.get("attempts") or [] for e in a.get("events") or []]
        blocked=any(e.get("status_code") in {401,403,407} or
                    e.get("error") in {"publisher_verification_required","captcha","access_required"} for e in events)
        if prior and lab.downloader.recover_staged(p,lab.root/"downloads",prior,preview=True,publication=claims.get(pid)):
            categories["local"].append(pid)
        elif osti_id(p) and any(receipt_url(f)==p["urls"]["pdf"] for f in prior):
            categories["report"].append(pid)
        elif prior and prior_version(p,lab.root/"downloads",prior):
            categories["edition"].append(pid)
        elif any(f.is_file() and f.stat().st_size>0 for f in partial_dir(
                lab.downloader.state_dir,p.get("doi") or pid).glob("*.part")):
            categories["resume"].append(pid)
        elif error in {"partial_download","https_public_url_required"}:
            categories["transport"].append(pid)
        elif blocked or row.get("needs_user_access"):
            continue
        elif error in {"network_error","timeout","worker_error","worker_failed","worker_unavailable","dns_unavailable",
                       "source_temporarily_unavailable"}:
            categories["transient"].append(pid)
        elif error=="repository_http_error" and any(e.get("status_code") in {500,502,503,504,520,524} for e in events):
            categories["transient"].append(pid)
        elif (not p.get("doi") and not row.get("path") and repository_urls(p) and
              error in {"repository_metadata_incomplete","repository_author_mismatch","repository_pdf_not_listed",
                        "doi_required_for_verified_download"}):
            categories["record"].append(pid)
        elif error=="no_verified_pdf_available" and any(
                a.get("provider") in {"scansci-pdf:openalex_oa","scansci-pdf:openaire"} and
                a.get("error") in {"index_unavailable","timeout","network_error","worker_error"} for a in row.get('attempts',[])):
            categories["transient"].append(pid)
    return dict(categories)


def _batches(flow,categories):
    result=[]
    for group in ("local","report","edition","record","transport","resume","transient"):
        pending=list(categories.get(group,[]))
        while pending:
            selected=diverse_batch(flow,pending,{})
            result.append({"group":group,"ids":selected})
            pending=[pid for pid in pending if pid not in selected]
    return result


def _snapshot(flow,s,request_id,preview,local_only=False,resume_only=False):
    if not s.get("history_recheck") or s.get("revision")!=s.get("confirmed_revision"):
        raise ValueError("只支持已确认范围的历史全文复查。")
    if local_only and resume_only:
        raise ValueError("只能选择一种补查范围。")
    key="followup_"+digest([s["id"],request_id]+(["local"] if local_only else ["resume"] if resume_only else []))
    try:
        return flow.store.get(KIND,key)
    except KeyError:
        pass
    if not preview and (s["phase"]!="partial" or any(not r["done"] for r in s["receipts"])
                        or len(s["ledger"])!=s["target_count"]):
        raise ValueError("请等已批准的主批次全部返回。")
    groups=classify(flow,s)
    if local_only:
        groups={k:v for k,v in groups.items() if k=="local"}
    elif resume_only:
        # A conflicting response was discarded, so a fresh transfer has to
        # start at byte zero. Never join the two conflicting responses.
        fresh=[pid for pid in groups.get("transport",[]) if
               s['ledger'][pid].get("error")=="partial_download" and
               any(e.get("repository_lookup")=="range_check" and e.get("reason")=="range_or_version_conflict"
                   for a in s["ledger"][pid].get("attempts",[]) for e in a.get("events",[]))]
        groups={k:v for k,v in {"resume":groups.get("resume",[]),"transport":fresh}.items() if v}
    plan={"id":key,"session":s["id"],"revision":s["revision"],"round":s["round"],"created_at":now(),
          "groups":{name:len(pids) for name,pids in groups.items()},"batches":_batches(flow,groups),
          "start_counts":flow.counts(s)}
    if not preview:
        flow.store.put(KIND,plan)
    return plan


def _emit(state,**fields):
    print(json.dumps({"state":state,**fields},ensure_ascii=False),flush=True)


def _drive(flow,plan,index,batch):
    sid=plan["session"]
    s=flow.get(sid)
    request=plan["id"]+"-"+str(index)
    marker="expansion-repair:"+digest([sid,plan["revision"],request])
    def own(state):
        return next((r for r in state["receipts"] if r["request_id"]==marker),None)
    receipt=own(s)
    if receipt and receipt.get("done"):
        return
    if not receipt:
        if s["phase"]!="partial":
            raise ValueError("任务状态已改变，已保留结果。")
        keys=[pid for pid in batch["ids"] if s["ledger"].get(pid,{}).get("status")=="failed"]
        if not keys:
            return
        flow.recheck_failed(sid,plan["revision"],request,plan["round"],paper_ids=keys,
                            foreground={"plan":plan["id"],"local_only":batch["group"]=="local"})
        s=flow.get(sid)
        receipt=own(s)
    if not receipt or (receipt.get("foreground") or {}).get("plan")!=plan["id"]:
        raise ValueError("未找到当前补查的下载凭据。")
    if receipt["done"]:
        return
    if s["phase"]!="downloading" or s["execution_status"]!="foreground":
        raise ValueError("任务已由用户暂停或修改，未重复派发。")
    jid=receipt.get("job_id") or "job_download_"+hashlib.sha256(marker.encode()).hexdigest()[:32]
    try:
        job=flow.lab.job(jid)
    except KeyError:
        job=None
    if job and job["status"] in {"queued","running","pausing"} and not owner_alive(job):
        # Only reclaim this exact run's abandoned job.
        flow.lab._recover(only=jid)
        if flow.lab.job(jid)["status"]=="paused":
            flow.lab.resume(jid)
    epoch=s["epoch"]
    last=-1
    while True:
        state=flow.get(sid)
        active=own(state)
        if active and active["done"]:
            return
        if (not active or state["epoch"]!=epoch or state["phase"]!="downloading" or
                state["execution_status"]!="foreground"):
            raise ValueError("补查已暂停，保留本组断点。")
        if active.get("job_id"):
            job=flow.lab.job(jid)
            if job["status"]=="failed":
                raise RuntimeError(job.get("error") or "下载任务中断")
            if job["status"] in {"queued","running","pausing"} and last==len(job["state"]["results"]):
                time.sleep(1.2)
                continue
            last=len(job["state"]["results"])
        flow.collect(state)


def follow(flow,sid,request_id,*,preview=True,local_only=False,resume_only=False):
    if not request_id or len(request_id)>120:
        raise ValueError("请设置稳定的 request-id")
    plan=_snapshot(flow,flow.get(sid),request_id,preview,local_only,resume_only)
    _emit("preview" if preview else "start",groups=plan["groups"],batches=len(plan["batches"]),before=plan["start_counts"])
    if preview:
        return plan
    for i,batch in enumerate(plan["batches"]):
        _drive(flow,plan,i,batch)
        _emit("batch",i=i+1,group=batch["group"],counts=flow.counts(flow.get(sid)))
    state=flow.get(sid)
    _emit("done",counts=flow.counts(state),shared=sum(bool(it.get("shared_pdf_with")) for it in distinct_documents(state["ledger"]).values()))
    return plan


def main():
    from litgraph.config import ROOT
    import pymupdf
    # Keep the status stream JSON-only. Damaged files still fail validation.
    pymupdf.TOOLS.mupdf_display_errors(False)
    pymupdf.TOOLS.mupdf_display_warnings(False)
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--session",required=True)
    parser.add_argument("--request-id",required=True)
    parser.add_argument("--run",action="store_true",help="Run once in the foreground. Without this flag only preview.")
    parser.add_argument("--local-only",action="store_true",help="Do not contact any provider. Check only stored files and receipts.")
    parser.add_argument("--resume-only",action="store_true",help="Only retry saved partial transfers or a previously discarded range conflict.")
    args=parser.parse_args()
    if not re.fullmatch(r"expansion_[0-9a-f]{20}",args.session):
        parser.error("无效的扩充任务编号")
    lab=LiteratureLab(ROOT,download_only=True)
    try:
        controller=ForegroundService(lab)
        try:
            with package_lock(lab.state/("history-"+args.session+".lock"),wait=False):
                follow(controller.expansion,args.session,args.request_id,preview=not args.run,local_only=args.local_only,
                       resume_only=args.resume_only)
        finally:
            controller.expansion.close()
    finally:
        lab.close()


if __name__=="__main__":
    main()
