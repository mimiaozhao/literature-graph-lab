"""Graph-owned task registry and handoff to the isolated reading backend.

Only this coordinator writes graph records. Reading workers own their package
files and indexes and receive versioned requests through ReadingBackend.call.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

from litgraph.store import now, dumps, doi_normalize
from litreading import PROCESSING_VERSION
from litreading.generation import instructions, output_schema


def digest(value):
    return hashlib.sha256(dumps(value).encode("utf-8")).hexdigest()


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(path)


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def process_identity():
    import psutil
    return {"owner_pid": os.getpid(), "owner_started": psutil.Process().create_time()}


def owner_alive(task):
    import psutil
    try:
        return psutil.Process(task.get("owner_pid", 0)).create_time() == task.get("owner_started")
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return False


def claimable(task):
    return task["status"]=="awaiting_generation" or (
        task["status"]=="leased" and (task.get("lease") or {}).get("expires_at",0)<=time.time())


@contextmanager
def package_lock(path, *, wait=True):
    """Qdrant local mode and package publication have a single writer/process."""
    import msvcrt
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as stream:
        if stream.tell() == 0:
            stream.write(b"0"); stream.flush()
        while True:
            try:
                stream.seek(0); msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError as exc:
                if not wait:
                    import errno
                    if exc.errno not in (errno.EACCES, errno.EAGAIN):
                        raise
                    raise BlockingIOError("Worker lock is in use") from exc
                time.sleep(.05)
        try:
            yield
        finally:
            stream.seek(0); msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)


class ReadingService:
    def __init__(self, lab, *, recover_background=True):
        from litreading.backend import ReadingBackend
        self.lab, self.store = lab, lab.store
        self.root = lab.root / "readings"
        self.root.mkdir(exist_ok=True)
        self.backend = ReadingBackend(lab.root, lab.config)
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="litreading")
        self.lock = threading.RLock()
        self.futures = {}
        self.closed = False
        if not recover_background:
            return
        # Waiting for generation needs no active worker. Only recover abandoned local work.
        with self.store.tx() as db:
            pending=db.execute("""SELECT data FROM records WHERE kind='reading_tasks'
                AND json_extract(data,'$.status') IN ('queued','preparing','indexing') ORDER BY rowid""").fetchall()
        # Opening the reader must not immediately refill a nearly full volume
        # with queued PDF extraction work. Keep the queue for a later startup.
        can_recover = not pending or self._has_workspace_space()
        for raw, in pending:
            task=json.loads(raw)
            if task["status"] in ("preparing", "indexing") and not owner_alive(task):
                task.update(status="queued", error="Recovered interrupted local processing", updated_at=now())
                with self.store.tx() as db:
                    changed=db.execute("UPDATE records SET data=? WHERE kind='reading_tasks' AND id=? AND data=?",
                                       (dumps(task),task["id"],raw))
                    if not changed.rowcount:continue
            if task["status"] == "queued" and can_recover:
                self._schedule(task["id"])
        for handoff in self.store.list("reading_handoffs"):
            if handoff["status"] != "completed":
                try:
                    record=self.store.get("files",handoff["file_id"])
                except KeyError:
                    handoff.update(status="failed",error="找不到交接的 PDF 记录，请重新导入正文。",updated_at=now())
                    self.store.put("reading_handoffs",handoff)
                    continue
                self.on_download(record, handoff.get("graph_id"), handoff.get("source_job_id"))

    def on_download(self, record, graph_id, source_job_id):
        hid = "handoff_" + digest([record["id"], graph_id, source_job_id])[:24]
        handoff = {"id": hid, "file_id": record["id"], "graph_id": graph_id,
                   "source_job_id": source_job_id, "status": "pending", "updated_at": now()}
        self.store.put("reading_handoffs", handoff)
        try:
            queued = self.enqueue_file(record, graph_id, source_job_id)
            result = {"reading_id": queued["reading"]["id"],
                      "reading_task_id": (queued.get("task") or {}).get("id"), "reading_handoff_id": hid}
            handoff.update(status="completed", **result)
        except Exception as exc:
            result = {"reading_handoff_id": hid, "reading_error": str(exc)}
            handoff.update(status="failed", error=str(exc))
        self.store.put("reading_handoffs", handoff)
        return result

    def _tx_get(self, db, kind, key):
        row = db.execute("SELECT data FROM records WHERE kind=? AND id=?", (kind, key)).fetchone()
        if row is None:
            raise KeyError(key)
        return json.loads(row[0])

    def _tx_put(self, db, kind, value):
        db.execute("INSERT OR REPLACE INTO records VALUES(?,?,?)", (kind, value["id"], dumps(value)))

    def list(self, paper_id=None, graph_id=None):
        if paper_id is not None:
            paper_id = self.store.paper(paper_id)["id"]
        members = None
        if graph_id is not None:
            self.store.get("graphs", graph_id)
            members = set(self.store.node_ids(graph_id))
        with self.store.tx() as db:aliases=dict(db.execute('SELECT alias,paper_id FROM aliases'))
        from litreading.publication import publication_key
        return sorted([r for r in self.store.list("readings")
                if (paper_id is None or aliases.get(r['paper_id'],r['paper_id']) == paper_id)
                and (members is None or aliases.get(r['paper_id'],r['paper_id']) in members)],key=publication_key,reverse=True)

    def get(self, reading_id):
        return self.store.get("readings", reading_id)

    def tasks(self, status=None):
        return [t for t in self.store.list("reading_tasks") if status is None or t["status"] == status]

    def task(self, task_id):
        return self.store.get("reading_tasks", task_id)

    def _check_graph(self, graph_id, paper_id):
        if graph_id is not None:
            self.store.get("graphs", graph_id)
            if paper_id not in self.store.node_ids(graph_id):
                raise ValueError("阅读文献必须属于指定图谱")

    def create(self, paper_ids, graph_id=None, source_job_id=None, reprocess=False, profile_snapshot=None):
        from litreader.profiles import freeze_profile
        profile_snapshot = freeze_profile(profile_snapshot, self.lab.root)
        if not isinstance(paper_ids, list) or not 1 <= len(paper_ids) <= 10:
            raise ValueError("每批阅读任务须包含 1–10 篇文献")
        # Preflight the complete batch, so an invalid item cannot partially enqueue it.
        files = []
        for pid in dict.fromkeys(paper_ids):
            paper = self.store.paper(pid)
            self._check_graph(graph_id, paper["id"])
            record = self.lab._cached_file(paper["id"])
            if record is None:
                raise ValueError("没有已核验的可用 PDF：" + paper["id"])
            files.append(record)
        readings, tasks = [], []
        for record in files:
            result = self.enqueue_file(record, graph_id, source_job_id, reprocess, profile_snapshot)
            readings.append(result["reading"])
            if result.get("task"):
                tasks.append(result["task"])
        return {"readings": readings, "tasks": tasks}

    def enqueue_file(self, record, graph_id=None, source_job_id=None, reprocess=False, profile_snapshot=None):
        from litreader.profiles import freeze_profile
        profile_snapshot = freeze_profile(profile_snapshot, self.lab.root)
        processing_version = PROCESSING_VERSION + "+profile-" + profile_snapshot["hash"][:12]
        if reprocess:
            processing_version += "-run-" + uuid.uuid4().hex[:12]
        if not self.lab.is_primary_eligible(record):
            raise ValueError("请先确认论文主文 PDF，补充材料不能自动进入阅读队列")
        path = self.lab.verified_file_path(record, force_hash=True)
        if path is None:
            raise ValueError("PDF 身份、路径或 SHA256 校验未通过")
        paper = self.store.paper(record["paper_id"])
        self._check_graph(graph_id, paper["id"])
        with self.lock, self.store.tx() as db:
            db.execute("BEGIN IMMEDIATE")
            candidates = [json.loads(row[0]) for row in db.execute("""
                SELECT r.data FROM records r LEFT JOIN aliases a ON a.alias=json_extract(r.data,'$.paper_id')
                WHERE r.kind='readings' AND coalesce(a.paper_id,json_extract(r.data,'$.paper_id'))=?
                AND json_extract(r.data,'$.pdf_sha256')=?""",(paper['id'],record['sha256']))]
            from litreading.publication import publication_key
            candidates.sort(key=publication_key,reverse=True)
            match = None if reprocess else next((r for r in candidates
                          if r["pdf_sha256"] == record["sha256"] and r["status"] == "ready"
                          and (r["processing_version"].split("+", 1)[0] == PROCESSING_VERSION or r["processing_version"].startswith("legacy-"))), None)
            if match is None and not reprocess:
                match = next((r for r in candidates if r["pdf_sha256"] == record["sha256"]
                              and r["processing_version"].split("+", 1)[0] == PROCESSING_VERSION), None)
            if match is None:
                rid = "reading_" + digest([paper["id"], record["sha256"], processing_version])[:24]
                tid = "readtask_" + uuid.uuid4().hex[:24]
                match = {"id": rid, "paper_id": paper["id"], "reading_paper_id": "P-" + record["sha256"][:12],
                         "pdf_sha256": record["sha256"], "source_version_id": "sha256:" + record["sha256"],
                         "processing_version": processing_version, "file_id": record["id"],
                         "profile_snapshot": copy.deepcopy(profile_snapshot), "profile_hash": profile_snapshot["hash"],
                         "pdf_url": "/api/v1/files/" + record["id"], "package_path": str(self.root / rid),
                         "status": "pending", "task_id": tid, "graph_ids": [], "source_job_ids": [],
                         "sync": {}, "created_at": now(), "updated_at": now()}
                task = {"id": tid, "reading_id": rid, "paper_id": paper["id"], "file_id": record["id"],
                        "pdf_sha256": record["sha256"], "stage": "cards", "status": "queued",
                        "revision": 0, "lease": None, "error": None, "created_at": now(), "updated_at": now()}
                task["profile_snapshot"], task["profile_hash"] = copy.deepcopy(profile_snapshot), profile_snapshot["hash"]
                self._tx_put(db, "reading_tasks", task)
            else:
                task = self._tx_get(db, "reading_tasks", match["task_id"]) if match.get("task_id") else None
                if task and task["status"] == "cancelled" and match["status"] != "ready":
                    task = {**task, "id": "readtask_" + uuid.uuid4().hex[:24], "status": "queued", "revision": 0,
                            "lease": None, "error": None, "created_at": now(), "updated_at": now()}
                    match["task_id"] = task["id"]
                    self._tx_put(db, "reading_tasks", task)
            if graph_id and graph_id not in match["graph_ids"]:
                match["graph_ids"].append(graph_id)
            if source_job_id and source_job_id not in match["source_job_ids"]:
                match["source_job_ids"].append(source_job_id)
            match["updated_at"] = now()
            self._tx_put(db, "readings", match)
        if match["status"] == "ready" and graph_id:
            try:
                self.sync(graph_id, match["id"])
            except Exception as exc:
                self._sync_error(match["id"], graph_id, exc)
        elif task and task["status"] == "queued":
            self._schedule(task["id"])
        return {"reading": self.get(match["id"]), "task": self.task(task["id"]) if task else None}

    def _has_workspace_space(self):
        return shutil.disk_usage(self.root).free >= 2 * 1024**3

    def _schedule(self, tid):
        with self.lock:
            if self.closed:
                return
            future = self.futures.get(tid)
            if future is None or future.done():
                self.futures[tid] = self.executor.submit(self._run, tid)
            elif self.task(tid)["status"] == "queued":
                future.add_done_callback(lambda _: self._schedule(tid))

    def _update_task(self, tid, **values):
        with self.store.tx() as db:
            db.execute("BEGIN IMMEDIATE")
            task = self._tx_get(db, "reading_tasks", tid)
            if task["status"] == "cancelled":
                return task
            task.update(values, updated_at=now())
            self._tx_put(db, "reading_tasks", task)
            return task

    def _run(self, tid):
        try:
            with self.store.tx() as db:
                db.execute("BEGIN IMMEDIATE")
                task = self._tx_get(db, "reading_tasks", tid)
                if task["status"] != "queued":
                    return
                if not self._has_workspace_space():
                    task.update(status="needs_attention", error="文献库所在磁盘可用空间不足 2 GB，已停止准备阅读包。释放空间后可重试。", updated_at=now())
                    self._tx_put(db, "reading_tasks", task)
                    return
                task.update(status="indexing" if task["stage"] == "index" else "preparing", **process_identity(), updated_at=now())
                self._tx_put(db, "reading_tasks", task)
            reading = self.get(task["reading_id"])
            root = Path(reading["package_path"])
            with package_lock(root / ".worker.lock"):
                if self.task(tid)["status"] == "cancelled":
                    return
                if task["stage"] == "index":
                    self._publish(reading)
                    return
                from litreading.parser import parse_pdf
                record = self.store.get("files", reading["file_id"])
                pdf = self.lab.verified_file_path(record, force_hash=True)
                if pdf is None:
                    raise ValueError("来源 PDF 已失效，无法处理阅读任务")
                if not (root / "source_map.json").exists():
                    parse_pdf(pdf, root, self.store.paper(reading["paper_id"]), reading["pdf_sha256"])
                from litreading.validation import validate_source, blocking_source_pages, repair_collapsed_boxes
                try:
                    source = validate_source(root)
                except ValueError as exc:
                    if task['stage'] != 'cards' or not str(exc).startswith('SOURCE_BBOX_INVALID:'):
                        raise
                    source = repair_collapsed_boxes(root)
                self._check_source_identity(reading, source)
                blocked = blocking_source_pages(root, source)
                if blocked:
                    detail = '、'.join(map(str, blocked))
                    self._update_task(tid, status="needs_attention",
                        error=f"SOURCE_REPAIR_REQUIRED: 第 {detail} 页缺少可靠文本。请核对原页，补充带文字层的主文 PDF 或完成 OCR 核验后重试。")
                    return
                self._write_bundle(reading, task["stage"])
                self._update_task(tid, status="awaiting_generation", error=None)
        except Exception as exc:
            self._update_task(tid, status="failed", error=str(exc))

    def _write_bundle(self, reading, stage):
        root = Path(reading["package_path"])
        task = self.task(reading["task_id"])
        bundle = {"schema_version": "reading-task-1.0", "task_id": task["id"], "reading_id": reading["id"],
                  "paper_id": self.store.canonical(reading["paper_id"]), "reading_paper_id": reading["reading_paper_id"],
                  "pdf_sha256": reading["pdf_sha256"], "source_version_id": reading["source_version_id"],
                  "stage": stage, "revision": task["revision"], "package_path": str(root),
                  "source_map": str(root / "source_map.json"), "pdf_path": str(root / "source" / "original.pdf"),
                  "cards_path": str(root / "cards.json") if stage == "layers" else None,
                  "instructions": instructions(stage, reading.get("profile_snapshot")), "executor": "codex_conversation",
                  "output_schema": output_schema(stage), "profile_hash": reading.get("profile_hash"),
                  "profile_snapshot": reading.get("profile_snapshot"), "processing_version": reading["processing_version"]}
        if (root / 'ocr_page_context.json').is_file():
            from litreading.ocr_pages import verified_labels
            labels=verified_labels(root, read_json(root/'source_map.json'))
            bundle['ocr_page_context']={'pages':list(labels.values()), 'instruction':
                'These image-bound OCR labels were checked against the original figure. Inspect the complete '
                'page images, including their legends. These are visual context, not native-text quotation nodes.'}
        write_json(root / "task_bundle.json", bundle)
        return bundle

    def claim(self, task_id=None, owner="codex", lease_seconds=1800):
        if not owner.strip() or not 30 <= lease_seconds <= 86400:
            raise ValueError("owner 不能为空；lease_seconds 须为 30–86400")
        with self.lock, self.store.tx() as db:
            db.execute("BEGIN IMMEDIATE")
            candidates = [self._tx_get(db, "reading_tasks", task_id)] if task_id else [json.loads(r[0]) for r in db.execute("SELECT data FROM records WHERE kind='reading_tasks' ORDER BY rowid")]
            task = next((t for t in candidates if claimable(t)), None)
            if task is None:
                if task_id:
                    raise ValueError("任务尚未等待生成，或已由其他执行器领取")
                return {"status": "empty", "task": None}
            task.update(status="leased", lease={"token": uuid.uuid4().hex, "owner": owner,
                                               "expires_at": time.time() + lease_seconds}, updated_at=now())
            self._tx_put(db, "reading_tasks", task)
        try:
            reading = self.get(task["reading_id"])
            bundle = self._write_bundle(reading, task["stage"])
        except Exception:
            self.release(task["id"],task["lease"]["token"],reason="生成材料准备失败，修复后可重试。")
            raise
        return {"task": task, "bundle": bundle, "lease_token": task["lease"]["token"], "revision": task["revision"]}

    def release(self, task_id, lease_token, reason=""):
        """Release only the caller's unsubmitted generation lease for a safe retry."""
        with self.lock, self.store.tx() as db:
            db.execute("BEGIN IMMEDIATE")
            task = self._tx_get(db, "reading_tasks", task_id)
            if task["status"] != "leased":
                return task
            if (task.get("lease") or {}).get("token") != lease_token:
                raise ValueError("LEASE_MISMATCH: generation lease belongs to another executor")
            task.update(status="awaiting_generation", lease=None, revision=task["revision"] + 1,
                        error=reason or None, updated_at=now())
            self._tx_put(db, "reading_tasks", task)
        return task

    def _check_source_identity(self, reading, source):
        paper = source["paper"]
        if paper.get("sha256") != reading["pdf_sha256"] or paper.get("paper_id") != reading["reading_paper_id"]:
            raise ValueError("阅读包与交接的 PDF 版本或原文标识不一致")

    def _visual_check(self, root, source, review):
        if not isinstance(review, dict):
            raise ValueError("新文献须提交 visual_review 页面检查记录")
        pages = {p["pdf_page"] for p in source["pages"]}
        reviewed = review.get("reviewed_pages")
        if (not isinstance(reviewed, list) or any(type(p) is not int for p in reviewed)
                or set(reviewed) != pages or review.get("unresolved") != []):
            from litreader.visual_review import failure_message
            raise ValueError(failure_message(pages, review))
        from litreading.validation import blocking_source_pages
        if blocked := blocking_source_pages(root, source):
            raise ValueError(f"SOURCE_REPAIR_REQUIRED: 第 {blocked} 页需先修复原文解析")

    def submit(self, task_id, lease_token, revision, submission_id, result):
        from litreading.validation import validate_source, normalize_cards, validate_layers
        if not isinstance(result, dict) or not submission_id.strip():
            raise ValueError("须提供结果对象及 submission_id")
        receipt_id = "submit_" + digest([task_id, submission_id])
        payload_hash = digest([revision, result])
        with self.lock, self.store.tx() as db:
            db.execute("BEGIN IMMEDIATE")
            receipt = db.execute("SELECT data FROM records WHERE kind='reading_submissions' AND id=?", (receipt_id,)).fetchone()
            if receipt:
                if json.loads(receipt[0])["payload_hash"] != payload_hash:
                    raise ValueError("同一 submission_id 不可用于不同结果")
                return self._tx_get(db, "reading_tasks", task_id)
            task = self._tx_get(db, "reading_tasks", task_id)
            lease = task.get("lease") or {}
            if task["status"] != "leased" or lease.get("token") != lease_token or lease.get("expires_at", 0) <= time.time():
                raise ValueError("领取凭据无效或已过期，请重新领取")
            if task["revision"] != revision:
                raise ValueError("提交版本已过期")
            reading = self._tx_get(db, "readings", task["reading_id"])
            producer = "codex_cli" if lease.get("owner") == "litreader" else "codex_conversation"
            root = Path(reading["package_path"])
            source = validate_source(root)
            self._check_source_identity(reading, source)
            if task["stage"] == "cards":
                self._visual_check(root, source, result.get("visual_review"))
                cards = normalize_cards(source, result.get("cards", []))
                for card in cards:
                    card.update(human_verified=False, verification_status="machine_reviewed",
                                semantic_validation="machine_reviewed_not_independently_validated",
                                analysis_producer=producer)
                write_json(root / "cards.json", cards)
                write_json(root / "visual_review.json", result["visual_review"])
                task.update(stage="layers", status="awaiting_generation")
            elif task["stage"] == "layers":
                cards = read_json(root / "cards.json")
                layers = result.get("layers", {})
                validate_layers(source, cards, layers)
                layers = {key: layers.get("layers", layers)[key] for key in ("L0", "L1", "L2", "L3", "L4")}
                knowledge = {"schema_version": "2.1", "paper_id": source["paper"]["paper_id"],
                             "source_version_id": source["paper"]["version_id"], "cards": cards, "layers": layers,
                             "provenance": {"producer": producer, "created_at": now(),
                                            "processing_version": reading["processing_version"], "pdf_sha256": reading["pdf_sha256"],
                                            "profile_hash": reading.get("profile_hash"),
                                            "profile_snapshot": reading.get("profile_snapshot"),
                                            "source_map_sha256": hashlib.sha256((root / "source_map.json").read_bytes()).hexdigest(),
                                            "human_verified_cards": 0}}
                if (root/'ocr_page_context.json').is_file():
                    knowledge['provenance']['ocr_page_context_sha256'] = hashlib.sha256((root/'ocr_page_context.json').read_bytes()).hexdigest()
                write_json(root / "knowledge.json", knowledge)
                write_json(root / "layers.json", {"paper_id": source["paper"]["paper_id"],
                                                  "source_version_id": source["paper"]["version_id"], "layers": layers})
                for level, content in layers.items():
                    write_json(root / "layers" / (level + ".json"), content)
                task.update(stage="index", status="queued")
            else:
                raise ValueError("本阶段不接受生成结果")
            task.update(revision=revision + 1, lease=None, error=None, updated_at=now(),
                        producer={"kind": producer, "owner": lease["owner"]})
            self._tx_put(db, "reading_tasks", task)
            self._tx_put(db, "reading_submissions", {"id": receipt_id, "task_id": task_id, "payload_hash": payload_hash,
                                                    "revision": revision, "created_at": now()})
        if task["stage"] == "layers":
            self._write_bundle(reading, "layers")
        else:
            self._schedule(task_id)
        return self.task(task_id)

    def _publish(self, reading):
        from litreading.validation import validate_package, validate_source
        root = Path(reading["package_path"])
        self._check_source_identity(reading, validate_source(root))
        report = validate_package(root)
        input_hashes = {name: hashlib.sha256((root / (name + ".json")).read_bytes()).hexdigest()
                        for name in ("source_map", "knowledge")}
        manifest = self.backend.call("build", root)
        indexed = self.backend.call("validate", root)
        if not indexed.get("ok", False):
            raise ValueError("索引校验失败：" + dumps(indexed))
        if input_hashes != {name: hashlib.sha256((root / (name + ".json")).read_bytes()).hexdigest()
                            for name in ("source_map", "knowledge")}:
            raise ValueError("索引构建期间源文件发生变化，请重新校验阅读包")
        tid = reading.get("task_id")
        if tid and self.task(tid)["status"] == "cancelled":
            return
        with self.store.tx() as db:
            db.execute("BEGIN IMMEDIATE")
            if tid and self._tx_get(db, "reading_tasks", tid)["status"] == "cancelled":
                return
            # Preserve subscriptions added by another process during indexing.
            reading = self._tx_get(db, "readings", reading["id"])
            reading.update(status="ready", validation=report, index_fingerprint=manifest.get("fingerprint"),
                           source_map_sha256=input_hashes["source_map"], knowledge_sha256=input_hashes["knowledge"],
                           available_layers=["L0", "L1", "L2", "L3", "L4"], updated_at=now())
            self._tx_put(db, "readings", reading)
        reader=getattr(self.lab,'_reader',None)
        if reader and hasattr(reader.search_engine,'request_refresh'):reader.search_engine.request_refresh()
        failed = False
        for gid in reading["graph_ids"]:
            try:
                self.sync(gid, reading["id"])
            except Exception as exc:
                failed = True
                self._sync_error(reading["id"], gid, exc)
        if tid:
            self._update_task(tid, status="sync_failed" if failed else "completed", stage="sync" if failed else "done",
                              error="引用同步失败，可恢复而无需重新深读" if failed else None)

    def register(self, path, paper_id, graph_id=None):
        """Read legacy originals; create a managed snapshot/index without changing them."""
        from litreading.validation import validate_package, validate_source
        source_root = Path(path).resolve()
        source = validate_source(source_root)
        validate_package(source_root)
        paper = self.store.paper(paper_id)
        self._check_graph(graph_id, paper["id"])
        source_doi = doi_normalize(source["paper"].get("doi"))
        if source_doi and paper.get("doi") and source_doi != doi_normalize(paper["doi"]):
            raise ValueError("阅读包 DOI 与文献身份不一致")
        pdf = Path(source["paper"].get("source_path", "source/original.pdf"))
        pdf = pdf if pdf.is_absolute() else source_root / pdf
        # Identity is independently checked by the existing PDF importer when needed.
        matching = next((f for f in self.lab.files(paper["id"]) if f.get("sha256") == source["paper"]["sha256"]
                         and self.lab.verified_file_path(f, force_hash=True)), None)
        if matching is None:
            matching = self.lab.import_pdf(pdf, paper["id"])
        if self.lab.verified_file_path(matching, force_hash=True) is None:
            raise ValueError("阅读包原文未通过目标文献身份校验")
        version = "legacy-" + digest([hashlib.sha256((source_root / "source_map.json").read_bytes()).hexdigest(),
                                     hashlib.sha256((source_root / "knowledge.json").read_bytes()).hexdigest()])[:20]
        existing = next((r for r in self.list(paper["id"]) if r["pdf_sha256"] == matching["sha256"]
                         and r["processing_version"] == version), None)
        rid = existing["id"] if existing else "reading_" + digest([paper["id"], matching["sha256"], version])[:24]
        root = self.root / rid
        with package_lock(root / ".worker.lock"):
            # A different process may have registered this version while we waited.
            try:
                existing = self.get(rid)
            except KeyError:
                existing = None
            if existing and existing["status"] == "ready":
                if graph_id:
                    self.sync(graph_id, rid)
                return self.get(rid)
            if not existing:
                root.mkdir(exist_ok=True)
                # Copy only data, never dependencies, old indexes, scripts or executable content.
                for name in ("source_map.json", "knowledge.json", "layers.json", "raw_layout.json", "formula_catalog.json",
                             "formula_review.json", "extraction_corrections.json", "source_audit.json", "visual_review.json", "ocr_page_context.json"):
                    if (source_root / name).is_file():
                        shutil.copy2(source_root / name, root / name)
                for name in ("assets", "layers"):
                    if (source_root / name).is_dir():
                        shutil.copytree(source_root / name, root / name, dirs_exist_ok=True)
                (root / "source").mkdir(exist_ok=True)
                shutil.copy2(pdf, root / "source" / "original.pdf")
                if source["paper"].get("source_path") != "source/original.pdf":
                    source["paper"]["source_path"] = "source/original.pdf"
                    write_json(root / "source_map.json", source)
                reading = {"id": rid, "paper_id": paper["id"], "reading_paper_id": source["paper"]["paper_id"],
                           "pdf_sha256": matching["sha256"], "source_version_id": source["paper"]["version_id"],
                           "processing_version": version, "file_id": matching["id"], "pdf_url": "/api/v1/files/" + matching["id"],
                           "package_path": str(root), "legacy_path": str(source_root), "status": "pending",
                           "task_id": None, "graph_ids": [graph_id] if graph_id else [], "source_job_ids": [], "sync": {},
                           "created_at": now(), "updated_at": now()}
                self.store.put("readings", reading)
            else:
                reading = existing
            self._publish(reading)
        return self.get(rid)

    def _ready(self, rid):
        reading = self.get(rid)
        if reading["status"] != "ready":
            raise ValueError("阅读包尚未完成校验与入库")
        from litreading.verified_cache import verified_source
        root = Path(reading["package_path"])
        source = verified_source(root)
        self._check_source_identity(reading, source)
        for name in ("source_map", "knowledge"):
            if hashlib.sha256((root / (name + ".json")).read_bytes()).hexdigest() != reading.get(name + "_sha256"):
                raise ValueError("阅读产物已变化；须登记新版本并重建索引")
        return reading, root

    def _read(self, rid, operation, **kwargs):
        reading, root = self._ready(rid)
        with package_lock(root / ".worker.lock"):
            result = self.backend.call(operation, root, **kwargs)
        for key in ("source_map_sha256", "knowledge_sha256"):
            if result.get(key) and result[key] != reading[key]:
                raise ValueError("READING_VERSION_CHANGED: reading changed during lookup")
        result.update(reading_id=rid, canonical_paper_id=self.store.canonical(reading["paper_id"]),
                      reading_paper_id=reading["reading_paper_id"], pdf_sha256=reading["pdf_sha256"],
                      source_version_id=reading["source_version_id"], pdf_url=reading["pdf_url"],
                      source_map_sha256=reading["source_map_sha256"], knowledge_sha256=reading["knowledge_sha256"],
                      processing_version=reading["processing_version"], index_fingerprint=result.get("fingerprint"),
                      source_pdf_url="/api/v1/readings/" + rid + "/assets/source/original.pdf")
        return result

    def asset(self, reading_id, resource_path):
        from litreading.backend import safe_source_file
        _, root = self._ready(reading_id)
        return safe_source_file(root, resource_path)

    def layers(self, reading_id, level=None):
        if level is not None and level not in ("L0", "L1", "L2", "L3", "L4"):
            raise ValueError("阅读层级必须为 L0–L4")
        return self._read(reading_id, "layers", level=level)

    def cards(self, reading_id, card_ids=None, offset=0, limit=50):
        return self._read(reading_id, "cards", card_ids=card_ids, offset=offset, limit=limit)

    def query(self, reading_id, question, top_k=5, level="auto", source_only=False):
        if not question.strip() or not 1 <= top_k <= 50 or level not in ("auto", "L0", "L1", "L2", "L3", "L4"):
            raise ValueError("查询问题、top_k 或层级无效")
        return self._read(reading_id, "query", question=question, top_k=top_k, level=level, source_only=source_only)

    def trace(self, reading_id, identifier):
        if not identifier.strip():
            raise ValueError("须指定卡片或原文节点 ID")
        return self._read(reading_id, "trace", identifier=identifier)

    def source_context(self, reading_id, node_ids, adjacent_pages=1, search_terms=None, requested_pages=None):
        """Select local neighbour nodes/page assets without retrieval providers."""
        if adjacent_pages not in (0,1):raise ValueError('LOCAL_CONTEXT_RANGE_INVALID')
        reading=self.get(reading_id);root=Path(reading['package_path']).resolve()
        if reading['status']!='ready':raise ValueError('LOCAL_SOURCE_READING_NOT_READY')
        if not root.is_relative_to(self.lab.root.resolve()):raise ValueError('LOCAL_SOURCE_PATH_INVALID')
        for name in ('source_map','knowledge'):
            if hashlib.sha256((root/(name+'.json')).read_bytes()).hexdigest()!=reading[name+'_sha256']:
                raise ValueError('LOCAL_SOURCE_VERSION_CHANGED: '+name)
        source=json.loads((root/'source_map.json').read_text(encoding='utf-8-sig'))
        self._check_source_identity(reading,source)
        pdf=Path(source['paper'].get('source_path','source/original.pdf'))
        pdf=(pdf if pdf.is_absolute() else root/pdf).resolve()
        if not pdf.is_relative_to(self.lab.root.resolve()):raise ValueError('LOCAL_PDF_PATH_INVALID')
        with pdf.open('rb') as stream:
            if hashlib.file_digest(stream,'sha256').hexdigest()!=reading['pdf_sha256']:raise ValueError('LOCAL_PDF_HASH_MISMATCH')
        nodes={n['node_id']:n for n in source['nodes']}
        if not set(node_ids)<=set(nodes):raise ValueError('LOCAL_CONTEXT_NODE_MISSING')
        pages={loc['pdf_page'] for nid in node_ids for loc in nodes[nid].get('source_locations',[])}
        wanted={p+d for p in pages for d in range(-adjacent_pages,adjacent_pages+1) if p+d>=1}
        explicit=set(requested_pages or [])
        if not explicit<={p['pdf_page'] for p in source['pages']}:raise ValueError('LOCAL_PAGE_OUT_OF_RANGE')
        wanted.update(explicit)
        # Neighbour text and same-page visual/caption nodes, not every text
        # fragment on all adjacent pages. All selected quotations remain whole.
        ordered=source['nodes'];positions={n['node_id']:i for i,n in enumerate(ordered)}
        chosen=set(node_ids)
        for nid in node_ids:
            i=positions[nid];chosen.update(n['node_id'] for n in ordered[max(0,i-2):i+3])
        chosen.update(n['node_id'] for n in ordered if n.get('node_type') in {'figure','table','formula'}
                      and any(loc.get('pdf_page') in pages for loc in n.get('source_locations',[])))
        chosen.update(n['node_id'] for n in ordered if any(loc.get('pdf_page') in explicit for loc in n.get('source_locations',[])))
        match_counts={}
        for term in search_terms or []:
            if not isinstance(term,str) or not term.strip() or len(term)>120:raise ValueError('LOCAL_CONTEXT_QUERY_INVALID')
            pattern=re.compile(r'(?<![\d.])'+r'\s+'.join(re.escape(word) for word in term.split())+r'(?![\d.])',re.I)
            hits=[n for n in ordered if n.get('node_type')!='reference' and pattern.search(n.get('content',''))]
            match_counts[term]={'available':len(hits),'selected':min(5,len(hits))}
            for node in hits[:5]:
                i=positions[node['node_id']];chosen.update(n['node_id'] for n in ordered[max(0,i-1):i+2])
        selected=[n['node_id'] for n in ordered if n['node_id'] in chosen and n.get('node_type')!='reference' and n.get('content','').strip()]
        wanted.update(loc['pdf_page'] for nid in selected for loc in nodes[nid].get('source_locations',[]))
        images=[]
        for page in source.get('pages',[]):
            if page['pdf_page'] not in wanted:continue
            path=(root/page['image_path']).resolve()
            if not path.is_relative_to(root.resolve()):raise ValueError('LOCAL_PAGE_PATH_INVALID')
            derived=False
            if not path.is_file():
                import pymupdf
                generated=self.lab.root/'.state/reader/local_page_images'/reading['pdf_sha256'];generated.mkdir(parents=True,exist_ok=True)
                temporary=generated/(uuid.uuid4().hex+'.png')
                with pymupdf.open(pdf) as document:
                    document[page['pdf_page']-1].get_pixmap(dpi=240,alpha=False).save(temporary)
                rendered_hash=hashlib.sha256(temporary.read_bytes()).hexdigest()
                path=generated/(f"page_{page['pdf_page']}_240_{rendered_hash[:20]}.png")
                if path.exists():
                    if hashlib.sha256(path.read_bytes()).hexdigest()!=rendered_hash:raise ValueError('LOCAL_DERIVED_IMAGE_HASH_MISMATCH')
                    temporary.unlink()
                else:os.replace(temporary,path)
                derived=True
            sha=hashlib.sha256(path.read_bytes()).hexdigest()
            if not derived and page.get('image_sha256') and sha!=page['image_sha256']:raise ValueError('LOCAL_PAGE_IMAGE_CHANGED')
            images.append({'reading_id':reading_id,'page':page['pdf_page'],'path':str(path),'sha256':sha,
                           'pdf_sha256':reading['pdf_sha256'],'source_map_sha256':reading['source_map_sha256'],
                           'derived_from_local_pdf':derived})
        return {'node_ids':selected,'nodes':[nodes[nid] for nid in selected],'images':images,'reading':reading,
                'source_policy':'local_only','local_match_counts':match_counts}

    def trace_many(self, reading_id, identifiers, saved_cards=False):
        if (type(saved_cards) is not bool or not isinstance(identifiers, list) or not (0 if saved_cards else 1) <= len(identifiers) <= 200
                or any(not isinstance(value, str) or not value.strip() for value in identifiers)):
            raise ValueError("须指定 1–200 个知识卡或原文节点 ID")
        result = self._read(reading_id, "trace_many", identifiers=identifiers, saved_cards=saved_cards)
        common = {key: value for key, value in result.items() if key not in {"traces", "errors", "audit_path", "card_ids"}}
        result["traces"] = {key: {**value, **common} for key, value in result["traces"].items()}
        return result

    def saved_card_evidence(self, reading_id):
        return self.trace_many(reading_id, [], saved_cards=True)

    def _sync_error(self, rid, gid, exc):
        with self.store.tx() as db:
            db.execute("BEGIN IMMEDIATE")
            reading = self._tx_get(db, "readings", rid)
            reading.setdefault("sync", {})[gid] = {"status": "failed", "error": str(exc), "updated_at": now()}
            self._tx_put(db, "readings", reading)

    def sync(self, graph_id, reading_id=None):
        self.store.get("graphs", graph_id)
        readings = [self.get(reading_id)] if reading_id else [r for r in self.list(graph_id=graph_id) if r["status"] == "ready"]
        outcomes = []
        for reading in readings:
            self._check_graph(graph_id, self.store.canonical(reading["paper_id"]))
            try:
                _, root = self._ready(reading["id"])
                source = read_json(root / "source_map.json")
                outcome = self.sync_source(graph_id, reading["paper_id"], source, reading["id"], reading["source_map_sha256"])
            except Exception as exc:
                # Explicit API/CLI retries need the same durable error record as
                # automatic publication, without discarding completed reading.
                self._sync_error(reading["id"], graph_id, exc)
                raise
            with self.store.tx() as db:
                db.execute("BEGIN IMMEDIATE")
                current = self._tx_get(db, "readings", reading["id"])
                if graph_id not in current["graph_ids"]:
                    current["graph_ids"].append(graph_id)
                current["sync"][graph_id] = {"status": "completed", "reference_count": outcome["reference_count"], "updated_at": now()}
                current["updated_at"] = now()
                self._tx_put(db, "readings", current)
            outcomes.append(outcome)
        return {"graph_id": graph_id, "results": outcomes}

    def sync_source(self, graph_id, paper_id, source, reading_id, source_hash):
        """Stable reference identity depends on raw citation text, not the entire source map."""
        from litgraph.providers import norm_title, normalize_doi
        pid = self.store.paper(paper_id)["id"]
        self._check_graph(graph_id, pid)
        refs = [n for n in source.get("nodes", []) if n.get("node_type") == "reference"]
        combined = ""; spans = []
        for node in refs:
            start = len(combined); combined += node.get("content", "") + "\n"
            spans.append((start, len(combined), node))
        if refs and all(n.get("reference_group_id") for n in refs):
            grouped = {}
            for node in refs:
                grouped.setdefault(node["reference_group_id"], []).append(node)
            entries = [(group[0].get("reference_number", i + 1),
                        " ".join(" ".join(n["content"] for n in group).split()),
                        [{"source_node_id": n["node_id"], "source_locations": n.get("source_locations", [])} for n in group])
                       for i, group in enumerate(grouped.values())]
        else:
            matches = list(re.finditer(r"(?:^|\n)\s*\[?(\d{1,4})\]\s*", combined))
            segments = [(int(m.group(1)), m.start(), matches[i + 1].start() if i + 1 < len(matches) else len(combined)) for i, m in enumerate(matches)]
            if not segments:
                segments = [(n.get("reference_number", i + 1), a, b) for i, (a, b, n) in enumerate(spans)]
            entries = [(number, " ".join(combined[a:b].split()),
                        [{"source_node_id": n["node_id"], "source_locations": n.get("source_locations", [])}
                         for lo, hi, n in spans if lo < b and hi > a]) for number, a, b in segments]
        known = self.store.graph(graph_id)["nodes"]
        records = []
        for number, text, anchors in entries:
            if not text:
                continue
            doi_match = re.search(r"10\.\d{4,9}/[^\s<>]+", text)
            doi = normalize_doi(doi_match.group().rstrip(".,;")) if doi_match else ""
            local_id = "ref:" + digest([source["paper"]["sha256"], re.sub(r"^\[?\d+\]?\s*[.]?", "", text).strip()])[:24]
            matching = [p for p in known if len(norm_title(p.get("title", ""))) > 20 and norm_title(p["title"]) in norm_title(text)]
            if doi:
                node = self.store.upsert_paper({"id": "doi:" + doi, "doi": doi, "title": text,
                                                "ids": {"local_reference": local_id}, "metadata_status": "reference_stub"})
            elif len(matching) == 1:
                node = matching[0]
            else:
                node = self.store.upsert_paper({"id": local_id, "title": text, "raw_reference": text,
                                                "ids": {"local_reference": local_id}, "metadata_status": "unresolved_reference"})
            evidence = {"reading_id": reading_id, "source_version_id": source["paper"]["version_id"],
                        "pdf_sha256": source["paper"]["sha256"], "source_map_sha256": source_hash,
                        "reference_number": number, "excerpt": text, "anchors": anchors}
            self.store.add_node(graph_id, node["id"])
            self.store.edge(graph_id, {"source": pid, "target": node["id"], "kind": "citation", "provider": "local_pdf",
                                      "method": "reading:" + reading_id, "fetched_at": now(), "evidence": evidence})
            records.append({"paper_id": node["id"], **evidence})
        self.store.cover(graph_id, {"paper_id": pid, "direction": "references", "provider": "reading:" + reading_id,
                                   "complete": True, "bibliographic_complete": False, "edge_count": len(records),
                                   "warnings": ["从阅读包提取的参考文献；条目身份和完整性仍需核对"]})
        return {"reading_id": reading_id, "graph_id": graph_id, "reference_count": len(records), "references": records}

    def graph_created(self, gid):
        for reading in self.list(graph_id=gid):
            if reading["status"] == "ready":
                try:
                    self.sync(gid, reading["id"])
                except Exception as exc:
                    self._sync_error(reading["id"], gid, exc)

    def attach(self, graph):
        from litreading.publication import publication_key
        grouped = {}
        ids=[p["id"] for p in graph["nodes"]]
        with self.store.tx() as db:
            rows=db.execute("""SELECT coalesce(a.paper_id,json_extract(r.data,'$.paper_id')) AS pid,
                                      json_remove(r.data,'$.profile_snapshot') AS reading,
                                      json_extract(t.data,'$.status') AS task_status, json_extract(t.data,'$.error') AS task_error,
                                      json_type(t.data,'$.error') AS error_type
                               FROM records r LEFT JOIN aliases a ON a.alias=json_extract(r.data,'$.paper_id')
                               LEFT JOIN records t ON t.kind='reading_tasks' AND t.id=json_extract(r.data,'$.task_id')
                               WHERE r.kind='readings' AND coalesce(a.paper_id,json_extract(r.data,'$.paper_id'))
                               IN (SELECT value FROM json_each(?))""",(dumps(ids),)).fetchall()
        for row in rows:
            reading=json.loads(row["reading"])
            error=row["task_error"]
            reading['task_error']=json.loads(error) if row['error_type'] in ('object','array') else error
            reading['task_status']=row['task_status']
            grouped.setdefault(row['pid'],[]).append(reading)
        for paper in graph["nodes"]:
            rows = sorted(grouped.get(paper["id"], []),key=publication_key,reverse=True)
            ready = next((r for r in rows if r["status"] == "ready"), None)
            current = ready or (rows[0] if rows else None)
            paper["reading"] = {"status": "not_started", "reading_id": None, "task_id": None}
            if current:
                paper["reading"] = {"status": current["status"] if ready else current["task_status"] or current["status"],
                                    "reading_id": current["id"], "task_id": current.get("task_id"),
                                    "pdf_sha256": current["pdf_sha256"], "available_layers": current.get("available_layers", []),
                                    "sync": current.get("sync", {}).get(graph["id"]), "error": current["task_error"]}
        return graph

    def resume(self, task_id):
        with self.lock:
            task = self.task(task_id)
            if task["status"] == "cancelled":
                raise ValueError("已取消任务不可恢复")
            if task["status"] in ("completed", "leased", "awaiting_generation", "preparing", "indexing"):
                return task
            if task["status"] == "sync_failed":
                reading = self.get(task["reading_id"])
                for gid in reading["graph_ids"]:
                    self.sync(gid, reading["id"])
                return self._update_task(task_id, status="completed", stage="done", error=None)
            self._update_task(task_id, status="queued", error=None, lease=None)
            self._schedule(task_id)
            return self.task(task_id)

    def rebuild(self, reading_id):
        """Rebuild only an unchanged published package with a stale implementation/model index."""
        self._ready(reading_id)
        with self.lock, self.store.tx() as db:
            db.execute("BEGIN IMMEDIATE")
            reading = self._tx_get(db, "readings", reading_id)
            if reading.get("task_id"):
                previous = self._tx_get(db, "reading_tasks", reading["task_id"])
                if previous["status"] in ("queued", "indexing", "preparing", "leased"):
                    return previous
            tid = "readtask_" + uuid.uuid4().hex[:24]
            task = {"id": tid, "reading_id": reading_id, "paper_id": reading["paper_id"],
                    "file_id": reading["file_id"], "pdf_sha256": reading["pdf_sha256"], "stage": "index",
                    "status": "queued", "revision": 0, "lease": None, "error": None,
                    "created_at": now(), "updated_at": now()}
            reading.update(task_id=tid, status="pending", updated_at=now())
            self._tx_put(db, "readings", reading)
            self._tx_put(db, "reading_tasks", task)
        self._schedule(tid)
        return self.task(tid)

    def cancel(self, task_id):
        with self.store.tx() as db:
            db.execute("BEGIN IMMEDIATE")
            task = self._tx_get(db, "reading_tasks", task_id)
            if task["status"] == "completed":
                return task
            task.update(status="cancelled", lease=None, revision=task["revision"] + 1, updated_at=now())
            self._tx_put(db, "reading_tasks", task)
        return task

    def close(self, wait=True):
        with self.lock:
            self.closed = True
        self.executor.shutdown(wait=wait)
