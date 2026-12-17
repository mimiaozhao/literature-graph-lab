"""Confirmed topic expansion; metadata discovery and verified downloads, no reading work."""
from copy import deepcopy
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import json
import re
import time
import uuid

from litgraph.store import now
from litgraph.providers import ProviderClient, ProviderError
from litgraph.jobs import SUCCESS
from litgraph.graph_downloads import WAITING
from review_writing.store import digest
from .expansion_models import Strategy, PlanningResult, ScreeningResult, PROMPTS
from .expansion_tasks import ExpansionTasks

KIND = "reader_expansions"
ACTIVE = {"planning", "discovering", "screening", "downloading", "waiting_sources", "opening_platforms", "round_planning"}
SOURCES = ("semantic_scholar", "openalex", "crossref")
CROSSREF_RANKING = "relevance-desc-v1"


def fusion_score(sources):
    ranks = {}
    for source in sources:
        if source.get("ranking_retired"): continue
        key = (source["provider"], source["query_id"])
        ranks[key] = min(ranks.get(key, source["rank"]), source["rank"])
    return sum(1/(60+rank) for rank in ranks.values())


class ExpansionService:
    def __init__(self, service):
        self.service, self.lab, self.store = service, service.lab, service.lab.store
        self.tasks = ExpansionTasks(self)
        # Independent request budgets, shared provider caches and persisted rate limits.
        original = self.lab.providers
        self.providers = ProviderClient(self.lab.state / "providers", self.lab.config) if isinstance(original, ProviderClient) else original

    def get(self, sid): return self.store.get(KIND, sid)
    def list(self): return self.store.list(KIND)
    def runnable(self): return self.store.runnable_reader_records(KIND)
    def task_profile(self, s): return s["profile_snapshot"]

    def latest_added(self):
        """Only the download ledger is needed when choosing papers for processing."""
        fields = ('id','prompt','created_at','phase','ledger','receipts','baseline_ids')
        sessions = self.store.project(KIND, fields)
        for s in sorted(sessions, key=lambda row: row['created_at'] or '', reverse=True):
            ledger = json.loads(s['ledger'] or '{}')
            if s['phase'] in {'paused','cancelled'}:
                pending = [r for r in json.loads(s['receipts'] or '[]') if not r.get('done')]
                if pending:
                    state = {**s, 'ledger':ledger, 'receipts':pending, 'baseline_ids':json.loads(s['baseline_ids'] or '[]')}
                    ledger = self.result_ledger(state, self.owned_jobs(state))
            ids = [pid for pid,row in ledger.items() if row.get('status')=='success']
            if ids:
                return {'id':s['id'], 'title':s['prompt'], 'created_at':s['created_at'], 'ids':ids}
        return None

    def alias_map(self):
        with self.store.tx() as db:
            return dict(db.execute("SELECT alias,paper_id FROM aliases"))

    def save(self, sid, expected_revision=None, *, expected_epoch=None, **changes):
        with self.service.lock:
            s = self.get(sid)
            if expected_revision is not None and s["revision"] != expected_revision:
                raise ValueError("STALE_EXPANSION_REVISION")
            if expected_epoch is not None and s["epoch"] != expected_epoch:
                raise ValueError("STALE_EXPANSION_CONTROL")
            s.update(changes, updated_at=now())
            return self.store.put(KIND, s)

    def commit(self, s, **changes):
        return self.save(s["id"], s["revision"], expected_epoch=s["epoch"], **changes)

    @staticmethod
    def budget(n): return {"candidates": None, "attempts": 3*n, "requests": None}

    @staticmethod
    def screening_capacity(s):
        limit = s["limits"].get("candidates")
        return 5 if limit is None else max(0, min(5, limit-s["used"]["candidates"]))

    @staticmethod
    def requests_available(s):
        limit = s["limits"].get("requests")
        return limit is None or s["used"]["requests"] < limit

    @staticmethod
    def validate_count(n):
        if type(n) is not int or n < 1: raise ValueError("目标篇数必须是正整数")

    def create(self, prompt, target_count=10, request_id=None, strategy=None, access_review=False):
        self.validate_count(target_count)
        if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 20000:
            raise ValueError("请输入可检索的研究需求（最多20000字）")
        parsed = Strategy.model_validate(strategy).model_dump() if strategy else None
        if request_id is not None and (not isinstance(request_id, str) or not request_id.strip() or len(request_id) > 200):
            raise ValueError("INVALID_EXPANSION_REQUEST_ID")
        with self.service.lock:
            if request_id:
                for old in self.list():
                    if old.get("request_id") == request_id:
                        if old["creation_hash"] != digest([prompt, target_count, parsed]): raise ValueError("EXPANSION_IDEMPOTENCY_CONFLICT")
                        return self.public(old)
            s = {"id": "expansion_"+uuid.uuid4().hex[:20], "revision": 1, "epoch": 0,
                 "prompt": prompt, "target_count": target_count, "request_id": request_id,
                 "creation_hash": digest([prompt, target_count, parsed]), "strategy": parsed,
                 "reference_date": datetime.now(timezone(timedelta(hours=8))).date().isoformat(),
                 "phase": "strategy_review" if parsed else "planning", "execution_status": "idle" if parsed else "queued",
                 "profile_snapshot": self.service.profiles.get(), "prompt_snapshot": deepcopy(PROMPTS),
                 "confirmed_revision": None, "baseline_ids": [], "round": 0, "limits": self.budget(target_count),
                 "used": {"candidates": 0, "attempts": 0, "requests": 0}, "candidates": {}, "streams": [],
                 "stream_index": 0, "receipts": [], "ledger": {}, "source_log": [], "task_id": None,
                 "pending_screen": [], "error": None, "stop_reason": None, "created_at": now(), "updated_at": now()}
            if access_review:s.update(access_policy={'version':1,'login_interval_seconds':2},access_history=[],round_history=[],round_requests=[])
            self.store.put(KIND, s)
        self.service.scheduler.wake()
        return self.public(s)

    def edit(self, sid, expected_revision, strategy, target_count):
        self.validate_count(target_count)
        parsed = Strategy.model_validate(strategy).model_dump()
        with self.service.lock:
            s = self.get(sid)
            if s['phase']=='round_strategy_review' and s.get('access_policy'):
                s=self.save(sid,expected_revision,round_proposal=parsed,target_count=target_count,revision=expected_revision+1,error=None)
                return self.public(s)
            if s["confirmed_revision"] is not None or s["phase"] not in {"strategy_review", "needs_input"}:
                raise ValueError("运行后请沿用策略创建新任务")
            s = self.save(sid, expected_revision, strategy=parsed, target_count=target_count,
                          revision=expected_revision+1, phase="strategy_review", error=None,
                          limits=self.budget(target_count), task_id=None)
        return self.public(s)

    def _baseline_files(self):
        """Freeze eligible attachment identities once. Only matches will need a full hash."""
        pending = {}
        with self.store.tx() as db:
            rows = db.execute("""
                SELECT f.id,json_extract(f.data,'$.paper_id'),json_extract(f.data,'$.sha256'),
                       json_extract(f.data,'$.status')
                FROM records f LEFT JOIN records choice
                  ON choice.kind='primary_pdfs' AND choice.id=json_extract(f.data,'$.paper_id')
                WHERE f.kind='files' AND json_extract(f.data,'$.identity_status')='verified'
                  AND (json_type(f.data,'$.primary_eligible') IS NOT 'false'
                       OR json_extract(choice.data,'$.file_id')=f.id)
                ORDER BY f.rowid DESC""")
            for fid, pid, sha, status in rows:
                if pid and sha and status in SUCCESS:
                    pending.setdefault(pid, []).append([fid, sha])
        return pending

    def _verify_baseline_matches(self, s, aliases, candidates):
        pending = s.get('baseline_pending_files')
        if not pending:
            return {}
        matched = {key: aliases.get(key,key) for key in pending if aliases.get(key,key) in candidates}
        if not matched:
            return {}
        verified = {aliases.get(pid,pid) for pid in s['baseline_ids']}
        records = []
        with self.store.tx() as db:
            for key, pid in matched.items():
                for fid, sha in pending[key]:
                    row = db.execute("SELECT data FROM records WHERE kind='files' AND id=?", (fid,)).fetchone()
                    if row:
                        record = json.loads(row[0])
                        if record.get('sha256') == sha and aliases.get(record['paper_id'],record['paper_id']) == pid:
                            records.append((pid,record))
        for pid, record in records:
            if pid not in verified and self.lab.verified_file_path(record,force_hash=True):
                verified.add(pid)
        return {'baseline_ids':sorted(verified),
                'baseline_pending_files':{k:v for k,v in pending.items() if k not in matched}}

    def confirm(self, sid, expected_revision):
        with self.service.lock:
            s = self.get(sid)
            if s["revision"] != expected_revision: raise ValueError("STALE_EXPANSION_REVISION")
            if s['phase']=='round_strategy_review' and s.get('round_proposal'):
                from .platform_access import start_round
                plan=s['round_proposal']
                streams=[{'query_id':q['id'],'query':q['query_en'],'provider':source,'cursor':None,'rank_offset':0,
                          'primed':False,'exhausted':False,'blocked_until':0,'errors':0,
                          **({'ranking_policy':CROSSREF_RANKING} if source=='crossref' else {})} for q in plan['queries'] for source in SOURCES]
                s=start_round(self,s,plan,streams);self.service.scheduler.wake();return self.public(s)
            if s["confirmed_revision"] == expected_revision: return self.public(s)
            if s["phase"] != "strategy_review" or not s["strategy"]: raise ValueError("请先生成并核对检索策略")
            baseline_files = self._baseline_files()
            streams = [{"query_id": q["id"], "query": q["query_en"], "provider": source, "cursor": None,
                        "rank_offset": 0, "primed": False, "exhausted": False, "blocked_until": 0, "errors": 0,
                        **({"ranking_policy": CROSSREF_RANKING} if source == "crossref" else {})}
                       for q in s["strategy"]["queries"] for source in SOURCES]
            s = self.commit(s, confirmed_revision=expected_revision, baseline_ids=[], baseline_pending_files=baseline_files, streams=streams,
                            round=1, phase="discovering", execution_status="queued", confirmed_at=now())
        self.service.scheduler.wake()
        return self.public(s)

    def owned_jobs(self, s):
        for receipt in s["receipts"]:
            jid = receipt.get("job_id") or "job_download_"+hashlib.sha256(receipt["request_id"].encode()).hexdigest()[:32]
            try: yield self.lab.job(jid)
            except KeyError: pass

    def retry_downloads(self, sid, expected_revision, paper_ids, request_id):
        """Explicit retry after a source correction; historical receipts stay intact."""
        if not request_id or len(request_id) > 200 or not 1 <= len(paper_ids) <= 10:
            raise ValueError("INVALID_RETRY_REQUEST")
        marker = "expansion-retry:"+digest([sid, expected_revision, request_id])
        with self.service.lock:
            s = self.get(sid)
            if s["revision"] != expected_revision: raise ValueError("STALE_EXPANSION_REVISION")
            ids = list(dict.fromkeys(self.lab.canonical_paper_id(pid) for pid in paper_ids))
            old = next((r for r in s["receipts"] if r["request_id"] == marker), None)
            if old:
                if old.get("requested_ids") != ids: raise ValueError("EXPANSION_IDEMPOTENCY_CONFLICT")
                return self.public(s)
            if s["phase"] not in {"paused", "partial", "round_review"} or any(not r["done"] for r in s["receipts"]):
                raise ValueError("请在当前下载完成并暂停后重试失败项")
            ledger = self.result_ledger(s, self.owned_jobs(s), force_hash=True)
            if len(ids) > s["target_count"]-self.counts({**s, "ledger": ledger})["success"]:
                raise ValueError("RETRY_EXCEEDS_REMAINING_TARGET")
            classes = {"direct", "background"} if s["strategy"]["include_background"] else {"direct"}
            aliases = self.alias_map()
            candidates = {aliases.get(k,k): v for k, v in s["candidates"].items()}
            for pid in ids:
                if ledger.get(pid, {}).get("status") != "failed" or candidates.get(pid, {}).get("classification") not in classes:
                    raise ValueError("RETRY_REQUIRES_FAILED_ACCEPTED_PAPER")
                from .platform_access import allowed
                if not allowed(s,candidates[pid]):raise ValueError('RETRY_UNSELECTED_PLATFORM')
            previous = {pid: deepcopy(ledger[pid]) for pid in ids}
            pending = []
            for pid in ids:
                local = self.lab.primary_file(pid, force_hash=True)
                if local:
                    ledger[pid] = {"paper_id": pid, "status": "existing", "file_id": local["id"], "reason": "重试前已有有效正文，不计入新增"}
                else:
                    pending.append(pid)
                    ledger[pid] = {"paper_id": pid, "status": "reserved", "round": s["round"]}
            receipt = {"request_id": marker, "requested_ids": ids, "paper_ids": pending,
                       "job_id": None, "done": not pending, "previous_results": previous}
            # The budget counts distinct papers, not repeated attempts at the same paper.
            s = self.commit(s, ledger=ledger, receipts=s["receipts"]+[receipt], epoch=s["epoch"]+1,
                            phase="downloading" if pending else "discovering", execution_status="queued",
                            resume_phase=None, error=None, stop_reason=None)
        self.service.scheduler.wake()
        return self.public(s)

    def control(self, sid, action, expected_revision):
        with self.service.lock:
            s = self.get(sid)
            if s["revision"] != expected_revision: raise ValueError("STALE_EXPANSION_REVISION")
            if s["phase"] == "cancelled":
                if action == "cancel": return self.public(s)
                raise ValueError("已取消任务不能继续，请创建新任务")
            if action in {"pause", "cancel"}:
                if s["phase"] == "completed" or (action == "pause" and s["phase"] == "paused"): return self.public(s)
                phase = "paused" if action == "pause" else "cancelled"
                s = self.commit(s, resume_phase=s.get("resume_phase") or s["phase"], phase=phase,
                                execution_status=phase, epoch=s["epoch"]+1)
                if getattr(self.service.scheduler, "active_expansion_id", None) == sid:
                    self.service.scheduler.cancel_work('expansion',sid)
                for job in self.owned_jobs(s):
                    if job["status"] in {"queued", "running", "pausing", "paused", "waiting_user"}:
                        (self.lab.pause if action == "pause" else self.lab.cancel)(job["id"])
            elif action == "resume":
                if s["phase"] not in {"paused", "waiting_user", "failed"}: return self.public(s)
                unfinished={r.get('job_id') or 'job_download_'+hashlib.sha256(r['request_id'].encode()).hexdigest()[:32]
                            for r in s['receipts'] if not r['done']}
                for job in self.owned_jobs(s):
                    if s.get('access_policy') and job['id'] not in unfinished:continue
                    if job["status"] in {"paused", "waiting_user", "partial", "failed"}: self.lab.resume(job["id"])
                if s.get("task_id") and getattr(self.service.scheduler, "active_expansion_id", None) != sid:
                    self.service.scheduler.recover_task(self.tasks, s["task_id"])
                phase = s.get("resume_phase") or ("discovering" if s["confirmed_revision"] else "planning")
                s = self.commit(s, phase=phase, execution_status="queued" if phase in ACTIVE else "idle",
                                resume_phase=None, error=None, epoch=s["epoch"]+1)
            elif action in {"remove_request_limit", "remove_candidate_limit"}:
                # Apply at a saved boundary, never invalidate an active model lease
                # or let a stale in-flight step restore the former finite budget.
                key, reason = ("candidates", "candidate_budget") if action == "remove_candidate_limit" else ("requests", "request_budget")
                if s["phase"] in ACTIVE:
                    raise ValueError("请先暂停任务，再移除"+("候选筛选额度" if key == "candidates" else "元数据请求额度"))
                if s["limits"].get(key) is None: return self.public(s)
                changes = {"limits": {**s["limits"], key: None}, "epoch": s["epoch"]+1}
                if s["phase"] == "partial" and s.get("stop_reason") == reason:
                    changes.update(phase="discovering", execution_status="queued", stop_reason=None, error=None)
                s = self.commit(s, **changes)
            elif action == "continue":
                if s.get('access_policy'):raise ValueError('请在轮次选择表中确认继续原范围或提出新的检索要求')
                if s["phase"] != "partial": raise ValueError("仅部分完成任务可以继续补检")
                allowance = self.budget(s["target_count"])
                limits = {k: None if allowance[k] is None or s["limits"].get(k) is None
                          else s["limits"][k]+allowance[k] for k in allowance}
                streams = deepcopy(s["streams"])
                for stream in streams:
                    stream.pop("disabled", None); stream["errors"] = 0
                s = self.commit(s, limits=limits, streams=streams, round=s["round"]+1,
                                phase="discovering", execution_status="queued", stop_reason=None, error=None,
                                epoch=s["epoch"]+1)
            else: raise ValueError("INVALID_EXPANSION_ACTION")
        self.service.scheduler.wake()
        return self.public(s)

    def recover(self, scheduler):
        for s in self.list():
            s = self.recover_openalex_paging(s)
            if s.get("task_id"): scheduler.recover_task(self.tasks, s["task_id"])
            if s["phase"] in ACTIVE and s.get('execution_status') in {'queued','running'}:
                self.save(s["id"], execution_status="queued", epoch=s["epoch"]+1, error=None)

    def recover_openalex_paging(self, s):
        """Migrate a keyless saved cursor at startup using its recorded page offset."""
        if s["phase"] in {"completed", "cancelled"} or getattr(self.providers, "openalex_cursor_available", lambda: True)():
            return s
        streams, logs = deepcopy(s["streams"]), deepcopy(s["source_log"])
        changed = False
        for stream in streams:
            old = stream.get("cursor")
            offset = stream.get("rank_offset", 0)
            if (stream["provider"] != "openalex" or not isinstance(old, str) or not old
                    or type(offset) is not int or offset <= 0 or offset % 50):
                continue
            latest = next((log for log in reversed(logs) if log.get("provider") == "openalex"
                           and log.get("query_id") == stream["query_id"]), {})
            stream["cursor"] = {"mode": "page", "page": offset//50+1, "per_page": 50}
            if "http_401" in latest.get("error", ""):
                stream.pop("disabled", None); stream["errors"] = 0; stream["blocked_until"] = 0
            stream["primed"] = False
            logs.append({"provider": "openalex", "query_id": stream["query_id"], "query": stream["query"],
                         "status": "pagination_migrated", "at": now(), "previous_cursor": old,
                         "next_cursor": deepcopy(stream["cursor"]), "rank_offset": offset,
                         "reason": "Public basic paging used without API key; original query and offset retained."})
            changed = True
        return self.save(s["id"], streams=streams, source_log=logs) if changed else s

    def guard_valid(self, task):
        s = self.get(task["session_id"])
        return s["revision"] == task["guard"]["revision"] and s["epoch"] == task["guard"]["epoch"] and s["phase"] in ACTIVE

    def recover_crossref_ranking(self, s):
        """Change cursor order only at a saved discovery boundary, once per stream."""
        if s["phase"] != "discovering": return False
        streams, logs = deepcopy(s["streams"]), deepcopy(s["source_log"])
        changed = [t for t in streams if t["provider"] == "crossref" and t.get("ranking_policy") != CROSSREF_RANKING]
        if not changed: return False
        query_ids = {t["query_id"] for t in changed}
        for stream in changed:
            logs.append({"provider": "crossref", "query_id": stream["query_id"], "query": stream["query"],
                         "status": "pagination_migrated", "at": now(), "previous_cursor": stream["cursor"],
                         "previous_rank_offset": stream["rank_offset"], "ranking_policy": CROSSREF_RANKING,
                         "reason": "Restart cursor with explicit relevance order; retain prior evidence and downloads."})
            # An old cursor belongs to a different sort order and cannot be reused.
            stream.update(cursor=None, rank_offset=0, primed=False, exhausted=False, errors=0,
                          ranking_policy=CROSSREF_RANKING)
            stream.pop("last_page", None); stream.pop("disabled", None)
            # Keep source cooldown; changing sort does not exempt rate limits.
        candidates = deepcopy(s["candidates"])
        for row in candidates.values():
            for source in row["sources"]:
                if source["provider"] == "crossref" and source["query_id"] in query_ids:
                    source["ranking_retired"] = True
            row["score"] = fusion_score(row["sources"])
        self.commit(s, streams=streams, source_log=logs, candidates=candidates)
        return True

    def validate_task(self, task, result):
        if task["stage"] == "expansion_plan":
            value = PlanningResult.model_validate(result).model_dump()
            if value["searchable"]:
                if not value["strategy"] or not 3 <= len(value["strategy"]["queries"]) <= 8:
                    raise ValueError("请生成3–8个检索分支")
            elif value["strategy"] is not None or not value["clarification"].strip():
                raise ValueError("请说明缺少的研究主题，strategy应为null")
            return value
        value = ScreeningResult.model_validate(result).model_dump()
        candidates = {p["paper_id"]: p for p in task["inputs"]["candidates"]}
        ids = [d["paper_id"] for d in value["decisions"]]
        if len(ids) != len(set(ids)) or set(ids) != set(candidates): raise ValueError("CANDIDATE_IDS_MISMATCH")
        from .metadata_quotes import align_metadata_quotes
        repairs = []
        for decision in value["decisions"]:
            p = candidates[decision["paper_id"]]
            abstract = p.get("abstract") or ""
            decision["metadata_quotes"], corrected = align_metadata_quotes(p, decision["metadata_quotes"])
            repairs.extend(corrected)
            if decision["classification"] in {"direct", "background"} and (
                    not abstract.strip() or not any(q in abstract for q in decision["metadata_quotes"])):
                raise ValueError("ABSTRACT_REQUIRED: 无充分摘要时请标为uncertain")
        if repairs:
            value["metadata_quote_repairs"] = repairs  # Backend audit, never accepted from a model response.
        return value

    def generate(self, s, stage, inputs):
        inputs = {**inputs, "prompt_snapshot": s["prompt_snapshot"]}
        task = self.tasks.create(s, stage, inputs, {"revision": s["revision"], "epoch": s["epoch"]})
        self.commit(s, task_id=task["id"])
        if task["status"] == "awaiting_generation":
            self.service.scheduler._generate(self.tasks, task, session_id=s["id"], session_api=self)
            task = self.tasks.task(task["id"])
        return task.get("result") if task["status"] == "completed" else None

    @contextmanager
    def requests(self, s):
        start = getattr(self.providers, "request_count", 0)
        before = getattr(self.providers, "request_budget", None)
        limit = s["limits"].get("requests")
        self.providers.request_budget = None if limit is None else start + max(0, limit-s["used"]["requests"])
        try: yield
        finally:
            spent = max(0, getattr(self.providers, "request_count", start)-start)
            self.providers.request_budget = before
            # Network usage counts even if a user paused during the request.
            with self.service.lock:
                current = self.get(s["id"])
                used = dict(current["used"]); used["requests"] += spent
                self.save(s["id"], used=used)
                s["used"]["requests"] = used["requests"]

    def eligible(self, s, p):
        strategy = s["strategy"]; year = p.get("year")
        if strategy["year_from"] is not None or strategy["year_to"] is not None:
            if not isinstance(year, int): return "uncertain", "年份缺失，无法核对时间范围"
            if (strategy["year_from"] is not None and year < strategy["year_from"]) or (strategy["year_to"] is not None and year > strategy["year_to"]):
                return "irrelevant", "不在已确认年份范围内"
        text = p.get("title", "")+"\n"+(p.get("abstract") or "")
        for term in strategy["exclude_terms"]:
            pattern = re.escape(term)
            if re.fullmatch(r"[\w\s-]+", term, re.ASCII): pattern = r"(?<!\w)"+pattern+r"(?!\w)"
            if re.search(pattern, text, re.I): return "irrelevant", "命中明确排除词："+term
        return None

    def step(self, s):
        try: self._step(s)
        except Exception as exc:
            current = self.get(s["id"])
            if current["epoch"] == s["epoch"] and current["phase"] in ACTIVE:
                self.commit(current, phase="waiting_user", resume_phase=current["phase"],
                            execution_status="waiting_user", error=str(exc))

    def _step(self, s):
        from . import platform_access as access
        if s['phase']=='opening_platforms':return access.open_next(self,s)
        if s['phase']=='round_planning':
            result=self.generate(s,'expansion_plan',{'request':s['prompt'],'target_count':s['target_count'],
                'reference_date':s.get('reference_date'),'previous_strategy':s['strategy'],
                'user_round_requirements':s['pending_round']['requirements'],'available_platforms':[{k:v for k,v in row.items() if k!='paper_ids'} for row in access.grouped(self,s)],
                'selected_platforms':(s.get('access_selection') or {}).get('platform_ids',[]),
                'remaining_target':max(0,s['target_count']-self.counts(s)['success']),
                'round_instruction':'依据用户新要求与本轮结果判断是否需要扩大范围，在clarification中说明理由。不要把平台可访问性当成科学相关性，不默认放宽必须条件。生成可供用户确认的下一轮策略，尚不执行检索。'})
            if result:self.commit(s,round_proposal=result['strategy'],round_rationale=result['clarification'],
                phase='round_strategy_review' if result['searchable'] else 'round_review',execution_status='waiting_user',
                revision=s['revision']+1,task_id=None,error=None if result['searchable'] else result['clarification'])
            return
        if self.recover_crossref_ranking(s): return
        if s["phase"] == "planning":
            result = self.generate(s, "expansion_plan", {"request": s["prompt"], "target_count": s["target_count"],
                                                       "reference_date": s.get("reference_date")})
            if result:
                self.commit(s, strategy=result["strategy"], phase="strategy_review" if result["searchable"] else "needs_input",
                            execution_status="idle", error=result["clarification"] or None)
            return
        if s["phase"] == "screening": return self.screen(s)
        if s["phase"] == "downloading": return self.collect(s)
        if s["phase"] == "waiting_sources":
            if time.time() < s.get("retry_at", 0): return
            s = self.commit(s, phase="discovering", retry_at=None)
        if s["phase"] != "discovering": return
        if self.counts(s)["success"] >= s["target_count"]:
            self.commit(s, phase="completed", execution_status="completed", stop_reason="target_reached"); return
        if s["used"]["attempts"] >= s["limits"]["attempts"]:
            self.finish_partial(s, "download_budget"); return
        if access.enabled(s) and not s.get('access_selection'):
            # This phase gathers one page per branch. While a branch is cooling
            # down, never page a successful branch past the user's round boundary.
            available = [t for t in s['streams'] if not t['exhausted'] and not t.get('disabled')]
            pending = [t for t in available if not t['primed']]
            if self.requests_available(s) and any(t['blocked_until'] <= time.time() for t in pending):
                return self.discover(s)
            # A resumed round can have old candidates even though every new
            # request is still waiting. Do not reopen the old platform list.
            if (available and self.requests_available(s)
                    and not any(s['round'] in p.get('discovery_rounds',[1]) for p in s['candidates'].values())):
                return self.discover(s)
            if s['candidates']:
                return access.prepare(self,s)
            if not self.requests_available(s):
                return self.finish_partial(s,'request_budget')
            reason = 'sources_unavailable' if any(t.get('disabled') for t in s['streams']) else 'candidates_exhausted'
            return self.finish_partial(s,reason)
        selected = self.accepted(s)
        if selected: return self.dispatch(s, selected)
        # Once the user approves a frozen candidate list, no other source
        # may advance until another round has been requested.
        primed = bool(s.get("access_selection")) or all(t["primed"] for t in s["streams"])
        pending = [p for p in s["candidates"].values() if not p.get("classification") and access.allowed(s,p)]
        capacity = self.screening_capacity(s)
        if primed and pending and capacity:
            pending.sort(key=lambda p: (-p["score"], p["paper_id"]))
            batch = pending[:capacity]
            self.commit(s, pending_screen=[p["paper_id"] for p in batch], phase="screening"); return
        if capacity == 0:
            self.finish_partial(s, "candidate_budget"); return
        if access.enabled(s) and not pending:return access.round_review(self,s,'selected_candidates_exhausted')
        if not self.requests_available(s):
            if pending:
                self.commit(s, streams=[{**t, "primed": True} for t in s["streams"]]); return
            self.finish_partial(s, "request_budget"); return
        return self.discover(s)

    def finish_partial(self, s, reason):
        if s.get('access_policy'):
            from .platform_access import round_review
            return round_review(self,s,reason)
        self.commit(s, phase="partial", execution_status="partial", stop_reason=reason)

    def discover(self, s):
        streams = deepcopy(s["streams"])
        indexes = [(s["stream_index"]+n) % len(streams) for n in range(len(streams))]
        available = [i for i in indexes if not streams[i]["exhausted"] and not streams[i].get("disabled")]
        ready = [i for i in available if streams[i]["blocked_until"] <= time.time()]
        if not ready:
            if available:
                self.commit(s, phase="waiting_sources", retry_at=min(streams[i]["blocked_until"] for i in available))
            else: self.finish_partial(s, "sources_unavailable" if any(t.get("disabled") for t in streams) else "candidates_exhausted")
            return
        idx = next((i for i in ready if not streams[i]["primed"]), ready[0]); stream = streams[idx]
        stream["primed"] = True
        log = {"provider": stream["provider"], "query": stream["query"], "query_id": stream["query_id"],
               "cursor": stream["cursor"], "at": now(), "round": s["round"]}
        candidates = deepcopy(s["candidates"])
        baseline = {}
        try:
            with self.requests(s):
                page = self.providers.search_topic_page(stream["query"], stream["provider"], cursor=stream["cursor"],
                            limit=50, year_from=s["strategy"]["year_from"], year_to=s["strategy"]["year_to"])
            signature = digest([p.get("id") for p in page["candidates"]])
            if page["candidates"] and signature == stream.get("last_page"):
                stream["disabled"] = True; log.update(status="repeated_page", count=0)
            else:
                papers = [self.store.upsert_paper(raw) for raw in page["candidates"]]
                aliases = self.alias_map()
                merged = {}
                # Resolve identity bridges once per page, not one SQL connection per pair.
                for key, row in candidates.items():
                    pid = aliases.get(key, key)
                    if pid in merged:
                        merged[pid]["sources"].extend(row["sources"])
                        merged[pid]["score"] = fusion_score(merged[pid]["sources"])
                    else: merged[pid] = {**row, "paper_id": pid}
                candidates = merged
                for position, paper in enumerate(papers):
                    rank = stream["rank_offset"] + (page["rank_positions"][position] if "rank_positions" in page else position+1)
                    pid = aliases.get(paper["id"], paper["id"])
                    prior = candidates.get(pid, {})
                    sources = prior.get("sources", [])+[{"provider": stream["provider"], "query_id": stream["query_id"], "rank": rank,
                               **({"ranking_policy": stream["ranking_policy"]} if stream.get("ranking_policy") else {})}]
                    row = {**prior, "paper_id": pid, "title": paper["title"], "abstract": paper.get("abstract") or prior.get("abstract") or "",
                           "doi": paper.get("doi"), "year": paper.get("year"),
                           "score": fusion_score(sources), "sources": sources}
                    if paper.get('type') == 'component' or paper.get('component_of'):
                        row.update(classification='irrelevant',reason='出版商标注的附属材料，独立解读需关联主论文。')
                    if s.get('access_policy'):
                        from .platform_access import classify
                        platform,basis=classify(paper)
                        row.update(platform_id=platform,platform_basis=basis,first_seen_round=prior.get('first_seen_round',s['round']),
                                   discovery_rounds=sorted(set(prior.get('discovery_rounds',[]))|{s['round']}))
                    candidates[pid] = row
                baseline = self._verify_baseline_matches(s,aliases,candidates)
                stream.update(cursor=page["cursor"], exhausted=page["exhausted"], last_page=signature,
                              rank_offset=stream["rank_offset"]+page.get("raw_count", len(page["candidates"])), errors=0)
                log.update(status="ok", count=len(page["candidates"]), next_cursor=page["cursor"])
                if page.get("invalid_count"):
                    log.update(invalid_count=page["invalid_count"])
        except (ProviderError, ValueError, KeyError, TypeError) as exc:
            stream["errors"] += 1
            stream["blocked_until"] = getattr(exc, "blocked_until", None) or time.time()+30
            if stream["errors"] >= 3 or any(code in str(exc) for code in ("http_401", "http_403", "http_400")):
                stream["disabled"] = True
            log.update(status="error", error=str(exc), retry_at=stream["blocked_until"])
        self.commit(s, candidates=candidates, streams=streams, stream_index=(idx+1) % len(streams), source_log=s["source_log"]+[log], **baseline)

    def screen(self, s):
        candidates = deepcopy(s["candidates"]); batch = []
        for pid in s["pending_screen"]:
            p = candidates[pid]
            if not p.get("abstract") and not p.get("hydrated") and self.requests_available(s):
                try:
                    with self.requests(s): resolved = self.providers.resolve(p.get("doi") or pid)
                    if resolved.get("status") == "resolved":
                        paper = self.store.upsert_paper(resolved["paper"])
                        p.update(abstract=paper.get("abstract") or "", year=paper.get("year"), title=paper["title"])
                except (ProviderError, ValueError, KeyError): pass
                p["hydrated"] = True
            blocked = self.eligible(s, p)
            if blocked: p.update(classification=blocked[0], reason=blocked[1], metadata_quotes=[], matched_conditions=[])
            elif not p.get("abstract", "").strip():
                p.update(classification="uncertain", reason="摘要缺失，无法确认相关性", metadata_quotes=[], matched_conditions=[])
            else: batch.append({k: p.get(k) for k in ("paper_id", "title", "abstract", "year", "doi")})
        s = self.commit(s, candidates=candidates)
        if batch:
            result = self.generate(s, "expansion_screen", {"strategy": s["strategy"], "candidates": batch})
            if result is None: return
            for decision in result["decisions"]: candidates[decision["paper_id"]].update(decision)
        used = dict(s["used"]); used["candidates"] += len(s["pending_screen"])
        self.commit(s, candidates=candidates, used=used, pending_screen=[], phase="discovering")

    def accepted(self, s):
        from .platform_access import allowed
        classes = {"direct", "background"} if s["strategy"]["include_background"] else {"direct"}
        aliases = self.alias_map()
        used = {aliases.get(pid, pid) for pid in s["ledger"]}
        values = [p for p in s["candidates"].values() if allowed(s,p) and p.get("classification") in classes and aliases.get(p["paper_id"], p["paper_id"]) not in used]
        return sorted(values, key=lambda p: (p["classification"] != "direct", -p["score"], p["paper_id"]))

    def dispatch(self, s, selected):
        from .platform_access import allowed
        if any(not allowed(s,p) for p in selected):raise ValueError('UNSELECTED_ACCESS_PLATFORM')
        with self.service.lock:
            current = self.get(s["id"])
            if current["epoch"] != s["epoch"]: raise ValueError("STALE_EXPANSION_CONTROL")
            ledger = deepcopy(current["ledger"])
            capacity = min(10, s["target_count"]-self.counts(s)["success"], s["limits"]["attempts"]-s["used"]["attempts"])
            ids = []
            for p in selected:
                pid = self.lab.canonical_paper_id(p["paper_id"])
                if pid in ids: continue
                local = self.lab.primary_file(pid, force_hash=True)
                if local:
                    ledger[pid] = {"paper_id": pid, "status": "existing", "file_id": local["id"], "reason": "已有有效正文，不计入新增"}
                else:
                    ids.append(pid)
                    ledger[pid] = {"paper_id": pid, "status": "reserved", "round": s["round"]}
                if len(ids) == capacity: break
            if not ids: self.commit(s, ledger=ledger); return
            marker = "expansion:"+digest([s["id"], s["confirmed_revision"], len(s["receipts"]), ids])
            receipt = {"request_id": marker, "paper_ids": ids, "job_id": None, "done": False}
            used = dict(s["used"]); used["attempts"] += len(ids)
            # Reserve before dispatch. A restart reuses this exact receipt.
            self.commit(s, ledger=ledger, receipts=s["receipts"]+[receipt], used=used, phase="downloading")

    def collect(self, s):
        receipts = deepcopy(s["receipts"])
        receipt = next((r for r in receipts if not r["done"]), None)
        if receipt is None: self.commit(s, phase="discovering"); return
        with self.service.lock:
            if self.get(s["id"])["epoch"] != s["epoch"]: raise ValueError("STALE_EXPANSION_CONTROL")
            job = self.lab.download(receipt["paper_ids"], enqueue_reading=False, request_id=receipt["request_id"])
            receipt["job_id"] = job["id"]
            self.commit(s, receipts=receipts)
        ledger = self.result_ledger(s, [job], force_hash=True)
        if job["status"] in {"queued", "running", "pausing"}:
            self.commit(s, receipts=receipts, ledger=ledger); return
        if job["status"] in {"waiting_user", "paused"}:
            self.commit(s, receipts=receipts, ledger=ledger, phase="waiting_user", resume_phase="downloading",
                        execution_status="waiting_user", error=job.get("message")); return
        for pid in receipt["paper_ids"]:
            pid = self.lab.canonical_paper_id(pid)
            if ledger.get(pid, {}).get("status") == "reserved":
                ledger[pid] = {"paper_id": pid, "status": "failed", "job_id": job["id"], "error": job.get("error") or "下载未返回有效正文"}
        receipt["done"] = True
        self.commit(s, receipts=receipts, ledger=ledger, phase="discovering")

    def result_ledger(self, s, jobs, *, force_hash=False):
        """Also expose in-flight completions after pause/cancel without dispatching work."""
        aliases = self.alias_map()
        ledger = {}
        for pid, row in s["ledger"].items():
            key = aliases.get(pid, pid)
            if ledger.get(key, {}).get("status") != "success": ledger[key] = deepcopy(row)
        baseline = {aliases.get(pid, pid) for pid in s["baseline_ids"]}
        for job in jobs:
            for row in job.get("state", {}).get("results", []):
                pid = aliases.get(row["paper_id"], row["paper_id"])
                entry = {**row, "paper_id": pid, "job_id": job["id"], "status": "failed", "download_status": row["status"]}
                try: file = self.store.get("files", row["file_id"]) if row.get("file_id") else None
                except KeyError: file = None
                if file and row["status"] in SUCCESS and self.lab.verified_file_path(file, force_hash=force_hash):
                    entry["status"] = "success" if file.get("download_job_id") == job["id"] and pid not in baseline else "existing"
                elif row["status"] in WAITING: entry["status"] = "waiting_user"
                if ledger.get(pid, {}).get("status") != "success" or entry["status"] == "success": ledger[pid] = entry
        return ledger

    def counts(self, s):
        aliases = self.alias_map() if s["ledger"] else {}
        groups = {}
        for pid, row in s["ledger"].items():
            key = aliases.get(pid, pid)
            if groups.get(key) != "success": groups[key] = row["status"]
        return {status: sum(v == status for v in groups.values()) for status in ("success", "existing", "failed", "reserved", "waiting_user")}

    def public(self, s, *, detail=True, offset=0, limit=50):
        if s["phase"] in {"paused", "cancelled"}:
            s = {**s, "ledger": self.result_ledger(s, self.owned_jobs(s))}
            if s["phase"] == "cancelled":
                for row in s["ledger"].values():
                    if row["status"] in {"reserved", "waiting_user"}: row["status"] = "cancelled"
        counts = self.counts(s)
        out = {k: s.get(k) for k in ("id", "revision", "prompt", "target_count", "phase", "execution_status", "round", "limits", "used",
                                      "error", "stop_reason", "retry_at", "created_at", "updated_at", "confirmed_revision")}
        out.update(counts=counts, remaining=max(0, s["target_count"]-counts["success"]), candidate_total=len(s["candidates"]))
        out['access_policy']=deepcopy(s.get('access_policy'))
        streams = s.get("streams", [])
        out["discovery_progress"] = {"initial_total": len(streams), "initial_done": sum(bool(t["primed"]) for t in streams),
                                     "screened": s["used"]["candidates"], "found": len(s["candidates"])}
        if not detail: return out
        if s.get('access_policy'):
            from .platform_access import grouped
            out.update(platforms=grouped(self,s),access_snapshot=s.get('access_snapshot'),access_selection=deepcopy(s.get('access_selection')),
                       platform_openings=deepcopy(s.get('platform_openings',[])),round_proposal=deepcopy(s.get('round_proposal')),
                       round_rationale=s.get('round_rationale'),round_history=deepcopy(s.get('round_history',[])),
                       more_pages_available=any(not t['exhausted'] for t in s['streams']))
        active = self.service.scheduler.workflow_workers.work_for('expansion')
        out["execution_detail"] = {"active": bool(active and active.get("id") == s["id"]),
                                   "waiting_for": (active.get("kind") if active and active.get("id") != s["id"] and s["phase"] in ACTIVE else None)}
        out["strategy"] = deepcopy(s["strategy"])
        values = sorted(s["candidates"].values(), key=lambda p: (-p["score"], p["paper_id"]))
        out["candidates"] = deepcopy(values[offset:offset+limit]); out.update(offset=offset, limit=limit)
        if s.get('phase') == 'access_review':
            aliases = self.alias_map()
            for candidate in out['candidates']:
                candidate['selection_paper_id'] = aliases.get(candidate['paper_id'], candidate['paper_id'])
        out["results"] = self.public_results(s["ledger"])
        if s['phase'] in {'paused','partial','round_review'} and out['remaining'] and all(r['done'] for r in s['receipts']):
            from .platform_access import allowed
            aliases=self.alias_map()
            accepted={'direct','background'} if (s.get('strategy') or {}).get('include_background') else {'direct'}
            retryable={aliases.get(p['paper_id'],p['paper_id']) for p in s['candidates'].values()
                       if p.get('classification') in accepted and allowed(s,p)}
            for row in out['results']:
                if row['status']=='failed' and aliases.get(row['paper_id'],row['paper_id']) in retryable:
                    row['retryable_in_session']=True
        out["source_log"] = s["source_log"][-100:]
        return out

    def public_results(self, ledger):
        if not ledger:
            return []
        file_ids = {r['file_id'] for r in ledger.values() if r.get('file_id')}
        with self.store.tx() as db:
            papers = {r['requested']:dict(r) for r in db.execute("""
                SELECT j.value AS requested,json_extract(p.data,'$.title') AS title,
                       json_extract(p.data,'$.doi') AS doi,json_extract(p.data,'$.year') AS year
                FROM json_each(?) j LEFT JOIN aliases a ON a.alias=j.value
                LEFT JOIN papers p ON p.id=COALESCE(a.paper_id,j.value)""", (json.dumps(list(ledger)),))}
            files = [json.loads(r[0]) for r in db.execute(
                "SELECT data FROM records WHERE kind='files' AND id IN (SELECT value FROM json_each(?))",
                (json.dumps(sorted(file_ids)),))]
        urls = {f['id']:self.lab.file_view(f)['pdf_url'] for f in files}
        return [{**row, 'title':papers[pid]['title'] or pid, 'doi':papers[pid]['doi'],
                 'year':papers[pid]['year'], 'pdf_url':urls.get(row.get('file_id'))}
                for pid,row in ledger.items()]

    def close(self):
        if self.providers is not self.lab.providers: self.providers.session.close()
