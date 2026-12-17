"""Small durable steps for local recall, semantic screening and bounded discovery."""
from copy import deepcopy
from litgraph.store import now
from review_writing.store import digest
from .research_discovery import ResearchDiscovery


def selected_evidence(section):
    chosen = set(section["selected"])
    return {eid for d in section["decisions"] if d["reading_id"] in chosen for eid in d["evidence_ids"]}


def has_gaps(section):
    chosen = selected_evidence(section)
    return not section["coverage"] or any(c["status"] != "supported" or not set(c["evidence_ids"]) <= chosen for c in section["coverage"])


def current_coverage(section):
    allowed = selected_evidence(section)
    result = deepcopy(section["coverage"])
    for item in result:
        if not set(item["evidence_ids"]) <= allowed:
            item.update(status="partial" if allowed.intersection(item["evidence_ids"]) else "missing",
                        reason="当前选文未保留完整支持材料："+item["reason"], evidence_ids=[e for e in item["evidence_ids"] if e in allowed])
    return result


def coverage_outside_selection(section):
    """Old coverage based on unselected papers needs semantic re-evaluation."""
    selected = selected_evidence(section)
    return any(not set(c['evidence_ids']) <= selected for c in section.get('coverage', []))


def coverage_inputs_for_selection(flow, section):
    from .coverage_policy import COVERAGE_SCOPE_VERSION
    inputs = screen_inputs(flow, section)
    selected = set(section['selected'])
    decisions = [d for d in section['decisions'] if d['reading_id'] in selected]
    cited = {eid for d in decisions for eid in d['evidence_ids']}
    return {**inputs, 'candidates': [c for c in inputs['candidates'] if c['reading_id'] in selected],
            'coverage_scope': {'version': COVERAGE_SCOPE_VERSION, 'selected_reading_ids': sorted(selected)},
            'decisions': decisions, 'evidence': [e for e in inputs['evidence'] if e['id'] in cited],
            'evidence_cache_keys': [key for key in inputs['evidence_cache_keys']
                                    if flow.evidence.load(key)['reading_id'] in selected]}


def screen_inputs(flow, section):
    candidates, all_records = [], []
    for key in section["evidence_cache_keys"]:
        item = flow.evidence.load(key)
        candidates.append({"reading_id": item["reading_id"], "title": item["snapshot"]["title"],
                           "abstract": item["snapshot"]["metadata"].get("abstract", ""), "cards": item["cards"]})
        if item.get("layers"):
            candidates[-1]["layer_context"] = item["layers"]
        if item["snapshot"].get("source_kind") == "pdf":
            candidates[-1]["source_kind"] = "verified_pdf"
        all_records.extend(item["records"])
    return {"requirement": section["requirement"], "candidates": candidates, "evidence": all_records,
            "evidence_cache_keys": section["evidence_cache_keys"]}


def bounded_batch(inputs):
    """Select whole excerpts within one stable batch, independent of new papers."""
    from .model_inputs import encoded_size
    original = inputs["evidence"]
    chosen, seen = [], set()
    for candidate in inputs["candidates"]:
        own = [r for r in original if r["reading_id"] == candidate["reading_id"]]
        if own:
            first = min(own, key=lambda r: len(r["source_exact_span"]))
            chosen.append(first);seen.add(first["id"])
    result = {**inputs, "evidence": chosen}
    size = encoded_size(result)
    for record in original:
        cost = encoded_size(record)
        if record["id"] not in seen and size + cost < 200000:
            chosen.append(record);seen.add(record["id"]);size += cost
    return result


def _task(flow, session, section, stage, inputs):
    task = flow.tasks.create(session, stage, inputs, {"node_id": section["node_id"], "section_id": section["id"], "section_revision": section.get("revision",0)})
    flow.save_section(section, task_id=task["id"])
    if task["status"] == "awaiting_generation":
        flow.service.scheduler._generate(flow.tasks, task, session_id=session["id"])
        task = flow.tasks.task(task["id"])
    return task


def _screen_batches(flow, session, section, stage, inputs):
    """Five papers per generation; completed batches survive any later failure."""
    decisions = []
    identity = "reading_id" if stage == "section_screen" else "paper_id"
    for offset in range(0,len(inputs["candidates"]),5):
        batch = inputs["candidates"][offset:offset+5]
        batch_inputs = {**inputs,"candidates":batch}
        if stage == "section_screen":
            ids = {p[identity] for p in batch}
            batch_inputs["evidence"] = [e for e in inputs["evidence"] if e["reading_id"] in ids]
            batch_inputs["evidence_cache_keys"] = [key for key in inputs["evidence_cache_keys"] if flow.evidence.load(key)["reading_id"] in ids]
            batch_inputs = bounded_batch(batch_inputs)
        guard={"node_id":section["node_id"],"section_id":section["id"],"section_revision":section.get("revision",0)}
        task=flow.tasks.create(session,stage,batch_inputs,guard)
        if task["status"] != "completed":
            flow.save_section(section,screened_count=offset,screen_total=len(inputs["candidates"]))
            task=_task(flow,session,section,stage,batch_inputs)
            if task["status"]=="completed":
                flow.save_section(section,screened_count=offset+len(batch))
            return None
        decisions.extend(task["result"]["decisions"])
    return decisions


def _ready_readings(flow):
    result = {}
    for reading in sorted(flow.service.lab.reading.list(), key=lambda r:r.get("created_at", "")):
        if reading["status"] == "ready":
            result[flow.service.lab.canonical_paper_id(reading["paper_id"])] = reading["id"]
    return result


def _append_ready(flow, section, ids):
    matches = deepcopy(section["matches"])
    seen = {row["reading_id"] for row in matches}
    papers = {flow.service.lab.canonical_paper_id(row.get("paper_id") or flow.service.lab.reading.get(row["reading_id"])["paper_id"]) for row in matches}
    for rid in ids:
        pid = flow.service.lab.canonical_paper_id(flow.service.lab.reading.get(rid)["paper_id"])
        if rid not in seen and pid not in papers:
            matches.append({"reading_id": rid, "paper_id": pid, "matches": []});seen.add(rid);papers.add(pid)
    return flow.save_section(section, matches=matches, status="collecting")


def local_matches(flow, session, section):
    if "evidence_sources" in session["research"]:
        from .review_sources import first_pass
        return first_pass(flow,session,section)
    ranked = {}
    queries = list(dict.fromkeys(section['requirement']['queries_zh'][:2] + section['requirement']['queries_en'][:2]))
    for query in queries:
        for position, row in enumerate(flow.service.search(query, limit=min(200, max(40, session['target_papers'])), screening='section')['results']):
            existing = ranked.setdefault(row['reading_id'], {**row, 'section_score': 0})
            existing['section_score'] += 1/(60+position)
            hits = existing.get('matches', [])
            for hit in row.get('matches', []):
                if hit not in hits:
                    hits.append(hit)
            existing['matches'] = hits[:6]
    preferred = set(session['research'].get('priority_reading_ids', []))
    rows = sorted(ranked.values(), key=lambda r: (-r['section_score'], r['reading_id'] not in preferred))
    return rows, queries


def _after_source(flow, session, section):
    research = session["research"]
    if has_gaps(section) and section.get("round_source") == "graph" and section.get("topic_round") != research["round"]:
        return flow.save_section(section, status="discovery_topic")
    return flow.save_section(section, status="ready")


def _dispatch_downloads(flow, session, section, pids):
    """Reserve the global unique-paper budget before creating a durable batch."""
    with flow.service.lock:
        if "evidence_sources" in session["research"]:
            raise ValueError("EXISTING_SOURCES_ONLY: 综述仅使用已有材料")
        fresh = flow.get(session["id"])
        research = fresh["research"]
        if not flow.active_section(section):
            raise ValueError("STALE_SECTION")
        ledger = deepcopy(research["download_ledger"])
        used = sum(v["round"] == research["round"] for v in ledger.values())
        local = [p for p in pids if callable(getattr(flow.service.lab, "primary_file", None)) and flow.service.lab.primary_file(p)]
        selected = [p for p in pids if p not in ledger and p not in local][:max(0, research["max_downloads"]-used)]
        for pid in selected:
            request_id = "section-download:" + digest([session["id"], research["round"], pid])
            ledger[pid] = {"round": research["round"], "request_id": request_id, "section_id": section["id"]}
        flow.save(session["id"], research["revision"], download_ledger=ledger)
        # Recover a crash after quota reservation, including completed batches.
        requests = {}
        for pid in pids:
            if pid in ledger:
                requests.setdefault(ledger[pid]["request_id"], []).append(pid)
        bids = list(section.get("download_batches", []))
        for pid in local:
            if pid in ledger:
                continue  # Its original download-and-process batch already owns it.
            marker = "section-local-process:" + digest([session["id"], pid, research["profile_snapshot"]["hash"]])
            existing = next((b for b in flow.service.batches() if b.get("research_request_id") == marker), None)
            batch = existing or flow.service._new_batch("process", [pid], reprocess=False, research_session_id=session["id"],
                          research_request_id=marker, profile_snapshot=research["profile_snapshot"])
            if batch["id"] not in bids:
                bids.append(batch["id"])
        for marker in requests:
            all_ids = [pid for pid, value in ledger.items() if value["request_id"] == marker]
            existing = next((b for b in flow.service.batches() if b.get("research_request_id") == marker), None)
            batch = existing or flow.service._new_batch("download", all_ids, process=True,
                    research_session_id=session["id"], research_request_id=marker,
                    profile_snapshot=research["profile_snapshot"])
            if batch["id"] not in bids:
                bids.append(batch["id"])
        current = flow.get(session["id"])["research"]
        flow.save(session["id"], current["revision"], batch_ids=list(dict.fromkeys(current["batch_ids"]+bids)))
        return bids


def step_section(flow, session, section):
    status = section["status"]; service = flow.service
    if status == "local_search":
        if ids := session["research"].get("source_reading_ids"):
            # A fixed source cohort reuses saved packages and never searches the
            # whole library or silently adds papers to a small acceptance run.
            if "evidence_sources" in session["research"]:
                from .review_sources import fixed_match
                rows=[fixed_match(flow,rid,section["requirement"]) for rid in ids]
            else:
                rows=[{"reading_id":rid,"paper_id":service.lab.reading.get(rid)["paper_id"],"matches":[]} for rid in ids]
            flow.save_section(section, matches=rows, status="collecting", source_log=section["source_log"]+
                              [{"kind": "local_selection", "found": len(rows), "at": now()}])
            return
        pool, queries = local_matches(flow, session, section)
        rows = pool[:20]
        flow.save_section(section, matches=rows, local_pool=pool, status="collecting", source_log=section["source_log"]+
                          [{"kind": "local", "queries": queries, "found": len(rows), 'available': len(pool), "at": now()}])
        return
    if status == "collecting":
        cursor = section["collect_cursor"]
        if cursor < len(section["matches"]):
            match = section["matches"][cursor]
            item = flow.evidence.get(match)
            flow.save_section(section, collect_cursor=cursor+1,
                              evidence_cache_keys=list(dict.fromkeys(section["evidence_cache_keys"]+[item["id"]])))
            return
        if not section["matches"]:
            flow.save_section(section, status="ready", coverage=[{"need_id": n["id"], "status": "missing", "reason": "本地未找到可用材料", "evidence_ids": []} for n in section["requirement"]["needs"]])
            return
        flow.save_section(section, status="screening")
        return
    if status == "screening":
        inputs = screen_inputs(flow, section)
        decisions = _screen_batches(flow,session,section,"section_screen",inputs)
        if decisions is None:
            return
        selected = section["selected"] if section.get("selection_manual") else [d["reading_id"] for d in decisions if d["classification"] in {"direct", "background"}]
        flow.save_section(section, decisions=decisions, selected=selected, status='coverage_check')
        return
    if status == 'coverage_check':
        task = _task(flow, session, section, "section_coverage", coverage_inputs_for_selection(flow, section))
        if task["status"] != "completed":
            return
        section = flow.save_section(section, coverage=task["result"]["coverage"],
            coverage_reading_ids=section['selected'][:], status="ready")
        if section.get("round_source"):
            _after_source(flow, session, section)
        return
    discovery = ResearchDiscovery(service)
    if status == "discovery_graph":
        ready = _ready_readings(flow)
        inverse = {rid:pid for pid,rid in ready.items()}
        seeds = [inverse[rid] for rid in section["selected"] if rid in inverse][:3]
        if not seeds:
            flow.save_section(section, status="discovery_topic")
            return
        papers, logs, pending = discovery.graph_candidates(section, seeds, session["research"]["round"])
        if pending:
            flow.save_section(section, graph_progress=logs)
            return
        candidates = discovery.candidates(papers, section["seen_candidates"])
        flow.save_section(section, candidate_pool=candidates, status="candidate_screening" if candidates else "discovery_topic",
                          round_source="graph", source_log=section["source_log"]+logs)
        return
    if status == "discovery_topic":
        papers, logs = discovery.topic_candidates(section, session["research"]["round"])
        candidates = discovery.candidates(papers, section["seen_candidates"])
        flow.save_section(section, candidate_pool=candidates, status="candidate_screening" if candidates else "ready", round_source="topic",
                          topic_round=session["research"]["round"], source_log=section["source_log"]+logs)
        return
    if status == "candidate_screening":
        inputs = {"requirement": section["requirement"], "candidates": section["candidate_pool"]}
        decisions = _screen_batches(flow,session,section,"candidate_screen",inputs)
        if decisions is None:
            return
        needs = {n["id"]: n for n in section["requirement"]["needs"]}
        allowed = [d["paper_id"] for d in decisions if d["classification"] == "direct" or
                   (d["classification"] == "background" and any(needs[nid]["kind"] in {"background", "method", "general"} for nid in d["need_ids"]))]
        allowed = list(dict.fromkeys(service.lab.canonical_paper_id(pid) for pid in allowed))
        ready = _ready_readings(flow)
        bids = _dispatch_downloads(flow, session, section, [pid for pid in allowed if pid not in ready]) if session.get("auto_download", True) else []
        section = flow.save_section(section, candidate_history=section["candidate_history"]+[
                {"round": session["research"]["round"], "source": section["round_source"], "candidates": section["candidate_pool"], "decisions": decisions}],
            seen_candidates=list(dict.fromkeys(section["seen_candidates"]+[p["paper_id"] for p in section["candidate_pool"]])),
            download_batches=bids, pending_paper_ids=allowed)
        if bids:
            flow.save_section(section, status="downloading")
        elif any(pid in ready and ready[pid] not in {m["reading_id"] for m in section["matches"]} for pid in allowed):
            _append_ready(flow, section, [ready[pid] for pid in allowed if pid in ready])
        else:
            _after_source(flow, session, section)
        return
    if status == "downloading":
        batches = [service.batch(bid) for bid in section["download_batches"]]
        children = [b["processing_batch_id"] for b in batches if b.get("processing_batch_id")]
        batches += [service.batch(bid) for bid in children if bid not in {b["id"] for b in batches}]
        if any(b["status"] in {"queued", "running"} for b in batches):
            return
        ready = _ready_readings(flow)
        new_ids = [ready[pid] for pid in section.get("pending_paper_ids", []) if pid in ready]
        if any(rid not in {m["reading_id"] for m in section["matches"]} for rid in new_ids):
            _append_ready(flow, section, new_ids)
            return
        blocked = [b for b in batches if b["status"] in {"waiting_user", "paused", "failed", "partial"}]
        if blocked:
            warning = [{"batch_id":b["id"],"status":b["status"],"reason":b.get("error") or str(b.get("errors") or "下载或处理未完成")} for b in blocked]
            section = flow.save_section(section, download_warnings=warning)
            if any(any(code in (b.get("error") or "") for code in ("CODEX_USAGE_LIMIT", "CODEX_LOGIN_REQUIRED", "CODEX_NOT_INSTALLED")) for b in blocked):
                flow.save_section(section, status="waiting_user", resume_status="downloading", error=warning[0]["reason"])
                return
            # A blocked publisher or invalid PDF is a retained gap, not a reason
            # to stop searching other authorized sources within the same budget.
            _after_source(flow, session, section)
        else:
            _after_source(flow, session, section)


def advance_round(flow, session, sections):
    research = session["research"]
    for section in sections:
        if coverage_outside_selection(section):
            flow.save_section(section, status='coverage_check', round_source=None)
            flow.save(session['id'], research['revision'], phase='searching', bound_project=None,
                      binding_started=False, binding_cursor=0, error=None)
            return
    if research.get("source_reading_ids"):
        flow.save(session["id"], research["revision"], phase="binding", error=None)
        return  # Keep unmet needs visible; fixed-source runs must never expand.
    if "evidence_sources" in research:
        from .review_sources import supplement
        return supplement(flow,session,sections)
    if any(flow.service.batch(bid)["status"] in {"queued","running"} for bid in research["batch_ids"]):
        return  # Also wait for valid PDFs processed separately from a blocked batch.
    ready = _ready_readings(flow)
    for section in sections:
        needs = {n["id"]:n for n in section["requirement"]["needs"]}
        allowed = {flow.service.lab.canonical_paper_id(d["paper_id"]) for history in section["candidate_history"] for d in history["decisions"]
                   if d["classification"] == "direct" or (d["classification"] == "background" and
                      any(needs[nid]["kind"] in {"background","method","general"} for nid in d["need_ids"]))}
        existing = {flow.service.lab.canonical_paper_id(m.get("paper_id") or flow.service.lab.reading.get(m["reading_id"])["paper_id"]) for m in section["matches"]}
        added = [rid for pid,rid in ready.items() if pid in allowed and pid not in existing]
        if added:
            _append_ready(flow, section, added)
            return
    from .research_count import selected_paper_ids
    selected = selected_paper_ids(flow, sections)
    deficient = [s for s in sections if has_gaps(s)]
    if len(selected) < session["target_papers"]:
        deficient = sorted(sections, key=lambda s: (not has_gaps(s), len(s["selected"])))
        # Use remaining local evidence before consuming network/download budgets.
        # A round still screens five papers per model call and preserves prior tasks.
        added = False
        for section in deficient:
            pool = section.get('local_pool')
            if pool is None:
                pool, _ = local_matches(flow, session, section)
                section = flow.save_section(section, local_pool=pool)
            seen = {m['reading_id'] for m in section['matches']}
            more = [m for m in pool if m['reading_id'] not in seen][:20]
            if more:
                flow.save_section(section, matches=section['matches']+more, status='collecting',
                    source_log=section['source_log']+[{'kind':'local','status':'continued','found':len(more),'at':now()}])
                added = True
        if added:
            flow.save(session['id'], research['revision'], phase='searching', error=None)
            return
    if deficient and research["round"] < research["max_rounds"]:
        flow.save(session["id"], research["revision"], phase="supplementing", round=research["round"]+1)
        for priority, section in enumerate(deficient):
            flow.save_section(section, status="discovery_graph", round_source=None, download_batches=[], priority=priority)
        return
    flow.save(session["id"], research["revision"], phase="binding", error=None)
