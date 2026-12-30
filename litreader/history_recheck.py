"""Finite, restartable rechecks of previously approved failed download attempts.

The derivative task owns its own receipts. It cannot resume or edit a source
task, initiate a search, expand the selection or enqueue a reading.
"""
from __future__ import annotations

from collections import defaultdict
import json
import shutil

from litgraph.books import catalog_fields
from litgraph.graph_downloads import WAITING
from litgraph.jobs import SUCCESS
from litgraph.providers import normalize_doi
from review_writing.store import digest
from .expansion_results import retry_context
from .platform_access import allowed


def _source_entries(flow,source_ids,extra_ids):
    aliases=flow.alias_map()
    def canon(key):
        return aliases.get(key,key)
    entries=defaultdict(list)
    owned=set()
    sources=[]
    for sid in source_ids:
        old=flow.get(sid)
        if (old.get("history_recheck") or not old.get("confirmed_revision")
                or old.get("phase") not in {"completed","partial","round_review","round_strategy_review","paused"}
                or any(not rec.get("done") for rec in old["receipts"])):
            raise ValueError("请只选择已确认且当前没有未完成下载的历史任务。")
        choices={canon(k):row for k,row in old["candidates"].items()}
        approvals={(rec.get("job_id"),canon(k)) for rec in old["receipts"] if rec.get("job_id") for k in rec["paper_ids"]}
        manual={canon(k) for r in old["receipts"] if r.get("catalog_selection") for k in r["paper_ids"]}
        classes={"direct","background"} if (old.get("strategy") or {}).get("include_background") else {"direct"}
        failures=0
        for key,row in old["ledger"].items():
            pid=canon(key)
            choice=choices.get(pid)
            if (row.get("status")!="failed" or not choice or not allowed(old,choice)
                    or (row.get("job_id"),pid) not in approvals
                    or (choice.get("classification") not in classes and pid not in manual)):
                continue
            ctx=retry_context(row,old["receipts"],pid)
            entries[pid].append((sid,ctx,row.get("download_status"),row.get("error")))
            failures+=1
        sources.append({"id":sid,"round":old["round"],"revision":old["revision"],"count":failures})
    if extra_ids:
        # Independent jobs must have actually returned a failure/wait state,
        # not merely listed a paper among the pending, unattempted queue.
        wants={canon(pid) for pid in extra_ids}
        found=set()
        with flow.store.tx() as db:
            for (receipts,) in db.execute("SELECT json_extract(data,'$.receipts') FROM records WHERE kind='reader_expansions'"):
                owned.update(r.get("job_id") for r in json.loads(receipts or "[]"))
            jobs=db.execute("""SELECT data FROM records WHERE kind='jobs' AND json_extract(data,'$.kind')='download'
                             AND json_extract(data,'$.status') IN ('completed','waiting_user','partial','failed','paused')
                             ORDER BY rowid DESC""").fetchall()
        for (raw,) in jobs:
            job=json.loads(raw)
            if job["id"] in owned or job["params"].get("repair") is not None:
                continue
            selected={canon(k) for k in job["params"]["paper_ids"]}
            for row in job["state"].get("results",[]):
                pid=canon(row.get("paper_id"))
                if (pid not in wants or pid not in selected or row.get("status") in SUCCESS
                        or row.get("status") not in WAITING|{"identity_mismatch","identity_unverified","unavailable","failed","not_found"}):
                    continue
                found.add(pid)
                entries[pid].append((job["id"],retry_context(row),row["status"],row.get("error")))
        if wants!=found:
            raise ValueError("仅可补充历史独立任务中实际尝试过且未取得正文的论文。")
    return entries,sources


def prepare(flow,source_ids,extra_ids):
    entries,sources=_source_entries(flow,source_ids,extra_ids)
    if not entries:
        raise ValueError("这些任务中没有可复查的历史失败项。")
    with flow.store.tx() as db:
        papers={pid:json.loads(data) for pid,data in db.execute(
            "SELECT id,data FROM papers WHERE id IN (SELECT value FROM json_each(?))",(json.dumps(list(entries)),))}
        local={pid for pid, in db.execute("""SELECT DISTINCT json_extract(data,'$.paper_id') FROM records
                    WHERE kind='files' AND json_extract(data,'$.identity_status')='verified'""")}
    if set(papers)!=set(entries):
        raise ValueError("有历史题录已迁移，请刷新后重新确认。")
    def priority(pid):
        p=papers[pid]
        direct=(p.get("urls") or {}).get("pdf") or ""
        if pid in local:
            return 0
        if any(status in {"identity_mismatch","identity_unverified"} for _,_,status,_ in entries[pid]):
            return 1
        if direct.startswith("https://arxiv.org/") or normalize_doi(p.get("doi")).startswith("10.48550/arxiv."):
            return 2
        if (p.get("ids") or {}).get("pmcid") or p.get("open_version_catalog"):
            return 3
        if not p.get("doi"):
            return 4
        return 5 if direct else 6
    # Stable order within each band. The scheduler selects different publishers together.
    ordered=sorted(entries,key=lambda pid:(priority(pid),digest([pid])))
    candidates={}
    for rank,pid in enumerate(ordered,1):
        p=papers[pid]
        contexts=[ctx for _,ctx,_,_ in entries[pid]]
        blocked=sorted({host for context in contexts for host in context["blocked_hosts"]})
        ctx={"blocked_hosts":blocked,"historical":True}
        if any(context.get("record_timeout") for context in contexts):
            ctx["record_timeout"]=True
        origins=list(dict.fromkeys(k for k,_,_,_ in entries[pid]))
        candidates[pid]={"paper_id":pid,"title":p.get("title") or pid,"doi":p.get("doi"),"year":p.get("year"),
            "abstract":"","classification":"direct","score":1/rank,"reason":"原任务已选，复查未取得有效正文的记录",
            "metadata_quotes":[],"matched_conditions":[],"sources":[{"provider":"history","query_id":"recheck","rank":rank}],
            "original_tasks":origins,"retry_plan":ctx,**catalog_fields(p)}
    summary={"sources":sources,"independent_count":len(set(extra_ids)),
             "source_failures":sum(s["count"] for s in sources),"unique":len(candidates)}
    return {"candidates":candidates,"summary":summary}


def start(flow,source_ids,request_id,extra_paper_ids=None,preview=False,expected_count=None):
    source_ids=list(dict.fromkeys(source_ids))
    extra=list(dict.fromkeys(extra_paper_ids or []))
    if not request_id.strip() or not (source_ids or extra):
        raise ValueError("请选择复查范围。")
    intent=digest([sorted(source_ids),sorted(extra)])
    with flow.service.lock:
        if not preview:
            sessions=flow.store.project("reader_expansions",["id","request_id","selection_hash","history_recheck","phase"])
            existing=next((old for old in sessions if old.get("request_id")==request_id),None)
            if existing:
                if existing.get("selection_hash")!=intent or not existing["history_recheck"]:
                    raise ValueError("EXPANSION_IDEMPOTENCY_CONFLICT")
                return flow.public(flow.get(existing["id"]),detail=False)
            if any(old["history_recheck"] and old["phase"]=="downloading" for old in sessions):
                raise ValueError("历史复查正在进行，请查看该任务。")
        plan=prepare(flow,source_ids,extra)
        summary=plan["summary"]
        if expected_count is not None and expected_count!=summary["unique"]:
            raise ValueError("复查范围已变化，请重新核对。")
        if preview:
            return {**summary,"selection_hash":intent}
        strategy=dict(research_object="以往未取得有效正文的已选文献",questions=["复查原文是否可以核验入库"],
                      required_conditions=[],optional_directions=[],keywords_zh=[],keywords_en=[],synonyms=[],
                      scope_in=["仅复查历史已尝试记录"],scope_out=[],exclude_terms=[],inferred_assumptions=[],
                      queries=[dict(id="recheck",purpose="复查正文",query_zh="历史失败项",query_en="previous downloads")],
                      year_from=None,year_to=None,include_background=False)
        title=f"历史全文复查 · {len(source_ids)} 个扩充任务 · {summary['unique']} 篇"
        plan["selection_hash"]=intent
        return flow.create(title,summary["unique"],request_id,strategy,history=plan)


def supplement(flow,s,ids):
    from .open_recovery import supplement_versions
    # Older searches used different pagination keys. The in-memory index
    # also includes independently verified records from those cached pages.
    publication_evidence(flow,s)
    supplement_versions(flow,s,ids)
    origins=defaultdict(list)
    for pid in ids:
        for source in s["candidates"].get(pid,{}).get("original_tasks",[]):
            if source.startswith("expansion_"):
                origins[source].append(pid)
    for source,keys in origins.items():
        try:
            original=flow.get(source)
        except KeyError:
            continue
        supplement_versions(flow,original,keys)


def step(flow,s):
    """Only the normal download queue can create files or change the outcome."""
    if s["phase"]!="downloading":
        return
    active=next((r for r in s["receipts"] if not r["done"]),None)
    if active:
        if active.get("job_id"):
            job=flow.lab.job(active["job_id"])
            if job["status"]=="failed" and len(job["state"]["results"])<len(active["paper_ids"]):
                return flow.commit(s,phase="waiting_user",execution_status="waiting_user",resume_phase="downloading",
                                   error=job.get("error") or "下载进程中断，已保留本组已完成的记录。")
            if job["status"] in {"queued","running","pausing"}:
                seen=sum(s["ledger"].get(pid,{}).get("status")!="reserved" for pid in active["paper_ids"])
                if seen==len(job["state"].get("results",[])):
                    return
        return flow.collect(s)
    done=set(s["ledger"])
    aliases=flow.alias_map()
    done.update(aliases.get(k,k) for k in list(done))
    pending=[pid for pid in s["candidates"] if aliases.get(pid,pid) not in done]
    if not pending:
        failed=bool(flow.counts(s)["failed"])
        phase="partial" if failed else "completed"
        flow.commit(s,phase=phase,execution_status=phase,stop_reason="history_checked",resume_phase=None)
        return
    if shutil.disk_usage(flow.lab.root).free<2*1024**3:
        raise ValueError("磁盘可用空间不足 2 GB，已保留复查进度，请释放空间后继续。")
    selected={}
    for pid in diverse_batch(flow,pending,aliases):
        key=aliases.get(pid,pid)
        selected.setdefault(key,s["candidates"][pid]["retry_plan"])
        if len(selected)==10:
            break
    ids=list(selected)
    selected=with_history_context(flow,s,selected)
    marker="expansion-repair:"+digest([s["id"],s["revision"],len(s["receipts"]),ids])
    receipt={"request_id":marker,"requested_ids":ids,"paper_ids":ids,"job_id":None,"done":False,
             "repair":selected,"return_state":{"phase":"downloading","execution_status":"queued"}}
    ledger=dict(s["ledger"])
    for pid in ids:
        ledger[pid]={"paper_id":pid,"status":"reserved","round":s["round"]}
    used={**s["used"],"attempts":s["used"]["attempts"]+len(ids)}
    flow.commit(s,ledger=ledger,used=used,receipts=s["receipts"]+[receipt])


def diverse_batch(flow,pending,aliases):
    """Prioritize different hosts so a large PDF does not serialize the whole batch."""
    from litgraph.history_download import domain
    if not hasattr(flow,"_history_hosts") or any(aliases.get(p,p) not in flow._history_hosts for p in pending):
        wanted=list(dict.fromkeys(aliases.get(p,p) for p in pending))
        with flow.store.tx() as db:
            rows=db.execute("SELECT id,json_extract(data,'$.doi'),json_extract(data,'$.urls') FROM papers "
                            "WHERE id IN (SELECT value FROM json_each(?))",(json.dumps(wanted),)).fetchall()
        flow._history_hosts={pid:domain({"doi":doi,"urls":json.loads(urls) if urls else {}})
                             for pid,doi,urls in rows}
    chosen=[]
    rest=[]
    seen=set()
    for pid in pending:
        host=flow._history_hosts.get(aliases.get(pid,pid),"other")
        if host in seen:
            rest.append(pid)
        else:
            seen.add(host)
            chosen.append(pid)
            if len(chosen)==10:
                break
    return chosen+rest[:10-len(chosen)]


def with_history_context(flow,s,plans):
    claims=publication_evidence(flow,s)
    result={}
    for pid,plan in plans.items():
        saved=s["candidates"].get(pid,{}).get("retry_plan") or {}
        combined={**saved,**plan,"historical":True}
        combined["blocked_hosts"]=sorted(set(plan.get("blocked_hosts",[]))|set(saved.get("blocked_hosts",[])))
        if pid in claims:
            combined["publication"]=claims[pid]
        result[pid]=combined
    return result


def publication_evidence(flow,s):
    """Build a small per-run index from the program's own previously fetched catalogue.
    No external tasks, URLs or titles can nominate a stored file.
    """
    import sqlite3
    from litgraph.providers import ProviderClient
    from litgraph.open_version import catalog_record
    from litgraph.archive_check import published_location,dissertation_location
    if not isinstance(flow.providers,ProviderClient):
        return {}
    prior=getattr(flow,"_history_publications",None)
    if prior and prior[0]==s["id"]:
        return prior[1]
    result={}
    try:
        with flow.store.tx() as db:
            selected=db.execute("""SELECT id,data FROM papers
               WHERE id IN (SELECT value FROM json_each(?))""",
               (json.dumps(list(s["candidates"])),)).fetchall()
        papers={pid:json.loads(raw) for pid,raw in selected}
        targets={(p.get('ids') or {}).get("openalex"):p for p in papers.values() if (p.get('ids') or {}).get("openalex")}
        if not hasattr(flow,"_version_pages"):
            flow._version_pages=set()
            flow._version_records={}
        if targets:
            with flow.providers._db() as db:
                rows=db.execute("SELECT payload FROM cache WHERE provider='openalex'")
                for (raw,) in rows:
                    data=json.loads(raw)
                    if not isinstance(data,dict):
                        continue
                    for w in data.get("results") or [data]:
                        if not isinstance(w,dict):
                            continue
                        oid=str(w.get("id") or "").rsplit("/",1)[-1]
                        p=targets.get(oid)
                        if p and (version:=catalog_record(p,w)):
                            flow._version_records[(normalize_doi(p.get("doi")),oid)]=version
                        if p and (claim:=(dissertation_location(p,w) if w.get("type")=="dissertation" else published_location(p,w))):
                            result[p["id"]]=claim
    except (sqlite3.Error,ValueError,TypeError,KeyError,AttributeError):
        pass
    flow._history_publications=(s["id"],result)
    return result

def distinct_documents(ledger):
    """Retain every selected record but credit identical verified bytes only once.

    Never rewrite the download job or coalesce a publisher DOI and a preprint.
    A genuinely different revision remains an independent document.
    """
    import re
    result=dict(ledger)
    by_hash=defaultdict(list)
    for pid,raw in ledger.items():
        if raw.get("status") not in {"existing","success"}:
            continue
        row=raw
        if raw.get("shared_pdf_with"):
            row=dict(raw)
            row["status"]=row.pop("original_download_outcome","existing")
            row.pop("shared_pdf_with",None)
            result[pid]=row
        sha=row.get("sha256")
        if (not row.get("file_id") or row.get("identity_status")!="verified"
                or not isinstance(sha,str) or not re.fullmatch(r"[a-fA-F0-9]{64}",sha)):
            continue
        by_hash[sha.lower()].append(pid)
    def priority(pid):
        row=result[pid]
        version=(row.get("identity_evidence") or {}).get("version_doi")
        different=bool(version and normalize_doi(pid)!=normalize_doi(version))
        return (row["status"]!="existing",different,pid)
    for ids in by_hash.values():
        if len(ids)<2:
            continue
        main=min(ids,key=priority)
        for pid in ids:
            if pid==main:
                continue
            result[pid]={**result[pid],"original_download_outcome":result[pid]["status"],
                         "status":"existing","shared_pdf_with":main}
    return result
