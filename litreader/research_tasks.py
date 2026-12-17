"""Durable pre-review tasks implementing the scheduler's existing claim/submit API."""
import copy
import json
import time
import uuid
from litgraph.store import dumps, now
from review_writing.store import digest
from .research_schema import MODELS, validate_outline, validate_screen


class ResearchTasks:
    def __init__(self, flow):
        self.flow, self.store = flow, flow.service.lab.store

    @staticmethod
    def read(db, key):
        row = db.execute("SELECT data FROM records WHERE kind='reader_generation_tasks' AND id=?", (key,)).fetchone()
        if not row:
            raise KeyError(key)
        return json.loads(row[0])

    @staticmethod
    def write(db, task):
        db.execute("INSERT OR REPLACE INTO records VALUES(?,?,?)", ("reader_generation_tasks", task["id"], dumps(task)))

    def task(self, tid):
        return self.store.get("reader_generation_tasks", tid)

    def create(self, session, stage, inputs, guard):
        profile = self.flow.task_profile(session) if hasattr(self.flow, 'task_profile') else session["research"]["profile_snapshot"]
        fingerprint = digest([stage, inputs, guard, profile["hash"]])
        tid = "readerplan_" + digest([session["id"], fingerprint])[:24]
        with self.store.tx() as db:
            try:
                return self.read(db, tid)
            except KeyError:
                task = {"id": tid, "session_id": session["id"], "stage": stage, "input_hash": fingerprint,
                        "guard": guard, "inputs": copy.deepcopy(inputs), "profile_snapshot": profile,
                        "status": "awaiting_generation", "revision": 0, "lease": None, "created_at": now()}
                self.write(db, task)
                return task

    def bundle(self, tid):
        task = self.task(tid)
        profile = task["profile_snapshot"]
        prompts = profile["profile"]["planning"]
        schema = MODELS[task["stage"]].model_json_schema()
        if task["stage"] == "section_coverage":
            inputs = task["inputs"]
            nids = [n["id"] for n in inputs["requirement"]["needs"]]
            eids = [e["id"] for e in inputs["evidence"]]
            schema["$defs"]["NeedCoverage"]["properties"]["need_id"]["enum"] = nids
            if eids:
                schema["$defs"]["NeedCoverage"]["properties"]["evidence_ids"]["items"]["enum"] = eids
            schema["properties"]["coverage"].update(minItems=len(nids), maxItems=len(nids))
        elif task["stage"] != "outline":
            inputs = task["inputs"]
            candidate_key = "reading_id" if task["stage"] == "section_screen" else "paper_id"
            decision = schema["$defs"]["PaperDecision" if task["stage"] == "section_screen" else "CandidateDecision"]["properties"]
            decision[candidate_key]["enum"] = [c[candidate_key] for c in inputs["candidates"]]
            nids = [n["id"] for n in inputs["requirement"]["needs"]]
            decision["need_ids"]["items"]["enum"] = nids
            schema["properties"]["decisions"].update(minItems=len(inputs["candidates"]), maxItems=len(inputs["candidates"]))
            if task["stage"] == "section_screen":
                eids = [e["id"] for e in inputs["evidence"]]
                if eids:
                    decision["evidence_ids"]["items"]["enum"] = eids
        prompt = prompts.get(task["stage"], prompts["section_screen"])
        if task["stage"] == "section_coverage":
            prompt += "\n本阶段已提供逐篇decisions，只返回coverage，不重复或修改逐篇判断。综合所有批次的原文证据检查需求覆盖；数量相加不等于条件可比或结论成立。supported只能引用关联本需求的direct证据；背景、方法或一般需求也可用background证据。其他背景证据可用于说明partial或missing，不能改成直接性能支持。"
        elif task["stage"] == "section_screen":
            prompt += "\n本阶段只筛选当前小批次的论文，严格只返回decisions，不生成coverage；整节需求覆盖将在全部批次汇总后单独核对。"
        return {"task_id": tid, "stage": task["stage"], "revision": task["revision"], "input_hash": task["input_hash"],
                "inputs": task["inputs"], "profile_snapshot": profile, "profile_hash": profile["hash"],
                "instructions": prompts["common"] + "\n" + prompt,
                "output_schema": schema}

    def claim(self, task_id, owner="litreader", lease_seconds=86400):
        with self.store.tx() as db:
            task = self.read(db, task_id)
            if task["status"] != "awaiting_generation" and not (task["status"] == "leased" and task["lease"]["expires_at"] < time.time()):
                raise ValueError("TASK_NOT_AVAILABLE")
            if not self.flow.guard_valid(task):
                raise ValueError("STALE_RESEARCH_INPUT")
            task.update(status="leased", lease={"token": uuid.uuid4().hex, "owner": owner, "expires_at": time.time()+lease_seconds})
            self.write(db, task)
        return {"task": task, "bundle": self.bundle(task_id), "revision": task["revision"],
                "lease_token": task["lease"]["token"], "input_hash": task["input_hash"]}

    def release(self, task_id, lease_token, reason=""):
        with self.store.tx() as db:
            task = self.read(db, task_id)
            if task["status"] != "leased":
                return task
            if task["lease"]["token"] != lease_token:
                raise ValueError("LEASE_MISMATCH")
            task.update(status="awaiting_generation", lease=None, revision=task["revision"]+1, error=reason)
            self.write(db, task)
            return task

    def submit(self, task_id, lease_token, revision, submission_id, input_hash, result):
        with self.store.tx() as db:
            task = self.read(db, task_id)
            receipt = digest([submission_id, revision, input_hash, result])
            if task.get("submission_id") == submission_id:
                if task.get("receipt") != receipt:
                    raise ValueError("IDEMPOTENCY_CONFLICT")
                return task
            lease = task.get("lease") or {}
            if task["status"] != "leased" or lease.get("token") != lease_token or lease.get("expires_at", 0) <= time.time():
                raise ValueError("LEASE_EXPIRED")
            if revision != task["revision"] or input_hash != task["input_hash"] or not self.flow.guard_valid(task):
                raise ValueError("STALE_RESEARCH_INPUT")
            value = self.flow.validate_task(task, result) if hasattr(self.flow, 'validate_task') else (
                validate_outline(result) if task["stage"] == "outline" else validate_screen(task["stage"], result, task["inputs"]))
            if task["stage"] == "outline" and task["inputs"].get("preserve_outline"):
                fields = ("id", "level", "title", "summary")
                if [[n[k] for k in fields] for n in value["nodes"]] != [[n[k] for k in fields] for n in task["inputs"]["preserve_outline"]]:
                    raise ValueError("OUTLINE_PRESERVE_REQUIRED: 仅补充证据需求与检索词，保留已有目录")
            task.update(status="completed", lease=None, revision=revision+1, result=value, receipt=receipt,
                        submission_id=submission_id, error=None, completed_at=now())
            self.write(db, task)
            return task
