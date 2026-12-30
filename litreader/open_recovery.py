"""Restore public location evidence from the expansion's own OpenAlex search cache."""
from __future__ import annotations

import json
import sqlite3
from urllib.parse import quote

from litgraph.open_version import catalog_record
from litgraph.providers import ProviderClient,normalize_doi


def _pages(session, provider):
    strategies={r["round"]:r["strategy"] for r in session.get("round_history",[]) if r.get("strategy")}
    for entry in reversed(session.get("source_log",[])):
        if entry.get("provider")!="openalex" or entry.get("status")!="ok" or not entry.get("query"):
            continue
        plan=strategies.get(entry.get("round")) or session.get("strategy") or {}
        filters=[]
        kind={"book":"book","chapter":"book-chapter","thesis":"dissertation","article":"article|review"}.get(plan.get("document_scope"))
        if kind:
            filters.append("type:"+kind)
        if plan.get("year_from"):
            filters.append(f"from_publication_date:{plan['year_from']}-01-01")
        if plan.get("year_to"):
            filters.append(f"to_publication_date:{plan['year_to']}-12-31")
        cursor=entry.get("cursor")
        params={"search":entry["query"],"per_page":50}
        if filters:
            params["filter"]=",".join(filters)
        if isinstance(cursor,dict):
            params.update(per_page=cursor.get("per_page",50),page=cursor.get("page",1))
        elif cursor or provider.openalex_cursor_available():
            params["cursor"]=cursor or "*"
        else:
            params["page"]=1
        yield provider.openalex_cache_key("/works",params)


def supplement_versions(flow,session,ids):
    """Read only cached catalogue rows. No web requests or downloads during discovery."""
    p=flow.providers
    if not isinstance(p,ProviderClient):
        return
    papers=[flow.store.paper(pid) for pid in ids]
    pending={normalize_doi(r["doi"]):r for r in papers
             if r.get("doi") and (r.get("ids") or {}).get("openalex") and (
                 not r.get("open_version_catalog") or (session.get("history_recheck") and
                     not any(a.get("raw_author_name") for a in r["open_version_catalog"].get("authorships",[]))))}
    if not pending:
        return
    try:
        with p._db() as db:
            if not hasattr(flow,"_version_pages"):
                flow._version_pages=set()
                flow._version_records={}
            direct=[]
            for doi,paper in pending.items():
                for value in ("https://doi.org/"+doi,paper["ids"]["openalex"]):
                    direct.append(p.openalex_cache_key("/works/"+quote(value,safe=""),{}))
            keys=list(dict.fromkeys([*direct,*_pages(session,p)]))
            keys=[key for key in keys if key not in flow._version_pages]
            rows=db.execute("SELECT key,payload FROM cache WHERE provider='openalex' AND key IN (SELECT value FROM json_each(?))",
                            (json.dumps(keys),)).fetchall()
            for key,text in rows:
                data=json.loads(text)
                for work in data.get("results",[data]):
                    if not isinstance(work,dict) or not work.get("doi") or not work.get("id"):
                        continue
                    doi=normalize_doi(work["doi"])
                    oid=str(work["id"]).rsplit("/",1)[-1]
                    summary=catalog_record({"ids":{"openalex":oid},"doi":doi,"title":work.get("title") or work.get("display_name")},work)
                    if summary:
                        flow._version_records[(doi,oid)]=summary
                flow._version_pages.add(key)
    except (sqlite3.Error,ValueError,KeyError,TypeError,AttributeError):
        return
    for doi,paper in pending.items():
        oid=str(paper["ids"]["openalex"]).rsplit("/",1)[-1]
        work=flow._version_records.get((doi,oid))
        summary=catalog_record(paper,work)
        if summary and summary!=paper.get("open_version_catalog"):
            flow.store.upsert_paper({"id":paper["id"],"open_version_catalog":summary})


def automatic_retry(flow,session):
    """One bounded, public-only retry for an authorized, failed work in the current scope."""
    from litgraph.open_version import retry_links
    from litgraph.downloads import DownloadAdapter
    from .platform_access import allowed
    from review_writing.store import digest
    if not isinstance(flow.lab.downloader,DownloadAdapter) or not session.get("confirmed_revision"):
        return False
    if session.get('related') or any(not r['done'] for r in session['receipts']):
        return False
    if not session.get('access_selection'):
        return False
    aliases=flow.alias_map()
    tried={aliases.get(pid,pid) for receipt in session["receipts"] if receipt.get("public_retry")
           for pid in receipt["paper_ids"]}
    chosen={aliases.get(pid,pid) for pid,entry in session['candidates'].items()
            if entry.get("classification")=="direct" and allowed(session,entry)}
    failed={k:r for k,r in session['ledger'].items() if r["status"]=="failed" and r.get('job_id')
            and r.get("provider")!="regular_browser" and not r.get("manual_pdf")
            and k in chosen and (k not in tried or new_repository_route(r)) and aliases.get(k,k)==k}
    if not failed:
        return False
    signature=digest([session['id'],session['revision'],session['round'],
                      [(k,r['job_id']) for k,r in failed.items()]])
    if getattr(flow,'_last_public_retry_scan',None)==signature:
        return False
    capacity=min(10,session["target_count"]-flow.counts(session)['success'])
    if capacity<=0:return False
    supplement_versions(flow,session,list(failed))
    plans={}
    for pid,row in failed.items():
        paper=flow.store.paper(pid)
        links=retry_links(paper,row,flow.lab.downloader.settings.get('sources'))
        if pid in tried:
            # A previous web-only 405 can switch to the official public API
            # once. Never repeat the web request or a refused API request.
            links=[link for link in links if link==new_repository_route(row)]
        if links and not flow.lab.primary_file(pid,force_hash=True):
            plans[pid]=links
        if len(plans)>=capacity:
            break
    if not plans:
        flow._last_public_retry_scan=signature
        return False
    # Only reserve. The ordinary download queue owns transport, cancellation,
    # document verification and all updates to the success counter.
    ledger=dict(session['ledger'])
    for pid in plans:
        ledger[pid]={"paper_id":pid,"status":"reserved","round":session["round"],"public_retry":True}
    receipt={"request_id":"expansion-public:"+digest([signature,plans]),"paper_ids":list(plans),
             "public_retry":plans,"done":False,"job_id":None,
             "previous_results":{pid:failed[pid] for pid in plans}}
    flow.commit(session,ledger=ledger,receipts=session["receipts"]+[receipt],phase='downloading')
    return True

def new_repository_route(row):
    """An actual method rejection on the old DSpace web viewer, not a login or rate gate."""
    from litgraph.epfl_public import resource
    events=[event for a in row.get("attempts",[]) for event in a.get("events",[])]
    if any(e.get("repository_lookup")=="epfl_bitstream" or e.get("status_code") in (401,403,429)
           or e.get("error") in {"access_required","rate_limited"} for e in events):
        return None
    return next((e["url"] for e in events if e.get("status_code")==405 and resource(e.get("url") or "")),None)
