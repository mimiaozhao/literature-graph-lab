"""Durable workflow scheduling and configurable per-paper model workers."""
from __future__ import annotations

import json
import threading
import uuid
import time
from pathlib import Path

from litgraph.store import now
from litgraph.reading_bridge import claimable


class ReaderScheduler:
    def __init__(self, service, *, start=True):
        self.service = service
        self.stop = threading.Event()
        self.changed = threading.Event()
        self.maintenance_lock = threading.RLock()
        self.active_batch_id = None
        self.thread = None
        self.last_started={}
        from .workflow_workers import WorkflowWorkers
        self.workflow_workers=WorkflowWorkers(self)
        self.work_pool=self.workflow_workers.pool
        self.paper_workers = None
        from .paper_writing.background import PaperLearningWorker
        self.paper_learning = PaperLearningWorker(self)
        self.owner_lock = None
        if start:
            self._acquire_worker()
            self.thread = threading.Thread(target=self._loop, name="reader-codex", daemon=True)
            try:
                self.thread.start()
            except BaseException:
                self._release_worker()
                raise

    def _acquire_worker(self):
        from litgraph.reading_bridge import package_lock
        owner = package_lock(self.service.root / ".state" / "reader-scheduler.lock", wait=False)
        try:
            owner.__enter__()
        except BlockingIOError:
            return False
        self.owner_lock = owner
        try:
            if callable(getattr(self.service.executor, "fork", None)):
                self.enable_parallel_reading()
            self._recover()
        except BaseException:
            self._release_worker()
            raise
        return True

    def _release_worker(self):
        if self.owner_lock is not None:
            self.owner_lock.__exit__(None, None, None)
            self.owner_lock = None

    def _recover(self):
        service = self.service
        service.expansion.recover(self)
        service.corpus_tree.recover(self)
        for name in ("evidence_trace", "proposals", "dual_review"):
            if workflow := getattr(service, name, None):
                workflow.recover(self)
        for session in service.novelty.list():
            if session.get('task_id'):
                self.recover_task(service.novelty.tasks,session['task_id'])
            if session['execution_status'] in {'queued','running'}:
                service.novelty.save(session['id'],phase='paused',resume_phase=session['phase'],execution_status='paused',error='服务重启，可继续查新。')
        for batch in service.batches():
            if batch["status"] in {"queued", "running"}:
                for item in batch.get("items", []):
                    if item.get("task_id"):
                        self.recover_task(service.lab.reading, item["task_id"])
                from .interrupted import recover_items
                service.save_batch(batch["id"],status="paused",items=recover_items(service,batch),
                                   restart_prompt=batch['kind'] in ('process','download'),
                                   restart_token=uuid.uuid4().hex,error="服务已重启，点击继续恢复已有进度。")
        # Only outstanding reader-owned leases can require recovery. Loading
        # the entire prompt/response history once per project held up startup.
        with service.lab.store.tx() as db:
            leases=db.execute("""SELECT id,json_extract(data,'$.session_id') AS session_id
                FROM records WHERE kind='reader_generation_tasks'
                AND json_extract(data,'$.status')='leased'
                AND json_extract(data,'$.lease.owner')='litreader'""").fetchall()
        for session in service.reviews.list():
            if session.get("research") and session["research"]["phase"] != "writing":
                research = session["research"]
                for task in leases:
                    if task["session_id"] == session["id"]:
                        self.recover_task(service.research.tasks, task["id"])
                if research.get("bound_project"):
                    bound = service.lab.review.get(research["bound_project"])
                    if bound.get("task_id"):
                        self.recover_task(service.lab.review, bound["task_id"])
                if research["phase"] not in {"outline_review", "evidence_review", "waiting_user", "paused", "cancelled"}:
                    if session.get('execution_status') in {'queued','running'}:
                        service.reviews.save(session["id"], execution_status="queued", error=None)
                continue
            if session.get("project_id"):
                project = service.lab.review.get(session["project_id"])
                session = service.reviews.sync_execution(session["id"], project)
                task = service.lab.review.task(project["task_id"]) if project.get("task_id") else None
                if session.get("execution_status") in {"queued", "running"} and task and task["status"] in {"awaiting_generation", "leased"}:
                    self.recover_task(service.lab.review, project["task_id"])
                    service.reviews.save(session["id"], execution_status="queued", error=None)

    def wake(self):
        self.changed.set()

    def enable_parallel_reading(self, executor_factory=None):
        if self.paper_workers is None:
            from .paper_workers import PaperWorkers
            self.paper_workers = PaperWorkers(self, executor_factory or self.service.executor.fork)
        return self.paper_workers

    def task_active(self, task_id):
        return self.workflow_workers.owns_task(task_id) or bool(self.paper_workers and self.paper_workers.owns_task(task_id))

    @property
    def active_work(self):
        active=self.workflow_workers.active()
        return active[0] if active else None  # Compatibility for older clients.

    def cancel_work(self, kind, session_id):
        return self.workflow_workers.cancel(kind, session_id)

    def recover_task(self, api, task_id):
        """Only reclaim this reader's abandoned leases, never another executor's."""
        if self.task_active(task_id):return
        task = api.task(task_id)
        lease = task.get("lease") or {}
        if task["status"] == "leased" and lease.get("owner") == "litreader":
            api.release(task_id, lease["token"], reason="阅读器恢复中断任务")

    def _loop(self):
        while not self.stop.is_set():
            try:
                if self.owner_lock is None and not self._acquire_worker():
                    self.stop.wait(1)
                    continue
                if self.paper_workers:
                    self.paper_workers.pump()
                self.workflow_workers.pump()
                self.paper_learning.pump()
            except Exception:
                # Each operation records its actionable error; a single failed
                # batch must never end the long-lived scheduler.
                import logging
                logging.getLogger(__name__).exception("Reader scheduler cycle failed")
            self.changed.wait(1)
            self.changed.clear()

    def queue_state(self):
        rows=[];store=self.service.lab.store
        for b in store.project('reader_batches',('id','kind','status','created_at')):
            if b['status'] in {'queued','running'}:rows.append({'id':b['id'],'kind':'batch','label':'文献处理' if b['kind']=='process' else '下载 / 本地任务'})
        with store.tx() as db:
            reviews=db.execute("SELECT id,json_extract(data,'$.execution_status') AS state,json_extract(data,'$.research.phase') AS phase FROM records WHERE kind='reader_reviews'").fetchall()
            other=db.execute("SELECT id,kind FROM records WHERE kind IN ('reader_novelty','reader_expansions') AND json_extract(data,'$.execution_status') IN ('queued','running')").fetchall()
            other+=db.execute("SELECT id,kind FROM records WHERE kind='reader_corpus_trees' AND json_extract(data,'$.execution_status') IN ('queued','running')").fetchall()
            other+=db.execute("SELECT id,kind FROM records WHERE kind IN ('reader_evidence_traces','reader_grant_proposals','dualrag_review') AND json_extract(data,'$.execution_status') IN ('queued','running')").fetchall()
            other+=db.execute("SELECT id,kind FROM records WHERE kind='reader_source_suggestions' AND json_extract(data,'$.execution_status')='queued' AND coalesce(json_extract(data,'$.due'),0)<=?",(time.time(),)).fetchall()
        for r in reviews:
            if r['state'] in {'queued','running'} and r['phase'] not in {'paused','cancelled','waiting_user','outline_review','evidence_review'}:
                rows.append({'id':r['id'],'kind':'review','label':'综述 / 章节检索'})
        kinds={'reader_novelty':('novelty','查新'),'reader_expansions':('expansion','文献扩充'),'reader_corpus_trees':('corpus_tree','全库研究方向归纳')}
        kinds.update(reader_evidence_traces=("evidence_trace","深度追查"),reader_grant_proposals=("proposals","项目申报书"))
        kinds["dualrag_review"]=("dual_review","DualRAG 综述")
        kinds["reader_source_suggestions"]=("suggestions","外部补检")
        for r in other:rows.append({'id':r['id'],'kind':kinds[r['kind']][0],'label':kinds[r['kind']][1]})
        active_tasks=self.workflow_workers.active()
        active_ids={u['id'] for u in active_tasks}
        active=active_tasks[0] if active_tasks else None
        processing = self.paper_workers.snapshot() if self.paper_workers else {'capacity': 1, 'model': 'gpt-6-luna', 'workers': []}
        waiting=sorted([u for u in rows if u['id'] not in active_ids and
            not (u['kind']=='batch' and self.paper_workers and self.paper_workers.managed(u['id']))],key=lambda u:self.last_started.get(u['id'],0))
        return {'active':active,'active_tasks':active_tasks,'waiting':waiting,'processing':processing,
            'workflow_lanes':list(self.workflow_workers.LANES),
            'concurrency':processing['capacity'],'reason':f"浏览器逐篇下载，全文解读当前并发上限 {processing['capacity']}。"}

    def _run_unit(self,unit):
        return self._run_unit_guarded(unit)

    def _run_unit_guarded(self,unit):
        sid=unit['id'];kind=unit['kind']
        if kind=='batch':
            if self.service.batch(sid)['status'] not in {'queued','running'}:return
            self.active_batch_id=sid
            try:self._step_batch(self.service.batch(sid))
            except Exception as exc:
                current=self.service.batch(sid)
                if current['status'] not in {'paused','cancelled'}:
                    code=getattr(exc,'code','');state='waiting_user' if any(k in code for k in ('LOGIN','LOGGED_IN','LIMIT')) else 'failed'
                    self.service.save_batch(sid,status=state,error=str(exc))
            finally:self.active_batch_id=None
        elif kind=='review':
            session=self.service.lab.store.get('reader_reviews',sid)
            if session.get('execution_status') not in {'queued','running'}:return
            if session.get('research') and session['research']['phase']!='writing':
                self.active_research_id=sid
                try:self.service.research.step(session)
                finally:self.active_research_id=None
            else:self._step_review(session)
        else:
            flow=getattr(self.service,kind);setattr(self,'active_'+kind+'_id',sid)
            try:
                session=flow.get(sid)
                if session.get('execution_status') in {'queued','running'}:flow.step(session)
            finally:setattr(self,'active_'+kind+'_id',None)

    def tick(self):
        for name in ("evidence_trace","proposals","dual_review"):
            flow=getattr(self.service,name,None)
            if flow:
                for row in flow.history():
                    if row["execution_status"] in {"queued","running"} and not self.stop.is_set():
                        flow.step(flow.get(row["id"]))
        for batch in reversed(self.service.batches()):
            if self.stop.is_set():
                return
            if batch["status"] in {"queued", "running"}:
                self.active_batch_id = batch["id"]
                try:
                    self._step_batch(batch)
                except Exception as exc:
                    current = self.service.batch(batch["id"])
                    if current["status"] not in {"paused", "cancelled"}:
                        code = getattr(exc, "code", "")
                        state = "waiting_user" if code in {"CODEX_NOT_LOGGED_IN", "CODEX_LOGIN_REQUIRED", "CODEX_LIMIT", "CODEX_USAGE_LIMIT"} or "LOGIN" in code or "LIMIT" in code else "failed"
                        self.service.save_batch(batch["id"], status=state, error=str(exc))
                finally:
                    self.active_batch_id = None
        for session in self.service.reviews.list():
            if session.get("research") and session["research"]["phase"] != "writing":
                if not self.stop.is_set() and session.get("execution_status") not in {"paused", "cancelled", "waiting_user", "failed"}:
                    self.active_research_id = session["id"]
                    try:
                        self.service.research.step(session)
                    finally:
                        self.active_research_id = None
                continue
            if not self.stop.is_set() and session.get("project_id") and session.get("execution_status") not in {"paused", "cancelled", "waiting_user", "failed"}:
                self._step_review(session)

        for session in self.service.novelty.runnable():
            if self.stop.is_set():return
            if session['execution_status'] in {'queued','running'}:
                self.active_novelty_id=session['id']
                try:self.service.novelty.step(session)
                finally:self.active_novelty_id=None

        for session in self.service.expansion.runnable():
            if self.stop.is_set(): return
            if session['execution_status'] in {'queued', 'running'}:
                self.active_expansion_id = session['id']
                try: self.service.expansion.step(session)
                finally: self.active_expansion_id = None

        for session in self.service.corpus_tree.runnable():
            if self.stop.is_set():return
            self.active_corpus_tree_id=session['id']
            try:self.service.corpus_tree.step(session)
            finally:self.active_corpus_tree_id=None

        if self.paper_workers:
            self.paper_workers.pump()

    def _dispatch_downloads(self, batch):
        # Each group has a stable receipt. A restart can happen after dispatch
        # and before the child id has been written back to its parent.
        ids = batch.get("download_pending", batch["paper_ids"])
        jobs = list(batch["jobs"])
        previous = len(jobs)
        attempt = batch.get("download_round",0)
        for start in range(10 * previous,len(ids),10):
            with self.service.lock:
                current = self.service.batch(batch["id"])
                if self.stop.is_set() or current["status"] not in {"queued","running"}:
                    return True
                if current["jobs"] != jobs or current.get("download_round",0) != attempt:
                    return True
                request = f"reader-download:{batch['id']}:{start}"
                if attempt:
                    request += f":retry:{attempt}"
                job = self.service.lab.download(ids[start:start+10],enqueue_reading=False,request_id=request)
                jobs.append(job["id"])
                self.service.save_batch(batch["id"],jobs=jobs,status="running")
        return len(jobs)!=previous

    def _step_batch(self, batch):
        if batch["kind"] == "install_translation":
            self.service.save_batch(batch["id"], status="running")
            result = self.service.translation.install_models()
            self.service.save_batch(batch["id"], status="completed", progress=100, result=result)
            return
        if batch["kind"] == "download":
            if self._dispatch_downloads(batch):
                return
            jobs = [self.service.lab.job(jid) for jid in batch["jobs"]]
            if any(j["status"] in {"queued", "running", "pausing"} for j in jobs):
                return
            blocked=[j for j in jobs if j['status'] in {'waiting_user','paused'} or
                     any(r.get('status')=='waiting_user' for r in (j.get('state') or j.get('result') or {}).get('results',[]))]
            if blocked:
                if batch.get("research_session_id") and batch.get("process"):
                    self._process_available_downloads(batch)
                    if self.service.batch(batch["id"])["status"] in {"paused", "cancelled"}:
                        return
                messages=[j.get('error') or j.get('message') for j in blocked]
                self.service.save_batch(batch["id"], status="waiting_user", error='；'.join(str(m) for m in messages if m) or '下载已暂停，请查看逐篇原因后继续。')
                return
            if not batch.get("process"):
                from litgraph.jobs import SUCCESS
                outcomes={r["paper_id"]:r for j in jobs
                          for r in ((j.get("result") or {}).get("results") or j.get("state",{}).get("results",[]))
                          if r.get("paper_id")}
                failed=[]
                for pid in batch["paper_ids"]:
                    row=outcomes.get(pid,{})
                    if row.get("status") in SUCCESS or self.service.lab.primary_file(pid):
                        continue
                    reason=next((j.get("error") for j in jobs if pid in j.get("params",{}).get("paper_ids",[]) and j.get("error")),None)
                    failed.append({"paper_id":pid,"error":row.get("error") or reason or "下载未返回有效正文"})
                done=len(batch["paper_ids"])-len(failed)
                self.service.save_batch(batch["id"], status="partial" if failed else "completed", progress=100,
                                        errors=failed,download_counts={"success":done,"failed":len(failed)},
                                        result={"jobs": [self.service.lab.public_job(j) for j in jobs]})
                return
        self._step_process(self.service.batch(batch["id"]))

    def _process_available_downloads(self, batch):
        """A blocked PDF must not prevent processing other successfully fetched files."""
        from review_writing.store import digest
        with self.service.lock:
            current = self.service.batch(batch["id"])
            session = self.service.research.get(batch["research_session_id"])
            if current["status"] in {"paused", "cancelled"} or session["research"]["phase"] in {"paused", "cancelled"}:
                return
            available = [pid for pid in batch["paper_ids"] if self.service.lab.primary_file(pid)]
            if not available:
                return
            marker = "research-partial-read:"+digest([batch["id"],sorted(available)])
            child = next((b for b in self.service.batches() if b.get("research_request_id") == marker), None)
            child = child or self.service._new_batch("process", available, reprocess=False,
                        research_session_id=session["id"], research_request_id=marker, profile_snapshot=batch["profile_snapshot"])
            research = session["research"]
            self.service.research.save(session["id"], research["revision"], batch_ids=list(dict.fromkeys(research["batch_ids"]+[child["id"]])))
            self.service.save_batch(batch["id"], processing_batch_id=child["id"], available_paper_ids=available)

    def _step_process(self, batch):
        lab = self.service.lab
        registered = {i['paper_id'] for i in batch['items'] if i.get('task_id') or i['status'] in {'completed','failed','skipped'}}
        missing = [pid for pid in batch['paper_ids'] if pid not in registered]
        if missing:
            for pid in (missing[:4] if self.paper_workers else missing):
                if self.service.batch(batch['id'])['status'] in {'paused','cancelled'} or self.stop.is_set():
                    return
                try:
                    result = lab.reading.create([pid], reprocess=batch.get("reprocess", False),
                                                profile_snapshot=batch["profile_snapshot"])
                    record = result["readings"][0]
                    entry = {"paper_id": pid, "reading_id": record["id"], "task_id": record.get("task_id"),
                                  "status": "completed" if record["status"] == "ready" else "pending",
                                  "reused": record['status']=='ready'}
                except Exception as exc:
                    entry = {"paper_id": pid, "status": "failed", "error": str(exc)}
                with self.service.lock:
                    items = self.service.batch(batch['id'])['items']
                    current = next((i for i in items if i['paper_id']==pid), None)
                    if current is None:
                        items.append(entry)
                    else:
                        current.update(entry)
                    self.service.save_batch(batch["id"], items=items, status="running")
            if self.paper_workers:
                self.paper_workers.add(batch['id'])
            return
        if self.paper_workers:
            self.paper_workers.add(batch['id'])
            return
        items = batch["items"]
        for item in items:
            if self.service.batch(batch['id'])['status'] in {'paused','cancelled'} or self.stop.is_set():
                return
            if item["status"] in {"completed", "failed", "skipped"}:
                continue
            if not item.get("reading_id") or not item.get("task_id"):
                try:
                    result = lab.reading.create([item["paper_id"]], reprocess=batch.get("reprocess", False),
                                                profile_snapshot=batch["profile_snapshot"])
                    record = result["readings"][0]
                    item.update(reading_id=record["id"], task_id=record.get("task_id"),
                                status="completed" if record["status"] == "ready" else "pending")
                    if item["status"] == "completed":
                        continue
                except Exception as exc:
                    item.update(status="failed", error=str(exc))
                    continue
            record = lab.reading.get(item["reading_id"])
            if record["status"] == "ready":
                item.update(status='completed', stage='done')
                continue
            task = lab.reading.task(item["task_id"])
            item["stage"] = task["stage"]
            if task["status"] in {"failed", "needs_attention", "sync_failed", "cancelled"}:
                item.update(status="failed", error=task.get("error") or task["status"])
            elif claimable(task):
                stage_weight = {"cards": .25, "layers": .65, "index": .9}
                progress = round(100 * sum(1 if row["status"] == "completed" else stage_weight.get(row.get("stage"), 0)
                                           for row in items) / len(items))
                self.service.save_batch(batch["id"], items=items, status="running", progress=progress,
                                        message="生成 " + task["stage"])
                try:
                    self._generate(lab.reading, task, batch_id=batch["id"])
                    # The generation commits receipts under the service lock. Never
                    # write back an earlier copy of its recovery flag or stage.
                    fresh=self.service.batch(batch['id'])
                    latest=next(i for i in fresh['items'] if i.get('task_id')==task['id'])
                    item.update(latest)
                except ValueError as exc:
                    # Scientific validation is per paper. Keep the rejected
                    # evidence and let independent papers finish.
                    if any(k in str(exc).upper() for k in ('LEASE','STALE','CANCELLED','IDEMPOTENCY')):
                        raise
                    item.update(status='failed',error=str(exc),failure_kind='validation',
                        last_submission=self.service.batch(batch['id']).get('last_submission'))
                    self.service.save_batch(batch['id'],items=items,generation={'task_id':task['id'],'stage':task['stage'],'status':'failed'})
                break  # Fairness: execute one scientific generation per cycle.
        current = self.service.batch(batch["id"])
        if current["status"] in {"paused", "cancelled"}:
            return
        done = sum(i["status"] == "completed" for i in items)
        finished = all(i["status"] in {"completed", "failed", "skipped"} for i in items)
        state = ("partial" if any(i["status"] == "failed" for i in items) else "completed") if finished else "running"
        progress = round(100 * sum(1 if row["status"] == "completed" else {"cards": .25, "layers": .65, "index": .9}.get(row.get("stage"), 0)
                                   for row in items) / len(items)) if not finished else round(done / len(items) * 100)
        updated = self.service.save_batch(batch["id"], items=items, progress=progress, status=state,
                                          message='' if finished else current.get('message',''),
                                          errors=[{"paper_id": i["paper_id"], "error": i.get("error")} for i in items if i["status"] == "failed"])
        if finished and updated.get("session_id"):
            self.service.reviews.include_ready(updated["session_id"], [i["reading_id"] for i in items if i["status"] == "completed"])

    def _generate(self, api, task, *, batch_id=None, session_id=None, session_api=None, executor=None, worker_id=None):
        with self.workflow_workers.generating(task['id']):
            return self._generate_owned(api,task,batch_id=batch_id,session_id=session_id,session_api=session_api,
                executor=executor or self.workflow_workers.current_executor(),worker_id=worker_id)

    def _generate_owned(self, api, task, *, batch_id=None, session_id=None, session_api=None, executor=None, worker_id=None):
        sessions = session_api or (self.service.reviews if session_id else None)
        if batch_id and self.service.batch(batch_id)['status'] in {'paused','cancelled'}:
            return
        if session_id and sessions.get(session_id).get('execution_status') in {'paused','cancelled'}:
            return
        try:
            claim = api.claim(task["id"], owner="litreader", lease_seconds=86400)
        except ValueError:
            if batch_id:
                current=api.task(task["id"])
                if current["status"]=="leased" and not claimable(current):
                    return
            raise
        claim_task = claim["task"]
        receipt_id = "reader-" + uuid.uuid4().hex
        request_dir = self.service.root / ".state" / "reader" / "submissions"
        request_dir.mkdir(parents=True, exist_ok=True)
        path = request_dir / (receipt_id + ".json")
        try:
            from .profiles import model_settings
            bundle = claim["bundle"]
            model = model_settings(bundle)
            if worker_id is not None:
                bundle = {**bundle, 'paper_worker': {'slot': worker_id, 'batch_id': batch_id, **model}}
            attempt_start=0
            prior=None
            replay=None
            if batch_id:
                from .interrupted import verified_result
                for row in self.service.batch(batch_id)['items']:
                    if row.get('task_id')==task['id'] and row.get('restore_result') and (row.get('generation') or {}).get('stage')==task['stage']:
                        replay=verified_result(self.service,row,task)
                        if replay is None:
                            raise ValueError('上次解读结果无法核实，请单独重试。')
                        self.service.update_batch_item(batch_id,task['id'],restore_result=False)
                        break
            if session_id or batch_id:
                session = sessions.get(session_id) if session_id else self.service.batch(batch_id)
                prior_submission=session.get('last_submission','')
                if batch_id:
                    prior_submission=next((i['last_submission'] for i in session.get('items',[]) if i.get('task_id')==task['id'] and i.get('last_submission')),prior_submission)
                prior_path = Path(prior_submission)
                if prior_path.is_file() and prior_path.resolve().is_relative_to(request_dir.resolve()):
                    prior = json.loads(prior_path.read_text(encoding="utf-8"))
                    obsolete_coverage = task["stage"] == "section_screen" and "COVERAGE" in (prior.get("validation_error") or "") and "coverage" not in bundle.get("output_schema", {}).get("properties", {})
                    compatible_stage=not batch_id or task['stage'] in prior.get('result',{})
                    if (compatible_stage and prior.get("task_id") == task["id"] and prior.get("input_hash") == claim.get("input_hash")
                            and prior.get("validation_error") and isinstance(prior.get("result"), dict) and not obsolete_coverage):
                        item_generation=next((i.get('generation') for i in session.get('items',[]) if i.get('task_id')==task['id']), None) if batch_id else None
                        generation=item_generation or session.get('generation') or {}
                        if batch_id and generation.get('task_id')==task['id'] and generation.get('stage')==task['stage'] and generation.get('status')=='running':
                            attempt_start=min(3,generation.get('attempt',0))
                        bundle = {**bundle, "validation_feedback": {"error": prior["validation_error"],
                                  "previous_result": prior["result"], "binding_diagnostics": prior.get("binding_diagnostics", {})}}
                        if task['stage'] in {'draft', 'repair'}:
                            from .prose_output import draft_feedback
                            bundle['validation_feedback']['prose_diagnostics'] = draft_feedback(prior['result'], bundle)
            if attempt_start>=3:raise ValueError('阶段校验尝试已用完，请查看单篇诊断后重试。')
            # Scientific/schema failures retain the existing three attempts.
            # Two extra attempts are available only while an append-only prose
            # length repair measurably improves without changing valid units.
            attempt_limit=5 if task['stage'] in {'draft','repair'} else 3
            for attempt in range(attempt_start,attempt_limit):
                if session_id and sessions.get(session_id).get('execution_status') in {'paused','cancelled'}:
                    api.release(task['id'],claim['lease_token'],reason='用户已停止此任务')
                    return
                if batch_id:
                    if self.service.batch(batch_id)['status'] in {'paused','cancelled'}:
                        api.release(task['id'],claim['lease_token'],reason='用户已停止生成')
                        return
                    self.service.generation_progress(batch_id, task['id'], {'task_id':task['id'], 'stage':task['stage'],
                        'attempt':attempt+1,'status':'running',**model,'worker_id':worker_id,
                        'receipt_path':str(request_dir / (receipt_id + "-" + str(attempt) + ".json")),
                        'started_at':now(),'validation_error':bundle.get('validation_feedback',{}).get('error')}, worker_id=worker_id)
                path = request_dir / (receipt_id + "-" + str(attempt) + ".json")
                from .codex_executor import CodexExecutionError
                generation_error = None
                from .review_partition import ReviewPartPending, ReviewPartValidationError
                correction=None
                try:
                    engine=executor or self.service.executor
                    if task['stage']=='corpus_tree_outline' and prior and hasattr(api,'retry_outline'):
                        correction=api.retry_outline(claim_task,bundle,prior,engine)
                    if replay is not None:
                        result,replay=replay,None
                    else:
                        result = correction[0] if correction else engine.generate(bundle)
                except ReviewPartPending as pending:
                    api.release(task['id'],claim['lease_token'],reason='分批生成结果已通过校验并保存，下一轮继续')
                    if session_id:
                        sessions.save(session_id,partition_progress=pending.progress,error=None)
                    return
                except ReviewPartValidationError as failure:
                    if session_id:
                        sessions.save(session_id,partition_progress=failure.progress,error=str(failure))
                    raise
                except CodexExecutionError as exc:
                    if exc.code != "CODEX_INVALID_RESULT":
                        raise
                    # JSON/schema errors need the same bounded feedback as
                    # scientific validation errors; they are never submitted.
                    generation_error = exc
                    result = exc.result if isinstance(exc.result, dict) else {}
                from .anchoring import align_card_quotes
                result, repairs = (result, []) if generation_error else align_card_quotes(bundle, result)
                if correction:repairs.append(correction[1])
                payload = {"task_id": task["id"], "lease_token": claim["lease_token"], "revision": claim["revision"],
                           "submission_id": receipt_id + ":" + str(attempt), "result": result}
                if "input_hash" in claim:
                    payload["input_hash"] = claim["input_hash"]
                path.write_text(json.dumps({**payload, "anchor_repairs":repairs,"stage":task["stage"],
                    "profile_hash":bundle.get("profile_hash"),"pdf_sha256":bundle.get("pdf_sha256"),
                    "validation_error":str(generation_error) if generation_error else None}, ensure_ascii=False, indent=2),encoding="utf-8")
                if session_id:
                    sessions.save(session_id, last_submission=str(path))
                if batch_id:
                    current = self.service.update_batch_item(batch_id, task['id'], last_submission=str(path))
                    if worker_id is None:
                        self.service.save_batch(batch_id, last_submission=str(path))
                    if current["status"] == "cancelled":
                        api.release(task["id"], claim["lease_token"], reason="用户取消")
                        return
                if self.stop.is_set():
                    api.release(task["id"], claim["lease_token"], reason="服务停止，已保存生成结果")
                    return
                if session_id and sessions.get(session_id).get("execution_status") in {"paused", "cancelled"}:
                    api.release(task["id"], claim["lease_token"], reason="用户已停止生成，已保存结果")
                    return
                try:
                    if generation_error:
                        raise ValueError(str(generation_error)) from generation_error
                    api.submit(**{key: value for key, value in payload.items() if key != "task_id"}, task_id=task["id"])
                    if batch_id:
                        self.service.generation_progress(batch_id, task['id'], {'task_id':task['id'],'stage':task['stage'],
                            'attempt':attempt+1,'status':'validated',**model,'worker_id':worker_id}, worker_id=worker_id)
                    return
                except ValueError as exc:
                    error = str(exc)
                    if task['stage']=='corpus_tree_outline':
                        prior={**payload,'validation_error':error}
                    diagnostics = {}
                    if task["stage"] == "plan" and not generation_error:
                        from .plan_feedback import plan_feedback
                        diagnostics = plan_feedback(result, claim["bundle"]["inputs"]["evidence"]["records"])
                    elif task['stage'] in {'draft', 'repair'}:
                        from .prose_output import draft_feedback
                        diagnostics = draft_feedback(result, claim['bundle'])
                    path.write_text(json.dumps({**payload, "anchor_repairs": repairs, "validation_error": error,
                                                "binding_diagnostics": diagnostics,
                                                "codex_run_id": generation_error.run_id if generation_error else None}, ensure_ascii=False, indent=2), encoding="utf-8")
                    current_task = api.task(task["id"])
                    lease = current_task.get("lease") or {}
                    valid_lease = (current_task.get("status") == "leased" and lease.get("token") == claim["lease_token"]
                                   and current_task.get("revision") == claim["revision"] and lease.get("expires_at", 0) > time.time())
                    terminal = any(marker in error.upper() for marker in ("LEASE", "STALE", "SUPERSEDED", "CANCELLED", "IDEMPOTENCY")) or any(
                        marker in error for marker in ("过期", "凭据无效", "已取消", "不支持本次提交"))
                    improving_length=False
                    if attempt>=2 and task['stage'] in {'draft','repair'} and not generation_error:
                        from .prose_output import length_repair_is_improving
                        improving_length=length_repair_is_improving(bundle,result,error)
                    exhausted=attempt>=attempt_limit-1 or (attempt>=2 and not improving_length)
                    if exhausted or terminal or not valid_lease:
                        raise
                    if batch_id and self.service.batch(batch_id)["status"] == "paused":
                        api.release(task["id"], claim["lease_token"], reason="校验未通过，已暂停")
                        return
                    # Keep the original frozen scope and schema. Only the
                    # rejected proposal and validator error are new input.
                    bundle = {**claim["bundle"], **({'paper_worker': bundle['paper_worker']} if 'paper_worker' in bundle else {}), "validation_feedback": {"error": error, "previous_result": result,
                              "binding_diagnostics": diagnostics,
                              "instruction": "Correct the rejected proposal using the supplied schema and exact original evidence. Empty required arrays are invalid: produce a substantive, evidence-backed result. Return the complete corrected stage JSON; never change source data or bypass validation."}}
        except Exception:
            release = getattr(api, "release", None)
            if release:
                release(task["id"], claim["lease_token"], reason="生成或提交未完成，可重新领取")
            raise

    def _step_review(self, session):
        from .workflows import APPROVAL_EXECUTION_STATES, BLOCKED_EXECUTION_STATES
        review = self.service.lab.review
        project = review.get(session["project_id"])
        session = self.service.reviews.sync_execution(session["id"], project)
        if session.get("execution_status") in BLOCKED_EXECUTION_STATES or project["status"] == "completed":
            return
        if project["status"] in {"needs_evidence", "awaiting_plan"} and "plan" not in project["heads"]:
            try:
                if self.service.reviews.evidence.step(session, project):
                    return
            except Exception as exc:
                if "EVIDENCE_BUSY" not in str(exc):
                    self.service.reviews.save(session["id"], execution_status="waiting_user", error=str(exc))
                return
        if not session.get("research"):
            self.service.reviews.check_gaps(session["id"])
        if project["status"] in APPROVAL_EXECUTION_STATES:
            return
        tid = project.get("task_id")
        if not tid:
            return
        task = review.task(tid)
        if task["status"] != "awaiting_generation":
            return
        try:
            self.service.reviews.save(session["id"], execution_status="running", error=None)
            self._generate(review, task, session_id=session["id"])
            current = self.service.reviews.sync_execution(session["id"])
            if current.get("execution_status") == "running":
                self.service.reviews.save(session["id"], execution_status="queued")
        except Exception as exc:
            current=self.service.lab.store.get('reader_reviews',session['id'])
            if current.get('execution_status') not in {'paused','cancelled'}:
                self.service.reviews.save(session["id"], execution_status="waiting_user", error=str(exc))

    def close(self):
        self.stop.set()
        self.changed.set()
        if self.thread:
            self.thread.join()
        try:
            self.paper_learning.close()
            if self.paper_workers:
                self.paper_workers.close()
            self.workflow_workers.close()
            if self.owner_lock is not None:
                for batch in self.service.batches():
                    if batch["status"] in {"running", "queued"}:
                        from .interrupted import recover_items
                        self.service.save_batch(batch["id"], status="paused",items=recover_items(self.service,batch),
                            restart_prompt=batch['kind'] in ('process','download'),restart_token=uuid.uuid4().hex,
                            error="服务已停止，可继续。")
        finally:
            self._release_worker()
