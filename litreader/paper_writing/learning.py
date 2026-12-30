"""Crash-resumable learning. Discovery has no side effects on the literature database."""
from __future__ import annotations

from collections import Counter
import math
import time

from . import digest, exclusive, load, save, settings, state_dir, utc, valid_hash
from .analysis import ANALYZER, TOPICS, summary
from .catalog import snapshot
from .close_reading import LearningFailure, study
from .editions import consolidate, publish, read_edition
from .sampling import packet, scan, select

RETRY_AFTER = {"CODEX_USAGE_LIMIT": 21600, "CODEX_LOGIN_REQUIRED": 3600,
               "CODEX_EXEC_FAILED": 1800, "CODEX_TIMEOUT": 1800, "PAUSED": 120}


def brief(job):
    return {key: job[key] for key in (
        "id", "scope", "phase", "started", "completed", "counts", "usage", "edition",
        "failed", "retry_at", "next_topic", "progress", "planned_calls", "learned_tasks", "report_ready"
    ) if key in job}


def changed(sources, active):
    prev = active.get("papers", {})
    return {pid: src for pid, src in sources.items() if prev.get(pid) != src.version}


def _checkpoint(state, job):
    job["updated"] = utc()
    save(state / "jobs" / (job["id"] + ".json"), job)
    save(state / "job.json", {"id": job["id"], **brief(job), "updated": job["updated"]})


def resume_job(state):
    current = load(state / "job.json", {})
    if current.get("id") and current.get("phase") in ("prepared", "running", "paused", "ready"):
        if not valid_hash(current["id"]):
            raise LearningFailure("INVALID_JOB_ID")
        record = load(state / "jobs" / (current["id"] + ".json"))
        if not record or record.get("id") != current["id"]:
            raise LearningFailure("MISSING_LEARNING_JOB")
        return record
    return None


def incremental_tasks(tasks, size, previous):
    """Keep repeated small batches affordable. Rotate among eligible roles.

    Every source contributes to local measurements. Re-evaluate at least one
    group per batch, giving priority to roles longest without fresh examples.
    """
    past = previous.get("counts", {}).get("last_reviewed", {})
    def priority(task):
        samples = tasks[task]
        good = [x for x in samples if not x["contrast_only"]]
        return (past.get(task, 0), -len(good), len(previous["topics"].get(task, [])),
                -sum(x["weight"] for x in good), task)
    allowed = min(3, max(1, size // 20))
    return {name: tasks[name] for name in sorted(tasks, key=priority)[:allowed]}


def build_job(state, sources, info, previous, config, *, full=False, force=False,
              progress=None, manual=False):
    scope = "full" if full or previous["id"] == "base" else "increment"
    pool = sources if scope == "full" else changed(sources, previous)
    if not pool or (scope == "increment" and not force and len(pool) < config["threshold"]):
        return None
    rows = scan(state, pool, progress)
    stats = summary(rows)
    successful = {r["paper_id"]: r["pdf_sha256"] for r in rows if r["status"] == "usable"}
    if scope == "increment" and not force and len(successful) < config["threshold"]:
        return None
    if not successful:
        raise LearningFailure("NO_USABLE_ORIGINALS")
    tasks = {}
    for name in TOPICS:
        limit = config["sample_size"] if scope == "full" else min(config["sample_size"], 3 + math.isqrt(len(successful)))
        choices = select(rows, name, limit)
        for c in choices:
            c["mapping_sha"] = pool[c["pid"]].mapping_sha
        if len(choices) >= (3 if scope == "full" else 4):
            tasks[name] = choices
    if scope == "increment":
        tasks = incremental_tasks(tasks, len(successful), previous)
    if not tasks:
        raise LearningFailure("NO_ELIGIBLE_SAMPLE")
    skipped = {r["paper_id"]: r.get("error") or r["status"] for r in rows if r["status"] != "usable"}
    identity = digest([scope, previous["id"], successful, tasks, config["model"], ANALYZER])
    job = {"id": identity, "started": utc(), "phase": "prepared", "scope": scope,
           "base": previous["id"], "model": config["model"], "analyzer": ANALYZER, "manual": manual,
           "papers": successful, "tasks": tasks, "outputs": {}, "skipped": skipped,
           "scope_info": {k: v for k, v in info.items() if k != "excluded_ids"},
           "stats": stats, "usage": {}, "attempts": {}, "progress": 0, "planned_calls": len(tasks),
           "counts": {"scanned": len(rows), "usable": len(successful),
                      "not_used": len(skipped), "sampled_papers": len({s["pid"] for v in tasks.values() for s in v}),
                      "samples": sum(map(len, tasks.values()))}}
    _checkpoint(state, job)
    return job


def _refresh_rows(state, sources, job, task):
    samples = job["tasks"][task]
    current = {sample["pid"]: sources[sample["pid"]] for sample in samples
               if sample["pid"] in sources and sources[sample["pid"]].version == sample["version"]}
    if len(current) != len(samples):
        raise LearningFailure("STALE_SOURCE")
    rows = scan(state, current)
    for r in rows:
        if r["status"] != "usable":
            raise LearningFailure("STALE_SOURCE")
    # A reading may finish between planning and close reading of its PDF.
    # Never reuse the raw-PDF block offsets in a different extraction.
    for c in samples:
        pid = c["pid"]
        if c.get("mapping_sha", current[pid].mapping_sha) != current[pid].mapping_sha:
            row = next(x for x in rows if x["paper_id"] == pid)
            equivalents = [choice for choice in row["candidates"] if choice["task"] == task]
            if not equivalents:
                raise LearningFailure("SOURCE_RECHECK_FAILED", "changed_extraction")
            best = min(equivalents, key=lambda w: (abs(w["page"] - c["page"]), -w["weight"]))
            c.update(best, mapping_sha=current[pid].mapping_sha)
    try:
        return packet(samples, rows, current, task)
    except (OSError, ValueError, IndexError, KeyError, RuntimeError) as e:
        raise LearningFailure("SOURCE_RECHECK_FAILED", type(e).__name__) from e


def execute(state, sources, job, *, cancel=None, executor=None, call_limit=None,
            on_progress=None, model_call=study):
    """Use at most one Codex process at once, and checkpoint after each group."""
    if job["analyzer"] != ANALYZER:
        raise LearningFailure("ANALYZER_CHANGED")
    calls = 0
    for topic in job["tasks"]:
        if topic in job["outputs"]:
            continue
        if call_limit is not None and calls >= call_limit:
            return
        if cancel and cancel():
            raise LearningFailure("PAUSED")
        job["phase"] = "running"
        job["next_topic"] = topic
        job.pop("failed", None)
        job.pop("retry_at", None)
        _checkpoint(state, job)
        items, anchors = _refresh_rows(state, sources, job, topic)
        if len(items) < 2:
            raise LearningFailure("NOT_ENOUGH_CONTEXTS", topic)
        record, cached = model_call(state, topic, items, anchors, job["model"], cancel=cancel, executor=executor)
        usage = Counter(job["usage"])
        if not cached:
            usage.update(record["usage"])
            calls += 1
        job["usage"] = dict(usage)
        job["outputs"][topic] = record["key"]
        job["progress"] = len(job["outputs"])
        _checkpoint(state, job)
        if on_progress:
            on_progress({**brief(job), "topic": topic, "cache": cached, "lessons": len(record["result"]["lessons"])})
    job["phase"] = "ready"
    job.pop("next_topic", None)
    _checkpoint(state, job)


def finish(state, sources, job, checks):
    if job["phase"] != "ready" or set(job["outputs"]) != set(job["tasks"]):
        raise LearningFailure("LEARNING_NOT_FINISHED")
    previous = read_edition(state)
    if previous.get("counts", {}).get("job") == job["id"]:
        # A crash between the committed pointer and last job checkpoint.
        version = previous["id"]
    else:
        if previous["id"] != job["base"]:
            raise LearningFailure("EDITION_CONFLICT")
        merged = dict(previous.get("papers", {})) if job["scope"] == "increment" else {}
        merged.update(job["papers"])
        papers = {pid: v for pid, v in merged.items() if pid in sources and sources[pid].version == v}
        records = [load(state / "readings" / (r + ".json")) for r in job["outputs"].values()]
        versions = set(papers.values())
        if any(src["pdf_sha256"] not in versions for r in records for src in r["sources"].values()):
            raise LearningFailure("STALE_SOURCE")
        old = previous if job["scope"] == "increment" else None
        topics = consolidate(records, old, versions)
        job["learned_tasks"] = {key: len(group) for key, group in topics.items()}
        if not any(r["result"]["lessons"] for r in records):
            raise LearningFailure("NO_NEW_LESSONS")
        # Preserve full topic coverage on incremental updates. Hard topics
        # must actually have evidence before we call the initial edition ready.
        minimum = previous["topics"].keys() if old else TOPICS.keys()
        sequence = (old or {}).get("counts", {}).get("sequence", 1) + 1 if old else 1
        reviewed = dict((old or {}).get("counts", {}).get("last_reviewed", {}))
        reviewed.update({name: sequence for name in job["outputs"]})
        counts = {"job": job["id"], "papers": len(papers), "last_batch": job["counts"],
                  "sequence": sequence, "last_reviewed": reviewed, "lessons": sum(map(len, topics.values())),
                  "last_usage": job["usage"]}
        version = publish(state, topics=topics, papers=papers, counts=counts, scope=job["scope"],
                          quality_checks=checks, minimum=minimum)
    job.update(phase="published", edition=version, completed=utc())
    job.pop("failed", None)
    job.pop("retry_at", None)
    _checkpoint(state, job)
    return version


def process(root, *, prepare=False, full=False, restart=False, force=False, auto=False, publish_only=False,
            limit=None, publish_ready=True, cancel=None, executor=None, on_progress=None,
            model_call=study, checks=None):
    state = state_dir(root)
    with exclusive(state / "learn.lock"):
        cfg = settings(state)
        if auto and not cfg["enabled"]:
            return {"phase": "disabled"}
        job = resume_job(state)
        if publish_only and (not job or job["phase"] != "ready" or restart
                             or set(job["outputs"]) != set(job["tasks"])):
            raise LearningFailure("NOT_READY_FOR_PUBLICATION")
        if job and restart:
            job.update(phase="superseded", completed=utc())
            _checkpoint(state, job)
            job = None
        if auto and job and (job.get("manual") or time.time() < job.get("retry_at", 0)):
            return brief(job)
        previous = read_edition(state)
        if auto and previous["id"] == "base":
            return {"phase": "awaiting_first_release"}
        sources, info = snapshot(root, cfg)
        def check_cancel(*args):
            if cancel and cancel():
                raise LearningFailure("PAUSED")
        if not job:
            job = build_job(state, sources, info, previous, cfg, full=full, force=force,
                            progress=check_cancel, manual=not auto)
            if not job:
                return {"phase": "below_threshold", "candidates": len(changed(sources, previous)),
                        "threshold": cfg["threshold"]}
        if prepare:
            return brief(job)
        if not auto:
            # Explicitly staged/limited runs must never be published or
            # silently resumed by the reader when it polls the queue.
            job["manual"] = not publish_ready or limit is not None or job["scope"] == "full"
        elif job["phase"] == "paused" and not job.get("retry_at"):
            return brief(job)
        try:
            execute(state, sources, job, cancel=cancel, executor=executor, call_limit=limit,
                    on_progress=on_progress, model_call=model_call)
            if job["phase"] == "ready" and publish_ready:
                if cancel and cancel():
                    raise LearningFailure("PAUSED")
                if checks is None:
                    from .review import release_checks as checks
                fresh, _ = snapshot(root, settings(state))
                finish(state, fresh, job, checks)
                from .report import refresh
                job["report_ready"] = refresh(root, fresh)
                _checkpoint(state, job)
        except LearningFailure as exc:
            kind = exc.code
            job["attempts"][kind] = job["attempts"].get(kind, 0) + 1
            job.update(phase="paused", failed=kind)
            if kind in RETRY_AFTER and (job["attempts"][kind] <= 2 or kind == "PAUSED"):
                job["retry_at"] = time.time() + RETRY_AFTER[kind]
            _checkpoint(state, job)
            raise
        except Exception as exc:
            job.update(phase="paused", failed=type(exc).__name__)
            _checkpoint(state, job)
            raise
        return brief(job)
