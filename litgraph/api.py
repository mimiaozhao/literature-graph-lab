from __future__ import annotations
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlparse
from typing import Literal
import json,uuid,re
from fastapi import FastAPI, HTTPException, UploadFile, File, Request, Query
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from pydantic import BaseModel,Field
from .config import ROOT
from .service import LiteratureLab
from .zotero_client import ZoteroError
from . import __version__

class ResolveRequest(BaseModel):
    identifier:str=Field(min_length=1,max_length=4000)
class GraphRequest(BaseModel):
    paper_id:str
    title:str|None=None
    topic:str|None=None
class ExpansionRequest(BaseModel):
    paper_id:str|None=None
    backward_depth:int=Field(3,ge=0,le=20)
    forward_depth:int=Field(1,ge=0,le=10)
    max_nodes:int=Field(300,ge=1,le=5000)
    max_requests:int=Field(200,ge=1,le=5000)
    max_seconds:int=Field(300,ge=1,le=3600)
    download_limit:int=Field(10,ge=0,le=10)
    topic:str=""
    exclude:str=""
class DownloadRequest(BaseModel):
    paper_ids:list[str]=Field(min_length=1,max_length=10)
    graph_id:str|None=None
    enqueue_reading:bool=True
    request_id:str|None=Field(None,min_length=1,max_length=250)
class TraceRequest(BaseModel):
    mode:Literal["foundation","earliest","classic"]="foundation"
    topic:str=""
    exclude:str=""
    metric:Literal["citations","pagerank","fwci"]="citations"
    limit:int=Field(20,ge=1,le=200)
class ReviewRequest(BaseModel):
    paper_id:str
    verdict:Literal["confirmed","rejected","pending_review"]
    notes:str=""
    evidence:list[dict]=[]
class ImportRequest(BaseModel):
    path:str
    paper_id:str
class ScienceDirectMode(BaseModel):
    model_config = {"extra":"forbid"}
    mode:Literal["auto","manual","connected"]
class RegularBrowserRequest(BaseModel):
    model_config = {"extra":"forbid"}
    paper_id:str=Field(min_length=1,max_length=4000)
    browser:Literal["default","edge","chrome"]="default"
class RagImportRequest(ImportRequest):
    graph_id:str|None=None
class PdfImportRequest(ImportRequest):
    verify_repository:bool=False
class PatchGraph(BaseModel):
    title:str|None=None
    topic:str|None=None
    exclude:str|None=None
class PrimaryPdfRequest(BaseModel):
    paper_id:str=Field(min_length=1,max_length=4000)
    file_id:str=Field(min_length=1,max_length=4000)

class BrowserConnectRequest(BaseModel):
    model_config = {"extra": "forbid"}
    browser: Literal["configured", "edge", "chrome", "brave", "vivaldi", "chromium", "opera"]

class ZoteroImportRequest(BaseModel):
    source_id: str = Field(min_length=1, max_length=160)

def create_app(root=None,lab=None):
    lab=lab or LiteratureLab(root)
    @asynccontextmanager
    async def lifespan(app):
        yield
        reader = getattr(app.state, "reader", None)
        if reader:
            reader.close()
        for j in lab.jobs():
            if j["status"] in ("running","queued"):lab.pause(j["id"])
        lab.close()
    app=FastAPI(title="文献扩充与溯源实验室",version=__version__,description="Local shared Python/CLI/HTTP API. Citation direction: citing → cited.",lifespan=lifespan)
    app.state.lab=lab
    app.add_middleware(TrustedHostMiddleware,allowed_hosts=["127.0.0.1","localhost","testserver"])
    @app.middleware("http")
    async def local_origin(request,call_next):
        origin=request.headers.get("origin")
        if request.method not in ("GET","HEAD","OPTIONS") and origin:
            if urlparse(origin).netloc!=request.url.netloc:
                return JSONResponse({"detail":"Only same-origin local requests are accepted."},status_code=403)
        return await call_next(request)
    @app.exception_handler(KeyError)
    async def missing(request,exc):return JSONResponse({"detail":"未找到记录："+str(exc)},status_code=404)
    @app.exception_handler(ValueError)
    async def invalid(request,exc):return JSONResponse({"detail":str(exc)},status_code=422)
    @app.exception_handler(ZoteroError)
    async def zotero_unavailable(request,exc):return JSONResponse({"detail":str(exc)},status_code=503)
    @app.get("/api/v1/health")
    def health():
        fallback=getattr(lab.downloader,"scihub_enabled",False) is True
        return {"status":"ok","version":__version__,"root":str(lab.root),"providers":{"semantic_scholar":{"key_configured":bool(lab.config.get("providers",{}).get("semantic_scholar_api_key"))},"openalex":{"key_configured":bool(lab.config.get("providers",{}).get("openalex_api_key"))},"crossref":{"key_required":False}},"institution":lab.config.get("institution",{"name":"","route":"campus_ip","access":"not_verified"}),"download":{"engine":"scansci-pdf","scihub_fallback":fallback,"version":"1.18.0","proxy_configured":bool(lab.config.get("download",{}).get("proxy"))}}
    @app.post("/api/v1/papers/resolve")
    def resolve(body:ResolveRequest):return lab.resolve(body.identifier)
    @app.get("/api/v1/library/papers")
    def library_papers(q:str="",collection:str="",tag:str="",fulltext:str="",
                       offset:int=Query(0,ge=0),limit:int=Query(50,ge=1,le=200)):
        return lab.library_papers(q=q,collection=collection,tag=tag,fulltext=fulltext,offset=offset,limit=limit)
    @app.get("/api/v1/library/facets")
    def library_facets():return lab.library_facets()
    @app.get("/api/v1/library/paper")
    def library_paper(paper_id:str=Query(min_length=1,max_length=4000)):
        return lab.library_paper(paper_id)
    @app.post("/api/v1/library/primary")
    def library_primary(body:PrimaryPdfRequest):return lab.select_primary_pdf(**body.model_dump())
    @app.post("/api/v1/papers/upload")
    def upload(file:UploadFile=File(...)):
        path=lab.root/"uploads"/(uuid.uuid4().hex+".pdf");total=0
        with path.open("wb") as out:
            while chunk:=file.file.read(1024*1024):
                total+=len(chunk)
                if total>50*1024*1024:
                    out.close();path.unlink(missing_ok=True);raise HTTPException(413,"PDF不能超过50MB")
                out.write(chunk)
        if not path.read_bytes()[:1024].lstrip().startswith(b"%PDF"):
            path.unlink(missing_ok=True);raise HTTPException(422,"文件不是PDF")
        result=lab.resolve(str(path))
        result["upload_path"]=str(path)
        if result.get("status")=="resolved":result["import_result"]=lab.import_pdf(path,result["paper"]["id"])
        return result
    @app.get("/api/v1/papers/{paper_id:path}/files")
    def files(paper_id:str):return {"files":lab.public_files(paper_id)}
    @app.get("/api/v1/files/{file_id}")
    def pdf(file_id:str):
        row=lab.store.get("files",file_id)
        path=lab.verified_file_path(row,force_hash=True)
        if not path:raise HTTPException(404,"没有通过身份和完整性校验的可用 PDF")
        return FileResponse(path,media_type="application/pdf",content_disposition_type="inline")
    @app.get("/api/v1/graphs")
    def graphs():return {"graphs":lab.list_graphs()}
    @app.post("/api/v1/graphs")
    def create(body:GraphRequest):return lab.create_graph(**body.model_dump())
    @app.get("/api/v1/graphs/{gid}")
    def graph(gid:str):return lab.graph(gid)
    @app.patch("/api/v1/graphs/{gid}")
    def patch(gid:str,body:PatchGraph):return lab.update_graph(gid,**body.model_dump(exclude_none=True))
    @app.post("/api/v1/graphs/{gid}/expand")
    def expand(gid:str,body:ExpansionRequest):
        if body.topic or body.exclude:lab.update_graph(gid,topic=body.topic or lab.store.get("graphs",gid)["topic"],exclude=body.exclude)
        return compact(lab.expand(gid,**body.model_dump()))
    @app.post("/api/v1/graphs/{gid}/trace")
    def trace(gid:str,body:TraceRequest):return lab.trace(gid,**body.model_dump())
    @app.post("/api/v1/graphs/{gid}/reviews")
    def review(gid:str,body:ReviewRequest):return lab.save_review(gid,**body.model_dump())
    @app.get("/api/v1/graphs/{gid}/evidence")
    def evidence(gid:str):return lab.evidence(gid)
    @app.get("/api/v1/graphs/{gid}/export")
    def export(gid:str,format:Literal["json","graphml","csv","bibtex","html","evidence"]="json"):
        path=lab.export(gid,format);return FileResponse(path,filename=path.name)
    @app.get("/api/v1/browser/options")
    def browser_options():
        fn = getattr(lab.downloader, "browser_options", None)
        return fn() if fn else {"browsers": [], "selected": None, "node_available": False,
                                "can_search_without_browser": True}
    @app.get("/api/v1/browser/status")
    def browser_status():
        fn = getattr(lab.downloader, "browser_status", None)
        result=fn() if fn else {"status": "disabled"}
        if getattr(lab.downloader,"scihub_enabled",False) is True:
            return {**result,"scihub_fallback":True}
        return result
    @app.get("/api/v1/browser/inspect")
    def browser_inspect(paper_id:str,pii:str=""):
        paper = lab.store.paper(paper_id)
        if pii:
            if not re.fullmatch(r"(?:S[0-9A-Z]{16}|[0-9]{15}[0-9X])", pii, re.I):
                raise ValueError("PII 格式无效")
            paper = {**paper, "pii": pii.upper()}
        fn = getattr(lab.downloader, "inspect_browser_paper", None)
        return fn(paper) if fn else {"status": "disabled", "tabs": []}
    @app.post("/api/v1/browser/sciencedirect-mode")
    def sciencedirect_mode(body:ScienceDirectMode):
        from .sciencedirect import save_mode
        return save_mode(lab,body.mode)
    @app.post("/api/v1/browser/open-regular")
    def open_regular(body:RegularBrowserRequest):
        from .sciencedirect import open_regular
        return open_regular(lab.store.paper(body.paper_id),body.browser)
    @app.post("/api/v1/browser/daily/{browser}")
    def choose_daily_browser(browser:Literal["default","edge","chrome","brave","vivaldi","chromium","opera"]):
        from .browser_options import installed_browser
        if browser!='default' and not installed_browser(browser):
            raise ValueError("这台电脑上未找到所选的浏览器")
        with lab._lock:
            lab.store.put("reader_preferences",dict(id='daily_browser',value=browser))
            lab.downloader.settings['daily_browser']=browser
        return lab.downloader.browser_status()

    @app.post("/api/v1/browser/connect")
    def browser_connect(body: BrowserConnectRequest | None = None):
        fn = getattr(lab.downloader, "connect_browser", None)
        if not fn:
            return {"status": "disabled"}
        return fn(body.browser) if body else fn()
    @app.post("/api/v1/browser/disconnect")
    def browser_disconnect():
        fn = getattr(lab.downloader, "disconnect_browser", None)
        return fn() if fn else {"status": "disabled"}
    @app.post("/api/v1/downloads")
    def download(body:DownloadRequest):return compact(lab.download(**body.model_dump()))
    @app.post("/api/v1/imports/rag")
    def rag(body:RagImportRequest):return lab.import_rag(body.path,body.paper_id,body.graph_id)
    @app.post("/api/v1/imports/pdf")
    def import_pdf(body:PdfImportRequest):
        if body.verify_repository:
            return lab.import_pdf(body.path,body.paper_id,verify_repository=True)
        return lab.import_pdf(body.path,body.paper_id)
    @app.get("/api/v1/imports/zotero/status")
    def zotero_status():
        return lab.zotero_status()

    @app.get("/api/v1/imports/zotero/preview")
    def zotero_preview():return lab.zotero_preview()
    @app.post("/api/v1/imports/zotero")
    def import_zotero(body: ZoteroImportRequest | None = None):
        return compact(lab.import_zotero(source_id=body.source_id) if body else lab.import_zotero())
    @app.get("/api/v1/imports/zotero/{job_id}/report")
    def zotero_report(job_id:str):
        job=lab.job(job_id)
        if job.get("kind")!="zotero_import":raise HTTPException(404,"没有 Zotero 导入报告")
        report=(job.get("result") or {}).get("report_path")
        if not report:raise HTTPException(404,"导入报告尚未生成")
        path=Path(report).resolve()
        if not path.is_relative_to((lab.root/"reports").resolve()) or not path.is_file():
            raise HTTPException(404,"导入报告不可用")
        return FileResponse(path,filename=path.name,media_type="application/json")
    def compact(j):
        return lab.public_job(j)
    @app.get("/api/v1/jobs")
    def jobs(graph_id:str|None=None,kind:str|None=None):
        rows=lab.jobs(graph_id,kind=kind) if kind and isinstance(lab,LiteratureLab) else lab.jobs(graph_id)
        return {"jobs":[compact(j) for j in rows if not kind or j.get("kind")==kind]}
    @app.get("/api/v1/jobs/{jid}")
    def job(jid:str):return compact(lab.job(jid))
    @app.post("/api/v1/jobs/{jid}/pause")
    def pause(jid:str):return compact(lab.pause(jid))
    @app.post("/api/v1/jobs/{jid}/resume")
    def resume(jid:str):return compact(lab.resume(jid))
    @app.post("/api/v1/jobs/{jid}/cancel")
    def cancel(jid:str):return compact(lab.cancel(jid))
    from litreading.api import mount_reading_api
    mount_reading_api(app,lab)
    from review_writing.api import mount_review_api
    mount_review_api(app,lab)
    # Existing embedders may supply a minimal graph/reading service protocol.
    # The desktop facade needs the complete shared application instance.
    if isinstance(lab, LiteratureLab):
        from litreader.api import mount_reader_api
        mount_reader_api(app,lab)
    web=ROOT/"web"
    app.mount("/vendor",StaticFiles(directory=web/"vendor"),name="vendor")
    @app.get("/")
    def index():return FileResponse(web/"index.html")
    @app.get("/app.js")
    def js():return FileResponse(web/"app.js",media_type="application/javascript")
    @app.get("/library")
    def library_page():return FileResponse(web/"library.html")
    @app.get("/library.js")
    def library_js():return FileResponse(web/"library.js",media_type="application/javascript")
    @app.get("/style.css")
    def css():return FileResponse(web/"style.css",media_type="text/css")
    return app
