"""Outline-first orchestration; retrieval, reading and writing remain existing services."""
from copy import deepcopy
from datetime import datetime, timezone
import uuid
from litgraph.store import now
from review_writing.store import digest
from review_writing.validation import validate_contract
from .research_schema import validate_outline, requirements
from .research_tasks import ResearchTasks
from .section_evidence import SectionEvidence


class ResearchWorkflow:
    def __init__(self, service):
        self.service, self.store = service, service.lab.store
        self.tasks = ResearchTasks(self)
        self.evidence = SectionEvidence(service)

    def get(self, sid):
        return self.store.get("reader_reviews", sid)

    def save(self, sid, revision, **changes):
        with self.service.lock:
            session = self.get(sid)
            if session["research"]["revision"] != revision:
                raise ValueError("STALE_RESEARCH_REVISION")
            session["research"].update(changes, updated_at=now())
            session.update(updated_at=now())
            return self.store.put("reader_reviews", session)

    def active_section(self, section):
        research = self.get(section["session_id"])["research"]
        return research.get("sections", {}).get(section["node_id"]) == section["id"] and bool(research.get("confirmed_hash"))

    def save_section(self, section, **changes):
        with self.service.lock:
            if not self.active_section(section):
                raise ValueError("STALE_SECTION")
            latest = self.store.get("reader_sections", section["id"])
            if latest.get("revision",0) != section.get("revision",0):
                raise ValueError("STALE_SECTION_REVISION")
            latest.update(changes, updated_at=now())
            return self.store.put("reader_sections", latest)

    def sections(self, session):
        return [self.store.get("reader_sections", key) for key in session["research"].get("sections", {}).values()]

    def guard_valid(self, task):
        session = self.get(task["session_id"])
        research, guard = session.get("research", {}), task["guard"]
        if research.get("phase") in {"paused", "cancelled"}:
            return False
        if task["stage"] == "outline":
            return research.get("revision") == guard["revision"] and research.get("phase") == "outline_generating"
        if research.get("phase") not in {"searching", "supplementing"} or research.get("sections", {}).get(guard["node_id"]) != guard["section_id"] or not research.get("confirmed_hash"):
            return False
        section = self.store.get("reader_sections", guard["section_id"])
        if section.get("revision",0) != guard.get("section_revision",0):
            return False
        for key in task["inputs"].get("evidence_cache_keys", []):
            self.evidence.load(key)
        return True

    def _new_research(self):
        profile = self.service.profiles.planning_snapshot()
        defaults = profile["profile"]["defaults"]
        return {"revision": 1, "phase": "outline_generating", "outline": None, "confirmed_hash": None,
                "sections": {}, "profile_snapshot": profile, "round": 0,
                "max_rounds": defaults["max_replenish_rounds"], "max_downloads": defaults["max_downloads"],
                "download_ledger": {}, "batch_ids": [], "history": [], "error": None, "started_at": now()}

    def prepare(self, topic, target_papers=10, scope_in=None, scope_out=None, language="zh", min_chars=1500, max_chars=2000, auto_download=True, source_reading_ids=None, initial_outline=None, **_):
        contract = validate_contract({"question": topic, "scope_in": scope_in or [topic], "scope_out": scope_out or [],
                    "language": language, "target_min_chars": min_chars, "target_max_chars": max_chars, "min_papers": target_papers})
        research = self._new_research()
        from .evidence_sources import frozen_sources
        research["evidence_sources"] = frozen_sources(self.service.lab)
        auto_download = False
        if trace_id := _.get("evidence_trace_id"):
            trace=self.service.evidence_trace.get(trace_id)
            if trace["execution_status"]!="completed":raise ValueError("请选择已完成的追查")
            self.service.evidence_trace.sources.verify(list(trace["evidence"].values()))
            research["evidence_trace_id"]=trace_id
        if source_reading_ids is not None:
            ids = list(dict.fromkeys(source_reading_ids))
            if not ids or target_papers > len(ids):
                raise ValueError("TARGET_EXCEEDS_FIXED_SOURCES")
            papers = set()
            for rid in ids:
                reading = self.service.lab.reading.get(rid)
                if reading["status"] != "ready":
                    raise ValueError("READING_NOT_READY")
                papers.add(self.service.lab.canonical_paper_id(reading["paper_id"]))
            if len(papers) != len(ids):
                raise ValueError("DUPLICATE_SOURCE_PAPER")
            research.update(source_reading_ids=ids, max_rounds=0)
            auto_download = False
        if initial_outline is not None:
            research.update(outline=validate_outline(initial_outline), phase="outline_review")
        session = {"id": "readersurvey_"+uuid.uuid4().hex[:20], "topic": topic, "contract": contract,
                   "target_papers": target_papers, "reading_ids": [], "results": [], "candidates": [], "batches": [],
                   "warnings": [], "project_id": None, "execution_status": "queued", "auto_download": auto_download,
                   "research": research, "created_at": now(), "updated_at": now()}
        self.store.put("reader_reviews", session)
        if initial_outline is None:
            task = self.tasks.create(session, "outline", {"contract": contract, "preserve_outline": []}, {"revision": 1})
            self.save(session["id"], 1, task_id=task["id"])
        else:
            self.service.reviews.save(session["id"], execution_status="awaiting_outline")
        self.service.scheduler.wake()
        return self.service.reviews.get(session["id"])

    def adopt(self, sid):
        with self.service.lock:
            session = self.get(sid)
            if session.get("research"):
                return self.service.reviews.get(sid)
            if not session.get("project_id"):
                raise ValueError("SAVED_PLAN_REQUIRED")
            project = self.service.lab.review.get(session["project_id"])
            if project["status"] != "awaiting_plan_approval":
                raise ValueError("ADOPT_REQUIRES_OUTLINE_REVIEW: 仅迁移待确认大纲，不打断正在写作的项目")
            from review_writing.outline import numbered_outline
            plan = self.service.lab.review._data(project, "plan")
            preserved = [{k: node[k] for k in ("id", "level", "title", "summary")} for node in numbered_outline(plan)]
            from .evidence_sources import frozen_sources
            session.update(research=self._new_research(), execution_status="queued", error=None, auto_download=False)
            session["research"]["evidence_sources"] = frozen_sources(self.service.lab)
            session["research"]["legacy_project"] = {"id": project["id"], "version": project["version"]}
            session["research"]["priority_reading_ids"] = session["reading_ids"][:]
            self.store.put("reader_reviews", session)
            task = self.tasks.create(session, "outline", {"contract": session["contract"], "preserve_outline": preserved}, {"revision": 1})
            self.save(sid, 1, task_id=task["id"])
        self.service.scheduler.wake()
        return self.service.reviews.get(sid)

    def edit(self, sid, outline, expected_revision):
        value = validate_outline(outline)
        with self.service.lock:
            session = self.get(sid); research = session["research"]
            if research["revision"] != expected_revision:
                raise ValueError("STALE_RESEARCH_REVISION")
            if research.get("bound_project"):
                project = self.service.lab.review.get(research["bound_project"])
                if project.get("task_id"):
                    self.service.lab.review.cancel(project["task_id"])
            history = research["history"] + [{"revision": research["revision"], "outline": research.get("outline"), "sections": research["sections"]}]
            session["research"] = {**research, "revision": expected_revision+1, "outline": value, "phase": "outline_review",
                "confirmed_hash": None, "task_id": None, "history": history, "bound_project": None, "error": None}
            session.update(execution_status="awaiting_outline", error=None, updated_at=now())
            self.store.put("reader_reviews", session)
        return self.service.reviews.get(sid)

    def confirm(self, sid, expected_revision, outline_hash):
        with self.service.lock:
            session = self.get(sid); research = session["research"]
            if expected_revision != research["revision"] or outline_hash != digest(research["outline"]):
                raise ValueError("STALE_RESEARCH_OUTLINE")
            if research.get("confirmed_hash") == outline_hash:
                return self.service.reviews.get(sid)
            value = validate_outline(research["outline"])
            sections = {}
            for req in requirements(value, session["contract"], research["profile_snapshot"]["hash"]):
                key = "readersection_" + digest([sid, req["node_id"], req["hash"]])[:24]
                sections[req["node_id"]] = key
                try:
                    self.store.get("reader_sections", key)
                except KeyError:
                    self.store.put("reader_sections", {"id": key, "session_id": sid, "node_id": req["node_id"], "requirement": req,
                        "query": (req["queries_en"] or req["queries_zh"])[0], "status": "local_search", "matches": [],
                        "evidence_cache_keys": [], "collect_cursor": 0, "decisions": [], "coverage": [], "selected": [],
                        "source_log": [], "seen_candidates": [], "candidate_history": [], "updated_at": now()})
            research.update(phase="searching", sections=sections, confirmed_hash=outline_hash,
                            confirmed_at=now(), started_at=now(), error=None, binding_started=False)
            session.update(execution_status="queued", error=None, updated_at=now())
            self.store.put("reader_reviews", session)
        self.service.scheduler.wake()
        return self.service.reviews.get(sid)

    def selection(self, sid, node_id, reading_ids, expected_revision, expected_updated_at=None):
        with self.service.lock:
            session = self.get(sid)
            if session["research"]["revision"] != expected_revision:
                raise ValueError("STALE_RESEARCH_REVISION")
            section = self.store.get("reader_sections", session["research"]["sections"][node_id])
            if expected_updated_at and section['updated_at'] != expected_updated_at:
                raise ValueError('STALE_SECTION_MATERIALS: 本节材料已更新，请刷新后再保存选文')
            if section["status"] not in {"ready", "waiting_user"} or not section["decisions"]:
                raise ValueError("SECTION_SCREENING_INCOMPLETE: 请等待本节语义核对完成")
            choices = {d["reading_id"] for d in section["decisions"] if d["evidence_ids"]}
            if not set(reading_ids) <= choices:
                raise ValueError("SELECT_VERIFIED_SECTION_EVIDENCE")
            self.save_section(section, selected=list(dict.fromkeys(reading_ids)), selection_manual=True,
                              status='coverage_check', round_source=None, revision=section.get('revision',0)+1)
            # Existing bound plans must not survive a changed material selection.
            research = session["research"]
            if research.get("bound_project"):
                project = self.service.lab.review.get(research["bound_project"])
                if project.get("task_id"):
                    self.service.lab.review.cancel(project["task_id"])
            pending = any(s['status'] not in {'ready', 'waiting_user'} for s in self.sections(session))
            phase = 'searching' if pending else 'binding'
            self.save(sid, expected_revision, phase=phase, bound_project=None, binding_started=False,
                      error=None, resume_phase=None)
            self.service.reviews.save(sid, execution_status="queued", error=None)
        self.service.scheduler.wake()
        return self.service.reviews.get(sid)

    def use_available(self, sid):
        session = self.get(sid); research = session["research"]
        if not research.get("confirmed_hash"):
            raise ValueError("OUTLINE_CONFIRMATION_REQUIRED")
        if not any(section["selected"] for section in self.sections(session)):
            raise ValueError("NO_VERIFIED_EVIDENCE: 尚无已筛选的原文证据")
        from .research_count import require_minimum
        require_minimum(self, session)
        for bid in research["batch_ids"]:
            if self.service.batch(bid)["status"] in {"queued", "running"}:
                self.service.control(bid, "pause")
        self.save(sid, research["revision"], phase="binding", bound_project=None, binding_started=False, error=None)
        self.service.reviews.save(sid, execution_status="queued", error=None)
        self.service.scheduler.wake()
        return self.service.reviews.get(sid)

    def apply_profile(self, sid, revision_id, reason):
        with self.service.lock:
            session = self.get(sid); research = session["research"]
            if not research.get("outline"):
                raise ValueError("OUTLINE_NOT_READY: 目录生成完成后可应用新配置")
            marker = "research-profile:"+digest([sid, revision_id])
            snapshot = self.service.profiles.planning_snapshot()
            try:
                receipt = self.store.get("reader_research_revisions", marker)
                if receipt["profile_hash"] != snapshot["hash"] or receipt["reason"] != reason:
                    raise ValueError("IDEMPOTENCY_CONFLICT")
                return self.service.reviews.get(sid)
            except KeyError:
                pass
            self.edit(sid, research["outline"], research["revision"])
            self.save(sid, research["revision"]+1, profile_snapshot=snapshot)
            self.store.put("reader_research_revisions", {"id":marker,"profile_hash":snapshot["hash"],"reason":reason})
        return self.service.reviews.get(sid)

    def retry(self, sid, node_ids=None, extra_rounds=0, retry_downloads=True):
        local=self.service.lab.store.get('reader_reviews',sid)
        if "evidence_sources" in (local.get("research") or {}):
            retry_downloads=False
        elif self.service.reviews.local_only(local) and (node_ids or extra_rounds or retry_downloads):
            raise ValueError('LOCAL_ONLY_SOURCE_POLICY: cannot restart searches or downloads')
        session = self.get(sid); research = session["research"]
        if extra_rounds and research.get("source_reading_ids"):
            raise ValueError("FIXED_SOURCE_SCOPE: 当前流程仅使用已指定文献，不能自动扩大范围")
        if not research.get("confirmed_hash") and research.get("resume_phase") != "outline_generating":
            raise ValueError("OUTLINE_CONFIRMATION_REQUIRED")
        for section in self.sections(session):
            if node_ids and section["node_id"] not in node_ids:
                continue
            if node_ids:
                self.save_section(section, status="local_search", matches=[], evidence_cache_keys=[], collect_cursor=0,
                                  decisions=[], coverage=[], selected=[], selection_manual=False, error=None,
                                  revision=section.get("revision",0)+1)
            if section.get("task_id"):
                self.service.scheduler.recover_task(self.tasks, section["task_id"])
            if section["status"] == "waiting_user":
                self.save_section(section, status=section.get("resume_status", "screening"), error=None)
        for bid in research.get("batch_ids", []) if retry_downloads else []:
            batch = self.service.batch(bid)
            if batch["status"] in {"failed", "paused", "waiting_user", "partial"}:
                self.service.control(bid, "resume")
        if research.get("task_id"):
            self.service.scheduler.recover_task(self.tasks, research["task_id"])
        phase = "supplementing" if extra_rounds else research.get("resume_phase") or "searching"
        changes = {"bound_project": None, "binding_started": False} if extra_rounds or node_ids else {}
        self.save(sid, research["revision"], phase=phase, resume_phase=None, max_rounds=research["max_rounds"]+extra_rounds, error=None, **changes)
        self.service.reviews.save(sid, execution_status="queued", error=None)
        if not retry_downloads and "evidence_sources" not in research:
            for bid in research.get("batch_ids", []):
                batch = self.service.batch(bid)
                if batch["kind"] == "download" and batch.get("process"):
                    self.service.scheduler._process_available_downloads(batch)
        self.service.scheduler.wake()
        return self.service.reviews.get(sid)

    def step(self, session):
        from .section_work import step_section, advance_round
        research = session["research"]; sid = session["id"]
        active = None
        try:
            if "evidence_sources" not in research and self.service.reviews.local_only(session) and research['phase'] not in {'binding','evidence_review','writing','paused','cancelled','waiting_user'}:
                raise ValueError('LOCAL_ONLY_SOURCE_POLICY: external research phase is disabled')
            if research["phase"] == "outline_generating":
                task = self.tasks.task(research["task_id"])
                if task["status"] == "awaiting_generation":
                    self.service.scheduler._generate(self.tasks, task, session_id=sid)
                    task = self.tasks.task(task["id"])
                if task["status"] == "completed":
                    self.save(sid, research["revision"], outline=task["result"], phase="outline_review", error=None)
                    self.service.reviews.save(sid, execution_status="awaiting_outline", error=None)
                return
            if research["phase"] in {"outline_review", "evidence_review", "writing", "paused", "cancelled", "waiting_user"}:
                return
            if research["phase"] == "binding":
                from .research_binding import bind_step
                bind_step(self, session)
                return
            sections = sorted(self.sections(session), key=lambda s:s.get("priority",0))
            for section in sections:
                if section["status"] not in {"ready", "waiting_user"}:
                    active = section
                    step_section(self, session, section)
                    return
            if any(s["status"] == "waiting_user" for s in sections):
                self.save(sid, research["revision"], phase="waiting_user", resume_phase=research["phase"], error="部分章节任务需要继续或处理登录问题；已有结果已保存。")
                self.service.reviews.save(sid, execution_status="waiting_user")
                return
            advance_round(self, session, sections)
        except Exception as exc:
            if "STALE_" in str(exc):
                return
            current = self.get(sid)["research"]
            if current["phase"] in {"paused", "cancelled"} or current["revision"] != research["revision"]:
                return
            if active:
                self.save_section(active, status="waiting_user", resume_status=active["status"], error=str(exc))
            self.save(sid, research["revision"], phase="waiting_user", resume_phase=research["phase"], error=str(exc))
            self.service.reviews.save(sid, execution_status="waiting_user", error=str(exc))

    def control(self, sid, action):
        session = self.get(sid); research = session["research"]
        if action == "resume":
            return self.retry(sid)
        if action not in {"pause", "cancel"}:
            raise ValueError("INVALID_RESEARCH_CONTROL")
        state = "paused" if action == "pause" else "cancelled"
        self.save(sid, research["revision"], phase=state, resume_phase=research["phase"])
        self.service.reviews.save(sid, execution_status=state)
        self.service.scheduler.cancel_work('review',sid)
        for bid in research["batch_ids"]:
            if self.service.batch(bid)["status"] in {"queued", "running"}:
                # The survey is cancelled, while owned child checkpoints remain
                # resumable. Never cancel unrelated library work.
                self.service.control(bid, "pause")
                if action == "cancel" and self.service.scheduler.active_batch_id == bid:
                    self.service.scheduler.cancel_work('batch',bid)
        return self.service.reviews.get(sid)

    def write(self, sid, plan_hash):
        with self.service.lock:
            session = self.get(sid); research = session["research"]
            if research["phase"] != "evidence_review" or not research.get("bound_project"):
                raise ValueError("BOUND_PLAN_REQUIRED: 先完成证据与论证计划核对")
            from .research_count import require_minimum
            require_minimum(self, session)
            for section in self.sections(session):
                for key in section["evidence_cache_keys"]:
                    self.evidence.load(key)
            project = self.service.lab.review.get(research["bound_project"])
            from review_writing.paper_count import require_paper_count
            plan = self.service.lab.review._data(project, 'plan')
            require_paper_count([s for p in plan['paragraphs'] for s in p['sentences']],
                self.service.lab.review._data(project, 'evidence')['records'],
                {**session['contract'], 'min_papers': session['target_papers']},
                self.service.lab.review._data(project, 'corpus'))
            self.service.lab.review.decide(project["id"], "plan", plan_hash, "confirmed", confirmed_by="user",
                    decision_id="reader-evidence-confirm:"+digest([sid, research["revision"], plan_hash]),
                    notes="用户核对章节选文、缺口和绑定论证计划后确认生成综述", collect_evidence=False)
            self.save(sid, research["revision"], phase="writing", error=None)
            self.service.reviews.save(sid, execution_status="queued", error=None)
        self.service.scheduler.wake()
        return self.service.reviews.get(sid)

    def public(self, session):
        from .section_work import current_coverage
        from .research_count import minimum_check, selected_paper_ids
        research = deepcopy(session["research"])
        research.pop("profile_snapshot", None)
        research.pop("evidence_sources", None)
        research.pop("history", None)
        research["outline_hash"] = digest(research["outline"]) if research.get("outline") else None
        sections = self.sections(session)
        identity_cache = {}
        by_node = {s["node_id"]: s for s in sections}
        tree = []
        nodes = (research.get("outline") or {}).get("nodes", [])
        for index, node in enumerate(nodes):
            ids = [node["id"]]
            for child in nodes[index+1:]:
                if child["level"] <= node["level"]:
                    break
                ids.append(child["id"])
            group = [by_node[nid] for nid in ids if nid in by_node]
            coverage = [item for s in group for item in current_coverage(s)]
            tree.append({"node_id": node["id"], "level": node["level"], "title": node["title"],
                         "papers": len(selected_paper_ids(self, group, identity_cache)),
                         "needs": len(coverage), "supported": sum(c["status"] == "supported" for c in coverage)})
        research["coverage_tree"] = tree
        research['paper_count_check'] = minimum_check(self, session, sections, identity_cache)
        research["selected_reading_count"] = research['paper_count_check']['selected']
        research["priority_reading_count"] = len(research.get("priority_reading_ids", []))
        research["target_papers"] = session["target_papers"]
        research["target_gap"] = max(0, session["target_papers"]-research["selected_reading_count"])
        research["updated_at"] = max([session["updated_at"], *[s.get("updated_at", "") for s in sections]])
        research["sections"] = [{k: s.get(k) for k in ("id", "node_id", "status", "collect_cursor", "screened_count", "screen_total", "coverage", "selected", "error", "download_warnings", "source_log", "updated_at")} |
                                {"coverage": current_coverage(s), "candidate_count": len(s.get("matches", [])), "decisions_count": len(s.get("decisions", []))} for s in sections]
        return research

    def materials(self, sid, node_id):
        session = self.get(sid)
        section = self.store.get("reader_sections", session["research"]["sections"][node_id])
        records, papers = [], []
        for key in section["evidence_cache_keys"]:
            item = self.evidence.load(key)
            records.extend(item["records"])
            papers.append({"reading_id": item["reading_id"], "paper": item["snapshot"]["metadata"]})
        from .review_sources import evidence_table
        return {"section": section, "papers": papers, "evidence": records,
                "evidence_table":evidence_table(section,papers,records)}

    def progress(self, session):
        research = session["research"]; sections = self.sections(session)
        phase = research["phase"]
        started = research.get("started_at") or research.get("confirmed_at") or session["created_at"]
        elapsed = max(0, int((datetime.now(timezone.utc)-datetime.fromisoformat(started)).total_seconds()))
        done = sum(s["status"] == "ready" for s in sections)
        labels = {"outline_generating": "正在生成目录与章节证据需求。", "outline_review": "请修改并确认目录，再启动按章节检索。",
                  "searching": f"按章节检索和核对证据：{done}/{len(sections)} 节完成。",
                  "supplementing": f"正在自动补充文献：第 {research['round']}/{research['max_rounds']} 轮。",
                  "binding": "正在将已确认目录与筛选证据绑定为论证计划。", "evidence_review": "材料与论证计划已准备，请核对证据后生成正文。",
                  "waiting_user": "已有进度已保存，部分任务需要处理后继续。", "paused": "任务已暂停，可继续。", "cancelled": "任务已取消。"}
        step = 2 if phase.startswith("outline") else 3
        percent = {"outline_generating": 5, "outline_review": 15, "searching": 20+int(25*done/max(1,len(sections))),
                   "supplementing": 45, "binding": 65, "evidence_review": 70}.get(phase, 20)
        partition=session.get('partition_progress') or {}
        if phase=='binding' and partition.get('stage')=='plan':
            labels['binding']=f"正在分批生成论证计划：{partition['completed']}/{partition['total']} 批已校验保存。"
            if partition.get('repairing'): labels['binding']+=' 当前批次正在按校验结果修订。'
            percent=65+int(5*partition['completed']/max(1,partition['total']))
        return {"phase": phase, "step": step, "percent": percent, "message": labels.get(phase, phase),
                "active": phase in {"outline_generating", "searching", "supplementing", "binding"}, "error": research.get("error"),
                "sections_completed": done, "sections_total": len(sections), "evidence_completed": sum(s.get("collect_cursor",0) for s in sections),
                "evidence_total": sum(len(s.get("matches",[])) for s in sections), "elapsed_seconds": elapsed,
                "updated_at": max([session["updated_at"], *[s.get("updated_at", "") for s in sections]])}
