"""Topic sessions compose existing review APIs; they do not implement writing."""
from __future__ import annotations

import uuid
import hashlib
import json
import copy
from pathlib import Path

from litgraph.store import now


APPROVAL_EXECUTION_STATES = {
    "awaiting_contract_approval": "awaiting_contract",
    "awaiting_plan_approval": "awaiting_plan",
    "awaiting_judgment_approval": "awaiting_judgment",
}
BLOCKED_EXECUTION_STATES = {"paused", "cancelled", "waiting_user", "failed"}


class ReviewWorkflow:
    def __init__(self, service):
        self.service = service
        from .selection_evidence import SelectionEvidence
        self.evidence = SelectionEvidence(service)

    def list(self):
        return [self._execution_state(session, self.service.lab.review.get(session["project_id"]))
                if session.get("project_id") else session
                for session in self.service.lab.store.list("reader_reviews")]

    def local_only(self,session):
        if session.get('source_policy')=='local_only':return True
        return bool(session.get('project_id') and self.service.lab.review.get(session['project_id']).get('source_policy')=='local_only')

    @staticmethod
    def _execution_state(session, project):
        """Project milestones supersede queue labels; explicit stops stay durable."""
        current = session.get("execution_status")
        if session.get("research") and session["research"]["phase"] != "writing":
            return session
        if current in BLOCKED_EXECUTION_STATES:
            return session
        if project['status']=='needs_attention':
            return {**session,'execution_status':'waiting_user','error':project.get('error') or session.get('error')}
        state = "completed" if project["status"] == "completed" else APPROVAL_EXECUTION_STATES.get(project["status"])
        if state is None and current in {"completed", *APPROVAL_EXECUTION_STATES.values()}:
            state = "queued"
        return {**session, "execution_status": state, "error": None} if state is not None else session

    def sync_execution(self, session_id, project=None):
        """Persist milestones for polling/restart without acquiring model tasks."""
        with self.service.lock:
            session = self.service.lab.store.get("reader_reviews", session_id)
            if not session.get("project_id"):
                return session
            project = project or self.service.lab.review.get(session["project_id"])
            aligned = self._execution_state(session, project)
            if any(aligned.get(key) != session.get(key) for key in ("execution_status", "error")):
                return self.save(session_id, execution_status=aligned["execution_status"], error=aligned.get("error"))
            return session

    def get(self, session_id):
        from .progress import review_progress
        session = self.service.lab.store.get("reader_reviews", session_id)
        if session.get("project_id"):
            project = self.service.lab.review.get(session["project_id"])
            session = {**self._execution_state(session, project), "project": project,
                       "artifacts": self.service.lab.review.artifacts(session["project_id"])}
            if project.get('source_policy'):session['source_policy']=project['source_policy']
            from .relevance import audit_corpus
            artifacts = session["artifacts"]["artifacts"]
            if not session.get("research"):
                session["relevance_audit"] = audit_corpus(session["topic"], artifacts["corpus"], artifacts.get("evidence", {}).get("records", []))
            if not project["heads"].get("plan") and project["status"] in {"needs_evidence", "awaiting_plan"}:
                current = self._evidence_progress(session, project)
                partial = session.get("evidence_progress") or {}
                if partial.get("version") == project["version"]:
                    current["completed"] = max(current["completed"], partial.get("completed", 0))
                session["evidence_progress"] = current
            task = self.service.lab.review.task(project["task_id"]) if project.get("task_id") else None
            session["progress"] = review_progress(session, project, session["artifacts"]["artifacts"], task)
        else:
            session["progress"] = review_progress(session)
        if session.get("research"):
            if session["research"]["phase"] != "writing":
                session["progress"] = self.service.research.progress(session)
            session["research"] = self.service.research.public(session)
        from .review_quality_progress import describe
        session['quality_progress']=describe(self.service,session)
        return session

    def save(self, session_id, **changes):
        with self.service.lock:
            session = self.service.lab.store.get("reader_reviews", session_id)
            session.update(changes, updated_at=now())
            return self.service.lab.store.put("reader_reviews", session)

    def progress(self, session_id):
        from .progress import review_progress
        session = self.service.lab.store.get("reader_reviews", session_id)
        from .review_quality_progress import describe
        quality_progress=describe(self.service,session)
        if session.get("research") and session["research"]["phase"] != "writing":
            progress = self.service.research.progress(session)
            return {"id": session_id, "progress": progress, "quality_progress":quality_progress, "status": session["research"]["phase"],
                    "execution_status": session["execution_status"], "version": session["research"]["revision"],
                    "updated_at": progress["updated_at"], "research": True,
                    "research_state": {k:v for k,v in self.service.research.public(session).items()
                                       if k in {"phase","revision","updated_at","sections","coverage_tree","round","error","batch_ids",
                                                "selected_reading_count","priority_reading_count","target_papers","target_gap","paper_count_check","download_ledger"}}}
        project, task, artifacts = None, None, {}
        if session.get("project_id"):
            review = self.service.lab.review
            project = review.get(session["project_id"])
            session = self._execution_state(session, project)
            if "plan" not in project["heads"] and project["status"] in {"needs_evidence", "awaiting_plan"}:
                evidence = self._evidence_progress(session, project)
                partial = session.get("evidence_progress") or {}
                if partial.get("version") == project["version"]:
                    evidence["completed"] = max(evidence["completed"], partial.get("completed", 0))
                session["evidence_progress"] = evidence
            for kind in ("plan", "draft", "draft_progress"):
                if kind in project["heads"]:
                    artifacts[kind] = review._data(project, kind)
            if project.get("task_id"):
                task = review.task(project["task_id"])
        return {"id": session_id, "progress": review_progress(session, project, artifacts, task), "quality_progress":quality_progress,
                "version": (project or {}).get("version"), "status": (project or {}).get("status"),
                "execution_status": session.get("execution_status"),
                "material_counts": [len(session.get(key, [])) for key in ("candidates", "batches", "reading_ids")],
                "updated_at": (project or {}).get("updated_at", session["updated_at"])}

    def _evidence_progress(self, session, project):
        return self.evidence.progress(session, project)

    def prepare(self, topic, target_papers=10, scope_in=None, scope_out=None, language="zh", min_chars=1500,
                max_chars=2000, auto_download=False):
        auto_download = False
        defaults = self.service.profiles.get()["profile"]["defaults"]
        result = self.service.search(topic, limit=min(target_papers, 200))
        session = {"id": "readersurvey_" + uuid.uuid4().hex[:20], "topic": topic,
                   "reading_ids": [row["reading_id"] for row in result["results"] if row.get("relevance", {}).get("recommended", True)], "results": result["results"],
                   "screened_out": result.get("screened_out", []),
                   "target_papers": target_papers, "contract": {"question": topic,
                   "scope_in": scope_in or [topic], "scope_out": scope_out or [], "language": language,
                   "target_min_chars": min_chars, "target_max_chars": max_chars, "max_auto_revisions": 2, 'min_papers': target_papers},
                   "auto_download": auto_download, "source_policy":"existing", "rounds": 0,
                   "max_replenish_rounds": defaults.get("max_replenish_rounds", 2),
                   "max_downloads": defaults.get("max_downloads", 10), "batches": [], "candidates": [],
                   "warnings": [], "project_id": None, "execution_status": "prepared",
                   "created_at": now(), "updated_at": now()}
        self.service.lab.store.put("reader_reviews", session)
        if len(session["reading_ids"]) < target_papers:
            self.replenish(session["id"])
        return self.get(session["id"])

    def replenish(self, session_id):
        session = self.get(session_id)
        if "evidence_sources" in (session.get("research") or {}):
            return self.service.research.retry(session_id,extra_rounds=1,retry_downloads=False)
        if session.get("source_policy") == "existing":
            if session["rounds"]>=session["max_replenish_rounds"]:return session
            gaps=session.get("artifacts",{}).get("artifacts",{}).get("evidence",{}).get("gaps",[])
            query=(gaps[-1].get("question") if gaps else None) or session["topic"]
            result = self.service.search(query,limit=min(200,max(20,session["target_papers"]*2)))
            candidates=[{**(r.get("paper") or self.service.lab.paper(r["paper_id"])),"paper_id":r["paper_id"],
                         "reading_id":r["reading_id"],"source":"existing"} for r in result["results"]]
            return self.save(session_id,results=result["results"],candidates=candidates,rounds=session["rounds"]+1,
                             warnings=["已检索现有阅读包，缺少的资料保留为缺口。"])
        if session.get('source_policy')=='local_only':raise ValueError('LOCAL_ONLY_SOURCE_POLICY: replenishment disabled')
        if session["rounds"] >= session["max_replenish_rounds"]:
            return self.save(session_id, warnings=[*session["warnings"], "已达到本次自动补检轮数，保留现有候选。"])
        query = session["topic"]
        if session.get("artifacts"):
            gaps = session["artifacts"]["artifacts"].get("evidence", {}).get("gaps", [])
            if gaps:
                gap = gaps[0]
                query = gap.get("question") or gap.get("description") or query
        found = self.service.candidates(query, limit=20)
        known = {row["paper_id"]: row for row in session["candidates"]}
        for row in found["candidates"]:
            known[row["paper_id"]] = row
        saved = self.save(session_id, candidates=list(known.values()), rounds=session["rounds"] + 1,
                          warnings=list(dict.fromkeys(session["warnings"] + found["warnings"])))
        if session["auto_download"]:
            already = {self.service.lab.canonical_paper_id(self.service.lab.reading.get(rid)["paper_id"]) for rid in session["reading_ids"]}
            ids = [row["paper_id"] for row in found["candidates"] if row["paper_id"] not in already
                   and row.get("relevance", {}).get("recommended", True)][:session["max_downloads"]]
            if ids:
                batch = self.service.download(ids, process=True, session_id=session_id)
                saved = self.save(session_id, batches=[*saved["batches"], batch["id"]])
        return saved

    def start(self, session_id, reading_ids):
        session = self.get(session_id)
        if session.get("project_id"):
            return session
        if not reading_ids:
            raise ValueError("READY_EVIDENCE_REQUIRED: 请先选择至少一篇已处理文献")
        # The start endpoint is called by the explicit '确认范围并开始' UI action.
        contract = {**session['contract'], 'min_papers': session['target_papers']}
        project = self.service.lab.review.create_legacy(contract, list(dict.fromkeys(reading_ids)),
                                                  profile_snapshot=self.service.profiles.get())
        project_id = project["id"]
        saved = self.save(session_id, project_id=project_id, reading_ids=reading_ids, contract=contract, execution_status="queued",
                          execution_started_at=now(), evidence_progress={"completed": 0, "total": len(reading_ids), "version": project["version"]})
        artifacts = self.service.lab.review.artifacts(project_id)
        self.service.lab.review.decide(project_id, "contract", artifacts["hashes"]["contract"], "confirmed",
                                      notes="用户确认研究范围并开始（阅读器操作或已授权调用）", decision_id="reader-contract:" + session_id,
                                      collect_evidence=False)
        self.service.scheduler.wake()
        return self.get(saved["id"])

    def include_ready(self, session_id, reading_ids):
        session = self.get(session_id)
        if self.local_only(session) and not set(reading_ids)<=set(session['reading_ids']):
            raise ValueError('LOCAL_ONLY_FROZEN_CORPUS: cannot silently add reading versions')
        valid = [rid for rid in reading_ids if self.service.lab.reading.get(rid)["status"] == "ready"]
        combined = list(dict.fromkeys(session["reading_ids"] + valid))
        # Latest ready version wins for a given canonical paper in a survey.
        latest = {}
        for rid in combined:
            latest[self.service.lab.canonical_paper_id(self.service.lab.reading.get(rid)["paper_id"])] = rid
        combined = list(latest.values())
        if set(combined) == set(session["reading_ids"]):
            return session
        pending = []
        if session.get("project_id"):
            examined = self.evidence.completed_ids(session, session["project"])
            pending = [rid for rid in combined if rid not in examined]
            self.service.lab.review.revise(session["project_id"], reading_ids=combined,
                                          reason="补充所选且已完成处理的文献", revision_id="reader-corpus:" + uuid.uuid4().hex)
        self.save(session_id, reading_ids=combined, pending_evidence_ids=pending, evidence_progress=None,
                  execution_status="queued" if session.get("project_id") else "prepared", error=None)
        self.service.scheduler.wake()
        return self.get(session_id)

    def apply_profile(self, session_id, revision_id, reason):
        if self.service.lab.store.get("reader_reviews", session_id).get("research"):
            return self.service.research.apply_profile(session_id, revision_id, reason)
        session = self.get(session_id)
        if not session.get("project_id"):
            raise ValueError("REVIEW_PROJECT_REQUIRED")
        self.service.lab.review.apply_profile(session["project_id"], profile_snapshot=self.service.profiles.get(),
                                             revision_id=revision_id, reason=reason)
        self.save(session_id, execution_status="queued", error=None)
        self.service.scheduler.wake()
        return self.get(session_id)

    def select_materials(self, session_id, reading_ids, version, revision_id):
        session = self.get(session_id)
        if not session.get("project_id") or session["project"]["version"] != version:
            raise ValueError("STALE_MATERIALS: 文献版本已变化，请刷新后选择")
        chosen = list(dict.fromkeys(reading_ids))
        if not chosen or any(self.service.lab.reading.get(rid)["status"] != "ready" for rid in chosen):
            raise ValueError("READY_EVIDENCE_REQUIRED: 请选择已完成的文献")
        if set(chosen) != set(session["reading_ids"]):
            completed = self.evidence.completed_ids(session, session["project"])
            self.service.lab.review.revise(session["project_id"], reading_ids=chosen, revision_id=revision_id,
                                          reason="用户核对相关性后更新综述选文，复用保留文献的已存证据")
            self.save(session_id, reading_ids=chosen, pending_evidence_ids=[rid for rid in chosen if rid not in completed],
                      selection_evidence=None, evidence_progress=None, execution_status="queued", error=None)
            self.service.scheduler.wake()
        return self.get(session_id)

    def edit_outline(self, session_id, paragraphs=None, plan_hash=None, revision_id=None, outline=None):
        session = self.get(session_id)
        if not session.get("project_id") or session.get("artifacts", {}).get("hashes", {}).get("plan") != plan_hash:
            raise ValueError("STALE_OUTLINE: 大纲版本已变化，请刷新后编辑")
        plan = copy.deepcopy(session["artifacts"]["artifacts"]["plan"])
        original = {p["id"]: p for p in plan["paragraphs"]}
        if outline is not None:
            from review_writing.schemas import OutlineNode
            from review_writing.outline import validate_outline
            plan["outline"] = [OutlineNode.model_validate(node).model_dump() for node in outline]
            ids = [pid for node in plan["outline"] for pid in node["paragraph_ids"]]
            if len(ids) != len(original) or set(ids) != set(original):
                raise ValueError("INVALID_OUTLINE: 每个证据段落应关联一次；增加论述内容请使用修改意见重新生成")
            plan["paragraphs"] = [original[pid] for pid in ids]
            validate_outline(plan)
        else:
            if not paragraphs or len(paragraphs) != len(original) or {p["id"] for p in paragraphs} != set(original):
                raise ValueError("INVALID_OUTLINE: 编辑应保留已绑定证据的段落；增删结构请使用修改意见重新生成")
            plan["paragraphs"] = [{**original[p["id"]], "question": p["question"], "intent": p["intent"]} for p in paragraphs]
            if plan.get("outline"):
                raise ValueError("INVALID_OUTLINE: 多级目录请使用目录编辑器保存")
        self.service.lab.review.revise(session["project_id"], plan=plan, revision_id=revision_id, reason="用户修改大纲标题、论述目的或段落顺序")
        self.save(session_id, execution_status="queued", error=None)
        self.service.scheduler.wake()
        return self.get(session_id)

    def regenerate_outline(self, session_id, instructions, plan_hash, revision_id):
        session = self.get(session_id)
        if not session.get("project_id") or session.get("artifacts", {}).get("hashes", {}).get("plan") != plan_hash:
            raise ValueError("STALE_OUTLINE: 大纲版本已变化，请刷新后编辑")
        snapshot = copy.deepcopy(session["artifacts"]["artifacts"]["profile"])
        snapshot.pop("hash", None)
        snapshot["profile"]["review"]["plan"] += "\n本次用户大纲修改意见（优先于此前修改意见，保留研究范围和证据绑定）：\n" + instructions
        self.service.lab.review.apply_profile(session["project_id"], profile_snapshot=snapshot, revision_id=revision_id, reason="按用户修改意见重新生成大纲")
        self.save(session_id, execution_status="queued", error=None, execution_started_at=now())
        self.service.scheduler.wake()
        return self.get(session_id)

    def check_gaps(self, session_id):
        session = self.get(session_id)
        if session.get('source_policy')=='local_only':return
        if session["rounds"] >= session["max_replenish_rounds"]:
            return
        gaps = session.get("artifacts", {}).get("artifacts", {}).get("evidence", {}).get("gaps", [])
        if not gaps:
            return
        stamp = hashlib.sha256(json.dumps(gaps, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        if session.get("gap_search_hash") == stamp:
            return
        self.save(session_id, gap_search_hash=stamp)
        try:
            self.replenish(session_id)
        except Exception as exc:
            self.save(session_id, warnings=[*session["warnings"], "缺口补检未完成：" + str(exc)])

    def amend_plan(self,session_id,request_id,reason):
        from review_writing.store import digest
        session=self.service.lab.store.get('reader_reviews',session_id)
        if session.get('execution_status') in {'paused','cancelled'}:raise ValueError('USER_STOPPED_REVIEW')
        project=self.service.lab.review.prepare_plan_amendment(session['project_id'],request_id,reason)
        if project['status'] not in {'awaiting_plan','awaiting_plan_approval'}:return self.get(session_id)
        with self.service.lock:
            current=self.service.lab.store.get('reader_reviews',session_id)
            if current.get('execution_status') in {'paused','cancelled'}:raise ValueError('USER_STOPPED_REVIEW')
            context=self.service.lab.review._data(project,'research_context')
            if current.get('research'):
                self.service.research.save(session_id,current['research']['revision'],
                    phase='evidence_review' if project['status']=='awaiting_plan_approval' else 'binding',
                    bound_project=project['id'],binding_context=context,binding_started=True,
                    binding_marker='research-amendment:'+digest([session_id,request_id]),error=None,resume_phase=None)
            self.save(session_id,execution_status='awaiting_plan' if project['status']=='awaiting_plan_approval' else 'queued',
                error=None,partition_progress=None)
        self.service.scheduler.wake()
        return self.get(session_id)

    def repair_proposal(self,session_id,request_id,base_version,plan_hash,draft_hash):
        session=self.service.lab.store.get('reader_reviews',session_id)
        if session.get('execution_status') in {'paused','cancelled'}:raise ValueError('USER_STOPPED_REVIEW')
        if not session.get('project_id'):raise ValueError('REVIEW_PROJECT_REQUIRED')
        project=self.service.lab.review.prepare_repair_proposal(session['project_id'],request_id,base_version,plan_hash,draft_hash)
        with self.service.lock:
            current=self.service.lab.store.get('reader_reviews',session_id)
            self.save(session_id,source_policy='local_only',auto_download=False)
            if current.get('execution_status') in {'paused','cancelled'}:return self.get(session_id)
            if project['status'] in {'awaiting_plan','awaiting_plan_approval'}:
                if current.get('research'):
                    self.service.research.save(session_id,current['research']['revision'],
                        phase='evidence_review' if project['status']=='awaiting_plan_approval' else 'binding',
                        bound_project=project['id'],binding_started=True,
                        binding_context=self.service.lab.review._data(project,'research_context'),
                        binding_marker='local-repair:'+request_id,error=None,resume_phase=None)
                self.save(session_id,execution_status='awaiting_plan' if project['status']=='awaiting_plan_approval' else 'queued',
                          error=None,partition_progress=None)
        self.service.scheduler.wake()
        return self.get(session_id)

    def local_source_image(self,session_id,image_id):
        session=self.service.lab.store.get('reader_reviews',session_id)
        project=self.service.lab.review.get(session['project_id'])
        report=self.service.lab.review._data(project,'local_source_rechecks',{})
        image=next((x for x in report.get('images',[]) if x['image_id']==image_id),None)
        if image is None:raise ValueError('LOCAL_IMAGE_NOT_FOUND')
        path=Path(image['path']).resolve()
        if not path.is_relative_to(self.service.root.resolve()) or not path.is_file():raise ValueError('LOCAL_IMAGE_PATH_INVALID')
        if hashlib.sha256(path.read_bytes()).hexdigest()!=image['sha256']:raise ValueError('LOCAL_IMAGE_HASH_MISMATCH')
        return path

    def resume(self, session_id):
        raw = self.service.lab.store.get("reader_reviews", session_id)
        if raw.get("research") and raw["research"]["phase"] != "writing":
            return self.service.research.retry(session_id,retry_downloads=not self.local_only(raw))
        session = self.get(session_id)
        if session.get("project_id"):
            project = self.service.lab.review.get(session["project_id"])
            if project.get("task_id"):
                self.service.scheduler.recover_task(self.service.lab.review, project["task_id"])
                self.service.lab.review.resume(project["task_id"])
        self.save(session_id, execution_status="queued", error=None)
        self.service.scheduler.wake()
        return self.get(session_id)

    def export(self, session_id):
        session = self.get(session_id)
        if not session.get("project_id"):
            raise ValueError("REVIEW_PROJECT_REQUIRED")
        result = self.service.lab.review.export(session["project_id"])
        export_id = "readerexport_" + uuid.uuid4().hex[:20]
        files = []
        allowed = (self.service.root / "review_runs").resolve()
        paths = {}
        for label, value in result["paths"].items():
            path = Path(value).resolve()
            if not path.is_relative_to(allowed) or not path.is_file():
                raise ValueError("INVALID_EXPORT_PATH")
            paths[path.name] = str(path)
            files.append({"name": path.name, "label": label, "url": "/api/v1/reader/exports/" + export_id + "/" + path.name})
        self.service.lab.store.put("reader_exports", {"id": export_id, "paths": paths, "created_at": now()})
        return {"files": files, "status": result["status"], "version": result["version"]}

