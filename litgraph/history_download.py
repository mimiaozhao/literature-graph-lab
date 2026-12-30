"""Bounded parallel transfers for a confirmed, finite historical scope.

Each child runs the ordinary verified-only HTTP adapter. The parent is the
only writer of jobs, library files, the cache index and searchable text.
Independent processes isolate PDF parsing. No browser is shared or opened.
"""
from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor, wait, FIRST_COMPLETED
import copy
import multiprocessing
from pathlib import Path
from queue import Empty
import time
from urllib.parse import urlsplit
from .downloads import DownloadAdapter
from .jobs import SUCCESS
from .books import work_kind
from .providers import normalize_doi


MAX_ACTIVE=3


def domain(paper):
    """Do not schedule a second primary transfer to the same publisher."""
    doi=normalize_doi(paper.get("doi"))
    urls=paper.get("urls") or {}
    for raw in (urls.get("pdf"),urls.get("landing")):
        if not raw:
            continue
        try:
            host=(urlsplit(raw).hostname or "").casefold().rstrip(".").removeprefix("www.")
        except (ValueError,TypeError):
            continue
        if host and host not in {"doi.org","dx.doi.org"}:
            return host
    return doi.partition("/")[0] or "other"


def supported(lab,job):
    params=job['params']
    plans=params.get('repair') or {}
    return (len(plans)>1 and not params.get("enqueue_reading",True)
            and all(plan.get('historical') for plan in plans.values())
            and type(lab.downloader) is DownloadAdapter and lab.downloader.interruptible
            and lab.downloader._browser_client is None)


class _IsolatedTransfer(DownloadAdapter):
    def _remember(self,paper,out_dir,result):
        # The parent serializes successful writes under the main adapter lock.
        pass

    def _progress(self, paper_id,source,size):
        _progress.put((paper_id,source,size))


def _init_worker(state,config,folder,stop,progress):
    global _adapter,_output,_stop,_progress
    import pymupdf
    pymupdf.TOOLS.mupdf_display_errors(False)
    pymupdf.TOOLS.mupdf_display_warnings(False)
    _adapter=_IsolatedTransfer(Path(state),config)
    _output=Path(folder)
    _stop=stop
    _progress=progress


def _interrupted():
    parent=multiprocessing.parent_process()
    return _stop.is_set() or bool(parent and not parent.is_alive())


def _transfer(paper,plan):
    if _interrupted():
        return {"status":"interrupted"}
    try:
        return _adapter.download(paper,_output,repair=plan,stop_requested=_interrupted)
    except (ValueError,RuntimeError,TypeError) as exc:
        # Quarantine one corrupt item; do not lose its peers or log raw content.
        return {"status":"unavailable","error":"worker_error","attempts":[],
                "error_class":type(exc).__name__}


def _ready(lab,pid,plan):
    cached=lab._cached_file(pid)
    if cached:
        return None,{**cached,"status":"cached","attempts":[],"elapsed_ms":0},cached,{}
    paper=lab.store.paper(pid)
    if paper["id"]!=pid:
        raise ValueError("论文标识已发生变化，请检查原始题录。")
    reusable=[]
    prior=lab._paper_records("files",pid)
    from .osti_metadata import publication_for
    claim=publication_for(lab,paper,prior,plan)
    found=lab.downloader.recover_staged(paper,lab.root/"downloads",prior,
                                        reusable=reusable,publication=claim)
    if not found:
        found=lab._chapter_from_library(paper)
    if not found and plan.get("local_only"):
        found={**lab.downloader._base(paper),"error":"local_verification_incomplete","provider":"local_recheck"}
    clean={key:value for key,value in plan.items() if key!="publication"}
    if reusable:
        clean["reused_urls"]=reusable
    if not found:
        from .arxiv_editions import prior_version
        version=prior_version(paper,lab.root/"downloads",prior)
        if version:
            clean["replaced_version"]=version
    return paper,found,None,clean


def save_verified_receipt(lab,job,paper,result):
    """Persist provenance first. Recheck only the file just acquired by this job."""
    if (result.get("status")!="identity_unverified" or result.get("error")!="doi_not_found_in_front_matter"
            or not result.get("path") or not result.get("sha256") or not paper
            or work_kind(paper) in {"book","chapter"}):
        return result,None
    pid=paper["id"]
    receipt=lab._save_download({**result,"paper_id":pid})
    from .osti_metadata import publication_for
    claim=publication_for(lab,paper,[receipt],job["params"]["repair"][pid])
    checked=lab.downloader.recover_staged(paper,lab.root/"downloads",[receipt],
                    publication=claim)
    if not checked:
        return result,receipt
    checked.update(verified_recheck=True,verified_from_live_receipt=True,
                   provider=result.get("provider"),elapsed_ms=result.get("elapsed_ms",0))
    checked["attempts"]=result.get("attempts",[])+checked["attempts"]
    return checked,None


def _commit(lab,job,pid,paper,result,cached,started):
    result.update(paper_id=pid,verified_recheck=True)
    result.setdefault("elapsed_ms",round((time.perf_counter()-started)*1000))
    if result.get("status") in {"interrupted","cancelled"}:
        return
    entry=None
    if not cached:
        result,entry=save_verified_receipt(lab,job,paper,result)
    if not cached and result.get("status") in SUCCESS and result.get("status") not in {"cached","already_downloaded"}:
        result["download_job_id"]=job["id"]
    entry=cached or entry or lab._save_download(result)
    if result.get("status")=="success" and not cached:
        with lab.downloader._download_lock:
            lab.downloader._remember(paper,lab.root/"downloads",result)
    result["acquired_by_job"]=entry.get("download_job_id")==job["id"]
    state=job["state"]
    state["results"]=[row for row in state["results"] if row["paper_id"]!=pid]
    state["results"].append({**result,"file_id":entry["id"]})
    state["index"]=len(state["results"])


def run(lab,job):
    """Save each finished result separately; a restart skips exactly those IDs."""
    jid=job["id"]
    state=job["state"]
    plans=job["params"]["repair"]
    ids=job["params"]["paper_ids"]
    finished={r['paper_id'] for r in state['results']}
    remaining=[pid for pid in ids if pid not in finished]
    keys={pid:domain(lab.store.paper(pid)) for pid in remaining}
    active={}
    streams={}
    ctx=multiprocessing.get_context("spawn")
    signal=ctx.Event()
    progress=ctx.Queue()
    settings=copy.deepcopy(lab.downloader.config)
    settings.setdefault("download",{})["sciencedirect_mode"]="manual" if lab.downloader.manual_sciencedirect else "connected"
    pool=ProcessPoolExecutor(max_workers=MAX_ACTIVE,mp_context=ctx,initializer=_init_worker,
               initargs=(str(lab.downloader.state_dir),settings,str(lab.root/"downloads"),signal,progress))
    def checkpoint():
        return lab._checkpoint(jid,state,progress=int(100*state['index']/len(ids)),
            message=f"历史复查本组 {state['index']}/{len(ids)}，正在处理 {len(active)} 篇")
    def stopped():
        return lab.job(jid)["status"] in {"cancelled","paused","pausing"}
    try:
        if not checkpoint():
            return
        while remaining or active:
            if stopped():
                signal.set()
            while remaining and len(active)<MAX_ACTIVE and not signal.is_set():
                busy={keys[item[0]] for item in active.values()}
                pid=next((p for p in remaining if keys[p] not in busy),None)
                if pid is None:
                    break
                remaining.remove(pid)
                started=time.perf_counter()
                paper,result,cached,plan=_ready(lab,pid,plans[pid])
                if result is not None:
                    _commit(lab,job,pid,paper,result,cached,started)
                elif not stopped():
                    future=pool.submit(_transfer,paper,plan)
                    active[future]=(pid,paper,started)
                if stopped():
                    signal.set()
                elif not checkpoint():
                    signal.set()
            if signal.is_set() and not active:
                lab._checkpoint(jid,state)
                return
            if not active:
                continue
            ready,_=wait(active,timeout=.65,return_when=FIRST_COMPLETED)
            while True:
                try:
                    pid,source,size=progress.get_nowait()
                except Empty:
                    break
                if any(t[0]==pid for t in active.values()):
                    streams[pid]={"paper_id":pid,"source":source,"received_bytes":size}
            for future in ready:
                pid,paper,started=active.pop(future)
                streams.pop(pid,None)
                answer=future.result()
                if answer.get("status")=="interrupted":
                    if not stopped():
                        raise RuntimeError("复查传输意外中断，已保留本组已返回的记录。")
                    signal.set()
                    continue
                _commit(lab,job,pid,paper,answer,None,started)
                if not signal.is_set() and not checkpoint():
                    signal.set()
            lab.downloader.active_transfers=tuple(streams.values())
            lab.downloader.active_transfer=next(iter(streams.values()),None)
        if not signal.is_set() and not stopped():
            lab._checkpoint(jid,state,status="completed",progress=100,message="本组历史复查完成",
                result={"results":state["results"],"downloaded":sum(x["status"] in SUCCESS for x in state["results"]),
                        "skipped":0,"total":len(ids)})
        else:
            lab._checkpoint(jid,state)
    finally:
        signal.set()
        pool.shutdown(wait=True,cancel_futures=True)
        lab.downloader.active_transfer=None
        lab.downloader.active_transfers=()
        progress.close()
        progress.join_thread()
