"""A small application facade; scientific work stays in the existing services."""
from __future__ import annotations

import copy
import json
import threading
import uuid
from pathlib import Path

from litgraph.store import now


class ReaderService:
    def __init__(self, lab, *, search=None, translation=None, executor=None, start_worker=True):
        from .profiles import ProfileStore
        from .search import SearchService
        from .translation import TranslationService
        from .codex_executor import CodexCliExecutor
        from .scheduler import ReaderScheduler
        from .workflows import ReviewWorkflow

        self.lab, self.root = lab, Path(lab.root)
        self.closed = False
        self.lock = threading.RLock()
        self.profiles = ProfileStore(self.root)
        self.search_engine = search or SearchService(lab)
        self.translation = translation or TranslationService(self.root, lab.config)
        self.executor = executor or CodexCliExecutor(self.root, lab.config.get("reader", {}))
        self.reviews = ReviewWorkflow(self)
        from .research import ResearchWorkflow
        self.research = ResearchWorkflow(self)
        from .novelty.service import NoveltyService
        self.novelty = NoveltyService(self)
        from .expansion import ExpansionService
        self.expansion = ExpansionService(self)
        from .knowledge import KnowledgeLibrary
        self.knowledge=KnowledgeLibrary(self)
        from .corpus_tree import CorpusTreeService
        self.corpus_tree=CorpusTreeService(self)
        from .evidence_trace import EvidenceTrace
        from .proposals import Proposals
        self.evidence_trace = EvidenceTrace(self)
        self.proposals = Proposals(self)
        from .dualrag.flow import DualReview
        self.dual_review = DualReview(self)
        from .source_suggestions import Suggestions
        self.suggestions=Suggestions(self)
        self.search_engine.on_index=self.knowledge.sync_publications
        self.scheduler = ReaderScheduler(self, start=start_worker)
        if start_worker and hasattr(self.search_engine,'start_background'):self.search_engine.start_background()

    def status(self):
        return {"codex": self.executor.status(), "translation": self.translation.status(),
                "index": self.search_engine.status(), "config_hash": self.profiles.get()["hash"]}

    def search(self, query, offset=0, limit=20, *, screening="topic", document_type=None, field="auto",operator="all",directions=None):
        options = {"screening": screening} if screening != "topic" else {}
        if field != "auto":
            options["field"] = field
        if operator!='all':options["operator"]=operator
        from .evidence_sources import literature_role
        if document_type or directions:
            if document_type not in {None,"review","book","research","article","unknown"} or not 1<=limit<=200 or offset<0:
                raise ValueError("INVALID_DOCUMENT_FILTER")
            scope=None
            if directions:
                from .research_space import map_scope
                scope=map_scope(self,query,directions)
                allowed={k for k,v in scope["papers"].items() if set(v['paths']).intersection(directions)}
            rows=[]
            cursor=0
            page_key=None
            while True:
                page=self.search_engine.search(query,offset=cursor,limit=200,**options)
                if cursor and page_key!=page.get("page_key"):
                    raise ValueError("检索期间索引已更新，请重新检索。")
                page_key=page.get("page_key")
                rows.extend(r for r in page["results"] if (not document_type or literature_role(r.get("paper",r))==document_type)
                            and (not scope or r["paper_id"] in allowed))
                cursor+=len(page["results"])
                if not page["results"] or cursor>=page["total"]:break
            needs_check=[r for r in rows if r.get("relevance",{}).get("status") in {"needs_review","out_of_scope"}]
            result={**page,"results":rows[offset:offset+limit],"offset":offset,"limit":limit,"total":len(rows),
                    "screened_out":needs_check[:200] if not offset else [],"screened_out_total":len(needs_check)}
            if scope:
                from review_writing.store import digest
                result.update(page_key=digest([page_key,scope['id'],directions,document_type]),map_id=scope['id'])
        else:
            result = self.search_engine.search(query, offset=offset, limit=limit, **options)
        for row in result["results"]:
            row["document_type"]=literature_role(row.get("paper",row))
            row["pdf_url"] = "/api/v1/reader/readings/" + row["reading_id"] + "/pdf"
        return result

    def papers(self, q="", status="", offset=0, limit=20, fulltext="available"):
        if offset < 0 or not 1 <= limit <= 200:
            raise ValueError("INVALID_PAGINATION")
        if status not in {"", "all", "ready", "unprocessed", "processing", "attention"}:
            raise ValueError("INVALID_PROCESSING_STATUS")
        if fulltext not in {"available", "missing", "unverified", "all"}:
            raise ValueError("INVALID_PDF_FILTER")
        from .catalog import paper_page
        return paper_page(self, q, status, offset, limit, fulltext)

    def batches(self):
        return self.lab.store.list("reader_batches")

    def batch_summaries(self,offset=0,limit=50):
        if offset<0 or not 1<=limit<=200:raise ValueError('INVALID_PAGINATION')
        with self.lab.store.tx() as db:
            total=db.execute("SELECT count(*) FROM records WHERE kind='reader_batches'").fetchone()[0]
            rows=db.execute("""SELECT json_remove(data,'$.profile_snapshot','$.result') AS compact,
                json_extract(data,'$.profile_snapshot.profile.defaults') AS defaults FROM records
                WHERE kind='reader_batches' ORDER BY
                CASE WHEN json_extract(data,'$.status') IN ('running','queued') THEN 0 ELSE 1 END,
                json_extract(data,'$.updated_at') DESC LIMIT ? OFFSET ?""",(limit,offset)).fetchall()
        values=[]
        for row in rows:
            b=json.loads(row['compact']);b['profile_snapshot']={'profile':{'defaults':json.loads(row['defaults'] or '{}')}};values.append(b)
        return {'batches':values,'total':total,'offset':offset,'next_offset':offset+limit if offset+limit<total else None}

    def selection_preview(self,paper_ids,reprocess=False):
        from .catalog import selection_preview
        if len(set(paper_ids)) > 5000:
            raise ValueError('TOO_MANY_PAPERS')
        return selection_preview(self, paper_ids, reprocess)

    def batch(self, batch_id):
        return self.lab.store.get("reader_batches", batch_id)

    def processing_diagnostic(self, task_id):
        task = self.lab.reading.task(task_id)
        reading = self.lab.reading.get(task['reading_id'])
        root = Path(reading['package_path']).resolve()
        path = (root / 'source_map.json').resolve()
        if not path.is_relative_to((self.root / 'readings').resolve()) or not path.is_relative_to(root):
            raise ValueError('原文解析记录路径无效')
        if not path.is_file():
            return {'pages':[], 'message':'本篇尚未生成原文解析记录。'}
        source = json.loads(path.read_text(encoding='utf-8-sig'))
        if source.get('paper',{}).get('sha256') != reading['pdf_sha256']:
            raise ValueError('解析记录与此任务的 PDF 版本不一致')
        coverage = source.get('coverage',{})
        pages = sorted({p for field in ('unresolved_pages','scanned_pages','unreadable_pages')
                        for p in coverage.get(field,[]) if type(p) is int and 1 <= p <= len(source.get('pages',[]))})
        file = self.lab.store.get('files', reading['file_id'])
        url = self.lab.file_view(file)['pdf_url'] if file.get('sha256')==reading['pdf_sha256'] else None
        return {'pages':pages, 'pdf_url':url, 'message':f"已解析 {len(source.get('pages',[]))} 页。"
                + ('以下页码来自本篇的原始解析记录。' if pages else '解析记录中没有缺少文字的页面。')}

    def save_batch(self, batch_id, **changes):
        with self.lock:
            batch = self.batch(batch_id)
            # Worker snapshots must never undo a newer user pause/cancel.
            # Explicit resume is handled by control(), under this same lock.
            if batch['status'] in {'paused', 'cancelled'} and changes.get('status') not in {None, 'paused', 'cancelled'}:
                changes.pop('status', None)
                changes.pop('error', None)
            batch.update(changes, updated_at=now())
            return self.lab.store.put("reader_batches", batch)

    def _new_batch(self, kind, paper_ids, **options):
        batch = {"id": "readerbatch_" + uuid.uuid4().hex[:20], "kind": kind, "status": "queued",
                 "paper_ids": paper_ids, "items": [], "jobs": [], "errors": [], "progress": 0,
                 "created_at": now(), "updated_at": now(), **options}
        self.lab.store.put("reader_batches", batch)
        self.scheduler.wake()
        return batch

    def update_batch_item(self, batch_id, task_id, **changes):
        """Merge one worker's result without overwriting sibling progress."""
        with self.lock:
            batch = self.batch(batch_id)
            item = next((i for i in batch['items'] if i.get('task_id') == task_id), None)
            if item is None:
                raise ValueError('STALE_BATCH_ITEM: task no longer belongs to batch')
            item.update(copy.deepcopy(changes))
            return self.save_batch(batch_id, items=batch['items'])

    def generation_progress(self, batch_id, task_id, generation, *, worker_id=None):
        with self.lock:
            result = self.update_batch_item(batch_id, task_id, generation=generation)
            if worker_id is None:  # Keep the serial API compatible for legacy callers.
                result = self.save_batch(batch_id, generation=generation)
            return result

    def _paper_ids(self, paper_ids):
        # Resolve aliases for a single request with one SQLite snapshot.
        with self.lab.store.tx() as db:
            rows=db.execute("""SELECT j.value,p.id FROM json_each(?) j
                LEFT JOIN aliases a ON a.alias=j.value
                LEFT JOIN papers p ON p.id=coalesce(a.paper_id,j.value) ORDER BY j.key""",
                (json.dumps(list(paper_ids)),)).fetchall()
        if any(pid is None for _,pid in rows):
            raise KeyError('所选文献不存在，请刷新后检查')
        ids = list(dict.fromkeys(pid for _,pid in rows))
        if not 1 <= len(ids) <= 5000:
            raise ValueError("SELECT_1_TO_5000_PAPERS")
        return ids

    def process(self, paper_ids, reprocess=False, models=None, request_id=None, *, snapshot=None, origin=None):
        from .profiles import batch_profile
        ids = self._paper_ids(paper_ids)
        config = batch_profile(snapshot or self.profiles.get(), models)
        # PDF validation takes place per item in reading.create, outside the UI lock.
        if len(ids)==1 and not origin and not request_id and not self.lab.primary_file(ids[0]):
            raise ValueError("所选文献没有已核验的可用 PDF，未创建处理任务")
        with self.lock:
            with self.lab.store.tx() as db:
                rows=db.execute("""SELECT data FROM records WHERE kind='reader_batches' AND
                  (json_extract(data,'$.status') IN ('queued','running','waiting_user','paused')
                   OR json_extract(data,'$.origin')=? OR json_extract(data,'$.process_request')=?)""",
                  (origin,request_id)).fetchall()
            batches=[json.loads(row[0]) for row in rows]
            if request_id:
                old = next((b for b in batches if b.get('process_request')==request_id),None)
                if old:
                    if old.get('requested_ids')!=ids or old.get('reprocess')!=reprocess or old.get('requested_models')!=models:
                        raise ValueError('请求标识已用于另一批文献')
                    return old
            owner = next((b for b in batches if origin and b.get('origin')==origin),None)
            if owner:
                ids=[i for i in ids if i not in owner['paper_ids']]
                if not ids or owner['status']=='cancelled':
                    return owner
            requested = ids[:]
            for batch in batches:
                if batch["kind"] == "process" and batch["status"] in {"queued", "running", "waiting_user", "paused"} and batch.get("reprocess", False) == reprocess and set(batch["paper_ids"]) == set(ids):
                    return batch
            for batch in batches:
                if batch['status'] not in {'queued', 'running', 'waiting_user', 'paused'} or not (batch['kind']=='process' or batch.get('process')):
                    continue
                settled = {self.lab.canonical_paper_id(i['paper_id']) for i in batch.get('items', []) if i['status'] in {'completed', 'failed', 'skipped'}}
                occupied = {self.lab.canonical_paper_id(pid) for pid in batch['paper_ids']} - settled
                if occupied.intersection(ids):
                    ids = [x for x in ids if x not in occupied]
                    if not ids:
                        return batch
            if owner:
                status = 'queued' if owner['status'] in ('completed','partial','failed') else owner['status']
                saved=self.save_batch(owner['id'],paper_ids=owner['paper_ids']+ids, status=status)
                self.scheduler.wake()
                return saved
            return self._new_batch("process",ids,reprocess=reprocess,profile_snapshot=config,origin=origin,
                                   requested_ids=requested,process_request=request_id,requested_models=models)

    def download(self, paper_ids, process=False, session_id=None):
        if session_id:
            session = self.lab.store.get("reader_reviews",session_id)
            if session.get("source_policy")=="existing" or "evidence_sources" in (session.get("research") or {}):
                raise ValueError("EXISTING_SOURCES_ONLY: 综述仅使用已有材料")
        if session_id and self.reviews.local_only(self.lab.store.get('reader_reviews',session_id)):
            raise ValueError('LOCAL_ONLY_SOURCE_POLICY: review download disabled')
        ids = self._paper_ids(paper_ids)
        if session_id:
            self.reviews.get(session_id)  # Validate before creating any job.
        with self.lock:
            for batch in self.batches():
                if batch["kind"] == "download" and batch["status"] in {"queued", "running", "waiting_user", "paused"} and batch.get("session_id") == session_id and set(batch["paper_ids"]) == set(ids) and batch.get("process") == process:
                    return batch
            return self._new_batch("download", ids, process=process, session_id=session_id,
                                   profile_snapshot=self.profiles.get())

    def control(self, batch_id, action):
        with self.lock:
            batch = self.batch(batch_id)
            if action in {'pause','cancel'} and batch['status'] in {'cancelled','completed'}:
                return batch
            if action in {"resume", "resume_pending"}:
                if batch["status"] == "cancelled":
                    raise ValueError("CANCELLED_BATCH_CANNOT_RESUME")
                if batch["status"] == "completed":
                    return batch
                generation=batch.get('generation') or {}
                if action=='resume_pending' and (batch['status']=='failed' or
                    (batch['status']=='paused' and (generation.get('status')=='failed' or generation.get('attempt',0)>=3))):
                    path=Path(batch.get('last_submission') or '')
                    if path.is_file() and path.resolve().is_relative_to((self.root/'.state/reader/submissions').resolve()):
                        rejected=json.loads(path.read_text(encoding='utf-8'))
                        if rejected.get('validation_error'):
                            for item in batch.get('items',[]):
                                if (item.get('task_id')==rejected.get('task_id') and item['status']=='pending'
                                    and self.lab.reading.get(item['reading_id'])['status']!='ready'
                                    and self.lab.reading.task(item['task_id'])['stage']==generation.get('stage')):
                                    item.update(status='failed',error=rejected['validation_error'],failure_kind='validation',last_submission=str(path))
                if batch['kind']=='download' and batch['status']=='partial' and action=='resume':
                    # Retry only missing originals. Keep the earlier receipts
                    # available for audit rather than relaunching completed jobs.
                    missing=[pid for pid in batch['paper_ids'] if not self.lab.primary_file(pid)
                             and not any(i['paper_id']==pid and i['status'] in {'completed','skipped'} for i in batch['items'])]
                    if missing:
                        batch.setdefault('previous_downloads',[]).append({
                            'jobs':batch['jobs'],'errors':batch.get('errors',[]),'at':now()})
                        batch.update(jobs=[],download_pending=missing,download_round=batch.get('download_round',0)+1)
                        batch.pop('result',None)
                        batch.pop('download_counts',None)
                        batch['items']=[i for i in batch['items'] if i['paper_id'] not in missing or i.get('task_id')]
                batch.update(status="queued", error=None,restart_prompt=False)
                for item in batch.get("items", []):
                    if item.get("task_id") and self.scheduler.active_batch_id != batch_id and not self.scheduler.task_active(item['task_id']):
                        self.scheduler.recover_task(self.lab.reading, item["task_id"])
                    if item.get("status") == "failed" and action == 'resume':
                        self._retry_item(item)
                for jid in batch.get("jobs", []):
                    job = self.lab.job(jid)
                    if job["status"] in {"paused", "partial", "failed", "waiting_user"}:
                        self.lab.resume(jid)
            elif action == "pause":
                batch["status"] = "paused"
                for jid in batch.get("jobs", []):
                    self.lab.pause(jid)
            elif action == "cancel":
                batch["status"] = "cancelled"
                for jid in batch.get("jobs", []):
                    self.lab.cancel(jid)
                if self.scheduler.paper_workers:
                    self.scheduler.paper_workers.cancel_batch(batch_id)
                if self.scheduler.active_batch_id == batch_id:
                    self.scheduler.cancel_work('batch',batch_id)
            else:
                raise ValueError("INVALID_BATCH_ACTION")
            batch["updated_at"] = now()
            self.lab.store.put("reader_batches", batch)
        self.scheduler.wake()
        return batch

    def _retry_item(self, item):
        # A failure before reading creation has no task for a worker to claim.
        # Re-enter initialization, also when the user replaced the primary PDF.
        task = self.lab.reading.task(item['task_id']) if item.get('task_id') else None
        primary = self.lab.primary_file(item['paper_id'])
        if primary is None:
            item.update(status='failed', error='没有已核验的可用 PDF：'+item['paper_id'])
            return
        if task and task.get('pdf_sha256') and task['pdf_sha256'] != primary.get('sha256'):
            previous = item.setdefault('previous_task_ids', [])
            if task['id'] not in previous:
                previous.append(task['id'])
            for key in ('reading_id','task_id','last_submission','generation','worker','stage'):
                item.pop(key,None)
            task = None
        if task and task['status'] in {'failed','needs_attention','sync_failed'}:
            self.lab.reading.resume(task['id'])
        item.update(status='pending',error=None)

    def retry_items(self,batch_id,paper_ids):
        ids=set(self._paper_ids(paper_ids))
        with self.lock:
            batch=self.batch(batch_id)
            if batch['status']=='cancelled':raise ValueError('CANCELLED_BATCH_CANNOT_RESUME')
            if not ids.issubset(set(batch['paper_ids'])):raise ValueError('PAPER_OUTSIDE_BATCH')
            matched = False
            for item in batch.get('items',[]):
                if item['paper_id'] in ids and item['status']=='failed':
                    self._retry_item(item)
                    matched = True
            if not matched:
                return batch
            batch.update(status='queued',error=None,updated_at=now())
            self.lab.store.put('reader_batches',batch)
        self.scheduler.wake()
        return batch

    def graph(self, paper_id):
        pid = self.lab.paper(paper_id)["id"]
        existing = next((g for g in self.lab.list_graphs() if self.lab.canonical_paper_id(g["seed_id"]) == pid), None)
        return self.lab.graph(existing["id"]) if existing else self.lab.create_graph(pid)

    def candidates(self, query, limit=20):
        warnings, term = [], query.strip()
        if not term:
            raise ValueError("TOPIC_REQUIRED")
        if any("\u3400" <= char <= "\u9fff" for char in term):
            try:
                term = self.translation.translate(term, source="zh", target="en")["translated_text"]
            except ValueError as exc:
                warnings.append(str(exc))
        found = self.lab.providers.search_topic(term, limit=limit)
        warnings.extend(found.get("warnings", []))
        rows = []
        for candidate in found["candidates"]:
            paper = self.lab.store.upsert_paper(candidate)
            row = {"paper_id": paper["id"], "paper": paper, "translated_title": "", "translated_abstract": ""}
            try:
                row["translated_title"] = self.translation.translate(paper["title"])["translated_text"]
                if paper.get("abstract"):
                    row["translated_abstract"] = self.translation.translate(paper["abstract"])["translated_text"]
            except ValueError as exc:
                row["translation_error"] = str(exc)
            rows.append(row)
        from .relevance import screen_results
        accepted, held = screen_results(query, rows)
        return {"candidates": accepted + held, "warnings": list(dict.fromkeys(warnings)), "query": query, "search_query": term}

    def reading_pdf(self, reading_id):
        return self.lab.reading.asset(reading_id, "source/original.pdf")

    def source_map(self, reading_id):
        reading = self.lab.reading.get(reading_id)
        # Validate the registered package before reading its internal source map.
        self.reading_pdf(reading_id)
        return json.loads((Path(reading["package_path"]) / "source_map.json").read_text(encoding="utf-8-sig"))

    def close(self):
        if self.closed:
            return
        self.closed = True
        self.scheduler.close()
        self.expansion.close()
        if hasattr(self.search_engine,'close'):self.search_engine.close()
        close = getattr(self.translation, "close", None)
        if close:
            close()

