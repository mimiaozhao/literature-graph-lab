"""Hand selected section evidence to the existing review plan and writing state machine."""
from review_writing.store import digest
from .section_work import selected_evidence, has_gaps, current_coverage


def bind_step(flow, session):
    research = session["research"]
    review = flow.service.lab.review
    sections = flow.sections(session)
    from .section_work import coverage_outside_selection
    for section in sections:
        if coverage_outside_selection(section):
            flow.save_section(section, status='coverage_check', round_source=None)
            flow.save(session['id'], research['revision'], phase='searching', bound_project=None,
                      binding_started=False, binding_cursor=0, error=None)
            return
    if any(s['status'] not in {'ready', 'waiting_user'} for s in sections):
        flow.save(session['id'], research['revision'], phase='searching', bound_project=None,
                  binding_started=False, binding_cursor=0, error=None)
        return
    from .research_count import minimum_check
    check = minimum_check(flow, session, sections)
    if not check['met']:
        message = (f"REVIEW_PAPER_COUNT_BELOW_MINIMUM: 至少须纳入并实际引用 {check['minimum']} 篇不同论文，"
                   f"当前已选 {check['selected']} 篇，还差 {check['gap']} 篇。请继续补检；未达最低篇数不能生成综述。")
        flow.save(session['id'], research['revision'], phase='waiting_user', resume_phase='searching',
                  bound_project=None, binding_started=False, binding_cursor=0, error=message)
        flow.service.reviews.save(session['id'], execution_status='waiting_user', error=message)
        return
    if not research.get("bound_project"):
        requests, readings, maps = {}, [], []
        for section in sections:
            selected = set(section["selected"])
            allowed = selected_evidence(section)
            for key in section["evidence_cache_keys"]:
                cached = flow.evidence.load(key)
                if cached["reading_id"] not in selected:
                    continue
                rid = cached["reading_id"]
                if rid not in readings:
                    readings.append(rid)
                request = requests.setdefault(rid, {"reading_id": rid, "card_ids": [], "node_ids": []})
                for record in cached["records"]:
                    if record["id"] in allowed:
                        kind, value = ("card_ids", record["card_id"]) if record.get("card_id") else ("node_ids", record["node_id"])
                        if value not in request[kind]:
                            request[kind].append(value)
            maps.append({"node_id": section["node_id"], "requirement_hash": section["requirement"]["hash"],
                         "selected_reading_ids": section["selected"], "evidence_ids": sorted(allowed),
                         "coverage": current_coverage(section), "has_gaps": has_gaps(section),
                         "decisions": [d for d in section["decisions"] if d["reading_id"] in selected]})
        if not readings:
            flow.save(session["id"], research["revision"], phase="evidence_review", error="尚无可用于正文的原文证据。缺口保留，可补检或调整目录。")
            flow.service.reviews.save(session["id"], execution_status="awaiting_evidence")
            return
        context = {"outline": research["outline"], "sections": maps, "outline_hash": research["confirmed_hash"],
                   "profile_hash": research["profile_snapshot"]["hash"]}
        contract = {**session['contract'], 'min_papers': session['target_papers']}
        marker = "research-binding:"+digest([session["id"], context, contract])
        # Each logical handoff is persisted and recoverable before any model run.
        if session.get("project_id"):
            project = review.revise(session["project_id"], contract=contract, reading_ids=readings, revision_id=marker, reason="按已确认目录和章节选文构建论证计划")
        else:
            project = review.create_legacy(contract, readings, profile_snapshot=research["profile_snapshot"], request_id=marker)
            flow.service.reviews.save(session["id"], project_id=project["id"])
        flow.service.reviews.save(session["id"], reading_ids=readings, contract=contract)
        flow.save(session["id"], research["revision"], bound_project=project["id"], binding_context=context,
                  binding_requests=list(requests.values()), binding_marker=marker, binding_started=False, binding_cursor=0)
        return
    project = review.get(research["bound_project"])
    if not research.get("binding_started"):
        review.decide(project["id"], "contract", project["heads"]["contract"]["sha256"], "confirmed",
                      decision_id=research["binding_marker"]+":scope", confirmed_by="user",
                      notes="用户确认前置目录与研究范围后启动章节检索；沿用同一范围", collect_evidence=False)
        requests = research['binding_requests']; cursor = research.get('binding_cursor', 0)
        if cursor < len(requests):
            batch = requests[cursor:cursor+10]
            review.evidence(project['id'], batch, research['binding_marker']+f':evidence:{cursor}')
            flow.save(session['id'], research['revision'], binding_cursor=cursor+len(batch))
            return
        review.bind_research_context(project["id"], research["binding_context"], research["profile_snapshot"])
        flow.save(session["id"], research["revision"], binding_started=True)
        return
    if project["status"] == "awaiting_plan_approval":
        flow.save(session["id"], research["revision"], phase="evidence_review", error=None)
        flow.service.reviews.save(session["id"], execution_status="awaiting_plan", error=None)
        return
    task = review.task(project["task_id"])
    if task["status"] == "awaiting_generation":
        flow.service.scheduler._generate(review, task, session_id=session["id"])
