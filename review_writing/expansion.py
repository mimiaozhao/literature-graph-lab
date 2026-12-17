"""Explicit, at-most-once dispatch from a review gap to public graph services.

The receipt is committed before calling the other subsystem. After a crash an
existing receipt is inspection-only: a graph job's request marker can recover
the association, but absence of that job never authorizes another dispatch.
"""
from __future__ import annotations

from .store import digest, now


_BUDGETS = {"backward_depth": (0, 20), "forward_depth": (0, 10),
            "max_nodes": (1, 5000), "max_requests": (1, 5000), "max_seconds": (1, 3600)}
_ACTIVE = {"queued", "running", "pausing"}
_RESUMABLE = {"partial", "paused", "waiting_user"}
_NEXT = "Inspect linked tasks, then explicitly revise corpus with ready_reading_ids"


class ExpansionMixin:
    def expand_gap(self, project_id, gap_id, request_id, graph_id=None, paper_id=None,
                   download_limit=10, **budget):
        return expand_gap(self, project_id, gap_id, request_id, graph_id, paper_id, download_limit, **budget)


def _save(service, key, **changes):
    with service.store.tx() as db:
        receipt = service.store.read(db, "expansions", key)
        # An inspection racing dispatch must not erase a recovered association.
        if receipt.get("job_id") and "job_id" not in changes:
            if changes.get("status") in {"dispatch_unknown", "dispatching", "inspection_failed"}:
                return receipt
        if receipt.get("job_id") and changes.get("job_id") not in (None, receipt["job_id"]):
            raise ValueError("EXPANSION_ASSOCIATION_CONFLICT: request is already linked to another job")
        updated = {**receipt, **changes}
        if updated != receipt:
            updated["updated_at"] = now()
            service.store.write(db, "expansions", updated)
        return updated


def _jobs(service, gid):
    jobs = service.lab.jobs(gid)
    if not isinstance(jobs, list):
        raise ValueError("INVALID_JOB_LIST: public jobs API did not return a list")
    # Retain the explicit graph boundary even if an adapter returns other jobs.
    return [job for job in jobs if isinstance(job, dict) and job.get("graph_id") == gid]


def _matches(jobs, marker):
    return [job for job in jobs if job.get("kind") == "expand"
            and isinstance(job.get("params"), dict)
            and job["params"].get("review_request_id") == marker]


def _source_ids(record):
    ids = record.get("source_job_ids", [])
    ids = set(ids if isinstance(ids, list) else [])
    if record.get("source_job_id"):
        ids.add(record["source_job_id"])
    return ids


def _refresh(service, receipt, job, jobs):
    """Resolve downstream IDs from public results and explicit source-job links."""
    gid, errors = receipt["graph_id"], []
    result = job.get("result") or {}
    download_id = result.get("download_job_id") if isinstance(result, dict) else None
    download = next((item for item in jobs if item.get("id") == download_id
                     and item.get("kind") == "download"), None)
    # A download may be created between the jobs snapshot and expansion result.
    if download_id and download is None:
        try:
            candidate = service.lab.job(download_id)
            if candidate.get("graph_id") == gid and candidate.get("kind") == "download":
                download = candidate
            else:
                errors.append("download_job_scope_mismatch")
        except Exception as exc:
            errors.append("download_job_unavailable: " + str(exc))
    source_jobs = {job["id"]}
    if download is not None:
        source_jobs.add(download_id)
    readings, tasks, reading_links_failed = [], [], False
    try:
        reading_api = getattr(service.lab, "reading", None)
        if reading_api is not None:
            readings = [r for r in reading_api.list(graph_id=gid)
                        if _source_ids(r) & source_jobs]
            # Some small public adapters expose only reading.task_id.
            if callable(getattr(reading_api, "tasks", None)):
                reading_ids = {r["id"] for r in readings}
                tasks = [t for t in reading_api.tasks()
                         if t.get("reading_id") in reading_ids
                         or _source_ids(t) & source_jobs]
    except Exception as exc:
        reading_links_failed = True
        errors.append("reading_links_unavailable: " + str(exc))
    reading_ids = sorted({r["id"] for r in readings})
    task_ids = sorted({t["id"] for t in tasks} | {r["task_id"] for r in readings if r.get("task_id")})
    ready_ids = sorted({r["id"] for r in readings if r.get("status") == "ready"})
    if reading_links_failed:
        reading_ids = sorted(set(reading_ids) | set(receipt.get("reading_ids", [])))
        task_ids = sorted(set(task_ids) | set(receipt.get("reading_task_ids", [])))
        ready_ids = sorted(set(ready_ids) | set(receipt.get("ready_reading_ids", [])))
    js, ds = job.get("status"), download.get("status") if download else None
    if errors:
        status = "needs_attention"
    elif ready_ids:
        status = "ready_for_corpus_revision"
    elif reading_ids:
        status = "waiting_for_reading"
    elif ds in _ACTIVE:
        status = "downloading"
    elif ds in {"failed", "cancelled"}:
        status = "download_" + ds
    elif download_id:
        status = "waiting_for_reading"
    elif js in _ACTIVE:
        status = "expanding"
    elif js in {"failed", "cancelled"}:
        status = "expansion_" + js
    elif js in _RESUMABLE:
        status = "expansion_needs_attention"
    else:
        status = "expansion_completed_no_downloads"
    return _save(service, receipt["id"], status=status, error=None, job_id=job["id"], job_status=js,
                 job_error=job.get("error"), download_error=download.get("error") if download else None,
                 download_job_id=download_id, download_status=ds, reading_ids=reading_ids,
                 reading_task_ids=task_ids, ready_reading_ids=ready_ids, link_errors=errors,
                 conflicting_job_ids=[], next_action=_NEXT)


def _recover(service, receipt, jobs):
    matches = _matches(jobs, receipt["review_request_id"])
    if len(matches) > 1:
        return _save(service, receipt["id"], status="needs_attention", error="AMBIGUOUS_REQUEST_MARKER",
                     conflicting_job_ids=sorted(job["id"] for job in matches))
    if matches:
        if receipt.get("job_id") and receipt["job_id"] != matches[0]["id"]:
            return _save(service, receipt["id"], status="needs_attention", error="EXPANSION_ASSOCIATION_CONFLICT",
                         conflicting_job_ids=[matches[0]["id"]])
        return _refresh(service, receipt, matches[0], jobs)
    return None


def expand_gap(service, project_id, gap_id, request_id, graph_id=None, paper_id=None,
               download_limit=10, **budget):
    """Dispatch only a new explicit request, or inspect/recover an existing one.

    The returned receipt never adds papers to a frozen corpus automatically.
    A new request ID is required after a known blocked/failed attempt. Unknown
    dispatch outcomes must first be investigated, rather than automatically retried.
    """
    if not isinstance(request_id, str) or not request_id.strip():
        raise ValueError("INVALID_EXPANSION: request_id is required")
    if type(download_limit) is not int or not 0 <= download_limit <= 10:
        raise ValueError("INVALID_EXPANSION: download_limit must be 0–10")
    if set(budget) - set(_BUDGETS):
        raise ValueError("INVALID_EXPANSION: unsupported budget options")
    for name, value in budget.items():
        lo, hi = _BUDGETS[name]
        if type(value) is not int or not lo <= value <= hi:
            raise ValueError(f"INVALID_EXPANSION: {name} must be an integer in {lo}–{hi}")
    if graph_id is not None and (not isinstance(graph_id, str) or not graph_id.strip()):
        raise ValueError("GRAPH_REQUIRED: explicitly select the expansion graph")
    if paper_id is not None and (not isinstance(paper_id, str) or not paper_id.strip()):
        raise ValueError("INVALID_EXPANSION: paper_id must be a nonempty string")
    project = service.get(project_id)
    if project.get("reuse_readings_only"):
        raise ValueError("EXISTING_SOURCES_ONLY: 新综述仅在本地已登记资料中补证")
    gid = graph_id or project.get("graph_id")
    if not gid:
        raise ValueError("GRAPH_REQUIRED: explicitly select the expansion graph")
    key = "expansion_" + digest([project_id, request_id])
    payload_hash = digest([gap_id, gid, paper_id, download_limit, budget])
    created = False
    # No graph service call runs under this transaction. Intent survives a crash.
    with service.store.tx() as db:
        try:
            receipt = service.store.read(db, "expansions", key)
        except KeyError:
            receipt = None
        if receipt is not None:
            if receipt["payload_hash"] != payload_hash:
                raise ValueError("IDEMPOTENCY_CONFLICT: expansion request changed")
        else:
            gaps = service._data(project, "evidence")["gaps"]
            if not any(gap["id"] == gap_id for gap in gaps):
                raise KeyError(gap_id)
            timestamp = now()
            receipt = {"id": key, "project_id": project_id, "gap_id": gap_id, "request_id": request_id,
                       "review_request_id": key, "payload_hash": payload_hash, "graph_id": gid,
                       "paper_id": paper_id, "download_limit": download_limit, "budget": budget,
                       "status": "intent_recorded", "job_id": None, "job_status": None,
                       "download_job_id": None, "download_status": None, "reading_ids": [],
                       "reading_task_ids": [], "ready_reading_ids": [], "link_errors": [], "error": None,
                       "created_at": timestamp, "updated_at": timestamp, "next_action": _NEXT}
            service.store.write(db, "expansions", receipt)
            service.store.event(db, project, "explicit_expansion_intent", request_id=key, graph_id=gid)
            created = True
    if "review_request_id" not in receipt:
        # Receipts from the old implementation cannot retrospectively prove a marker.
        return _save(service, key, status="needs_attention", error="LEGACY_EXPANSION_REQUIRES_INSPECTION")
    try:
        jobs = _jobs(service, gid)
    except Exception as exc:
        return _save(service, key, status="inspection_failed", error=str(exc))
    recovered = _recover(service, receipt, jobs)
    if recovered is not None:
        return recovered
    if not created:
        if receipt.get("job_id"):
            return _save(service, key, status="needs_attention", error="RECORDED_JOB_MARKER_NOT_FOUND")
        if receipt["status"] in {"intent_recorded", "dispatching"}:
            return _save(service, key, status="dispatch_unknown", error="NO_MARKED_JOB_FOUND; no automatic redispatch")
        return receipt
    # The graph API otherwise returns active unrelated jobs, or resumes paused
    # jobs and replaces their params. Neither action can establish our provenance.
    blockers = [j for j in jobs if j.get("kind") == "expand" and j.get("status") in _ACTIVE | _RESUMABLE]
    if blockers:
        return _save(service, key, status="blocked_existing_expansion", error="UNRELATED_EXPANSION_EXISTS",
                     conflicting_job_ids=sorted(j["id"] for j in blockers))
    _save(service, key, status="dispatching")
    try:
        job = service.lab.expand(gid, paper_id=paper_id, download_limit=download_limit,
                                 review_request_id=key, **budget)
    except Exception as exc:
        # The other service may have durably created the job before raising.
        try:
            recovered = _recover(service, receipt, _jobs(service, gid))
        except Exception:
            recovered = None
        return recovered if recovered is not None else _save(service, key, status="dispatch_unknown", error=str(exc))
    if not isinstance(job, dict) or job.get("graph_id") != gid or job.get("kind") != "expand" or not job.get("id") \
            or (job.get("params") or {}).get("review_request_id") != key:
        return _save(service, key, status="needs_attention", error="UNRELATED_DISPATCH_RESULT",
                     conflicting_job_ids=[job["id"]] if isinstance(job, dict) and job.get("id") else [])
    # A successful, marked return itself proves association even if jobs() is
    # temporarily unavailable; downstream resolution remains read-only.
    try:
        latest = _jobs(service, gid)
        recovered = _recover(service, receipt, latest)
        if recovered is not None:
            return recovered
    except Exception:
        latest = jobs
    return _refresh(service, receipt, job, latest)
