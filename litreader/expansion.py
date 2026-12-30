"""Confirmed topic expansion, verified downloads and per-paper reading handoff."""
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
    def summaries(self):
        # Polling the history must not inflate old candidates and download traces.
        # Each save replaces its row. A short expiry also covers out-of-process edits.
        with self.store.tx() as db:
            index=db.execute("SELECT id,rowid FROM records WHERE kind=? ORDER BY rowid DESC",(KIND,)).fetchall()
        previous=getattr(self,'_summary_cache',{})
        cache={}
        for sid,revision in index:
            key=(sid,revision)
            cached=previous.get(key)
            if cached and cached[0]>time.monotonic():
                cache[key]=cached
                continue
            try:
                state=self.get(sid)
            except KeyError:
                continue
            public=self.public(state,detail=False)
            ttl=0 if state['phase'] in ACTIVE else 15
            cache[key]=(time.monotonic()+ttl,public)
        self._summary_cache=cache
        return [deepcopy(row) for _,row in cache.values()]

    def runnable(self):
        return [s for s in self.store.runnable_reader_records(KIND)
                if (s.get("network_retry") or {}).get("after",0)<=time.time()]
    def task_profile(self, s): return s["profile_snapshot"]

    def latest_added(self):
        """Only the download ledger is needed when choosing papers for processing."""
        fields = ('id','prompt','created_at','phase','ledger','receipts','baseline_ids','history_recheck')
        sessions = self.store.project(KIND, fields)
        for s in sorted(sessions, key=lambda row: row['created_at'] or '', reverse=True):
            ledger = json.loads(s['ledger'] or '{}')
            if s['phase'] in {'paused','cancelled'}:
                pending = [r for r in json.loads(s['receipts'] or '[]') if not r.get('done')]
                if pending:
                    state = {**s, 'ledger':ledger, 'receipts':pending, 'baseline_ids':json.loads(s['baseline_ids'] or '[]')}
                    ledger = self.result_ledger(state, self.owned_jobs(state))
            if s.get("history_recheck"):
                from .history_recheck import distinct_documents
                ledger=distinct_documents(ledger)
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
            if s.get("history_recheck") and "ledger" in changes:
                from .history_recheck import distinct_documents
                changes["ledger"]=distinct_documents(changes["ledger"])
                changes["history_recheck"]={**s["history_recheck"],"shared_files":sum(
                    bool(row.get("shared_pdf_with")) for row in changes["ledger"].values())}
            # A late, verified receipt can arrive during another download's status poll.
            if "ledger" in changes and "epoch" not in changes:
                for pid,row in s.get("ledger",{}).items():
                    if row.get("provider")=="regular_browser" and row.get("status") in ("success","existing") and changes["ledger"].get(pid,{}).get("status") in ("failed","reserved"):
                        changes["ledger"][pid]=row
            original=s["updated_at"]
            s.update(changes, updated_at=now())
            if s.get("history_recheck") and self.service.scheduler is None:
                # The desktop can pause/cancel this same task in another
                # process. Never overwrite a newer control or receipt.
                from litgraph.store import dumps
                with self.store.tx() as db:
                    saved=db.execute("""UPDATE records SET data=? WHERE kind=? AND id=?
                                       AND json_extract(data,'$.updated_at')=?""",
                                     (dumps(s),KIND,sid,original))
                    if saved.rowcount!=1:
                        raise ValueError("STALE_EXPANSION_CONTROL")
                return s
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
        """A user-approved finite citation set, with no keyword discovery."""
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

    def create(self, prompt, target_count=10, request_id=None, strategy=None, access_review=False,*,models=None,related=None, document_scope="all",history=None):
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
        from .profiles import batch_profile
        fingerprint=digest([prompt,target_count,parsed]+([models] if models else [])+([related['selection_hash']] if related else [])
                           + ([history["selection_hash"]] if history else [])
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
                 "profile_snapshot": batch_profile(self.service.profiles.get(), models), "prompt_snapshot": deepcopy(PROMPTS),
                 "confirmed_revision": None, "baseline_ids": [], "round": 0, "limits": self.budget(target_count),
                 "used": {"candidates": 0, "attempts": 0, "requests": 0}, "candidates": {}, "streams": [],
                 "stream_index": 0, "receipts": [], "ledger": {}, "source_log": [], "task_id": None,
                 "pending_screen": [], "error": None, "stop_reason": None, "created_at": now(), "updated_at": now()}
            s["requested_scope"] = document_scope
            s["auto_read"] = not history and (access_review or bool(models) or related is not None)
            if history:
                if not parsed or related or access_review or len(history["candidates"])!=target_count:
                    raise ValueError("INVALID_HISTORY_SELECTION")
                s.update(history_recheck=history["summary"],selection_hash=history["selection_hash"],
                         candidates=history["candidates"],round=1,confirmed_revision=1,phase="downloading",
                         execution_status="queued",limits={"attempts":target_count,"requests":0,"candidates":0})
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
        return self.public(s,detail=not history)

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

    def unsettled_jobs(self,s):
        """Closed history receipts already have immutable outcomes in the ledger."""
        if s.get("history_recheck"):
            s={**s,"receipts":[r for r in s["receipts"] if not r["done"]]}
        return self.owned_jobs(s)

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

    def recheck_failed(self,sid,expected_revision,request_id,expected_round,paper_ids=None,new_sources_only=False,*,foreground=None):
        """Recheck the original approved failures without advancing search or changing strategy."""
        if not request_id.strip():
            raise ValueError("INVALID_RETRY_REQUEST")
        with self.service.lock:
            s=self.get(sid)
            if foreground and (not s.get("history_recheck") or not paper_ids):
                raise ValueError("前台复验只适用于已完成派发的历史复查任务。")
            if s['revision']!=expected_revision or s['round']!=expected_round:
                raise ValueError("轮次或检索策略已变化，请刷新任务。")
            marker="expansion-repair:"+digest([sid,expected_revision,request_id])
            old=next((r for r in s["receipts"] if r.get("request_id")==marker),None)
            if old:
                if (bool(old.get("new_sources_only"))!=new_sources_only or
                        (paper_ids is not None and paper_ids!=old["requested_ids"]) or (paper_ids is None and old.get("explicit_subset"))):
                    raise ValueError("EXPANSION_IDEMPOTENCY_CONFLICT")
                return self.public(s)
            review=s.get("phase")=="round_review" and s.get("execution_status")=="waiting_user"
            if not review and not (s.get("history_recheck") and s.get("phase")=="partial"):
                raise ValueError("请在本轮结束、等待确认下一轮时复查。")
            public=self.public(s)
            failed=[r["paper_id"] for r in public["results"] if r.get("retryable_in_session") and r["status"]=="failed"]
            reviewed={p for r in s["receipts"] if r.get("repair") for p in r["repair"]}
            # On large lists review the untouched failures before retrying the
            # same failures. Never sweep in papers outside the current selection.
            ids=sorted(failed,key=lambda pid:pid in reviewed)[:min(5000,public["remaining"])]
            if paper_ids is not None:
                if (not paper_ids or len(paper_ids)>public["remaining"] or len(paper_ids)!=len(set(paper_ids))
                        or not set(paper_ids).issubset(failed)):
                    raise ValueError("只可复查该任务已选范围内尚未取得正文的失败项。")
                ids=paper_ids
            if not ids:
                raise ValueError("本轮没有可复查的失败项。")
            return self.retry_downloads(sid,expected_revision,ids,request_id,repair=True,
                                        explicit_subset=paper_ids is not None,new_sources_only=new_sources_only,foreground=foreground)

    def retry_downloads(self, sid, expected_revision, paper_ids, request_id, *, catalog=False, repair=False, explicit_subset=False,new_sources_only=False,foreground=None):
        """Explicit retry after a source correction; historical receipts stay intact."""
        if not request_id or len(request_id) > 200 or not 1 <= len(paper_ids) <= 5000:
            raise ValueError("INVALID_RETRY_REQUEST")
        marker = ("expansion-repair:" if repair else "expansion-catalog:" if catalog else "expansion-retry:")+digest([sid, expected_revision, request_id])
        with self.service.lock:
            s = self.get(sid)
            if s["revision"] != expected_revision: raise ValueError("STALE_EXPANSION_REVISION")
            if s.get("history_recheck") and (catalog or not repair):
                raise ValueError("请在历史复查结束后使用复查入口。")
            if foreground and (s.get("phase")!="partial" or not s.get("history_recheck") or not repair):
                raise ValueError("历史任务尚未结束或用户已修改了任务。")
            ids = list(dict.fromkeys(self.lab.canonical_paper_id(pid) for pid in paper_ids))
            old = next((r for r in s["receipts"] if r["request_id"] == marker), None)
            if old:
                if old.get("requested_ids") != ids: raise ValueError("EXPANSION_IDEMPOTENCY_CONFLICT")
                return self.public(s)
            if (not s.get("strategy") or s["phase"] not in {"paused", "partial", "round_review"}
                    or any(not r["done"] for r in s["receipts"])):
                raise ValueError("请在当前下载完成并暂停后重试失败项")
            ledger = self.result_ledger(s, self.unsettled_jobs(s), force_hash=True)
            if not s.get("manual_ids") and len(ids) > s["target_count"]-self.counts({**s, "ledger": ledger})["success"]:
                raise ValueError("RETRY_EXCEEDS_REMAINING_TARGET")
            classes = {"direct", "background"} if s["strategy"]["include_background"] else {"direct"}
            aliases = self.alias_map()
            approved=s["candidates"] if s.get("history_recheck") else self.enrich_catalog(s["candidates"])
            candidates = {aliases.get(k,k): v for k, v in approved.items()}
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
            if repair:
                from .expansion_results import retry_context
                receipt["explicit_subset"]=explicit_subset
                receipt["new_sources_only"]=new_sources_only
                receipt["repair"]={pid:retry_context(previous[pid],s["receipts"],pid,new_sources_only=new_sources_only)
                                   for pid in pending}
                if s.get("history_recheck"):
                    from .history_recheck import with_history_context
                    receipt["repair"]=with_history_context(self,s,receipt["repair"])
                if foreground:
                    from litgraph.reading_bridge import process_identity
                    receipt["foreground"]={**process_identity(),"plan":foreground["plan"]}
                    if foreground.get("local_only"):
                        for choice in receipt["repair"].values():
                            choice["local_only"]=True
            if catalog or any(pid in catalog_ids for pid in ids) or s["phase"]=="round_review" or s.get("history_recheck"):
                receipt["catalog_selection"] = catalog
                receipt["return_state"] = {key:s.get(key) for key in ("phase","execution_status","resume_phase","stop_reason")}
                used = dict(s["used"])
                if catalog:
                    if used["attempts"] + len(pending) > s["limits"]["attempts"]:
                        raise ValueError("本轮下载额度已用完，请开启下一轮检索。")
                    used["attempts"] += len(pending)
                changes = {"phase":"downloading", "execution_status":"queued", "error":None} if pending else {}
                if foreground and pending:
                    # The CLI owns only this receipt. The web scheduler must
                    # not dispatch a second copy or suspend other reader jobs.
                    changes["execution_status"]="foreground"
                s = self.commit(s, ledger=ledger, used=used, receipts=s["receipts"]+[receipt],
                                epoch=s["epoch"]+1, **changes)
                if pending and not foreground:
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
                for job in self.unsettled_jobs(s):
                    if job["status"] in {"queued", "running", "pausing", "paused", "waiting_user"}:
                        (self.lab.pause if action == "pause" else self.lab.cancel)(job["id"])
            elif action == "resume":
                if s["phase"] not in {"paused", "waiting_user", "failed"}: return self.public(s)
                unfinished={r.get('job_id') or 'job_download_'+hashlib.sha256(r['request_id'].encode()).hexdigest()[:32]
                            for r in s['receipts'] if not r['done']}
                for job in self.unsettled_jobs(s):
                    if (s.get('access_policy') or s.get('history_recheck')) and job['id'] not in unfinished:continue
                    if job["status"] in {"paused", "waiting_user", "partial", "failed"}: self.lab.resume(job["id"])
                if s.get("task_id") and getattr(self.service.scheduler, "active_expansion_id", None) != sid:
                    self.service.scheduler.recover_task(self.tasks, s["task_id"])
                phase = s.get("resume_phase") or ("discovering" if s["confirmed_revision"] else "planning")
                s = self.commit(s, phase=phase, execution_status="queued" if phase in ACTIVE else "idle",
                                resume_phase=None, restart_prompt=False, manual_resume_pending=False, network_retry=None, error=None, epoch=s["epoch"]+1)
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
                if s.get('history_recheck'):raise ValueError('历史复查不进行新一轮检索。')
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
        with self.store.tx() as db:
            rows=db.execute("""SELECT id FROM records WHERE kind IN ('reader_novelty','reader_expansions')
                AND kind=? AND json_extract(data,'$.execution_status') IN ('running','queued','foreground')""",
                (KIND,)).fetchall()
        for ident, in rows:
            s=self.get(ident)
            if s.get("history_recheck") and s.get("execution_status")=="foreground":
                from litgraph.reading_bridge import owner_alive
                owner=next((r.get("foreground") for r in s["receipts"] if not r["done"]),None)
                if owner and not owner_alive(owner):
                    self.commit(s,phase="paused",resume_phase="downloading",execution_status="paused",
                                epoch=s["epoch"]+1,error="前台复查进程已退出，可从断点继续。")
                continue
            s = self.recover_openalex_paging(s)
            if s.get("task_id"): scheduler.recover_task(self.tasks, s["task_id"])
            if s["phase"] in ACTIVE and s.get('execution_status') in {'queued','running'}:
                self.save(s["id"], phase="paused", resume_phase=s["phase"], execution_status="paused",
                          restart_prompt=True, restart_token=digest([s["id"],s["epoch"],"resume"]), epoch=s["epoch"]+1, error="上次运行中断，等待确认后继续。")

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
        if (s.get("network_retry") or {}).get("after",0)>time.time():
            return
        try:
            self._step(s)
            if s.get("network_retry"):
                current=self.get(s["id"])
                if current["epoch"]==s["epoch"] and current.get("network_retry")==s["network_retry"]:
                    self.commit(current,network_retry=None,retry_at=None,error=None)
        except Exception as exc:
            current = self.get(s["id"])
            if current["epoch"] == s["epoch"] and current["phase"] in ACTIVE:
                message=str(exc)
                failures=(current.get("network_retry") or {}).get("failures",0)
                if (current["phase"] in {"planning","screening","round_planning"} and
                        getattr(exc,"code",None)=="CODEX_EXEC_FAILED" and failures<2 and
                        re.search(r"waiting for network|connection (?:reset|failed)|error sending request|timed out",message,re.I)
                        and not re.search(r"unauthori[sz]ed|sign in|login|quota|forbidden|(?:401|403|429)\b",message,re.I)):
                    after=time.time()+(20,60)[failures]
                    self.commit(current,execution_status="queued",
                                network_retry={"failures":failures+1,"after":after},
                                retry_at=after,error="筛选执行器暂时断网，保留原批次，等待自动重试。")
                    return
                self.commit(current, phase="waiting_user", resume_phase=current["phase"],
                            execution_status="waiting_user", network_retry=None, retry_at=None, error=message)

    def _step(self, s):
        from . import platform_access as access
        if s.get("history_recheck"):
            from .history_recheck import step
            return step(self,s)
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
        if s.get("manual_ids") and s["phase"] == "discovering":
            return self.finish_partial(s, "selected_candidates_exhausted")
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
        from .open_recovery import automatic_retry
        if automatic_retry(self,s):return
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
            from .expansion_delivery import deliver
            deliver(self,s,ledger)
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
        if not receipt.get("job_id") and not receipt.get("manual"):
            from .open_recovery import supplement_versions
            if s.get("history_recheck"):
                from .history_recheck import supplement
                supplement(self,s,receipt["paper_ids"])
            else:
                supplement_versions(self, s, receipt["paper_ids"])
            if not receipt.get("repair"):
                self.supplement_selected_books(s, receipt["paper_ids"])
        with self.service.lock:
            if self.get(s["id"])["epoch"] != s["epoch"]: raise ValueError("STALE_EXPANSION_CONTROL")
            options={"public_retry":receipt["public_retry"]} if receipt.get("public_retry") else {}
            if receipt.get("repair"):
                options["repair"]=receipt["repair"]
            job = self.lab.download(receipt["paper_ids"], enqueue_reading=False, request_id=receipt["request_id"], **options)
            receipt["job_id"] = job["id"]
            self.commit(s, receipts=receipts)
        ledger = self.result_ledger(s, [job], force_hash=True)
        from .expansion_delivery import deliver
        deliver(self,s,ledger)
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
        if s.get("manual_ids"):
            if any(not part["done"] for part in receipts):
                return self.commit(s,receipts=receipts,ledger=ledger,phase='downloading')
            partial=any(ledger.get(pid,{}).get('status') not in ('success','existing') for pid in s['manual_ids'])
            end='partial' if partial else 'completed'
            return self.commit(s,receipts=receipts,ledger=ledger,phase=end,execution_status=end,
                               stop_reason='selected_candidates_exhausted')
        credited=self.counts({**s,"ledger":ledger})
        if receipt.get("return_state") and credited["success"]+(credited["existing"] if s.get("history_recheck") else 0) >= s["target_count"]:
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
                if ledger.get(pid,{}).get("manual_imported"):
                    manual = ledger[pid]
                    try:
                        attached = self.store.get("files", manual["file_id"])
                    except KeyError:
                        attached = None
                    if attached and self.lab.verified_file_path(attached, force_hash=force_hash):
                        continue
                if ledger.get(pid, {}).get("status") != "success" or entry["status"] == "success": ledger[pid] = entry
        if s.get("history_recheck"):
            from .history_recheck import distinct_documents
            return distinct_documents(ledger)
        return ledger

    def counts(self, s):
        aliases = self.alias_map() if s["ledger"] else {}
        ledger=s["ledger"]
        if s.get("history_recheck"):
            from .history_recheck import distinct_documents
            ledger=distinct_documents(ledger)
        groups = {}
        for pid, row in ledger.items():
            key = aliases.get(pid, pid)
            if groups.get(key) != "success": groups[key] = row["status"]
        return {status: sum(v == status for v in groups.values()) for status in ("success", "existing", "failed", "reserved", "waiting_user")}

    def public(self, s, *, detail=True, offset=0, limit=50, kind="all"):
        if s["phase"] in {"paused", "cancelled"}:
            s = {**s, "ledger": self.result_ledger(s, self.unsettled_jobs(s))}
            if s["phase"] == "cancelled":
                for row in s["ledger"].values():
                    if row["status"] in {"reserved", "waiting_user"}: row["status"] = "cancelled"
        if s.get("history_recheck"):
            from .history_recheck import distinct_documents
            s={**s,"ledger":distinct_documents(s["ledger"])}
        counts = self.counts(s)
        out = {k: s.get(k) for k in ("id", "revision", "prompt", "target_count", "phase", "execution_status", "round", "limits", "used",
                                      "error", "stop_reason", "retry_at", "created_at", "updated_at", "confirmed_revision")}
        out.update(counts=counts, remaining=max(0, s["target_count"]-counts["success"]), candidate_total=len(s["candidates"]))
        out['models']={k:v for k,v in s.get('profile_snapshot',{}).get('profile',{}).get('defaults',{}).items()
                       if k in ('model','reasoning_effort','screen_model','screen_reasoning_effort')}
        out['reading_batch_id']=s.get('reading_batch_id')
        if s.get('manual_ids'):
            out['target_count']=len(s['manual_ids'])
            out['manual_selection']=True
            out['remaining']=sum(s['ledger'].get(pid,{}).get('status') not in ('success','existing') for pid in s['manual_ids'])
        if s.get('related'):
            out['related']=s['related']
            out['remaining']=max(0,out['remaining']-counts['existing'])
        if s.get("history_recheck"):
            out["history_recheck"]={**s["history_recheck"],
                "shared_files":sum(bool(x.get("shared_pdf_with")) for x in s["ledger"].values())}
            out["remaining"]=max(0,out["remaining"]-counts["existing"])
        out['access_policy']=deepcopy(s.get('access_policy'))
        out['sciencedirect_manual']=getattr(self.lab.downloader,"manual_sciencedirect",False) is True
        out["manual_resume_pending"]=bool(s.get("manual_resume_pending"))
        plan = s.get("strategy") or {}
        identifier, value = plan_identifier(plan)
        out['scihub_fallback'] = (not s.get('history_recheck') and getattr(self.lab.downloader,'scihub_enabled',False) is True
                                  and plan.get('document_scope') not in {'book','chapter'} and identifier!='eprints')
        if identifier:
            out['lookup'] = {'kind':identifier, 'value':value}
            if not s.get('related'):
                out['remaining'] = max(0,out['remaining']-counts['existing'])
        streams = s.get("streams", [])
        out["discovery_progress"] = {"initial_total": len(streams), "initial_done": sum(bool(t["primed"]) for t in streams),
                                     "screened": s["used"]["candidates"], "found": len(s["candidates"])}
        if not detail: return out
        if not s.get("history_recheck"):
            s = {**s, "candidates":self.enrich_catalog(s["candidates"])}
        if s.get('access_policy'):
            from .platform_access import grouped
            out.update(platforms=grouped(self,s),access_snapshot=s.get('access_snapshot'),access_selection=deepcopy(s.get('access_selection')),
                       platform_openings=deepcopy(s.get('platform_openings',[])),round_proposal=deepcopy(s.get('round_proposal')),
                       round_rationale=s.get('round_rationale'),round_history=deepcopy(s.get('round_history',[])),
                       more_pages_available=any(not t['exhausted'] for t in s['streams']))
        active = self.service.scheduler.workflow_workers.work_for('expansion') if self.service.scheduler is not None else None
        out["execution_detail"] = {"active": bool(active and active.get("id") == s["id"]),
                                   "waiting_for": (active.get("kind") if active and active.get("id") != s["id"] and s["phase"] in ACTIVE else None)}
        out["strategy"] = deepcopy(s["strategy"])
        values = sorted(s["candidates"].values(), key=lambda p: (-p["score"], p["paper_id"]))
        out["kind_counts"] = dict(Counter(p.get("work_kind","other") for p in values))
        if kind != "all":
            values = [p for p in values if p.get("work_kind","other") == kind]
        out["candidates"] = deepcopy(values[offset:offset+limit])
        if s.get("history_recheck"):
            for p in out["candidates"]:
                p.pop("retry_plan",None)
        out.update(offset=offset, limit=limit, kind=kind, filtered_total=len(values))
        if s.get('phase') == 'access_review':
            aliases = self.alias_map()
            if kind != 'all':
                out['filtered_ids'] = list(dict.fromkeys(aliases.get(p['paper_id'],p['paper_id']) for p in values))
            for candidate in out['candidates']:
                candidate['selection_paper_id'] = aliases.get(candidate['paper_id'], candidate['paper_id'])
        out["results"] = self.public_results(s["ledger"],s["candidates"])
        if any(r.get("repair") for r in s.get("receipts",[])):
            from .expansion_results import blocking_reason
            for row in out["results"]:
                if row['status']!='failed' or not row.get('verified_recheck'):
                    continue
                for receipt in reversed(s['receipts']):
                    previous=receipt.get("previous_results",{}).get(row["paper_id"])
                    if not previous or not (issue:=blocking_reason(previous)):
                        continue
                    if (receipt.get("new_sources_only") and (row.get("source_issue") or {}).get("kind") in {None,"no_open_copy"}
                            and issue.get("kind")!="no_open_copy"):
                        row["source_issue"]=issue
                        row["new_sources_only"]=True
                        continue
                    if issue.get("http_status"):
                        row["prior_source_issue"]=issue
                        break
        transfer = getattr(self.lab.downloader, "active_transfer", None)
        if s.get("history_recheck") and s["phase"]=="downloading":
            pending={pid for r in s["receipts"] if not r["done"] for pid in r["paper_ids"]}
            out["active_transfers"]=[dict(t) for t in getattr(self.lab.downloader,"active_transfers",())
                                     if t.get("paper_id") in pending]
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
                    if row.get("verified_recheck") and row.get("doi") and row.get("work_kind") not in {"book","chapter","thesis"}:
                        row['can_attach_pdf']=True
        out["source_log"] = s["source_log"][-100:]
        return out

    def public_results(self, ledger, candidates=None):
        from litgraph.sciencedirect import article_url
        if not ledger:
            return []
        file_ids = {r['file_id'] for r in ledger.values() if r.get('file_id')}
        with self.store.tx() as db:
            papers = {r['requested']:dict(r) for r in db.execute("""
                SELECT j.value AS requested,json_extract(p.data,'$.title') AS title,
                       json_extract(p.data,'$.doi') AS doi,json_extract(p.data,'$.year') AS year,
                       json_extract(p.data,'$.authors') AS contributors,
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
            if row.get('status') in {'failed','waiting_user'}:
                link = article_url({'doi':paper['doi'],'urls':{'landing':paper['landing']}})
                if link:
                    result['regular_url'] = link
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
        from .expansion_results import annotate
        annotate(results,papers,candidates)
        return results

    def close(self):
        if self.providers is not self.lab.providers: self.providers.session.close()
