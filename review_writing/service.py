"""Durable, versioned Python state machine for evidence-constrained writing."""
from __future__ import annotations

import copy
import os
import time
import uuid

from .store import ReviewStore, digest, identifier, now


ACTIVE = {"awaiting_generation", "leased", "needs_attention"}
INPUTS = {
    "plan": ("contract", "corpus", "evidence", "templates", "profile", "research_context", "base_plan", "base_draft", "plan_amendment_request", "repair_proposal_request", "quality_policy", "local_source_rechecks"),
    "draft": ("contract", "corpus", "evidence", "templates", "plan", "draft_progress", "profile", "quality_policy", "local_source_rechecks"),
    "audit": ("contract", "corpus", "evidence", "plan", "draft", "profile", "quality_policy", "local_source_rechecks", "repair_proposal_request", "base_plan", "base_draft"),
    "repair": ("contract", "corpus", "evidence", "plan", "draft", "audit", "profile", "quality_policy", "local_source_rechecks", "review_issues"),
}
RISK_WORDS = ("证明", "因此", "导致", "首次", "普遍", "优于", "尚无", "无人", "因果")
OPTIONAL_INPUTS = {'profile','research_context','base_plan','base_draft','plan_amendment_request','repair_proposal_request','quality_policy','local_source_rechecks','review_issues'}


class ReviewService:
    def __init__(self, lab, gateway=None):
        from .library import LibraryGateway
        self.lab = lab
        self.store = ReviewStore(lab.root)
        self.gateway = gateway or LibraryGateway(lab)
        from pathlib import Path
        import hashlib
        package=Path(__file__).resolve().parent
        files=['service.py','validation.py','quality.py','quality_flow.py','quality_export.py','prior_findings.py','repair_proposal.py','local_sources.py',
               'quantities.py','source_selectors.py','quality_profile.py','schemas.py','library.py','context.py','generation.py','budgets.py','outline.py','exporting.py']
        self.runtime_source_hashes={str(package/name):hashlib.sha256((package/name).read_bytes()).hexdigest() for name in files}

    def list(self):
        projects = self.store.list("projects")
        if hasattr(type(self.lab), "reader"):
            fields = ("id","question","depth","phase","execution_status","revision","updated_at","error")
            return self.lab.store.project("dualrag_review", fields) + projects
        return projects

    def get(self, project_id):
        if project_id.startswith("dualrag_review_"):
            return self.lab.reader.dual_review.view(project_id)
        return self.store.get("projects", project_id)

    def tasks(self, project_id=None, status=None):
        return [t for t in self.store.list("tasks") if (project_id is None or t["project_id"] == project_id)
                and (status is None or t["status"] == status)]

    def task(self, task_id):
        return self.store.get("tasks", task_id)

    def _save(self, db, project):
        project["updated_at"] = now()
        self.store.write(db, "projects", project)
        self.store.write(db, "versions", {**project, "project_id": project["id"],
                                         "id": project["id"] + ":" + str(project["version"])})
        return project

    def _version(self, project_id, version=None):
        project = self.get(project_id)
        if version is None or version == project["version"]:
            return project
        if type(version) is not int or version < 1:
            raise ValueError("INVALID_VERSION: version must be a positive integer")
        record = self.store.get("versions", project_id + ":" + str(version))
        record["id"] = project_id
        return record

    def artifacts(self, project_id, version=None):
        if project_id.startswith("dualrag_review_"):
            if version is not None:
                raise ValueError("新版综述只支持读取当前交付版本。")
            return self.get(project_id)
        project = self._version(project_id, version)
        result = {name: self.store.load(ref) for name, ref in project["heads"].items()}
        return {"project_id": project_id, "version": project["version"], "status": project["status"],
                "hashes": {name: ref["sha256"] for name, ref in project["heads"].items()},
                "artifacts": result, "decisions": self._decisions(project),
                "history": project.get("artifact_history", []),
                "identity_map": self._identity_map(project)}

    def _identity_map(self, project):
        return [{"reading_id": r["reading_id"], "snapshot_paper_id": r["paper_id"],
                 "current_paper_id": self.lab.canonical_paper_id(r["paper_id"])}
                for r in self._data(project, "corpus")["readings"]]

    def _data(self, project, name, default=None):
        ref = project["heads"].get(name)
        return self.store.load(ref) if ref else default

    def _put(self, project, name, value):
        project["heads"][name] = self.store.artifact(project["id"], project["version"], name, value)
        reference = {"version": project["version"], **project["heads"][name]}
        history = project.setdefault("artifact_history", [])
        if reference not in history:
            history.append(reference)

    def _decisions(self, project):
        return [d for d in self.store.list("decisions") if d["project_id"] == project["id"]
                and d["version"] <= project["version"]]

    def _confirmed(self, db, project, kind, artifact_hash):
        decisions = [d for d in self.store.rows(db, "decisions") if d["project_id"] == project["id"]
                     and d["kind"] == kind and d["artifact_hash"] == artifact_hash
                     and d["version"] <= project["version"]
                     and d.get("approval_context") == self._approval_context(project, kind)]
        return bool(decisions and decisions[-1]["verdict"] == "confirmed")

    def _approval_context(self, project, kind):
        names = ("contract",) if kind == "contract" else (
            ("contract", "corpus", "evidence", "templates", "plan") if kind == "plan" else
            ("contract", "corpus", "evidence", "templates", "plan", "draft", "audit"))
        if kind != "contract" and "profile" in project["heads"]:
            names = (*names, "profile")
        if kind != "contract" and "research_context" in project["heads"]:
            names = (*names, "research_context")
        if kind!='contract' and 'quality_policy' in project['heads']:names=(*names,'quality_policy')
        return digest({name: project["heads"].get(name, {}).get("sha256") for name in names})

    def _inputs(self, project, stage):
        return digest({name: project["heads"].get(name, {}).get("sha256") for name in INPUTS[stage]
                       if name not in OPTIONAL_INPUTS or name in project["heads"]})

    def _new_task(self, db, project, stage):
        fingerprint = self._inputs(project, stage)
        existing = next((t for t in self.store.rows(db, "tasks") if t["project_id"] == project["id"]
                         and t["version"] == project["version"] and t["stage"] == stage
                         and t["input_hash"] == fingerprint and t["status"] in ACTIVE), None)
        if existing:
            return existing
        task = {"id": identifier("reviewtask"), "project_id": project["id"], "version": project["version"],
                "stage": stage, "status": "awaiting_generation", "revision": 0, "lease": None,
                "input_hash": fingerprint, "error": None, "created_at": now(), "updated_at": now()}
        task["input_refs"] = {name: copy.deepcopy(project["heads"].get(name)) for name in INPUTS[stage]
                              if name not in OPTIONAL_INPUTS or name in project["heads"]}
        task["profile_hash"] = project.get("profile_hash")
        if stage == "draft":
            completed = {s["id"] for s in self._data(project, "draft_progress", {"sentences": []})["sentences"]}
            paragraph = next((p for p in self._data(project, "plan")["paragraphs"]
                              if any(s["id"] not in completed for s in p["sentences"])), None)
            if paragraph is None:
                raise ValueError("DRAFT_ALREADY_ASSEMBLED: every paragraph has been submitted")
            task["paragraph_id"] = paragraph["id"]
        self.store.write(db, "tasks", task)
        project["task_id"] = task["id"]
        project["status"] = "awaiting_" + stage
        return task

    def _ensure_plan(self, db, project):
        if not self._confirmed(db, project, "contract", project["heads"]["contract"]["sha256"]):
            project["status"] = "awaiting_contract_approval"
        elif not self._data(project, "evidence", {}).get("records"):
            project["status"] = "needs_evidence"
        elif "plan" not in project["heads"]:
            self._new_task(db, project, "plan")

    def automatic_evidence_progress(self, project):
        readings = self._data(project, "corpus")["readings"]
        stamp = digest([project["heads"]["contract"]["sha256"], project["heads"]["corpus"]["sha256"]])
        completed = 0
        seen = False
        with self.store.tx() as db:
            for offset in range(0, len(readings), 10):
                key = "evidence_" + digest([project["id"], f"auto-local:{stamp}:{offset}"])
                row = db.execute("SELECT json_extract(data,'$.status') FROM records WHERE kind='requests' AND id=?", (key,)).fetchone()
                if row:
                    seen = True
                    if row[0] == "completed":
                        completed += len(readings[offset:offset + 10])
        evidence = self._data(project, "evidence") if not seen else None
        # Explicitly collected evidence is an existing supported API workflow.
        complete = completed == len(readings) or (not seen and bool(evidence["records"] or evidence["queries"]))
        return {"completed": len(readings) if complete else completed, "total": len(readings), "complete": complete}

    def _automatic_evidence(self, project, *, max_batches=None, on_progress=None):
        """A confirmed scope may query the frozen local corpus, never the network."""
        with self.store.tx() as db:
            if not self._confirmed(db, project, "contract", project["heads"]["contract"]["sha256"]):
                return project
        progress = self.automatic_evidence_progress(project)
        if progress["complete"]:
            return project
        question = self._data(project, "contract")["question"]
        readings = self._data(project, "corpus")["readings"]
        stamp = digest([project["heads"]["contract"]["sha256"], project["heads"]["corpus"]["sha256"]])
        batches = 0
        for offset in range(0, len(readings), 10):
            request_id = f"auto-local:{stamp}:{offset}"
            key = "evidence_" + digest([project["id"], request_id])
            with self.store.tx() as db:
                row = db.execute("SELECT json_extract(data,'$.status') FROM records WHERE kind='requests' AND id=?", (key,)).fetchone()
            if row and row[0] == "completed":
                continue
            callback = (lambda count, offset=offset: on_progress(offset + count, len(readings))) if on_progress else None
            self.evidence(project["id"], [{"reading_id": r["reading_id"], "question": question}
                                         for r in readings[offset:offset + 10]], request_id, on_progress=callback)
            batches += 1
            if max_batches is not None and batches >= max_batches:
                break
        return self.get(project["id"])

    def create(self, contract, reading_ids, graph_id=None, allow_multiple_versions=False, profile_snapshot=None, request_id=None):
        if hasattr(type(self.lab),"reader"):
            return self.lab.reader.dual_review.from_contract(contract,reading_ids,graph_id,allow_multiple_versions,request_id)
        return self.create_legacy(contract,reading_ids,graph_id,allow_multiple_versions,profile_snapshot,request_id)

    def create_legacy(self, contract, reading_ids, graph_id=None, allow_multiple_versions=False, profile_snapshot=None, request_id=None):
        from .validation import validate_contract, validate_corpus
        from litreader.profiles import freeze_profile
        profile_snapshot = freeze_profile(profile_snapshot, self.lab.root)
        contract = validate_contract(contract)
        create_hash = digest([contract, reading_ids, graph_id, allow_multiple_versions, profile_snapshot])
        if request_id:
            try:
                receipt = self.store.get("creations", request_id)
                if receipt["hash"] != create_hash:
                    raise ValueError("IDEMPOTENCY_CONFLICT: create request changed")
                return self.get(receipt["project_id"])
            except KeyError:
                pass
        corpus = validate_corpus(self.gateway.snapshot(reading_ids, graph_id, allow_multiple_versions))
        count = len({r['paper_id'] for r in corpus['readings']})
        if count < contract.get('min_papers', 0):
            raise ValueError(f"REVIEW_PAPER_COUNT_BELOW_MINIMUM: 至少须纳入 {contract['min_papers']} 篇不同论文，当前 {count} 篇")
        project = {"id": identifier("review"), "version": 1, "status": "awaiting_contract_approval","reuse_readings_only":True,
                   "graph_id": graph_id, "allow_multiple_versions": allow_multiple_versions, "heads": {},
                   "task_id": None, "repair_count": 0, "error": None, "created_at": now(),
                   "profile_hash": profile_snapshot["hash"], "profile_revision": profile_snapshot["revision"]}
        templates = {value["id"]: value for value in profile_snapshot["profile"]["templates"]}
        for kind, value in {"contract": contract, "corpus": corpus, "templates": templates, "profile": profile_snapshot,
                            "evidence": {"records": [], "queries": [], "gaps": []}}.items():
            self._put(project, kind, value)
        if profile_snapshot['profile'].get('quality'):
            from .quality import policy
            self._put(project,'quality_policy',policy())
            project['source_policy']='local_only'
        with self.store.tx() as db:
            if request_id:
                existing = db.execute("SELECT data FROM records WHERE kind='creations' AND id=?", (request_id,)).fetchone()
                if existing:
                    import json
                    receipt = json.loads(existing[0])
                    if receipt["hash"] != create_hash:
                        raise ValueError("IDEMPOTENCY_CONFLICT")
                    return self.store.read(db,"projects",receipt["project_id"])
            self._save(db, project)
            self.store.event(db, project, "created")
            if request_id:
                self.store.write(db,"creations",{"id":request_id,"hash":create_hash,"project_id":project["id"]})
        return project

    def _fork(self, db, project, reason, invalidate):
        from .source_revision import capture
        previous_sources = capture(self,project) if "plan" in invalidate else None
        for task in self.store.rows(db, "tasks"):
            if task["project_id"] == project["id"] and task["status"] in ACTIVE:
                task.update(status="superseded", lease=None, revision=task["revision"] + 1, updated_at=now())
                self.store.write(db, "tasks", task)
        project["version"] += 1
        if previous_sources:
            self._put(project,"source_revision_base",previous_sources)
        project.update(task_id=None, repair_count=0, error=None)
        for name in invalidate:
            project["heads"].pop(name, None)
        if 'audit' in invalidate:project['heads'].pop('model_audit',None)
        if "plan" in invalidate or "draft" in invalidate:
            project["heads"].pop("draft_progress", None)
        self.store.event(db, project, "revision", reason=reason)

    def evidence(self, project_id, requests=None, request_id=None, *, on_progress=None):
        if project_id.startswith("dualrag_review_"):
            if requests is not None:
                raise ValueError("新版综述在任务中自动收集证据。")
            return self.lab.reader.dual_review.evidence(project_id)
        project = self.get(project_id)
        if requests is None:
            return {"project_id": project_id, "version": project["version"],
                    "evidence_hash": project["heads"]["evidence"]["sha256"],
                    **self._data(project, "evidence")}
        if not isinstance(requests, list) or not requests or len(requests) > 10:
            raise ValueError("INVALID_BATCH: provide 1–10 evidence requests")
        if not request_id or not request_id.strip():
            raise ValueError("REQUEST_ID_REQUIRED: stable request_id is required")
        rid = "evidence_" + digest([project_id, request_id])
        payload_hash = digest(requests)
        base_hash = digest(project["heads"])
        with self.store.tx() as db:
            try:
                receipt = self.store.read(db, "requests", rid)
            except KeyError:
                receipt = None
            if receipt:
                if receipt["payload_hash"] != payload_hash:
                    raise ValueError("IDEMPOTENCY_CONFLICT: request_id cannot change its requests")
                if receipt["status"] == "completed":
                    return receipt["result"]
                if receipt["status"] == "running" and receipt["expires_at"] > time.time():
                    import psutil
                    if psutil.pid_exists(receipt["owner_pid"]):
                        raise ValueError("EVIDENCE_BUSY: request is already running")
            self.store.write(db, "requests", {"id": rid, "project_id": project_id, "payload_hash": payload_hash,
                                              "status": "running", "owner_pid": os.getpid(),
                                              "expires_at": time.time() + 900})
        try:
            if on_progress:
                collected = self.gateway.collect(self._data(project, "corpus"), requests, on_progress=on_progress)
            else:
                collected = self.gateway.collect(self._data(project, "corpus"), requests)
            from .validation import validate_evidence
            existing = self._data(project, "evidence")
            merged = {e["id"]: e for e in existing["records"]}
            for record in collected["records"]:
                if record["id"] in merged and merged[record["id"]] != record:
                    # A rebuilt index yields a distinct retrieval event, not a
                    # replacement for an immutable source-evidence record.
                    if {k: v for k, v in merged[record["id"]].items() if k != "index_fingerprint"} != {
                            k: v for k, v in record.items() if k != "index_fingerprint"}:
                        raise ValueError("EVIDENCE_ID_COLLISION: source evidence changed")
                    continue
                merged[record["id"]] = record
            records = validate_evidence(list(merged.values()), self._data(project, "corpus"))
            gaps = copy.deepcopy(existing["gaps"])
            for gap in collected.get("gaps", []):
                gap = {**gap, "id": gap.get("id") or "gap_" + digest(gap)[:24], "status": "open"}
                if not any(g["id"] == gap["id"] for g in gaps):
                    gaps.append(gap)
            result = {"records": records, "queries": existing["queries"] + collected.get("queries", []), "gaps": gaps}
            with self.store.tx() as db:
                current = self.store.read(db, "projects", project_id)
                if current["version"] != project["version"] or digest(current["heads"]) != base_hash:
                    raise ValueError("STALE_INPUT: project changed during evidence collection")
                if "plan" in current["heads"]:
                    self._fork(db, current, "New evidence collection", ("plan", "draft", "audit"))
                else:
                    for pending in self.store.rows(db, "tasks"):
                        if pending["project_id"] == project_id and pending["status"] in ACTIVE:
                            pending.update(status="superseded", lease=None, revision=pending["revision"] + 1)
                            self.store.write(db, "tasks", pending)
                self._put(current, "evidence", result)
                self._ensure_plan(db, current)
                self._save(db, current)
                response = {"project_id": project_id, "version": current["version"],
                            "evidence_hash": current["heads"]["evidence"]["sha256"], **result}
                self.store.write(db, "requests", {"id": rid, "project_id": project_id, "payload_hash": payload_hash,
                                                  "status": "completed", "result": response})
                self.store.event(db, current, "evidence_collected", request_id=request_id, records=len(records))
            return response
        except Exception as exc:
            with self.store.tx() as db:
                self.store.write(db, "requests", {"id": rid, "project_id": project_id, "payload_hash": payload_hash,
                                                  "status": "failed", "error": str(exc)})
            raise

    def bundle(self, task_id):
        from .generation import instructions, output_schema
        task = self.task(task_id)
        project = self._version(task["project_id"], task["version"])
        data = {name: self.store.load(ref) if ref else None for name, ref in task["input_refs"].items()}
        context = None
        if task["stage"] == "draft":
            from .outline import paragraph_outline
            data["outline_context"] = paragraph_outline(data["plan"], task["paragraph_id"])
            from .context import paragraph_context
            context = paragraph_context(data["plan"], data["evidence"]["records"], data["corpus"], task["paragraph_id"])
            data["plan"], data["corpus"] = context["plan"], context["corpus"]
            data["evidence"] = {"records": context["evidence"]}
            data["templates"] = {p["template_id"]: data["templates"][p["template_id"]]
                                 for p in data["plan"]["paragraphs"]}
            # Previous prose supplies continuity, not extra scientific evidence.
            data["previous_prose"] = [{"id": s["id"], "text": s["text"]} for s in
                                      (data.pop("draft_progress") or {"sentences": []})["sentences"]]
        schema=output_schema(task['stage'])
        if data.get('quality_policy'):
            from .quality import plan_schema,QualityAudit
            if task['stage']=='plan':schema=plan_schema()
            elif task['stage']=='audit':schema=QualityAudit.model_json_schema()
        if task['stage']=='plan' and data.get('plan_amendment_request'):
            schema={'type':'object','$defs':schema.get('$defs',{}),'additionalProperties':False,
                    'properties':{'plan':{k:v for k,v in schema.items() if k!='$defs'},
                                  'notes':{'type':'array','items':{'type':'object','properties':{
                                      'claim_id':{'type':'string'},'issues':{'type':'array','items':{'type':'string'}}},
                                      'required':['claim_id','issues'],'additionalProperties':False}}},'required':['plan','notes']}
        result={"task_id": task_id, "project_id": project["id"], "version": project["version"],
                "stage": task["stage"], "input_hash": task["input_hash"], "revision": task["revision"],
                "instructions": instructions(task["stage"], data.get("profile")), "inputs": data,
                "profile_snapshot": data.get("profile"), "profile_hash": task.get("profile_hash"),
                "output_schema": schema, "paragraph_id": task.get("paragraph_id"),
                "scope": {k: v for k, v in (context or {}).items() if k.startswith("allowed_")},
                "required_judgments": self._risks(project) if "draft" in project["heads"] else [],
                "blocking_findings": project.get("blocking_findings", []),
                "length_check": project.get("length_check")}
        length=result["length_check"] or {}
        if task["stage"]=="repair" and length.get("scope")=="substantive_body_only" and length["chars"]>length["maximum"]:
            from .budgets import compression_caps
            result["compression_caps"]=compression_caps(data["plan"],data["draft"],length["maximum"])
            result["instructions"]+="\n按 compression_caps 对应句子的非空白字符上限精简重复文字，保留必要条件、数值、证据与引文绑定。"
        if data.get('quality_policy'):
            result['source_policy']='local_only'
            result['instructions']+='\nLOCAL_ONLY_SOURCE_POLICY: Use only supplied frozen local files/evidence. No browser, web search, provider lookup, download or external-source tool is allowed. The model service itself remains authorized.'
            if task['stage']=='draft' and data.get('local_source_rechecks'):
                from .local_sources import attach_images
                result=attach_images(result)
        return result

    def claim(self, task_id=None, owner="codex", lease_seconds=1800):
        if not owner.strip() or not 30 <= lease_seconds <= 86400:
            raise ValueError("INVALID_LEASE: owner required; lease_seconds must be 30–86400")
        with self.store.tx() as db:
            candidates = [self.store.read(db, "tasks", task_id)] if task_id else self.store.rows(db, "tasks")
            task = next((t for t in candidates if t["status"] == "awaiting_generation" or
                         (t["status"] == "leased" and t["lease"]["expires_at"] <= time.time())), None)
            if task is None:
                if task_id:
                    raise ValueError("TASK_NOT_AVAILABLE: task is not awaiting generation")
                return {"status": "empty", "task": None}
            project = self.store.read(db, "projects", task["project_id"])
            if task["version"] != project["version"] or task["input_hash"] != self._inputs(project, task["stage"]):
                raise ValueError("STALE_INPUT: task inputs have changed")
            task.update(status="leased", lease={"token": uuid.uuid4().hex, "owner": owner,
                                                 "expires_at": time.time() + lease_seconds}, updated_at=now())
            self.store.write(db, "tasks", task)
        return {"task": task, "bundle": self.bundle(task["id"]), "lease_token": task["lease"]["token"],
                "revision": task["revision"], "input_hash": task["input_hash"]}

    def release(self, task_id, lease_token, reason=""):
        """Return the caller's unsubmitted generation task to its durable queue."""
        with self.store.tx() as db:
            task = self.store.read(db, "tasks", task_id)
            if task["status"] != "leased":
                return task
            if (task.get("lease") or {}).get("token") != lease_token:
                raise ValueError("LEASE_MISMATCH: generation lease belongs to another executor")
            task.update(status="awaiting_generation", lease=None, revision=task["revision"] + 1,
                        error=reason or None, updated_at=now())
            self.store.write(db, "tasks", task)
        return task

    def apply_profile(self, project_id, profile_snapshot=None, revision_id=None, reason=""):
        """Explicitly fork an existing review; global edits never touch old projects."""
        from litreader.profiles import freeze_profile
        if not revision_id or not reason.strip():
            raise ValueError("INVALID_PROFILE_REVISION: revision_id and reason are required")
        snapshot = freeze_profile(profile_snapshot, self.lab.root)
        payload_hash = digest([snapshot, reason])
        rid = "profile_" + digest([project_id, revision_id])
        with self.store.tx() as db:
            try:
                previous = self.store.read(db, "revisions", rid)
            except KeyError:
                previous = None
            if previous:
                if previous["payload_hash"] != payload_hash:
                    raise ValueError("IDEMPOTENCY_CONFLICT: profile revision_id changed its payload")
                return previous["result"]
            project = self.store.read(db, "projects", project_id)
            self._fork(db, project, reason, ("plan", "draft", "audit"))
            self._put(project, "profile", snapshot)
            self._put(project, "templates", {value["id"]: value for value in snapshot["profile"]["templates"]})
            project.update(profile_hash=snapshot["hash"], profile_revision=snapshot["revision"])
            self._ensure_plan(db, project)
            self._save(db, project)
            self.store.write(db, "revisions", {"id": rid, "payload_hash": payload_hash, "result": project})
        return project

    def _risks(self, project):
        if 'quality_policy' in project['heads']:
            issues=self._data(project,'review_issues',{'issues':[]})['issues']
            return [{'sentence_id':x['sentence_id'],'risk_flags':[x['category']]}
                    for x in issues if x.get('status')=='open' and x.get('action')=='human_judgment' and x.get('sentence_id')]
        plan, draft = self._data(project, "plan", {}), self._data(project, "draft", {})
        claims = {c["id"]: c for c in plan.get("claims", [])}
        risks = []
        for paragraph in plan.get("paragraphs", []):
            for sentence in paragraph["sentences"]:
                flags = []
                for cid in sentence["claim_ids"]:
                    claim = claims[cid]
                    flags.extend(claim.get("risk_flags", []))
                    if claim["kind"] == "system_inference":
                        flags.append("system_inference")
                    if claim["kind"] == "author_hypothesis":
                        flags.append("author_hypothesis")
                    if claim["kind"] == "system_synthesis":
                        flags.append("system_synthesis")
                if sentence["function"] == "explain":
                    flags.append("mechanism_explanation")
                if sentence.get("comparison_mode") == "quantitative_ranking":
                    flags.append("quantitative_comparison")
                if any(r["role"] == "counterexample" and r["paragraph_id"] == paragraph["id"] for r in plan["paper_roles"]):
                    flags.append("counterexample_judgment")
                text = next((s["text"] for s in draft.get("sentences", []) if s["id"] == sentence["id"]), "")
                flags.extend("strengthening:" + w for w in RISK_WORDS if w in text)
                if flags:
                    risks.append({"sentence_id": sentence["id"], "risk_flags": sorted(set(flags))})
        for item in self._data(project, "audit", {}).get("sentences", []):
            if item.get("risk_flags") or item["verdict"] == "needs_review":
                risks.append({"sentence_id": item["sentence_id"],
                              "risk_flags": item.get("risk_flags", []) or ["semantic_review_required"]})
        combined = {}
        for r in risks:
            combined.setdefault(r["sentence_id"], set()).update(r["risk_flags"])
        return [{"sentence_id": key, "risk_flags": sorted(value)} for key, value in combined.items()]

    def _finish_audit(self, db, project):
        for kind in ("contract", "plan"):
            if not self._confirmed(db, project, kind, project["heads"][kind]["sha256"]):
                project.update(status="awaiting_" + kind + "_approval", error="APPROVAL_REQUIRED: " + kind)
                return
        if 'quality_policy' in project['heads']:
            from .quality_flow import finish_audit
            return finish_audit(self,db,project)
        audit = self._data(project, "audit")
        unsupported = [a for a in audit["sentences"] if a["verdict"] == "unsupported"]
        contract = self._data(project, "contract")
        draft = self._data(project, "draft")
        count = sum(len("".join(s["text"].split())) for s in draft["sentences"])
        project["length_check"] = {"chars": count, "minimum": contract["target_min_chars"],
                                   "maximum": contract["target_max_chars"]}
        if not contract["target_min_chars"] <= count <= contract["target_max_chars"]:
            unsupported.append({"reason": "DRAFT_LENGTH_OUTSIDE_CONTRACT", "chars": count})
        from .paper_count import paper_count_check
        project['paper_count_check'] = paper_count_check(draft['sentences'], self._data(project, 'evidence')['records'],
                                                       contract, self._data(project, 'corpus'))
        if not project['paper_count_check']['met']:
            unsupported.append({'reason': 'DRAFT_PAPER_COUNT_BELOW_MINIMUM', **project['paper_count_check']})
        if unsupported:
            project["blocking_findings"] = unsupported
            if project["repair_count"] < contract["max_auto_revisions"]:
                self._new_task(db, project, "repair")
            else:
                project.update(status="needs_attention", error="REPAIR_LIMIT: unresolved semantic findings")
            return
        risks = self._risks(project)
        artifact_hash = project["heads"]["draft"]["sha256"]
        decisions = [d for d in self.store.rows(db, "decisions") if d["project_id"] == project["id"]
                     and d["kind"] == "judgment" and d["artifact_hash"] == artifact_hash
                     and d["version"] == project["version"]
                     and d.get("approval_context") == self._approval_context(project, "judgment")]
        judged = {}
        for decision in decisions:
            for item in decision["item_ids"]:
                judged[item] = decision["verdict"]
        pending = [r for r in risks if judged.get(r["sentence_id"]) != "confirmed"]
        project["required_judgments"] = pending
        project.pop("blocking_findings", None)
        project.update(status="awaiting_judgment_approval" if pending else "completed", error=None)

    def submit(self, task_id, lease_token, revision, submission_id, input_hash, result):
        from .validation import validate_plan, validate_draft, validate_audit, deterministic_findings
        if not submission_id or not isinstance(result, dict):
            raise ValueError("INVALID_SUBMISSION: submission_id and result object required")
        receipt_id = "submission_" + digest([task_id, submission_id])
        payload_hash = digest([revision, input_hash, result])
        with self.store.tx() as db:
            try:
                receipt = self.store.read(db, "submissions", receipt_id)
            except KeyError:
                receipt = None
            if receipt:
                if receipt["payload_hash"] != payload_hash:
                    raise ValueError("IDEMPOTENCY_CONFLICT: submission_id was used for another result")
                return receipt["result"]
            task = self.store.read(db, "tasks", task_id)
            lease = task.get("lease") or {}
            if task["status"] != "leased" or lease.get("token") != lease_token or lease.get("expires_at", 0) <= time.time():
                raise ValueError("LEASE_EXPIRED: claim the task again")
            project = self.store.read(db, "projects", task["project_id"])
            if revision != task["revision"] or project["version"] != task["version"]:
                raise ValueError("STALE_REVISION: submission cannot overwrite current work")
            if input_hash != task["input_hash"] or input_hash != self._inputs(project, task["stage"]):
                raise ValueError("STALE_INPUT: evidence or plan fingerprint changed")
            evidence = self._data(project, "evidence")["records"]
            stage = task["stage"]
            if stage == "plan":
                amendment=self._data(project,'plan_amendment_request')
                if amendment:
                    from .amendments import verify_proposal
                    proposal,report=verify_proposal(self,project,result)
                else:proposal=result
                quality='quality_policy' in project['heads']
                if bool(proposal.get('quality_contract_version'))!=quality:raise ValueError('QUALITY_CONTRACT_VERSION_MISMATCH')
                value = validate_plan(proposal, evidence, self._data(project, "corpus"), self._data(project, "contract"),
                                      templates=self._data(project, "templates"))
                if quality:
                    from .quality import validate_visual_sources
                    validate_visual_sources(value,self._data(project,'local_source_rechecks',{}),self._data(project,'corpus'),evidence)
                from .outline import validate_research_binding
                validate_research_binding(value, self._data(project, "research_context"))
                self._put(project, "plan", value)
                if amendment:self._put(project,'plan_amendment_report',report)
                if self._data(project,'repair_proposal_request'):
                    from .repair_proposal import proposal_report
                    self._put(project,'repair_proposal_report',proposal_report(self,project,value))
                project["status"] = "awaiting_plan_approval"
            elif stage in {"draft", "repair"}:
                if not self._confirmed(db, project, "plan", project["heads"]["plan"]["sha256"]):
                    raise ValueError("PLAN_NOT_APPROVED: draft requires the approved plan")
                value = result
                if stage == "repair":
                    # Repair output is a patch of existing sentence IDs; bindings
                    # and the completed draft are still checked against the plan.
                    if set(result) != {"sentences"}:
                        raise ValueError("INVALID_PATCH: only sentences may be patched")
                    old = self._data(project, "draft")
                    patches = {s["id"]: s for s in result["sentences"]}
                    if len(patches) != len(result["sentences"]) or not set(patches) <= {s["id"] for s in old["sentences"]}:
                        raise ValueError("INVALID_PATCH: unknown or duplicate sentence ID")
                    value = {"sentences": [patches.get(s["id"], s) for s in old["sentences"]]}
                plan = self._data(project, "plan")
                if stage == "draft":
                    paragraph = next(p for p in plan["paragraphs"] if p["id"] == task["paragraph_id"])
                    value = validate_draft(value, {**plan, "paragraphs": [paragraph]}, evidence)
                    previous = self._data(project, "draft_progress", {"sentences": []})
                    combined={s['id']:s for s in previous['sentences']+value['sentences']}
                    assembled = {"sentences": [combined[s['id']] for p in plan['paragraphs'] for s in p['sentences'] if s['id'] in combined]}
                    self._put(project, "draft_progress", assembled)
                    if len(assembled["sentences"]) == sum(len(p["sentences"]) for p in plan["paragraphs"]):
                        self._put(project, "draft", validate_draft(assembled, plan, evidence))
                        self._new_task(db, project, "audit")
                    else:
                        self._new_task(db, project, "draft")
                else:
                    value = validate_draft(value, plan, evidence)
                    self._put(project, "draft", value)
                    project["heads"].pop("audit", None)
                    project['heads'].pop('model_audit',None)
                    project["repair_count"] += 1
                    self._new_task(db, project, "audit")
            elif stage == "audit":
                value = validate_audit(result, self._data(project, "draft"))
                if 'quality_policy' in project['heads']:
                    from .quality import validate_quality_audit
                    value=validate_quality_audit(value,self._data(project,'draft'),self._data(project,'plan'),evidence,baseline=self._data(project,'repair_proposal_request'))
                self._put(project,'model_audit',copy.deepcopy(value))
                from .validation import merge_audit_findings
                value=merge_audit_findings(value,self._data(project,'draft'),self._data(project,'plan'),evidence)
                self._put(project, "audit", value)
                if 'quality_policy' in project['heads']:
                    from .quality import assessment_reports,issue_ledger
                    quality,contributions=assessment_reports(value,self._data(project,'draft'),evidence,self._data(project,'contract'),self._data(project,'corpus'),self.lab.canonical_paper_id)
                    self._put(project,'quality_report',quality);self._put(project,'citation_contributions',contributions)
                    self._put(project,'review_issues',issue_ledger(self._data(project,'review_issues'),value,self._data(project,'draft'),self._data(project,'plan'),project['heads']['evidence']['sha256']))
                self._finish_audit(db, project)
            else:
                raise ValueError("INVALID_STAGE: no generator is configured")
            task.update(status="completed", lease=None, revision=revision + 1, updated_at=now(),
                        producer={"kind": "codex_cli" if lease["owner"] == "litreader" else "codex_conversation", "owner": lease["owner"]},
                        result_hash=digest(value), error=None)
            self.store.write(db, "tasks", task)
            self._save(db, project)
            self.store.event(db, project, "stage_submitted", task_id=task_id, stage=stage, submission_id=submission_id)
            response = {"task": task, "project": project}
            self.store.write(db, "submissions", {"id": receipt_id, "payload_hash": payload_hash, "result": response})
        return response

    def decide(self, project_id, kind, artifact_hash, verdict, notes="", item_ids=None,
               decision_id=None, confirmed_by="user", collect_evidence=True):
        if kind not in {"contract", "plan", "judgment"} or verdict not in {"confirmed", "rejected"}:
            raise ValueError("INVALID_DECISION: unsupported kind or verdict")
        if not decision_id or not confirmed_by.strip():
            raise ValueError("DECISION_ID_REQUIRED: identify this explicit human decision")
        if confirmed_by.lower() in {"codex", "model", "assistant", "system", "ai"}:
            raise ValueError("HUMAN_DECISION_REQUIRED: generator cannot certify a human decision")
        payload = {"kind": kind, "artifact_hash": artifact_hash, "verdict": verdict, "notes": notes,
                   "item_ids": item_ids or [], "confirmed_by": confirmed_by}
        did = "decision_" + digest([project_id, decision_id])
        with self.store.tx() as db:
            try:
                previous = self.store.read(db, "decisions", did)
            except KeyError:
                previous = None
            if previous:
                if previous["payload_hash"] != digest(payload):
                    raise ValueError("IDEMPOTENCY_CONFLICT: decision_id was used for another decision")
                return self.store.read(db, "projects", project_id)
            project = self.store.read(db, "projects", project_id)
            name = "draft" if kind == "judgment" else kind
            if artifact_hash != project["heads"].get(name, {}).get("sha256"):
                raise ValueError("STALE_APPROVAL: decision must identify the current artifact")
            if kind == "judgment":
                if "audit" not in project["heads"]:
                    raise ValueError("AUDIT_REQUIRED: review the audited draft first")
                risks = {r["sentence_id"] for r in self._risks(project)}
                if not item_ids or not set(item_ids) <= risks:
                    raise ValueError("INVALID_JUDGMENT: select existing flagged sentences")
            decision = {"id": did, "project_id": project_id, "version": project["version"],
                        "created_at": now(), "payload_hash": digest(payload),
                        "approval_context": self._approval_context(project, kind), **payload}
            self.store.write(db, "decisions", decision)
            if verdict == "rejected":
                project.update(status="needs_attention", error="HUMAN_REJECTED: " + kind)
                for task in self.store.rows(db, "tasks"):
                    if task["project_id"] == project_id and task["status"] in ACTIVE:
                        task.update(status="superseded", lease=None, revision=task["revision"] + 1)
                        self.store.write(db, "tasks", task)
            elif kind == "contract":
                self._ensure_plan(db, project)
                if "audit" in project["heads"]:
                    self._finish_audit(db, project)
            elif kind == "plan":
                if not self._confirmed(db, project, "contract", project["heads"]["contract"]["sha256"]):
                    raise ValueError("CONTRACT_NOT_APPROVED: confirm research scope first")
                if 'repair_proposal_request' in project['heads'] and 'draft' not in project['heads']:
                    from .repair_proposal import reusable_paragraphs
                    kept=reusable_paragraphs(self,project)
                    self._put(project,'draft_progress',kept)
                    plan=self._data(project,'plan')
                    if len(kept['sentences'])==sum(len(p['sentences']) for p in plan['paragraphs']):
                        from .validation import validate_draft
                        self._put(project,'draft',validate_draft(kept,plan,self._data(project,'evidence')))
                        self._new_task(db,project,'audit')
                    else:self._new_task(db,project,'draft')
                elif 'plan_amendment_request' in project['heads'] and 'base_draft' in project['heads'] and 'draft' not in project['heads']:
                    from .amendments import rebind_draft
                    restored=rebind_draft(self._data(project,'base_draft'),self._data(project,'plan'))
                    from .validation import validate_draft
                    restored=validate_draft(restored,self._data(project,'plan'),self._data(project,'evidence'))
                    self._put(project,'draft',restored);self._put(project,'draft_progress',restored)
                    self._new_task(db,project,'audit')
                elif "source_revision_base" in project["heads"] and "draft" not in project["heads"]:
                    from .source_revision import retained
                    kept=retained(self,project)
                    self._put(project,"draft_progress",kept)
                    plan=self._data(project,"plan")
                    if len(kept["sentences"])==sum(len(p["sentences"]) for p in plan["paragraphs"]):
                        from .validation import validate_draft
                        self._put(project,"draft",validate_draft(kept,plan,self._data(project,"evidence")))
                        self._new_task(db,project,"audit")
                    else:
                        self._new_task(db,project,"draft")
                elif "draft" not in project["heads"]:
                    self._new_task(db, project, "draft")
                elif "audit" in project["heads"]:
                    self._finish_audit(db, project)
                else:
                    self._new_task(db, project, "audit")
            else:
                self._finish_audit(db, project)
            self._save(db, project)
            self.store.event(db, project, "human_decision", decision_id=did)
        return self._automatic_evidence(project) if collect_evidence and kind == "contract" and verdict == "confirmed" else project

    def revise(self, project_id, contract=None, reading_ids=None, plan=None, reason="", revision_id=None):
        from .validation import validate_contract, validate_corpus, validate_plan, validate_evidence
        if not revision_id or not reason.strip() or all(v is None for v in (contract, reading_ids, plan)):
            raise ValueError("INVALID_REVISION: specify a change, reason and revision_id")
        payload_hash = digest([contract, reading_ids, plan, reason])
        rid = "revision_" + digest([project_id, revision_id])
        try:
            previous = self.store.get("revisions", rid)
            if previous["payload_hash"] != payload_hash:
                raise ValueError("IDEMPOTENCY_CONFLICT: revision_id changed its payload")
            return previous["result"]
        except KeyError:
            pass
        old = self.get(project_id)
        new_contract = validate_contract(contract) if contract is not None else self._data(old, "contract")
        corpus = validate_corpus(self.gateway.snapshot(reading_ids, old["graph_id"], old["allow_multiple_versions"])) if reading_ids is not None else self._data(old, "corpus")
        evidence = self._data(old, "evidence")
        if reading_ids is not None:
            allowed = {(r["reading_id"], r["source_map_sha256"], r["knowledge_sha256"]) for r in corpus["readings"]}
            evidence = {"records": [e for e in evidence["records"] if
                                     (e["reading_id"], e["source_map_sha256"], e["knowledge_sha256"]) in allowed],
                        "queries": [], "gaps": []}
            validate_evidence(evidence["records"], corpus)
        validated_plan = validate_plan(plan, evidence["records"], corpus, new_contract,
                                       templates=self._data(old, "templates")) if plan is not None else None
        with self.store.tx() as db:
            try:
                previous = self.store.read(db, "revisions", rid)
            except KeyError:
                previous = None
            if previous:
                if previous["payload_hash"] != payload_hash:
                    raise ValueError("IDEMPOTENCY_CONFLICT: revision_id changed its payload")
                return previous["result"]
            current = self.store.read(db, "projects", project_id)
            if digest(current["heads"]) != digest(old["heads"]) or current["version"] != old["version"]:
                raise ValueError("STALE_REVISION: project changed while preparing revision")
            self._fork(db, current, reason, ("plan", "draft", "audit"))
            for key, value in (("contract", new_contract), ("corpus", corpus), ("evidence", evidence)):
                self._put(current, key, value)
            if validated_plan is not None:
                self._put(current, "plan", validated_plan)
                current["status"] = "awaiting_plan_approval"
            else:
                self._ensure_plan(db, current)
            self._save(db, current)
            self.store.write(db, "revisions", {"id": rid, "payload_hash": payload_hash, "result": current})
        return current

    def prepare_plan_amendment(self,project_id,request_id,reason):
        from .amendments import prepare
        return prepare(self,project_id,request_id,reason)

    def bind_research_context(self, project_id, context, profile_snapshot):
        """Bind a frozen pre-outline to an unsubmitted plan task in this version."""
        from litreader.profiles import freeze_profile
        from litreader.research_schema import validate_outline
        validate_outline(context["outline"])
        snapshot = freeze_profile(profile_snapshot)
        with self.store.tx() as db:
            project = self.store.read(db, "projects", project_id)
            if self._data(project, "research_context") == context:
                return project
            if "plan" in project["heads"]:
                raise ValueError("RESEARCH_CONTEXT_REQUIRES_NEW_VERSION")
            records = {r["id"] for r in self._data(project, "evidence")["records"]}
            if any(not set(section["evidence_ids"]) <= records for section in context["sections"]):
                raise ValueError("RESEARCH_EVIDENCE_MISSING")
            task = self.store.read(db, "tasks", project["task_id"]) if project.get("task_id") else None
            if task and task["status"] in ACTIVE:
                task.update(status="superseded",lease=None,revision=task["revision"]+1)
                self.store.write(db,"tasks",task)
            self._put(project,"research_context",context)
            self._put(project,"profile",snapshot)
            self._put(project,"templates",{t["id"]:t for t in snapshot["profile"]["templates"]})
            project.update(profile_hash=snapshot["hash"],profile_revision=snapshot["revision"])
            self._ensure_plan(db,project)
            self._save(db,project)
        return project

    def trace(self, project_id, sentence_id, version=None):
        project = self._version(project_id, version)
        draft = self._data(project, "draft", {})
        sentence = next((s for s in draft.get("sentences", []) if s["id"] == sentence_id), None)
        if sentence is None:
            raise KeyError(sentence_id)
        evidence = {e["id"]: e for e in self._data(project, "evidence")["records"]}
        sources = [evidence[eid] for eid in sentence["evidence_ids"]]
        return {"project_id": project_id, "version": project["version"], "sentence": sentence,
                "draft_hash": project["heads"]["draft"]["sha256"], "evidence": sources,
                "source_urls": [{"evidence_id": e["id"], "pdf_url": ("/api/v1/files/"+e["file_id"] if e.get("file_id")
                                  else "/api/v1/readings/"+e["reading_id"]+"/assets/source/original.pdf"), "page": e["page"]} for e in sources],
                "mode": "frozen_evidence_snapshot", "human_confirmation": [d for d in self._decisions(project)
                    if d["artifact_hash"] == project["heads"]["draft"]["sha256"] and sentence_id in d["item_ids"]
                    and d["version"] == project["version"]
                    and d.get("approval_context") == self._approval_context(project, "judgment")]}

    def templates(self, project_id, templates=None, revision_id=None, reason=""):
        from .templates import import_templates
        project = self.get(project_id)
        if templates is None:
            return {"project_id": project_id, "version": project["version"],
                    "templates": list(self._data(project, "templates").values()),
                    "template_hash": project["heads"]["templates"]["sha256"]}
        if not revision_id or not reason.strip():
            raise ValueError("INVALID_TEMPLATE_REVISION: revision_id and reason are required")
        values = import_templates(templates)
        payload_hash = digest([values, reason])
        rid = "templates_" + digest([project_id, revision_id])
        with self.store.tx() as db:
            try:
                previous = self.store.read(db, "revisions", rid)
            except KeyError:
                previous = None
            if previous:
                if previous["payload_hash"] != payload_hash:
                    raise ValueError("IDEMPOTENCY_CONFLICT: template revision_id changed its payload")
                return previous["result"]
            project = self.store.read(db, "projects", project_id)
            current = self._data(project, "templates")
            current.update({value["id"]: value for value in values})
            self._fork(db, project, reason, ("plan", "draft", "audit"))
            self._put(project, "templates", current)
            self._ensure_plan(db, project)
            self._save(db, project)
            self.store.write(db, "revisions", {"id": rid, "payload_hash": payload_hash, "result": project})
        return project

    def reaudit(self, project_id, request_id, reason):
        """Recheck a saved draft without rewriting evidence, prose or the plan."""
        if not request_id or not reason.strip():
            raise ValueError('REAUDIT_REQUEST_REQUIRED')
        marker = 'reaudit_' + digest([project_id, request_id])
        with self.store.tx() as db:
            project = self.store.read(db, 'projects', project_id)
            if 'draft' not in project['heads']:
                raise ValueError('DRAFT_REQUIRED')
            signature = digest([project['version'], project['heads']['draft']['sha256'], reason])
            previous = next((r for r in self.store.rows(db, 'reaudit_requests') if r['id']==marker), None)
            if previous:
                if previous['signature'] != signature:
                    raise ValueError('IDEMPOTENCY_CONFLICT')
                return project
            current = self.store.read(db, 'tasks', project['task_id']) if project.get('task_id') else None
            if current and current['status'] in ACTIVE:
                raise ValueError('REVIEW_TASK_ACTIVE')
            project['heads'].pop('audit', None)
            project.pop('blocking_findings', None)
            project.pop('required_judgments', None)
            project['error'] = None
            task = self._new_task(db, project, 'audit')
            self._save(db, project)
            self.store.write(db, 'reaudit_requests', {'id':marker,'signature':signature,'task_id':task['id']})
            self.store.event(db, project, 'reaudit_requested', reason=reason, task_id=task['id'])
            return project

    def export(self, project_id, version=None, allow_draft=True):
        if project_id.startswith("dualrag_review_"):
            if version is not None:
                raise ValueError("新版综述导出只支持当前交付版本。")
            from litreader.dualrag.render import export_files
            flow=self.lab.reader.dual_review
            return export_files(flow,flow.get(project_id),allow_draft)
        from .exporting import render_export
        project = self._version(project_id, version)
        if "draft" not in project["heads"]:
            raise ValueError("DRAFT_REQUIRED: no draft is available to export")
        if not allow_draft and project["status"] != "completed":
            raise ValueError("NOT_COMPLETE: required audits or human decisions remain")
        if project["status"] == "completed":
            with self.store.tx() as db:
                if not all(self._confirmed(db, project, k, project["heads"][k]["sha256"]) for k in ("contract", "plan")):
                    raise ValueError("NOT_COMPLETE: required approval has been revoked")
        data = {name: self._data(project, name, {} if name != "evidence" else {"records": [], "gaps": []})
                for name in ("contract", "corpus", "evidence", "plan", "draft", "audit")}
        from .paper_count import require_paper_count
        require_paper_count(data['draft']['sentences'], data['evidence']['records'], data['contract'], data['corpus'], 'DRAFT')
        decisions = self._decisions(project)
        identity_map = self._identity_map(project)
        stamp = digest([project["heads"], decisions, project["status"], identity_map])[:24]
        output = self.store.runs / project_id / "exports" / str(project["version"]) / stamp
        source_verification={}
        if 'quality_policy' in project['heads']:
            from .quality import assessment_reports,validate_quality_audit
            if not allow_draft:
                checked=validate_quality_audit(data['audit'],data['draft'],data['plan'],data['evidence']['records'],baseline=self._data(project,'repair_proposal_request'))
                from .quality import validate_visual_sources
                validate_visual_sources(data['plan'],self._data(project,'local_source_rechecks',{}),data['corpus'],data['evidence']['records'])
                quality,_=assessment_reports(checked,data['draft'],data['evidence']['records'],data['contract'],data['corpus'],self.lab.canonical_paper_id)
                issues=self._data(project,'review_issues',{'issues':[]})
                if not quality['length_met'] or not quality['paper_count_met'] or any(x['status']=='open' for x in issues['issues']):
                    raise ValueError('QUALITY_EXPORT_BLOCKED: unresolved content/source requirements')
                source_verification=self.gateway.verify_local_sources(data['corpus'],data['evidence']['records'],data['draft']['sentences'])
        if any(r.get("source_kind")=="pdf" for r in data["corpus"]["readings"]):
            self.gateway.verify_local_sources(data["corpus"],data["evidence"]["records"],data["draft"]["sentences"])
        paths = render_export(output, **data, decisions=decisions, status=project["status"])
        context=self._data(project,"research_context",{})
        if context and context.get("sections"):
            from litreader.review_sources import evidence_table
            from litgraph.store import dumps
            papers=[{"reading_id":r["reading_id"],"paper":r} for r in data["corpus"]["readings"]]
            tables=[{"section":s["node_id"],"coverage":s.get("coverage",[]),
                     "rows":evidence_table(s,papers,data["evidence"]["records"])} for s in context["sections"]]
            path=output/"section_evidence.json"
            if path.is_symlink():raise ValueError("UNSAFE_EXPORT_PATH")
            path.write_text(dumps(tables),encoding="utf-8")
            paths["section_evidence"]=str(path.resolve())
        if 'quality_policy' in project['heads']:
            from .quality_export import write_reports
            reports={name:self._data(project,name,{}) for name in ('quality_report','review_issues','citation_contributions','local_source_rechecks','repair_proposal_report')}
            reports['source_verification']=source_verification
            paths.update(write_reports(output,reports))
        import json
        tasks = [{key: t.get(key) for key in ("id", "stage", "paragraph_id", "version", "status", "revision", "input_hash", "input_refs",
                                             "producer", "result_hash", "created_at", "updated_at")}
                 for t in self.tasks(project_id) if t["version"] <= project["version"]]
        provenance = {"project_id": project_id, "version": project["version"], "tasks": tasks,
                      "identity_map": identity_map,
                      "artifacts": project.get("artifact_history", []),
                      "profile_hash": project.get("profile_hash"), "profile_snapshot": self._data(project, "profile"),
                      "length_check": project.get("length_check"),
                      "required_judgments": project.get("required_judgments", []),
                      "blocking_findings": project.get("blocking_findings", [])}
        for key, value in (("generation", provenance), ("gaps", data["evidence"]["gaps"])):
            path = output / (key + ".json")
            if path.is_symlink():
                raise ValueError("UNSAFE_EXPORT_PATH: symbolic links are not export targets")
            path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
            paths[key] = str(path.resolve())
        return {"project_id": project_id, "version": project["version"], "status": project["status"], "paths": paths}

    def resume(self, task_id):
        with self.store.tx() as db:
            task = self.store.read(db, "tasks", task_id)
            if task["stage"]=="audit" and task["status"]=="completed":
                project=self.store.read(db,"projects",task["project_id"])
                length=project.get("length_check") or {}
                if (project.get("task_id")==task_id and project["status"]=="needs_attention"
                        and str(project.get("error")).startswith("QUALITY_NO_PROGRESS: 压缩正文")
                        and length.get("chars",0)>length.get("maximum",0)):
                    key=digest(["sentence-compression-1",project["version"],project["heads"]["plan"]["sha256"],length["maximum"]])
                    if project.get("bounded_compression_request")!=key:
                        project.update(bounded_compression_request=key,length_repair_progress={},error=None)
                        new_task=self._new_task(db,project,"repair")
                        self._save(db,project)
                        return new_task
            if task["status"] in {"cancelled", "superseded"}:
                raise ValueError("TASK_TERMINAL: create a revision instead")
            if task["status"] == "needs_attention":
                task.update(status="awaiting_generation", error=None)
                self.store.write(db, "tasks", task)
            return task

    def prepare_repair_proposal(self,project_id,request_id,base_version,plan_hash,draft_hash):
        from .repair_proposal import prepare
        return prepare(self,project_id,request_id,base_version,plan_hash,draft_hash)

    def cancel(self, task_id):
        with self.store.tx() as db:
            task = self.store.read(db, "tasks", task_id)
            if task["status"] not in {"completed", "cancelled", "superseded"}:
                task.update(status="cancelled", lease=None, revision=task["revision"] + 1, updated_at=now())
                self.store.write(db, "tasks", task)
                project = self.store.read(db, "projects", task["project_id"])
                if project["version"] == task["version"]:
                    project["status"] = "cancelled"
                    self._save(db, project)
            return task

    def expand_gap(self, project_id, gap_id, request_id, graph_id=None, paper_id=None, download_limit=10, **budget):
        from .quality import require_local
        require_local(self.get(project_id),'expand_gap')
        from .expansion import expand_gap
        return expand_gap(self, project_id, gap_id, request_id, graph_id, paper_id, download_limit, **budget)

    def close(self, wait=True):
        # Conversation leases are durable; no background generation is running.
        return None
