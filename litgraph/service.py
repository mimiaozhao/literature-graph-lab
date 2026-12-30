from __future__ import annotations
import hashlib, json, os, threading, time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from .config import ROOT, load_config
from .store import Store, now, ident, dumps
from .jobs import JobMixin, SUCCESS
from .graph_downloads import GraphDownloadMixin
from .library import LibraryMixin
from .zotero_import import ZoteroImportMixin

class LiteratureLab(LibraryMixin, ZoteroImportMixin, GraphDownloadMixin, JobMixin):
    """Shared SDK, CLI and HTTP service. All durable state lives under root."""
    def __init__(self,root=None,*,providers=None,downloader=None,recover_background=True,download_only=False):
        self.root=Path(root or ROOT).resolve();self.state=self.root/".state"
        for f in (self.state,self.root/"downloads",self.root/"exports",self.root/"uploads"): f.mkdir(parents=True,exist_ok=True)
        self.config=load_config(self.root);self.store=Store(self.state/"literature.sqlite3")
        if providers is None:
            from .providers import ProviderClient
            providers=ProviderClient(self.state/"providers",self.config)
        if downloader is None:
            from .downloads import DownloadAdapter
            downloader=DownloadAdapter(self.state/"scansci",self.config)
            if not download_only:
                from .regular_inbox import RegularInbox
                downloader.daily=True
                try:
                    downloader.settings['daily_browser']=self.store.get('reader_preferences','daily_browser')['value']
                except KeyError:
                    pass
                self.regular_inbox=RegularInbox(self)
        self.providers=providers;self.downloader=downloader
        self.executor=ThreadPoolExecutor(max_workers=1,thread_name_prefix="litgraph")
        self._lock=threading.RLock();self._futures={}
        if download_only:
            self.reading=None
            self.review=None
            return
        if recover_background:
            self._recover()
        from .reading_bridge import ReadingService
        self.reading=ReadingService(self,recover_background=recover_background)
        from review_writing.service import ReviewService
        self.review=ReviewService(self)
    def paper(self,paper_id):
        """Public read-only identity and metadata lookup for module adapters."""
        return self.store.paper(paper_id)
    @property
    def reader(self):
        """Lazy desktop facade shared by SDK and HTTP callers."""
        with self._lock:
            if not hasattr(self, "_reader"):
                from litreader.service import ReaderService
                self._reader = ReaderService(self)
            return self._reader
    def canonical_paper_id(self,paper_id):
        return self.store.canonical(paper_id)
    def resolve(self,identifier):
        from .repository_download import eprint_record_url
        record = eprint_record_url(str(identifier).strip())
        if record:
            # Earlier catalogues stored the legacy PDF URL without the EPrints identifier.
            from urllib.parse import urlsplit
            host = urlsplit(record).hostname
            with self.store.tx() as db:
                matches = db.execute("""
                    SELECT id, json_extract(data,'$.urls') FROM papers
                    WHERE instr(lower(json_extract(data,'$.urls')),?) > 0
                """, (host,)).fetchall()
            for pid, raw_urls in matches:
                urls = json.loads(raw_urls)
                if any(eprint_record_url(urls.get(field)) == record for field in ("landing","pdf")):
                    return {"status":"resolved", "paper":self.store.paper(pid), "warnings":[], "candidates":[]}
            result = self.downloader.resolve_repository(record)
        else:
            result=self.providers.resolve(str(identifier))
        if result.get("paper"):
            result["paper"].setdefault("metadata_status","resolved")
            result["paper"]=self.store.upsert_paper(result["paper"])
        result["candidates"]=[self.store.upsert_paper(p.get("paper",p)) for p in result.get("candidates",[])]
        return result
    def create_graph(self,paper_id,title=None,topic=None):
        p=self.store.paper(paper_id)
        g={"id":ident("g_"),"title":title or p["title"],"seed_id":p["id"],"topic":topic or p["title"],"exclude":"","created_at":now(),"updated_at":now(),"schema_version":1}
        self.store.put("graphs",g);self.store.add_node(g["id"],p["id"])
        self.reading.graph_created(g["id"])
        for source in self.store.list("rag_sources"):
            if self.store.canonical(source["paper_id"])==p["id"]:
                try:self.import_rag(source["directory"],p["id"],graph_id=g["id"])
                except (ValueError,OSError,KeyError) as exc:
                    source["sync_error"]={"graph_id":g["id"],"error":str(exc)}
                    self.store.put("rag_sources",source)
        return self.graph(g["id"])
    def list_graphs(self):
        with self.store.tx() as db:
            rows=db.execute("""SELECT g.data,json_extract(p.data,'$.title') AS seed_title,
                    (SELECT count(*) FROM graph_nodes n WHERE n.graph_id=g.id) AS node_count
                FROM records g LEFT JOIN aliases a ON a.alias=json_extract(g.data,'$.seed_id')
                LEFT JOIN papers p ON p.id=coalesce(a.paper_id,json_extract(g.data,'$.seed_id'))
                WHERE g.kind='graphs' ORDER BY g.rowid DESC""").fetchall()
        return [{**json.loads(row['data']), 'node_count':row['node_count'],
                 'seed_title':row['seed_title']} for row in rows]
    def graph(self,gid):
        from .analysis import enrich_graph
        g=self.store.graph(gid);jobs=self.jobs(gid)
        g["frontier_count"]=sum(len(j.get("state",{}).get("queue",[]))+len(j.get("state",{}).get("pending_hydration",[])) for j in jobs if j["status"] not in ("completed","cancelled"))
        return self.reading.attach(self.attach_downloads(enrich_graph(g)))
    def update_graph(self,gid,**values):
        g=self.store.get("graphs",gid)
        for key in ("title","topic","exclude"):
            if key in values:g[key]=str(values[key])
        g["updated_at"]=now();self.store.put("graphs",g)
        return self.graph(gid)
    def trace(self,gid,mode="foundation",topic="",exclude="",metric="citations",limit=20):
        from .analysis import trace_candidates
        if mode not in ("foundation","earliest","classic"):raise ValueError("未知溯源模式")
        g=self.graph(gid)
        result=trace_candidates(g,mode=mode,topic=topic or g.get("topic",""),exclude=exclude or g.get("exclude",""),metric=metric,limit=limit)
        latest={}
        # Store.graph returns newest insertions first, providing a stable
        # tie-breaker if two review timestamps are identical.
        for review in g.get("reviews",[]):
            if review.get("graph_id")!=gid or review.get("verdict") not in ("confirmed","rejected","pending_review"):
                continue
            pid=self.store.canonical(review.get("paper_id",""))
            previous=latest.get(pid)
            if previous is None or str(review.get("created_at") or "")>str(previous.get("created_at") or ""):
                latest[pid]=review
        counts={"confirmed":0,"rejected":0,"pending_review":0}
        for candidate in result.get("candidates",[]):
            candidate["computed_status"]=candidate.get("status","pending_review")
            review=latest.get(self.store.canonical(candidate["id"]))
            candidate["review"]=dict(review) if review else None
            candidate["status"]=review["verdict"] if review else candidate["computed_status"]
            counts[candidate["status"]]+=1
        result["review_summary"]=counts
        if any(candidate.get("review") for candidate in result.get("candidates",[])):
            result["summary"]=result["summary"].replace(
                "所有候选均待原文核实。",
                "已记录人工核验：确认 %d 篇，排除 %d 篇，待核实 %d 篇；算法候选层保持独立。" %
                (counts["confirmed"],counts["rejected"],counts["pending_review"]))
            result["limitations"]=[
                item.replace("所有结果均为待核实候选；",
                             "算法计算层均为待核实候选，显示的核验状态来自已保存的人工记录；")
                for item in result.get("limitations",[])]
        result.update(graph_id=gid,generated_at=now(),id=ident("trace_"))
        self.store.put("traces",result);return result
    def save_review(self,gid,paper_id,verdict,notes,evidence):
        if verdict not in ("confirmed","rejected","pending_review"):raise ValueError("核验状态无效")
        pid=self.store.paper(paper_id)["id"];self.store.get("graphs",gid)
        if verdict=="confirmed" and (not notes.strip() or not evidence):raise ValueError("确认奠基性结论需要说明和原文证据")
        for item in evidence:
            if not isinstance(item,dict) or not (item.get("quote") or item.get("excerpt")):raise ValueError("证据需含 quote 或 excerpt")
            if not (item.get("page") or item.get("url") or item.get("source_node_id")):raise ValueError("证据需含页码、原文URL或源节点ID")
        return self.store.put("reviews",{"id":ident("review_"),"graph_id":gid,"paper_id":pid,"verdict":verdict,"notes":notes,"evidence":evidence,"created_at":now()})
    def _cached_file(self,pid):
        return self.primary_file(pid,force_hash=True)
    def _save_download(self,result):
        record={**result,"id":ident("file_"),"created_at":now()}
        self.store.put("files",record)
        if record.get("path") and record.get("status") in SUCCESS:
            primary = self.primary_file(record["paper_id"], force_hash=True)
            if primary:
                self._ensure_primary_evidence(primary)
        return record
    def _extract_evidence(self,file):
        import pymupdf as fitz
        try:
            data=Path(file["path"]).read_bytes()
            if hashlib.sha256(data).hexdigest()!=file["sha256"]:
                return None
            with fitz.open(stream=data,filetype="pdf") as doc:
                pages=[{"page":n+1,"text":page.get_text()} for n,page in enumerate(doc)]
        except (OSError,RuntimeError,ValueError):
            return None
        pid=file["paper_id"]
        text={"id":pid,"file_id":file["id"],"sha256":file["sha256"],"pages":pages,"extracted_at":now()}
        # A user may have changed the selection while these pages were being parsed.
        with self._lock,self.store.tx() as db:
            db.execute("BEGIN IMMEDIATE")
            selection=db.execute("SELECT data FROM records WHERE kind='primary_pdfs' AND id=?",(pid,)).fetchone()
            files=db.execute("""SELECT data FROM records WHERE kind='files'
                                AND json_extract(data,'$.paper_id')=? ORDER BY rowid DESC""",(pid,))
            primary=self._primary_from_records(pid,[json.loads(r[0]) for r in files],json.loads(selection[0]) if selection else None)
            if primary and primary["id"]==file["id"] and primary["sha256"]==file["sha256"]:
                db.execute("INSERT OR REPLACE INTO records VALUES('texts',?,?)",(pid,dumps(text)))
        return text
    def files(self,pid):
        canonical_id = self.store.canonical(pid)
        return [f for f in self.store.list("files") if f["paper_id"]==canonical_id]
    def import_pdf(self,path,paper_id,verify_repository=False):
        options={'verify_repository':True, 'prior_receipts':self._paper_records('files', self.store.canonical(paper_id))} if verify_repository else {}
        result=self.downloader.import_pdf(Path(path),self.store.paper(paper_id),self.root/"downloads",**options)
        result["paper_id"]=self.store.canonical(paper_id);return self._save_download(result)
    def import_rag(self,directory,paper_id,graph_id=None):
        import re
        from .providers import normalize_doi,norm_title
        path=Path(directory).resolve();source=path/"source_map.json"
        source_bytes=source.read_bytes()
        data=json.loads(source_bytes.decode("utf-8-sig"));pid=self.store.paper(paper_id)["id"]
        supplied=(data.get("paper") or {}).get("doi")
        if supplied and normalize_doi(supplied)!=normalize_doi(self.store.paper(pid).get("doi")):
            raise ValueError("RAG库与目标论文DOI不一致")
        pdf=path/"source"/"original.pdf";pdf_result=None
        if pdf.exists():
            supplied_hash=(data.get("paper") or {}).get("sha256")
            if supplied_hash and hashlib.sha256(pdf.read_bytes()).hexdigest()!=supplied_hash:
                raise ValueError("RAG来源PDF哈希不一致")
            pdf_result=self.import_pdf(pdf,pid)
            if not self.verified_file_path(pdf_result,force_hash=True):
                raise ValueError("RAG原文未通过文献身份和文件校验")
        raw=data.get("nodes",[]);raw=list(raw.values()) if isinstance(raw,dict) else raw
        refs=[n for n in raw if "reference" in str(n.get("node_type",n.get("type",n.get("kind","")))).lower()]
        combined="";spans=[]
        for n in refs:
            text=n.get("content") or n.get("text") or ""
            start=len(combined);combined+=text+"\n"
            spans.append((start,len(combined),n))
        matches=list(re.finditer(r"\[(\d{1,4})\]\s*",combined))
        segments=[(int(m.group(1)),m.start(),matches[i+1].start() if i+1<len(matches) else len(combined)) for i,m in enumerate(matches)]
        if not segments:
            segments=[(i+1,start,end) for i,(start,end,n) in enumerate(spans)]
        digest=hashlib.sha256(source_bytes).hexdigest()
        available=[g for g in self.store.list("graphs") if pid in self.store.node_ids(g["id"])]
        if graph_id is not None:
            self.store.get("graphs",graph_id)
            graphs=[g for g in available if g["id"]==graph_id]
            if not graphs:raise ValueError("RAG文献必须属于指定图谱")
        else:
            # Preserve the single-graph call, but never silently mutate several graphs.
            graphs=available if len(available)==1 else []
        registration_id="rag_"+hashlib.sha256((pid+str(path)).encode()).hexdigest()[:24]
        registration={"id":registration_id,"paper_id":pid,"directory":str(path),"source_sha256":digest,"created_at":now()}
        known={}
        for g in graphs:
            for n in self.store.graph(g["id"])["nodes"]:known[n["id"]]=n
        records=[];resolved_count=0
        for number,start,end in segments:
            text=" ".join(combined[start:end].split());anchors=[{"source_node_id":n.get("node_id",n.get("id")),"source_locations":n.get("source_locations",[])} for lo,hi,n in spans if lo<end and hi>start]
            found=re.search(r"10\.\d{4,9}/[^\s<>]+",text);doi=normalize_doi(found.group().rstrip(".,;")) if found else ""
            matches_known=[p for p in known.values() if len(norm_title(p.get("title","")))>20 and norm_title(p["title"]) in norm_title(text)]
            if doi:
                node=self.store.upsert_paper({"id":"doi:"+doi,"doi":doi,"title":text,"metadata_status":"reference_stub","sources":["rag_import"]})
            elif len(matches_known)==1:
                node=matches_known[0];resolved_count+=1
            else:
                local_id="ref:"+hashlib.sha256((pid+text).encode()).hexdigest()[:20]
                chunks=re.split(r"\.\s+",re.sub(r"^\[\d+\]\s*","",text))
                title=max(chunks,key=len) if chunks else text
                node=self.store.upsert_paper({"id":local_id,"title":title,"raw_reference":text,"ids":{"local_reference":local_id},"metadata_status":"unresolved_reference","sources":["rag_import"]})
            evidence={"source_map":str(source),"source_sha256":digest,"reference_number":number,"excerpt":text,"anchors":anchors}
            records.append({"paper_id":node["id"],**evidence})
        record={"id":"import_"+hashlib.sha256((pid+digest+str(graph_id)).encode()).hexdigest()[:24],"paper_id":pid,"source_map":str(source),"reference_node_count":len(refs),"reference_count":len(records),"linked_existing":resolved_count,"references":records,"pdf":pdf_result,"created_at":now(),"synced_graph_ids":[g["id"] for g in graphs]}
        self.store.replace_rag_import(registration, record)
        return record
    def evidence(self,gid):
        result=self.trace(gid)
        ids={c.get("paper_id") or c.get("id") or c.get("paper",{}).get("id") for c in result.get("candidates",[])}
        texts=[]
        for pid in ids:
            primary = self.primary_file(pid, force_hash=True)
            if primary:
                text = self._ensure_primary_evidence(primary)
                if text:
                    texts.append(text)
        return {"schema_version":1,"graph_id":gid,"trace":result,"texts":texts,"reviews":self.store.graph(gid)["reviews"]}
    def export(self,gid,format="json"):
        from .exporting import export_graph
        if format=="evidence":
            path=self.root/"exports"/(gid+"_evidence.json")
            path.write_text(json.dumps(self.evidence(gid),ensure_ascii=False,indent=2),encoding="utf-8");return path
        return export_graph(self.graph(gid),format,self.root/"exports",trace=self.trace(gid))
    def close(self,wait=True):
        if hasattr(self,"regular_inbox"):
            self.regular_inbox.close()
        reader = getattr(self, "_reader", None)
        if reader:
            reader.close()
        if wait:
            from concurrent.futures import wait as wait_futures
            while True:
                with self._lock: active=[f for f in self._futures.values() if not f.done()]
                if not active:break
                wait_futures(active)
        self.executor.shutdown(wait=wait)
        if self.reading is not None:self.reading.close(wait=wait)
        if self.review is not None:self.review.close(wait=wait)
        close_downloader = getattr(self.downloader, "close", None)
        if close_downloader: close_downloader()
