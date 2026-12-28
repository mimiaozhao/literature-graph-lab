"""Confirmed topic expansion; metadata discovery and verified downloads, no reading work."""
from collections import Counter
from copy import deepcopy
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import json
import re
import time
import uuid

from litgraph.store import now
from litgraph.books import SCOPES, book_isbns, can_screen_catalog, catalog_fields, isbn13, work_kind
from litgraph.providers import ProviderClient, ProviderError, normalize_doi
from litgraph.repository_download import eprint_record_url
from litgraph.jobs import SUCCESS
from litgraph.graph_downloads import WAITING
from review_writing.store import digest
from .expansion_models import Strategy, PlanningResult, ScreeningResult, PROMPTS
from .expansion_tasks import ExpansionTasks

KIND = "reader_expansions"
ACTIVE = {"planning", "discovering", "screening", "downloading", "waiting_sources", "opening_platforms", "round_planning"}
SOURCES = ("semantic_scholar", "openalex", "crossref")
CROSSREF_RANKING = "relevance-desc-v1"


def direct_identifier(text):
    if number := isbn13(text):
        return "isbn", number
    if doi := normalize_doi(text):
        return "doi", doi
    if record := eprint_record_url(text):
        return "eprints", record
    return None, None


def direct_strategy(kind, identifier, scope):
    label = {"isbn":"ISBN", "doi":"DOI", "eprints":"机构库记录"}[kind]
    return Strategy(
        research_object=label + " " + identifier, questions=["核对指定" + label + "对应的文献与版本"],
        required_conditions=["与指定记录一致"], optional_directions=[], keywords_zh=[],
        keywords_en=[identifier], synonyms=[], scope_in=[], scope_out=[], exclude_terms=[],
        inferred_assumptions=[], queries=[{"id":kind, "purpose":"按" + label + "精确匹配",
                                          "query_zh":label + " " + identifier, "query_en":identifier}],
        year_from=None, year_to=None, include_background=False, document_scope=scope,
    ).model_dump(exclude_defaults=True)


def search_streams(plan):
    streams = []
    for query in plan["queries"]:
        kind, _ = direct_identifier(query["query_en"])
        providers = {"isbn":("crossref",), "doi":("doi",), "eprints":("eprints",)}.get(kind, SOURCES)
        for source in providers:
            stream = {"query_id":query["id"], "query":query["query_en"], "provider":source,
                      "cursor":None, "rank_offset":0, "primed":False, "exhausted":False,
                      "blocked_until":0, "errors":0}
            if source == "crossref":
                stream["ranking_policy"] = CROSSREF_RANKING
            streams.append(stream)
    return streams


def plan_identifier(plan):
    queries = plan.get("queries", [])
    return direct_identifier(queries[0]["query_en"]) if len(queries) == 1 else (None,None)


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

    def from_map(self,seed,direction,rows,request_id,intent):
        """A user-approved finite citation set. No keyword discovery or automatic reading."""
        if not rows:raise ValueError('请勾选关联论文')
        name={'references':'参考文献','citations':'后续引用','both':'双向关联'}[direction]
        topic=(seed.get('title') or seed.get('doi') or seed['id'])[:900]
        strategy=dict(research_object=topic,questions=['沿实际引文关系取得已选论文的全文'],
            required_conditions=[],optional_directions=[],keywords_zh=[],keywords_en=[],synonyms=[],
            scope_in=['仅下载本次确认的关联论文'],scope_out=[],exclude_terms=[],inferred_assumptions=[],
            queries=[dict(id='lineage',purpose='已选引用关系，不进行关键词扩展',query_zh=name,query_en='citation links')],
            year_from=None,year_to=None,include_background=False)
        related=dict(seed=seed['id'],direction=direction,selection_hash=intent,rows=rows)
        return self.create('引文追溯 · '+name+' · '+topic,len(rows),request_id,strategy,related=related)

    def create(self, prompt, target_count=10, request_id=None, strategy=None, access_review=False,*,related=None, document_scope="all"):
        self.validate_count(target_count)
        if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 20000:
            raise ValueError("请输入可检索的研究需求（最多20000字）")
        if document_scope not in SCOPES:
            raise ValueError("无效的资料类型。")
        parsed = Strategy.model_validate(strategy).model_dump(exclude_defaults=True) if strategy else None
        kind, identifier = direct_identifier(prompt.strip())
        if not parsed and not kind and re.fullmatch(r"(?i)(?:isbn(?:-1[03])?\s*[:：]?\s*[\dX\- ‐‑–]+|[\dX\- ‐‑–]{10,25})",prompt.strip()):
            raise ValueError("ISBN 校验未通过，请核对数字和末位校验码。")
        if not parsed and kind:
            if kind == "isbn" and document_scope not in {"book", "chapter", "all"}:
                raise ValueError("按 ISBN 查找时请选择专著整书或书籍章节。")
            if kind == "isbn" and document_scope == "all":
                document_scope = "book"
            parsed = direct_strategy(kind, identifier, document_scope)
            if kind != "isbn" or document_scope == "book":
                target_count = 1
        if parsed and document_scope != "all":
            parsed["document_scope"] = document_scope
        if request_id is not None and (not isinstance(request_id, str) or not request_id.strip() or len(request_id) > 200):
            raise ValueError("INVALID_EXPANSION_REQUEST_ID")
        fingerprint=digest([prompt,target_count,parsed]+([related['selection_hash']] if related else [])
                           + ([document_scope] if not parsed and document_scope != "all" else []))
        with self.service.lock:
            if request_id:
                for old in self.list():
                    if old.get("request_id") == request_id:
                        if old["creation_hash"] != fingerprint: raise ValueError("EXPANSION_IDEMPOTENCY_CONFLICT")
                        return self.public(old)
            s = {"id": "expansion_"+uuid.uuid4().hex[:20], "revision": 1, "epoch": 0,
                 "prompt": prompt, "target_count": target_count, "request_id": request_id,
                 "creation_hash": fingerprint, "strategy": parsed,
                 "reference_date": datetime.now(timezone(timedelta(hours=8))).date().isoformat(),
                 "phase": "strategy_review" if parsed else "planning", "execution_status": "idle" if parsed else "queued",
                 "profile_snapshot": self.service.profiles.get(), "prompt_snapshot": deepcopy(PROMPTS),
                 "confirmed_revision": None, "baseline_ids": [], "round": 0, "limits": self.budget(target_count),
                 "used": {"candidates": 0, "attempts": 0, "requests": 0}, "candidates": {}, "streams": [],
                 "stream_index": 0, "receipts": [], "ledger": {}, "source_log": [], "task_id": None,
                 "pending_screen": [], "error": None, "stop_reason": None, "created_at": now(), "updated_at": now()}
            s["requested_scope"] = document_scope
            if access_review:s.update(access_policy={'version':1,'login_interval_seconds':2},access_history=[],round_history=[],round_requests=[])
            if related:
                candidates={}
                for rank,row in enumerate(related['rows'],1):
                    pid=row['id']
                    candidates[pid]={'paper_id':pid,'title':row['title'],'doi':row['doi'],'year':row['year'],
                        'abstract':'','classification':'direct','score':1/rank,'citation_round':row['round'],
                        'reason':'按实际引文关系选定，科学相关性仍需核对','metadata_quotes':[],'matched_conditions':[],
                        'sources':[{'provider':'citation_map','query_id':'lineage','rank':rank}]}
                if len(candidates)!=target_count:raise ValueError('选文中有重复论文')
                s.update(related={'seed':related['seed'],'direction':related['direction']},selection_hash=related['selection_hash'],
                    confirmed_revision=1,candidates=candidates,round=1,phase='discovering',execution_status='queued')
            self.store.put(KIND, s)
        self.service.scheduler.wake()
        return self.public(s)

    def edit(self, sid, expected_revision, strategy, target_count):
        self.validate_count(target_count)
        parsed = Strategy.model_validate(strategy).model_dump(exclude_defaults=True)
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
                streams=search_streams(plan)
                s=start_round(self,s,plan,streams);self.service.scheduler.wake();return self.public(s)
            if s["confirmed_revision"] == expected_revision: return self.public(s)
            if s["phase"] != "strategy_review" or not s["strategy"]: raise ValueError("请先生成并核对检索策略")
            baseline_files = self._baseline_files()
            streams = search_streams(s["strategy"])
            s = self.commit(s, confirmed_revision=expected_revision, baseline_ids=[], baseline_pending_files=baseline_files, streams=streams,
                            round=1, phase="discovering", execution_status="queued", confirmed_at=now())
        self.service.scheduler.wake()
        return self.public(s)

    def owned_jobs(self, s):
        for receipt in s["receipts"]:
            jid = receipt.get("job_id") or "job_download_"+hashlib.sha256(receipt["request_id"].encode()).hexdigest()[:32]
            try: yield self.lab.job(jid)
            except KeyError: pass

    def catalog_candidate(self, s, candidate):
        from .platform_access import allowed
        return (bool(s.get("confirmed_revision")) and candidate.get("classification") == "uncertain"
                and not (candidate.get("abstract") or "").strip()
                and can_screen_catalog(candidate) and not self.eligible(s, candidate) and allowed(s, candidate))

    def enrich_catalog(self, candidates):
        """Older sessions retained only titles, years and DOIs. Read current bibliographic fields in bulk."""
        missing = [key for key, item in candidates.items() if not item.get("work_kind")
                   or (item.get("work_kind") in {"book","chapter"} and not item.get("isbns"))
                   or (item.get("work_kind") == "chapter" and not (item.get("pages") and item.get("book_title")))]
        if not missing:
            return candidates
        with self.store.tx() as db:
            records = db.execute("""
                SELECT s.value, p.data FROM json_each(?) s
                LEFT JOIN aliases a ON a.alias=s.value
                JOIN papers p ON p.id=coalesce(a.paper_id,s.value)
            """, (json.dumps(missing),)).fetchall()
        result = dict(candidates)
        papers = {pid:json.loads(data) for pid,data in records}
        cached = self.providers.cached_book_fields(papers) if isinstance(self.providers,ProviderClient) else {}
        for pid, paper in papers.items():
            row = dict(candidates[pid])
            for key,value in catalog_fields({**paper, **cached.get(pid,{})}).items():
                if not row.get(key):
                    row[key] = value
            result[pid] = row
        return result

    def retry_downloads(self, sid, expected_revision, paper_ids, request_id, *, catalog=False):
        """Explicit retry after a source correction; historical receipts stay intact."""
        if not request_id or len(request_id) > 200 or not 1 <= len(paper_ids) <= 10:
            raise ValueError("INVALID_RETRY_REQUEST")
        marker = ("expansion-catalog:" if catalog else "expansion-retry:")+digest([sid, expected_revision, request_id])
        with self.service.lock:
            s = self.get(sid)
            if s["revision"] != expected_revision: raise ValueError("STALE_EXPANSION_REVISION")
            ids = list(dict.fromkeys(self.lab.canonical_paper_id(pid) for pid in paper_ids))
            old = next((r for r in s["receipts"] if r["request_id"] == marker), None)
            if old:
                if old.get("requested_ids") != ids: raise ValueError("EXPANSION_IDEMPOTENCY_CONFLICT")
                return self.public(s)
            if (not s.get("strategy") or s["phase"] not in {"paused", "partial", "round_review"}
                    or any(not r["done"] for r in s["receipts"])):
                raise ValueError("请在当前下载完成并暂停后重试失败项")
            ledger = self.result_ledger(s, self.owned_jobs(s), force_hash=True)
            if len(ids) > s["target_count"]-self.counts({**s, "ledger": ledger})["success"]:
                raise ValueError("RETRY_EXCEEDS_REMAINING_TARGET")
            classes = {"direct", "background"} if s["strategy"]["include_background"] else {"direct"}
            aliases = self.alias_map()
            candidates = {aliases.get(k,k): v for k, v in self.enrich_catalog(s["candidates"]).items()}
            catalog_ids = {aliases.get(pid,pid) for r in s["receipts"] if r.get("catalog_selection") for pid in r["requested_ids"]}
            for pid in ids:
                if catalog:
                    if pid in ledger or not self.catalog_candidate(s, candidates.get(pid, {})):
                        raise ValueError("仅可选择当前范围内尚未下载、缺少摘要并待核对的书籍、章节或学位论文。")
                    continue
                manual = pid in catalog_ids and self.catalog_candidate(s, candidates.get(pid, {}))
                if ledger.get(pid, {}).get("status") != "failed" or (not manual and candidates.get(pid, {}).get("classification") not in classes):
                    raise ValueError("RETRY_REQUIRES_FAILED_ACCEPTED_PAPER")
                from .platform_access import allowed
                if not allowed(s,candidates[pid]):raise ValueError('RETRY_UNSELECTED_PLATFORM')
            previous = {pid: deepcopy(ledger[pid]) for pid in ids if pid in ledger}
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
            if catalog or any(pid in catalog_ids for pid in ids):
                receipt["catalog_selection"] = catalog
                receipt["return_state"] = {key:s.get(key) for key in ("phase","execution_status","resume_phase","stop_reason")}
                used = dict(s["used"])
                if catalog:
                    if used["attempts"] + len(pending) > s["limits"]["attempts"]:
                        raise ValueError("本轮下载额度已用完，请开启下一轮检索。")
                    used["attempts"] += len(pending)
                changes = {"phase":"downloading", "execution_status":"queued", "error":None} if pending else {}
                s = self.commit(s, ledger=ledger, used=used, receipts=s["receipts"]+[receipt],
                                epoch=s["epoch"]+1, **changes)
                if pending:
                    self.service.scheduler.wake()
                return self.public(s)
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
                if s.get('related'):raise ValueError('这是固定引文范围，请从引文追溯页重新选择要扩充的论文。')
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
            value = PlanningResult.model_validate(result).model_dump(exclude_defaults=True)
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
            if decision["classification"] in {"direct", "background"}:
                if p.get("catalog_only") and not abstract.strip() and can_screen_catalog(p):
                    if p["title"] not in decision["metadata_quotes"]:
                        raise ValueError("TITLE_REQUIRED: 题录初筛需引用完整题名。")
                elif not abstract.strip() or not any(q in abstract for q in decision["metadata_quotes"]):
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
        scope = strategy.get("document_scope", "all")
        if scope != "all" and work_kind(p) != scope:
            return "irrelevant", "不属于已确认的资料类型"
        kind, identifier = plan_identifier(strategy)
        if kind == "isbn" and identifier not in book_isbns(p):
            return "irrelevant", "书号与已确认版本不符"
        if kind == "doi" and normalize_doi(p.get("doi")) != identifier:
            return "irrelevant", "DOI 与指定记录不符"
        if kind == "eprints" and p.get("record_url") != identifier:
            return "irrelevant", "机构库记录与指定地址不符"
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
            scope = s.get("requested_scope", "all")
            result = self.generate(s, "expansion_plan", {"request": s["prompt"], "target_count": s["target_count"],
                                                       "document_scope": scope,
                                                       "reference_date": s.get("reference_date")})
            if result:
                if result["strategy"] and scope != "all":
                    result["strategy"]["document_scope"] = scope
                self.commit(s, strategy=result["strategy"], phase="strategy_review" if result["searchable"] else "needs_input",
                            execution_status="idle", error=result["clarification"] or None)
            return
        if s["phase"] == "screening": return self.screen(s)
        if s["phase"] == "downloading": return self.collect(s)
        if s["phase"] == "waiting_sources":
            if time.time() < s.get("retry_at", 0): return
            s = self.commit(s, phase="discovering", retry_at=None)
        if s["phase"] != "discovering": return
        counts = self.counts(s)
        if counts["success"] >= s["target_count"]:
            self.commit(s, phase="completed", execution_status="completed", stop_reason="target_reached"); return
        if (plan_identifier(s["strategy"])[0] and counts["existing"]
                and counts["success"] + counts["existing"] >= s["target_count"]):
            self.commit(s, phase="completed", execution_status="completed", stop_reason="already_in_library")
            return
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
        if s.get('related'):
            count=self.counts(s)
            pending=bool(count['failed'] or count['waiting_user'] or count['reserved'])
            state='partial' if pending else 'completed'
            self.commit(s,phase=state,execution_status=state,stop_reason='selected_candidates_exhausted' if pending else 'target_reached')
            return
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
                scope = s["strategy"].get("document_scope", "all")
                filters = {"document_scope":scope} if scope != "all" else {}
                if stream["provider"] in {"eprints", "doi"}:
                    if stream["provider"] == "eprints":
                        self.providers.request_count += 1
                        result = self.lab.resolve(stream["query"])
                    else:
                        result = self.providers.resolve(stream["query"])
                    if not result.get("paper"):
                        raise ProviderError(stream["provider"], next(iter(result.get("warnings") or []), "not_found"))
                    page = {"candidates":[result["paper"]], "exhausted":True, "cursor":None}
                else:
                    page = self.providers.search_topic_page(stream["query"], stream["provider"], cursor=stream["cursor"],
                                limit=50, year_from=s["strategy"]["year_from"], year_to=s["strategy"]["year_to"], **filters)
            signature = digest([p.get("id") for p in page["candidates"]])
            if page["candidates"] and signature == stream.get("last_page"):
                stream["disabled"] = True; log.update(status="repeated_page", count=0)
            else:
                papers = [(i, self.store.upsert_paper(raw)) for i,raw in enumerate(page["candidates"])
                          if scope == "all" or work_kind(raw) == scope]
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
                for position, paper in papers:
                    rank = stream["rank_offset"] + (page["rank_positions"][position] if "rank_positions" in page else position+1)
                    pid = aliases.get(paper["id"], paper["id"])
                    prior = candidates.get(pid, {})
                    sources = prior.get("sources", [])+[{"provider": stream["provider"], "query_id": stream["query_id"], "rank": rank,
                               **({"ranking_policy": stream["ranking_policy"]} if stream.get("ranking_policy") else {})}]
                    row = {**prior, "paper_id": pid, "title": paper["title"], "abstract": paper.get("abstract") or prior.get("abstract") or "",
                           "doi": paper.get("doi"), "year": paper.get("year"), **catalog_fields(paper),
                           "score": fusion_score(sources), "sources": sources}
                    if stream["provider"] == "eprints":
                        row["record_url"] = eprint_record_url(stream["query"])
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
        exact, _ = plan_identifier(s["strategy"])
        for pid in s["pending_screen"]:
            p = candidates[pid]
            if (not exact and not p.get("abstract") and not can_screen_catalog(p)
                    and not p.get("hydrated") and self.requests_available(s)):
                try:
                    with self.requests(s): resolved = self.providers.resolve(p.get("doi") or pid)
                    if resolved.get("status") == "resolved":
                        paper = self.store.upsert_paper(resolved["paper"])
                        p.update(abstract=paper.get("abstract") or "", year=paper.get("year"), title=paper["title"],
                                 **catalog_fields(paper))
                except (ProviderError, ValueError, KeyError): pass
                p["hydrated"] = True
            blocked = self.eligible(s, p)
            if blocked: p.update(classification=blocked[0], reason=blocked[1], metadata_quotes=[], matched_conditions=[])
            elif exact:
                label = {"isbn":"ISBN", "doi":"DOI", "eprints":"机构库记录"}[exact]
                p.update(classification="direct", screening_basis=exact, reason="与指定" + label + "和资料类型一致",
                         metadata_quotes=[p["title"]], matched_conditions=[s["strategy"]["research_object"]])
            else:
                missing = not (p.get("abstract") or "").strip()
                catalog = missing and can_screen_catalog(p)
                if missing and not (catalog and s["strategy"].get("document_scope") in {"book","chapter","thesis"}):
                    reason = "缺少摘要，可核对题录后单独选择下载。" if catalog else "摘要缺失，无法确认相关性"
                    p.update(classification="uncertain", reason=reason, metadata_quotes=[], matched_conditions=[])
                    continue
                item = {k:p.get(k) for k in ("paper_id", "title", "abstract", "year", "doi")}
                if work_kind(p) in {"book","chapter","thesis"}:
                    item.update(catalog_fields(p), catalog_only=catalog)
                p["screening_basis"] = "catalog" if catalog else "abstract"
                batch.append(item)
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

    def supplement_selected_books(self, s, ids):
        """Do not query external sources when rendering or filtering an old session."""
        if not isinstance(self.providers, ProviderClient):
            return
        papers = {pid:self.store.paper(pid) for pid in ids}
        cached = self.providers.cached_book_fields(papers)
        for pid,paper in papers.items():
            kind = work_kind(paper)
            if not paper.get("doi") or kind not in {"book", "chapter"}:
                continue
            if paper.get("isbns") and (kind == "book" or (paper.get("book_title") and paper.get("pages"))):
                continue
            if self.get(s["id"])["epoch"] != s["epoch"]:
                return
            try:
                patch = cached.get(pid)
                if not patch and self.requests_available(s):
                    with self.requests(s):
                        patch = self.providers.book_supplement(paper)
                if patch:
                    self.store.upsert_paper({"id":paper["id"], **patch})
            except (ProviderError, ValueError, TypeError, IndexError, KeyError, AttributeError):
                # A failed catalogue lookup must not block the existing PDF routes.
                continue

    def collect(self, s):
        receipts = deepcopy(s["receipts"])
        receipt = next((r for r in receipts if not r["done"]), None)
        if receipt is None: self.commit(s, phase="discovering"); return
        if not receipt.get("job_id"):
            self.supplement_selected_books(s, receipt["paper_ids"])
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
        after = receipt.get("return_state") or {"phase":"discovering"}
        if receipt.get("return_state") and self.counts({**s,"ledger":ledger})["success"] >= s["target_count"]:
            after = {"phase":"completed","execution_status":"completed","stop_reason":"target_reached","resume_phase":None}
        self.commit(s, receipts=receipts, ledger=ledger, **after)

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

    def public(self, s, *, detail=True, offset=0, limit=50, kind="all"):
        if s["phase"] in {"paused", "cancelled"}:
            s = {**s, "ledger": self.result_ledger(s, self.owned_jobs(s))}
            if s["phase"] == "cancelled":
                for row in s["ledger"].values():
                    if row["status"] in {"reserved", "waiting_user"}: row["status"] = "cancelled"
        counts = self.counts(s)
        out = {k: s.get(k) for k in ("id", "revision", "prompt", "target_count", "phase", "execution_status", "round", "limits", "used",
                                      "error", "stop_reason", "retry_at", "created_at", "updated_at", "confirmed_revision")}
        out.update(counts=counts, remaining=max(0, s["target_count"]-counts["success"]), candidate_total=len(s["candidates"]))
        if s.get('related'):
            out['related']=s['related']
            out['remaining']=max(0,out['remaining']-counts['existing'])
        out['access_policy']=deepcopy(s.get('access_policy'))
        plan = s.get("strategy") or {}
        identifier, value = plan_identifier(plan)
        out['scihub_fallback'] = (getattr(self.lab.downloader,'scihub_enabled',False) is True
                                  and plan.get('document_scope') not in {'book','chapter'} and identifier!='eprints')
        if identifier:
            out['lookup'] = {'kind':identifier, 'value':value}
            if not s.get('related'):
                out['remaining'] = max(0,out['remaining']-counts['existing'])
        streams = s.get("streams", [])
        out["discovery_progress"] = {"initial_total": len(streams), "initial_done": sum(bool(t["primed"]) for t in streams),
                                     "screened": s["used"]["candidates"], "found": len(s["candidates"])}
        if not detail: return out
        s = {**s, "candidates":self.enrich_catalog(s["candidates"])}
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
        out["kind_counts"] = dict(Counter(p.get("work_kind","other") for p in values))
        if kind != "all":
            values = [p for p in values if p.get("work_kind","other") == kind]
        out["candidates"] = deepcopy(values[offset:offset+limit])
        out.update(offset=offset, limit=limit, kind=kind, filtered_total=len(values))
        if s.get('phase') == 'access_review':
            aliases = self.alias_map()
            if kind != 'all':
                out['filtered_ids'] = list(dict.fromkeys(aliases.get(p['paper_id'],p['paper_id']) for p in values))
            for candidate in out['candidates']:
                candidate['selection_paper_id'] = aliases.get(candidate['paper_id'], candidate['paper_id'])
        out["results"] = self.public_results(s["ledger"],s["candidates"])
        transfer = getattr(self.lab.downloader, "active_transfer", None)
        if (isinstance(transfer, dict) and s["phase"] == "downloading"
                and any(not r["done"] and transfer["paper_id"] in r["paper_ids"] for r in s["receipts"])):
            out["active_transfer"] = dict(transfer)
        if s['phase'] in {'paused','partial','round_review'} and out['remaining'] and all(r['done'] for r in s['receipts']):
            from .platform_access import allowed
            aliases=self.alias_map()
            accepted={'direct','background'} if (s.get('strategy') or {}).get('include_background') else {'direct'}
            retryable={aliases.get(p['paper_id'],p['paper_id']) for p in s['candidates'].values()
                       if p.get('classification') in accepted and allowed(s,p)}
            previous = {aliases.get(pid,pid) for pid in s["ledger"]}
            if s["strategy"] and s["used"]["attempts"] < s["limits"]["attempts"]:
                for candidate in out["candidates"]:
                    pid = aliases.get(candidate["paper_id"], candidate["paper_id"])
                    if pid not in previous and self.catalog_candidate(s,candidate):
                        candidate["catalog_download_available"] = True
            for receipt in s["receipts"]:
                if receipt.get("catalog_selection"):
                    retryable.update(pid for pid in receipt["requested_ids"]
                                     if self.catalog_candidate(s,s["candidates"].get(pid,{})))
            for row in out['results']:
                if row['status']=='failed' and aliases.get(row['paper_id'],row['paper_id']) in retryable:
                    row['retryable_in_session']=True
        out["source_log"] = s["source_log"][-100:]
        return out

    def public_results(self, ledger, candidates=None):
        if not ledger:
            return []
        file_ids = {r['file_id'] for r in ledger.values() if r.get('file_id')}
        with self.store.tx() as db:
            papers = {r['requested']:dict(r) for r in db.execute("""
                SELECT j.value AS requested,json_extract(p.data,'$.title') AS title,
                       json_extract(p.data,'$.doi') AS doi,json_extract(p.data,'$.year') AS year,
                       json_extract(p.data,'$.urls.landing') AS landing,json_extract(p.data,'$.urls.pdf') AS pdf,
                       json_extract(p.data,'$.type') AS type,json_extract(p.data,'$.isbns') AS isbns,
                       json_extract(p.data,'$.pages') AS pages,json_extract(p.data,'$.publisher') AS publisher,
                       json_extract(p.data,'$.edition') AS edition,json_extract(p.data,'$.book_title') AS book_title
                FROM json_each(?) j LEFT JOIN aliases a ON a.alias=j.value
                LEFT JOIN papers p ON p.id=COALESCE(a.paper_id,j.value)""", (json.dumps(list(ledger)),))}
            files = [json.loads(r[0]) for r in db.execute(
                "SELECT data FROM records WHERE kind='files' AND id IN (SELECT value FROM json_each(?))",
                (json.dumps(sorted(file_ids)),))]
        urls = {f['id']:self.lab.file_view(f)['pdf_url'] for f in files}
        by_id = {f['id']:f for f in files}
        from litgraph.repository_download import eprint_record_url, https_url
        results = []
        for pid, row in ledger.items():
            paper = papers[pid]
            result = {**row, 'title':paper['title'] or pid, 'doi':paper['doi'],
                      'year':paper['year'], 'pdf_url':urls.get(row.get('file_id'))}
            if isinstance(paper["isbns"],str) and paper["isbns"].startswith("["):
                paper["isbns"] = json.loads(paper["isbns"])
            result.update(catalog_fields(paper))
            if candidates and pid in candidates:
                for key,value in catalog_fields(candidates[pid]).items():
                    if not result.get(key):
                        result[key] = value
            file = by_id.get(row.get('file_id')) or {}
            if result['pdf_url'] and file.get('identity_evidence'):
                proof = file['identity_evidence']
                result.update(identity_evidence=proof, page_count=file.get('page_count'))
                parent = proof.get('parent_book')
                if parent:
                    try:
                        book = self.store.get('files',parent['file_id'])
                    except KeyError:
                        book = None
                    if book and book.get('sha256') == parent['sha256']:
                        location = self.lab.file_view(book)['pdf_url']
                        if location:
                            result['parent_pdf_url'] = location + '#page=' + str(parent['pdf_start'])
            if not paper['doi']:
                record = eprint_record_url(paper['landing']) or eprint_record_url(paper['pdf'])
                result['record_url'] = record or https_url(paper['landing']) or https_url(paper['pdf'])
            results.append(result)
        return results

    def close(self):
        if self.providers is not self.lab.providers: self.providers.session.close()
