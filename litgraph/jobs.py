from __future__ import annotations
import json,os,time,threading
from .store import now,ident
TERMINAL={"completed","failed","cancelled","partial","paused","waiting_user"}
SUCCESS={"downloaded","open_access_downloaded","cached","already_downloaded","imported","success"}
DEFAULT_EXPANSION={"backward_depth":3,"forward_depth":1,"max_nodes":300,"max_requests":200,"max_seconds":300,"download_limit":10}
class JobMixin:
    def _recover(self,*,only=None):
        import psutil
        with self.store.tx() as db:
            pending=db.execute("""SELECT data FROM records WHERE kind='jobs'
                AND json_extract(data,'$.status') IN ('running','pausing','queued')""").fetchall()
        for raw, in pending:
            j=json.loads(raw)
            if only is not None and j["id"]!=only:
                continue
            try:live=psutil.Process(j.get("owner_pid",0)).create_time()==j.get("owner_started")
            except (psutil.NoSuchProcess,psutil.AccessDenied):live=False
            if not live:
                from .store import dumps
                if j['kind']=='download' and j['status']!='pausing' and not j.get('params',{}).get('request_id'):
                    import uuid
                    j.update(restart_prompt=True,restart_token=uuid.uuid4().hex)
                j.update(status="paused",message="上次进程已退出，断点已保存，可继续。",updated_at=now())
                with self.store.tx() as db:
                    db.execute("UPDATE records SET data=? WHERE kind='jobs' AND id=? AND data=?",(dumps(j),j["id"],raw))
    def _new_job(self,kind,gid,params,state):
        import psutil
        j={"id":ident("job_"),"kind":kind,"graph_id":gid,"status":"queued","progress":0,"message":"任务已加入本地队列","params":params,"state":state,"created_at":now(),"updated_at":now(),"result":None,"error":None,"owner_pid":os.getpid(),"owner_started":psutil.Process().create_time()}
        self.store.put("jobs",j);self._submit(j["id"]);return j
    def _submit(self,jid):
        with self._lock:
            f=self._futures.get(jid)
            if not f or f.done():self._futures[jid]=self.executor.submit(self._run,jid)
            elif self.job(jid)["status"]=="queued":f.add_done_callback(lambda _:self._submit(jid))
    def job(self,jid):return self.store.get("jobs",jid)
    def jobs(self,gid=None,*,kind=None):
        if not gid and not kind:
            return self.store.list("jobs")
        with self.store.tx() as db:
            sql="SELECT data FROM records WHERE kind='jobs'"
            args=[]
            if gid:
                sql+=" AND json_extract(data,'$.graph_id')=?"
                args.append(gid)
            if kind:
                sql+=" AND json_extract(data,'$.kind')=?"
                args.append(kind)
            rows=db.execute(sql+" ORDER BY rowid DESC",args).fetchall()
        return [json.loads(row[0]) for row in rows]
    def pause(self,jid):
        with self._lock:
            j=self.job(jid)
            if j["status"] in ("queued","running"):
                j.update(status="pausing" if j["status"]=="running" else "paused",message="正在保存断点",updated_at=now());self.store.put("jobs",j)
            return j
    def cancel(self,jid):
        with self._lock:
            j=self.job(jid)
            if j["status"] in {"cancelled","completed"}:return j
            j.update(status="cancelled",message="已取消，保留已有结果",updated_at=now());return self.store.put("jobs",j)
    def resume(self,jid,**params):
        import psutil
        with self._lock:
            j=self.job(jid)
            if j["status"] in ("running","queued","pausing","completed"):return j
            if j["status"]=="cancelled":raise ValueError("已取消任务不可恢复")
            j["params"].update(params);j.update(status="queued",restart_prompt=False,error=None,updated_at=now(),message="从断点继续",owner_pid=os.getpid(),owner_started=psutil.Process().create_time())
            self.store.put("jobs",j);self._submit(jid);return j
    def wait(self,jid,timeout=600,poll=0.2):
        deadline=time.monotonic()+timeout
        while time.monotonic()<deadline:
            j=self.job(jid)
            if j["status"] in TERMINAL:return j
            time.sleep(poll)
        return self.job(jid)
    def expand(self,gid,*,paper_id=None,**params):
        g=self.store.get("graphs",gid);anchor=self.store.paper(paper_id or g["seed_id"])["id"]
        opt={**DEFAULT_EXPANSION,**self.config.get("expansion",{}),**params}
        for key,lo,hi in (("backward_depth",0,20),("forward_depth",0,10),("max_nodes",1,5000),("max_requests",1,5000),("max_seconds",1,3600),("download_limit",0,10)):
            opt[key]=int(opt[key])
            if not lo<=opt[key]<=hi:raise ValueError(f"{key} 必须在 {lo}–{hi} 之间")
        for j in self.jobs(gid):
            if j["kind"]!="expand":continue
            if j["status"] in ("running","queued","pausing"):return j
            if j["params"].get("anchor")==anchor and j["status"] in ("partial","paused","waiting_user"):return self.resume(j["id"],**opt)
        opt["anchor"]=anchor
        queue=[{"paper_id":anchor,"direction":d,"depth":0,"cursor":None} for d,n in (("references",opt["backward_depth"]),("citations",opt["forward_depth"])) if n>0]
        return self._new_job("expand",gid,opt,{"queue":queue,"visited":[],"new_ids":[],"warnings":[]})
    def download(self,paper_ids,graph_id=None,wait=False,timeout=600,*,enqueue_reading=True,request_id=None,public_retry=None,repair=None):
        if getattr(self,"reading",True) is None and (enqueue_reading or graph_id or repair is None):
            raise ValueError("下载专用进程只可执行已确认的正文复查。")
        if isinstance(paper_ids,str):paper_ids=[paper_ids]
        ids=list(dict.fromkeys(self.store.paper(p)["id"] for p in paper_ids))
        max_size = 5000 if request_id and request_id.startswith(('expansion-retry:','expansion-repair:','expansion-catalog:')) else 10
        if not 1<=len(ids)<=max_size:raise ValueError(f"每批下载1–{max_size}篇")
        if graph_id is not None:
            self.store.get("graphs",graph_id)
            if not set(ids).issubset(set(self.store.node_ids(graph_id))):raise ValueError("下载文献必须属于指定文献图")
        if type(enqueue_reading) is not bool:raise ValueError("enqueue_reading 必须是布尔值")
        params={"paper_ids":ids,"enqueue_reading":enqueue_reading}
        if repair is not None:
            if (enqueue_reading or not request_id or not request_id.startswith("expansion-repair:")
                    or public_retry is not None or set(repair)!=set(ids)):
                raise ValueError("INVALID_FAILED_RECHECK")
            params["repair"]=repair
        if public_retry is not None:
            if (enqueue_reading or not request_id or not request_id.startswith('expansion-public:')
                    or set(public_retry)!=set(ids)):
                raise ValueError("INVALID_PUBLIC_RETRY")
            params['public_retry']=public_retry
        if request_id is not None:
            import hashlib,json,psutil
            from .store import dumps
            if not isinstance(request_id,str) or not request_id.strip() or len(request_id)>250:raise ValueError("INVALID_DOWNLOAD_REQUEST_ID")
            params["request_id"]=request_id
            jid="job_download_"+hashlib.sha256(request_id.encode()).hexdigest()[:32]
            with self.store.tx() as db:
                db.execute("BEGIN IMMEDIATE")
                row=db.execute("SELECT data FROM records WHERE kind='jobs' AND id=?",(jid,)).fetchone()
                if row:
                    j=json.loads(row[0])
                    if j["params"]!=params or j.get("graph_id")!=graph_id:raise ValueError("DOWNLOAD_IDEMPOTENCY_CONFLICT")
                else:
                    j={"id":jid,"kind":"download","graph_id":graph_id,"status":"queued","progress":0,
                       "message":"任务已加入本地队列","params":params,"state":{"index":0,"results":[]},
                       "created_at":now(),"updated_at":now(),"result":None,"error":None,
                       "owner_pid":os.getpid(),"owner_started":psutil.Process().create_time()}
                    db.execute("INSERT INTO records VALUES('jobs',?,?)",(jid,dumps(j)))
            if j["status"]=="queued":self._submit(jid)
            return self.wait(jid,timeout) if wait else j
        for j in self.jobs(graph_id):
            if j.get("graph_id")==graph_id and j["kind"]=="download" and j["status"] in ("queued","running") and j["params"].get("paper_ids")==ids and j["params"].get("enqueue_reading",True)==enqueue_reading and not j["params"].get("request_id"):
                return self.wait(j["id"],timeout) if wait else j
        j=self._new_job("download",graph_id,params,{"index":0,"results":[]})
        return self.wait(j["id"],timeout) if wait else j
    def _checkpoint(self,jid,state,**fields):
        with self._lock:
            j=self.job(jid);j["state"]=state;j["updated_at"]=now()
            if j["status"]=="cancelled":self.store.put("jobs",j);return False
            if j["status"] in ("pausing","paused"):
                j.update(status="paused",message="断点已保存");self.store.put("jobs",j);return False
            j.update(fields);self.store.put("jobs",j);return True
    def _run(self,jid):
        import msvcrt
        lock=open(self.state/"worker.lock","a+b");acquired=False
        if lock.tell()==0:lock.write(b"0");lock.flush()
        try:
            while not acquired:
                if self.job(jid)["status"] in ("cancelled","paused"):return
                try:
                    lock.seek(0);msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1);acquired=True
                except OSError:time.sleep(.25)
            j=self.job(jid)
            if not self._checkpoint(jid,j["state"],status="running",message="正在执行"):return
            if j["kind"]=="expand":self._run_expand(jid)
            elif j["kind"]=="download":self._run_download(jid)
            elif j["kind"]=="zotero_import":self._run_zotero_import(jid)
            elif j["kind"]=="zotero_read":
                from .zotero_selection import run_selection
                run_selection(self,jid)
            else:raise ValueError("未知任务类型："+j["kind"])
        except Exception as exc:
            with self._lock:
                j=self.job(jid)
                if j["status"] not in ("cancelled","paused"):
                    j.update(status="failed",error=f"{type(exc).__name__}: {exc}",message="任务错误，已有结果与断点已保留",updated_at=now());self.store.put("jobs",j)
        finally:
            try:
                for name in ("request_budget", "request_deadline"):
                    if hasattr(self.providers,name):setattr(self.providers,name,None)
            finally:
                try:
                    if acquired:lock.seek(0);msvcrt.locking(lock.fileno(),msvcrt.LK_UNLCK,1)
                finally:lock.close()
    def _run_expand(self,jid):
        j=self.job(jid);gid=j["graph_id"];opt=j["params"];state=j["state"];queue=state["queue"]
        visited=set(state.get("visited",[]));existing=set(self.store.node_ids(gid));batch_new=[];warnings=state.setdefault("warnings",[])
        if opt["backward_depth"]>1:
            for edge in self.store.graph(gid)["edges"]:
                pid=self.store.canonical(edge["target"])
                if edge.get("provider")=="local_pdf" and edge["source"]==opt["anchor"] and pid+"|references" not in visited and not any(e["paper_id"]==pid and e["direction"]=="references" for e in queue):
                    queue.append({"paper_id":pid,"direction":"references","depth":1,"cursor":None})
        started=time.monotonic();before=getattr(self.providers,"request_count",0);reason=None
        self.providers.request_budget=before+opt["max_requests"];self.providers.request_deadline=started+opt["max_seconds"]
        while queue:
            used=getattr(self.providers,"request_count",0)-before
            if len(batch_new)>=opt["max_nodes"] or used>=opt["max_requests"] or time.monotonic()-started>=opt["max_seconds"]:
                reason="node_budget" if len(batch_new)>=opt["max_nodes"] else "request_budget" if used>=opt["max_requests"] else "time_budget";break
            if not self._checkpoint(jid,state,message=f"新增 {len(batch_new)} 篇；待处理 {len(queue)} 个分支",progress=min(89,int(len(batch_new)/opt["max_nodes"]*89))):return
            e=queue[0];key=e["paper_id"]+"|"+e["direction"];limit=opt["backward_depth"] if e["direction"]=="references" else opt["forward_depth"]
            if key in visited or e["depth"]>=limit:queue.pop(0);continue
            paper=self.store.paper(e["paper_id"]);page=e.get("pending")
            if paper.get("metadata_status") in ("reference_stub","unresolved_reference") and not e.get("hydrated"):
                resolved=self.providers.resolve(paper.get("doi") or (paper["title"] if paper.get("metadata_status")=="unresolved_reference" else paper["id"]))
                if resolved.get("paper"):
                    replacement=resolved["paper"];replacement.setdefault("ids",{}).update({k:v for k,v in paper.get("ids",{}).items() if k=="local_reference"});replacement["metadata_status"]="resolved";paper=self.store.upsert_paper(replacement)
                e["hydrated"]=True
            if page is None:page=self.providers.neighbors(paper,e["direction"],e.get("cursor"));e["pending"]=page
            warnings.extend(w for w in page.get("warnings",[]) if w not in warnings)
            cursor=page.get("cursor")
            advances=cursor is not None and cursor!=e.get("cursor") and not page.get("blocked_until") and not (isinstance(cursor,dict) and cursor.get("retry"))
            if not (page.get("papers") or page.get("edges")) and not page.get("complete") and not advances:
                self._page_coverage(gid,paper["id"],e,page,blocked=True)
                e.pop("pending",None);queue.append(queue.pop(0));state["blocked_round"]=state.get("blocked_round",0)+1
                if state["blocked_round"]>=len(queue):reason="provider_unavailable";break
                continue
            state["blocked_round"]=0;papers=list(page.get("papers",[]))
            while papers:
                raw=papers[0]
                if self.store.canonical(raw["id"]) not in existing and len(batch_new)>=opt["max_nodes"]:break
                papers.pop(0);p=self.store.upsert_paper(raw);pid=p["id"];self.store.add_node(gid,pid)
                if pid not in existing:existing.add(pid);batch_new.append(pid);state.setdefault("new_ids",[]).append(pid)
                if e["depth"]+1<limit and pid+"|"+e["direction"] not in visited and not any(c["paper_id"]==pid and c["direction"]==e["direction"] for c in queue):
                    queue.append({"paper_id":pid,"direction":e["direction"],"depth":e["depth"]+1,"cursor":None})
            page["papers"]=papers;pending_edges=[]
            for edge in page.get("edges",[]):
                if self.store.canonical(edge["source"]) in existing and self.store.canonical(edge["target"]) in existing:self.store.edge(gid,edge)
                else:pending_edges.append(edge)
            page["edges"]=pending_edges
            if papers:reason="node_budget";break
            complete=bool(page.get("complete"))
            self._page_coverage(gid,paper["id"],e,page)
            e.pop("pending",None);e.pop("accepted",None)
            if complete:visited.add(key);state["visited"]=sorted(visited);queue.pop(0)
            elif page.get("cursor") is not None and page["cursor"]!=e.get("cursor"):e["cursor"]=page["cursor"]
            else:queue.append(queue.pop(0));reason="incomplete_source";break
            if not self._checkpoint(jid,state):return
        state["visited"]=sorted(visited)
        hydration=state.setdefault("pending_hydration",[])
        for pid in state.get("new_ids",[]):
            pid=self.store.canonical(pid)
            if self.store.paper(pid).get("metadata_status")=="reference_stub" and pid not in hydration:hydration.append(pid)
        while hydration:
            if time.monotonic()-started>=opt["max_seconds"] or getattr(self.providers,"request_count",0)-before>=opt["max_requests"]:
                reason=reason or "metadata_budget";break
            if not self._checkpoint(jid,state,message=f"正在补全文献信息，剩余 {len(hydration)} 篇"):return
            pid=hydration[0];p=self.store.paper(pid)
            if p.get("metadata_status")!="reference_stub":hydration.pop(0);continue
            resolved=self.resolve(p.get("doi") or pid)
            if resolved.get("status")!="resolved":
                reason=reason or "metadata_unavailable";break
            hydration.pop(0)
        g=self.store.get("graphs",gid);g["updated_at"]=now();self.store.put("graphs",g)
        result={"added_nodes":len(batch_new),"total_nodes":len(existing),"remaining_branches":len(queue),"remaining_metadata":len(hydration),"stop_reason":reason,"requests":getattr(self.providers,"request_count",0)-before,"warnings":warnings[-30:]}
        pending_downloads=[pid for pid in state.get("new_ids",[]) if pid not in state.get("scheduled_download_ids",[])]
        if opt["download_limit"] and pending_downloads:
            from .analysis import enrich_graph
            enriched=enrich_graph(self.store.graph(gid))
            candidates=[p for p in enriched["nodes"] if p["id"] in pending_downloads and not self._cached_file(p["id"])]
            candidates.sort(key=lambda p:p.get("graph_metrics",{}).get("relevance") or 0,reverse=True)
            selected=[p["id"] for p in candidates[:opt["download_limit"]]]
            if selected:
                result["download_job_id"]=self.download(selected,gid)["id"]
                state.setdefault("scheduled_download_ids",[]).extend(selected)
        self._checkpoint(jid,state,status="partial" if queue or hydration else "completed",progress=100,message="本轮完成，剩余分支或元数据可继续" if queue or hydration else "扩展完成",result=result)
    def _page_coverage(self,gid,pid,entry,page,*,blocked=False):
        direction=entry["direction"]
        provider=page.get("provider","unknown")
        current=dict(page.get("coverage",{}))
        with self.store.tx() as db:
            row=db.execute("SELECT data FROM coverage WHERE graph_id=? AND paper_id=? AND direction=? AND provider=?",
                           (gid,pid,direction,provider)).fetchone()
            previous=json.loads(row[0]) if row else {}
            # The persisted cursor identifies the preceding page, including checkpoints from older builds.
            if entry.get("cursor") is None or previous.get("cursor")!=entry["cursor"]:
                previous={}
            totals=entry.get("coverage_totals",{})
            if totals.get("provider")==provider:
                previous=totals
            endpoint="$.source" if direction=="references" else "$.target"
            count=db.execute("""SELECT count(*) FROM graph_edges WHERE graph_id=? AND json_extract(data,?)=?
                              AND json_extract(data,'$.provider')=? AND json_extract(data,'$.kind')='citation'""",
                             (gid,endpoint,pid,provider)).fetchone()[0]
            covered={**previous,**current,"paper_id":pid,"direction":direction,"provider":provider,"edge_count":count,
                     "complete":bool(page.get("complete")),"pagination_complete":bool(page.get("complete")),
                     "cursor":entry.get("cursor") if blocked else page.get("cursor"),"blocked_until":page.get("blocked_until"),
                     "warnings":list(dict.fromkeys(previous.get("warnings",[])+page.get("warnings",[]))),
                     "unlinked_records":previous.get("unlinked_records",0)+current.get("unlinked_records",0),"fetched_at":now()}
            if previous.get("bibliographic_complete") is False:
                covered["bibliographic_complete"]=False
            db.execute("INSERT OR REPLACE INTO coverage VALUES(?,?,?,?,?)",(gid,pid,direction,provider,json.dumps(covered,ensure_ascii=False)))
            # A stalled page can be replayed. Only advance the running totals when its cursor advances.
            advanced=not blocked and page.get("cursor") is not None and page["cursor"]!=entry.get("cursor")
            base=covered if advanced else previous
            entry["coverage_totals"]={"provider":provider,"unlinked_records":base.get("unlinked_records",0),
                                      "bibliographic_complete":base.get("bibliographic_complete"),"warnings":base.get("warnings",[])}

    def _run_download(self,jid):
        j=self.job(jid);ids=j["params"]["paper_ids"];state=j["state"]
        if j["params"].get("repair"):
            from .history_download import supported, run
            if not hasattr(self,"regular_inbox") and supported(self,j):
                return run(self,j)
            if any(v.get("historical") for v in j["params"]["repair"].values()):
                # An explicit browser connection can take over after a pause.
                # Do not assume that a parallel batch returned in input order.
                finished={r["paper_id"] for r in state["results"]}
                ids=[p for p in ids if p in finished]+[p for p in ids if p not in finished]
                state["index"]=len(finished)
        while state["index"]<len(ids):
            if not self._checkpoint(jid,state,progress=int(state["index"]/len(ids)*100),message=f"正在下载 {state['index']+1}/{len(ids)}"):return
            started=time.perf_counter()
            pid=ids[state["index"]];cached=self._cached_file(pid)
            previous=next((r for r in reversed(state["results"]) if r.get("paper_id")==pid),None)
            phase=state.setdefault("download_phases",{}).get(pid) or (previous or {}).get("resume_stage")
            paper = None if cached else self.store.paper(pid)
            recovered = None
            repair=(j["params"].get("repair") or {}).get(pid)
            reuse=[]
            if not cached and not phase and callable(getattr(type(self.downloader), "recover_staged", None)):
                archive={"reusable":reuse} if (repair or {}).get("historical") else {}
                prior=self._paper_records("files",pid)
                if (repair or {}).get("historical"):
                    from .osti_metadata import publication_for
                    claim=publication_for(self,paper,prior,repair)
                    if claim:
                        archive["publication"]=claim
                recovered = self.downloader.recover_staged(paper,self.root/"downloads",prior,**archive)
            if not cached and not phase and not recovered:
                recovered = self._chapter_from_library(paper)
            if cached:
                result={**cached,"status":"cached","attempts":[],"elapsed_ms":round((time.perf_counter()-started)*1000)}
            elif recovered:
                result = recovered
            elif (repair or {}).get("local_only"):
                result={**self.downloader._base(paper),"error":"local_verification_incomplete","provider":"local_recheck"}
            elif j["params"].get("repair") is not None:
                plan={key:value for key,value in repair.items() if key!="publication"}
                if reuse:
                    plan["reused_urls"]=reuse
                if plan.get("historical"):
                    from .arxiv_editions import prior_version
                    version=prior_version(paper,self.root/"downloads",self._paper_records("files",pid))
                    if version:
                        plan["replaced_version"]=version
                result=self.downloader.download(paper,self.root/"downloads",repair=plan,
                    stop_requested=lambda:self.job(jid)["status"] in {"cancelled","pausing","paused"})
                if result.get("status")=="interrupted":
                    self._checkpoint(jid,state)
                    return
            elif j["params"].get("public_retry"):
                links=j["params"]["public_retry"].get(pid,[])
                result=self.downloader.download(paper,self.root/"downloads",public_retry=links,
                    stop_requested=lambda:self.job(jid)["status"] in {"cancelled","pausing","paused"})
                if result.get('status')=='interrupted':
                    self._checkpoint(jid,state)
                    return
                result["public_retry"]=True
            elif (getattr(self.downloader,'scihub_enabled',False) is True or
                  getattr(self.downloader,'interruptible',False) is True):
                result=self.downloader.download(paper,self.root/"downloads",
                    phase="browser" if phase=="browser" else "auto",
                    stop_requested=lambda:self.job(jid)["status"] in {"cancelled","pausing","paused"})
                if result.get('status')=='interrupted':
                    self._checkpoint(jid,state)
                    return
            elif phase=="browser" and hasattr(self.downloader,"download_browser"):
                result=self.downloader.download_browser(paper,self.root/"downloads")
            else:
                result=self.downloader.download(paper,self.root/"downloads")
            inbox=getattr(self,"regular_inbox",None)
            allowed=getattr(self.downloader,'settings',{}).get('sources')
            if (inbox and paper and result.pop('regular_handoff',False) and result.get('status') not in SUCCESS and
                    not (repair or {}).get("local_only")
                    and (allowed is None or 'browser' in allowed)):
                try:
                    result=inbox.receive(jid,paper,result,lambda: self.job(jid)['status'] in ('cancelled','pausing','paused'))
                except (OSError,ValueError,KeyError) as exc:
                    result={**self.downloader._base(paper),'error':'regular_browser_failed','message':str(exc)}
                if result.get('status')=='interrupted':
                    self._checkpoint(jid,state)
                    return
            if j["params"].get("repair") is not None:
                result["verified_recheck"]=True
            result.setdefault("elapsed_ms",round((time.perf_counter()-started)*1000))
            if result.get("error")=="library_no_permission" and result.get("status") not in SUCCESS:
                result.update(status="unavailable",retryable=False,skipped=True)
                result.pop("resume_stage",None);result.pop("next_action",None)
                state["download_phases"].pop(pid,None)
            if result.get("resume_stage"):state["download_phases"][pid]=result["resume_stage"]
            elif result.get("status") in SUCCESS or result.get('round_invalid'):state["download_phases"].pop(pid,None)
            if previous:
                result["attempts"]=previous.get("attempts",[])+result.get("attempts",[])
                result["elapsed_ms"]+=previous.get("elapsed_ms",0)
            result["paper_id"]=pid
            if not cached and result.get("status") in SUCCESS and result.get("status") not in {"cached","already_downloaded"}:
                result["download_job_id"]=jid
            staged=None
            if not cached and (repair or {}).get("historical") and result.get("path") and result.get("status")=="identity_unverified":
                from .history_download import save_verified_receipt
                result,staged=save_verified_receipt(self,j,paper,result)
                if result.get("status")=="success":
                    result["download_job_id"]=jid
            record=cached or staged or self._save_download(result)
            result["acquired_by_job"]=record.get("download_job_id")==jid
            if (result.get("status") in SUCCESS and j["params"].get("enqueue_reading",True)
                    and self.job(jid)["status"]!="cancelled"):
                result.update(self.reading.on_download(record,j.get("graph_id"),jid))
            state["results"]=[r for r in state["results"] if r.get("paper_id")!=pid]
            state["results"].append({**result,"file_id":record["id"]})
            if result.get("status") in ("auth_required","waiting_user","carsi_waiting_user","publisher_verification_waiting_user","needs_login","authentication_required","publisher_blocked_waiting_user","sciencedirect_robot_check"):
                message=(result.get("next_action") or {}).get("message") or "下载等待操作，请查看逐篇原因后继续。"
                self._checkpoint(jid,state,status="waiting_user",message=message,result={"results":state["results"]});return
            state["index"]+=1
            if not self._checkpoint(jid,state):return
        skipped=sum(r.get("error")=="library_no_permission" or bool(r.get("round_invalid")) for r in state["results"])
        message=f"下载批次结束，已跳过 {skipped} 篇无全文权限文献" if skipped else "下载批次结束，请查看逐篇状态"
        if any(r.get('round_invalid') for r in state['results']):
            message=f"下载批次结束，{skipped} 篇未取得有效正文，已跳过。可查看逐篇来源记录。"
        self._checkpoint(jid,state,status="completed",progress=100,message=message,result={"results":state["results"],"downloaded":sum(r.get("status") in SUCCESS for r in state["results"]),"skipped":skipped,"total":len(ids)})
