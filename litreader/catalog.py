"""Read a processing-library page without decorating the entire library."""
from collections import defaultdict
import json
from pathlib import Path
import re
import unicodedata

from litgraph.library import _search_text
from litgraph.search_text import doi_query
from litreading.publication import publication_key


_QUERY_PUNCTUATION=str.maketrans({"’":"'","‘":"'","“":'"',"”":'"',"\u00ad":"","\u200b":"","\ufeff":""})
_SEPARATORS=re.compile(r"[\s\-‐‑‒–—−,;:，；：、。]+")
_ACCENTS=re.compile(r"[\u0300-\u036f]")


def catalog_search_text(value):
    """Normalize a searchable copy; the displayed paper and source text stay unchanged."""
    text=_search_text(value).translate(_QUERY_PUNCTUATION)
    return _SEPARATORS.sub(' ',_ACCENTS.sub('',unicodedata.normalize('NFD',text))).strip()


def catalog_matcher(query):
    """Whitespace joins keywords across fields, double quotes preserve phrases."""
    raw=_search_text(query).translate(_QUERY_PUNCTUATION).strip()
    if not raw:return None
    doi=doi_query(raw)
    if doi:
        return lambda text,identifier: doi_query(identifier)==doi
    terms=tuple(dict.fromkeys(term for phrase,word in re.findall(r'"([^"]+)"|([^"\s]+)',raw)
                              if (term:=catalog_search_text(phrase or word))))
    if not terms:return lambda text,identifier: False
    return lambda text,identifier: all(term in text for term in terms)


def _error(value, kind):
    return json.loads(value) if value is not None and kind in {"object", "array"} else value


def pdf_states(lab, *, ids=None, primary_ids=None, available_only=False, stop_after=None):
    """Check file availability once, outside the metadata transaction/lock."""
    grouped = defaultdict(list)
    wanted = set(ids) if ids is not None else None
    for record in lab.store.list("files"):
        if wanted is not None and record.get('paper_id') not in wanted:
            continue
        grouped[record.get("paper_id")].append(record)
    primaries = {r["paper_id"]:r for r in lab.store.list("primary_pdfs")}
    result = {}
    root = (lab.root / "downloads").resolve()
    for pid in ids if ids is not None else grouped:
        records = grouped.get(pid)
        if not records:
            continue
        selected = lab._primary_from_records(pid, records, primaries.get(pid))
        if selected:
            result[pid] = "available"
            if primary_ids is not None:
                primary_ids[pid] = selected['id']
            if stop_after is not None and len(result)>=stop_after:
                break
            continue
        if available_only:
            continue
        for record in records:
            if not record.get("path"): continue
            try:
                path = Path(record["path"]).resolve()
                if not path.is_relative_to(root) or not path.is_file(): continue
                with path.open('rb') as source:
                    if source.read(5) == b'%PDF-': result[pid] = "unverified"; break
            except (OSError,ValueError): continue
    return result


def processing_summary(db, aliases):
    grouped, tasks, blocked, seen = defaultdict(list), {}, {}, set()
    occupied, owned_tasks, live_tasks = set(), set(), set()
    canonical = lambda pid: aliases.get(pid, pid)
    for row in db.execute("""SELECT id,json_extract(data,'$.paper_id') AS paper_id,
            json_extract(data,'$.status') AS status,json_extract(data,'$.task_id') AS task_id,
            json_extract(data,'$.created_at') AS created_at,
            COALESCE(json_extract(data,'$.updated_at'),json_extract(data,'$.created_at'),'') AS updated
            FROM records WHERE kind='readings' ORDER BY rowid DESC"""):
        grouped[canonical(row["paper_id"])].append(dict(row))
    for row in db.execute("""SELECT id,json_extract(data,'$.status') AS status,
            json_extract(data,'$.error') AS error,json_type(data,'$.error') AS error_type
            FROM records WHERE kind='reading_tasks'"""):
        tasks[row["id"]] = {"status": row["status"], "error": _error(row["error"], row["error_type"])}
    for row in db.execute("""SELECT json_extract(data,'$.paper_ids') AS paper_ids,
            json_extract(data,'$.items') AS items,json_extract(data,'$.status') AS status,
            json_extract(data,'$.error') AS error,json_type(data,'$.error') AS error_type
            FROM records WHERE kind='reader_batches'
            AND (json_extract(data,'$.kind')='process' OR json_extract(data,'$.process')=1)
            ORDER BY json_extract(data,'$.created_at') DESC,rowid DESC"""):
        items=json.loads(row['items'] or '[]')
        owned_tasks.update(i['task_id'] for i in items if i.get('task_id'))
        owned_tasks.update(tid for i in items for tid in i.get('previous_task_ids', []))
        if row['status'] in {'queued','running','paused','waiting_user'}:
            settled={canonical(i['paper_id']) for i in items if i.get('status') in {'completed','failed','skipped'}}
            occupied.update(canonical(pid) for pid in json.loads(row['paper_ids'] or '[]') if canonical(pid) not in settled)
            live_tasks.update(i['task_id'] for i in items if i.get('task_id') and i.get('status') not in {'completed','failed','skipped'})
        failures = {canonical(item["paper_id"]): item["error"] for item in items
                    if item.get("paper_id") and item.get("status") == "failed" and item.get("error")}
        batch_error = _error(row["error"], row["error_type"]) if row["status"] in {"failed", "waiting_user"} else None
        for pid in json.loads(row["paper_ids"] or '[]'):
            pid = canonical(pid)
            if pid in seen: continue
            seen.add(pid)
            error = failures.get(pid) or batch_error
            if error: blocked[pid] = error
    summary = {}
    for pid in grouped.keys() | blocked.keys() | occupied:
        readings = sorted(grouped.get(pid, []), key=publication_key, reverse=True)
        ready = next((r for r in readings if r["status"] == "ready"), None)
        # A previous extraction can fail before a newer version is published.
        # Only failures after the latest usable version still need attention.
        newer = readings[:readings.index(ready)] if ready else readings
        associated = [tasks[r["task_id"]] for r in newer if r.get("task_id") in tasks]
        attention = pid in blocked or any(t["status"] in {"failed", "needs_attention", "sync_failed"} for t in associated)
        active = pid in occupied or any(tasks[r['task_id']]['status'] in {'queued','preparing','awaiting_generation','leased','indexing'}
            and (r['task_id'] not in owned_tasks or r['task_id'] in live_tasks or tasks[r['task_id']]['status'] in {'preparing','leased','indexing'})
            for r in readings if r.get('task_id') in tasks)
        summary[pid] = {"reading_status": "ready" if ready else "attention" if attention else "processing" if active else "unprocessed",
            "processing_active":active,
            "reading_ids": [r["id"] for r in readings], "latest_reading_id": ready["id"] if ready else None,
            "processing_error": blocked.get(pid) or next((t["error"] for t in associated if t.get("error")), None)}
    return summary


def selection_preview(service, paper_ids=None, reprocess=False):
    """Read metadata in bulk, then check the selected main files outside the DB lock."""
    lab = service.lab
    with lab.store.tx() as db:
        db.execute("BEGIN")
        aliases = dict(db.execute("SELECT alias,paper_id FROM aliases"))
        summary = processing_summary(db, aliases)
        ids = None if paper_ids is None else list(dict.fromkeys(aliases.get(pid, pid) for pid in paper_ids))
        restriction = "" if ids is None else " AND json_extract(data,'$.paper_id') IN (SELECT value FROM json_each(?))"
        args = () if ids is None else (json.dumps(ids),)
        files = defaultdict(list)
        for row in db.execute("SELECT data FROM records WHERE kind='files'" + restriction + " ORDER BY rowid DESC", args):
            record = json.loads(row[0])
            files[record['paper_id']].append(record)
        primaries = {r[0]: json.loads(r[1]) for r in db.execute(
            "SELECT id,data FROM records WHERE kind='primary_pdfs'" + restriction, args)}
        if ids is None:
            ids = [pid for pid in files if summary.get(pid, {}).get('reading_status') in (None, 'unprocessed', 'attention')
                   and not summary.get(pid, {}).get('processing_active')]
        metadata = {r['id']:dict(r) for r in db.execute("""
            SELECT id,json_extract(data,'$.title') AS title,json_extract(data,'$.doi') AS doi,
                   json_extract(data,'$.year') AS year
            FROM papers WHERE id IN (SELECT value FROM json_each(?))""",(json.dumps(ids),))}
    rows = []
    for pid in ids:
        if pid not in metadata:
            if paper_ids is not None:
                raise KeyError(pid)
            continue
        info = summary.get(pid, {})
        status = info.get('reading_status', 'unprocessed')
        primary = None
        if info.get('processing_active'):
            state = 'busy'
        else:
            primary = lab._primary_from_records(pid, files.get(pid, []), primaries.get(pid))
            state = 'missing_pdf' if not primary else 'ready' if status == 'ready' and not reprocess else 'eligible'
        if paper_ids is not None or state == 'eligible':
            paper = metadata[pid]
            rows.append({'paper_id':pid, 'title':paper['title'], 'doi':paper['doi'], 'year':paper['year'],
                         'pdf_url':'/api/v1/files/'+primary['id'] if primary else None,
                         'state':state, 'reading_status':status, 'processing_error':info.get('processing_error'),
                         'latest_reading_id':info.get('latest_reading_id')})
    return {'papers':rows, 'eligible':[r['paper_id'] for r in rows if r['state']=='eligible'],
            'counts':{s:sum(r['state']==s for r in rows) for s in ('eligible','ready','busy','missing_pdf')}}


def paper_page(service, query, status, offset, limit, fulltext="available", *, compact=False, first_page=False):
    store = service.lab.store
    if status not in {"", "all", "ready", "unprocessed", "processing", "attention"}:
        raise ValueError("INVALID_PROCESSING_STATUS")
    primary_ids = {}
    with store.tx() as db:
        db.execute("BEGIN")
        aliases = dict(db.execute("SELECT alias,paper_id FROM aliases"))
        summary = processing_summary(db, aliases)
        clauses, args = [], []
        match = catalog_matcher(query)
        if match:
            def matches(title, authors, doi):
                try: authors = json.loads(authors) if authors else []
                except (ValueError, TypeError): pass
                return match(catalog_search_text([title, authors, doi]),doi)
            db.create_function("reader_query_match", 3, matches, deterministic=True)
            clauses.append("reader_query_match(json_extract(data,'$.title'),json_extract(data,'$.authors'),json_extract(data,'$.doi'))")
        if status not in {"", "all"}:
            db.create_function("reader_paper_state", 1, lambda pid: summary.get(pid, {}).get("reading_status", "unprocessed"), deterministic=True)
            clauses.append("reader_paper_state(id)=?"); args.append(status)
        where = " WHERE "+" AND ".join(clauses) if clauses else ""
        matches = [row[0] for row in db.execute("SELECT id FROM papers"+where+" ORDER BY rowid DESC",args)]
    check = matches[offset:offset+limit] if fulltext in {"", "all"} else matches
    stop_after = limit+1 if first_page and compact and not offset and fulltext=='available' else None
    available = pdf_states(service.lab, ids=check, primary_ids=primary_ids, available_only=fulltext=="available",stop_after=stop_after)
    if fulltext == 'missing':
        matches = [pid for pid in matches if available.get(pid) != 'available']
    elif fulltext not in {'','all'}:
        matches = [pid for pid in matches if available.get(pid) == fulltext]
    total = None if stop_after and len(matches)>=stop_after else len(matches)
    selected = matches[offset:offset+limit]
    with store.tx() as db:
        page = [json.loads(row[0]) for row in db.execute(
            "SELECT data FROM papers WHERE id IN (SELECT value FROM json_each(?)) ORDER BY rowid DESC",
            (json.dumps(selected),))]
    # Rich metadata is only attached to this page; file validation reuses the
    # existing stat/hash cache populated by the availability pass above.
    if compact:
        page = [{k:row[k] for k in ('id','title','authors','year','doi','journal','venue') if k in row} for row in page]
        for row in page:
            file_id=primary_ids.get(row['id'])
            row['download']={'status':'downloaded' if file_id else available.get(row['id'],'missing'),
                             'pdf_url':'/api/v1/files/'+file_id if file_id else None}
    elif page:
        page = service.lab._decorate_library(page, service.lab._library_sources())
    empty = {"reading_status": "unprocessed", "reading_ids": [], "latest_reading_id": None, "processing_error": None}
    return {"papers": [{**paper, **summary.get(paper["id"], empty),
                         "pdf_status": available.get(paper["id"], "missing"),
                         "processable": bool(paper.get("download",{}).get("status")=="downloaded" and paper["download"].get("pdf_url"))} for paper in page],
            "total": total, "offset": offset, "limit": limit, "fulltext": fulltext}
