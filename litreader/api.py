"""HTTP transport for the shared reader facade."""
from __future__ import annotations

import subprocess
import shutil
import uuid
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Query
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, model_validator


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SearchRequest(Request):
    query: str = Field(max_length=20000)
    field: Literal["auto", "title", "author", "doi", "phrase","source","card","layer","content"] = "auto"
    operator: Literal["all","any"]="all"
    directions:list[str]=Field(default_factory=list,max_length=400)
    compact: bool = False
    document_type: Literal["book","review","research","article","unknown"] | None = None
    offset: int = Field(0, ge=0)
    limit: int = Field(20, ge=1, le=200)


class ResumeRequest(Request):
    tokens: list[str] = Field(min_length=1, max_length=5000)
    resume: bool


class ProcessRequest(Request):
    paper_ids: list[str] = Field(min_length=1, max_length=5000)
    reprocess: bool = False
    models: dict[str,str] | None = None
    request_id: str | None = Field(None, max_length=160)


class ZoteroSelection(Request):
    keys: list[str] = Field(min_length=1, max_length=100)

class SelectionPreview(Request):
    paper_ids:list[str]=Field(min_length=1,max_length=5000)
    reprocess:bool=False


class DownloadRequest(Request):
    paper_ids: list[str] = Field(min_length=1, max_length=100)
    process: bool = False
    session_id: str | None = None


class TranslationRequest(Request):
    text: str = Field(min_length=1, max_length=20000)
    source: Literal["en", "zh"] = "en"
    target: Literal["en", "zh"] = "zh"


class CandidateRequest(Request):
    query: str = Field(min_length=1, max_length=4000)
    limit: int = Field(20, ge=1, le=100)


class ConfigRequest(Request):
    profile: dict
    expected_revision: int = Field(ge=0)

class InstitutionRequest(Request):
    name: str = Field(max_length=200)
    entity_id: str = Field(max_length=2048)
    expected_revision: str = Field(min_length=1, max_length=128)


class RevisionRequest(Request):
    expected_revision: int = Field(ge=0)


class GraphRequest(Request):
    paper_id: str = Field(min_length=1, max_length=4000)


class PrepareReviewRequest(Request):
    topic: str = Field(min_length=1, max_length=4000)
    target_papers: int = Field(10, ge=1, le=200)
    scope_in: list[str] = Field(default_factory=list)
    scope_out: list[str] = Field(default_factory=list)
    language: Literal["zh", "en"] = "zh"
    min_chars: int = Field(1500, ge=1, le=100000)
    max_chars: int = Field(2000, ge=1, le=100000)
    auto_download: bool = False

    @model_validator(mode="after")
    def check_length(self):
        if self.min_chars > self.max_chars:
            raise ValueError("min_chars must not exceed max_chars")
        return self


class ReadingSelection(Request):
    reading_ids: list[str] = Field(min_length=1, max_length=200)


class ResearchPrepare(PrepareReviewRequest):
    auto_download: bool = False
    evidence_trace_id: str | None = None
    source_reading_ids: list[str] | None = Field(None, min_length=1, max_length=200)
    initial_outline: dict | None = None


class MaterialSelection(ReadingSelection):
    version: int = Field(ge=1)
    revision_id: str = Field(min_length=1)


class RepairProposalRequest(Request):
    request_id: str = Field(min_length=1,max_length=200)
    base_version: int = Field(ge=1)
    plan_hash: str = Field(pattern='^[0-9a-f]{64}$')
    draft_hash: str = Field(pattern='^[0-9a-f]{64}$')
    source_policy: Literal['local_only'] = 'local_only'


class ProfileApplication(Request):
    revision_id: str = Field(min_length=1)
    reason: str = Field("更新阅读器写作要求", min_length=1)


class OutlineParagraph(Request):
    id: str = Field(min_length=1, max_length=4000)
    question: str = Field(min_length=1, max_length=4000)
    intent: str = Field(min_length=1, max_length=8000)


class OutlineEdit(Request):
    paragraphs: list[OutlineParagraph] | None = Field(None, min_length=1, max_length=500)
    outline: list[dict] | None = Field(None, min_length=1, max_length=500)
    plan_hash: str = Field(min_length=1)
    revision_id: str = Field(min_length=1)

    @model_validator(mode="after")
    def one_format(self):
        if (self.paragraphs is None) == (self.outline is None):
            raise ValueError("Provide either paragraphs or outline")
        return self


class OutlineRegeneration(Request):
    instructions: str = Field(min_length=1, max_length=8000)
    plan_hash: str = Field(min_length=1)
    revision_id: str = Field(min_length=1)


class ResearchEdit(Request):
    outline: dict
    expected_revision: int = Field(ge=1)


class ResearchConfirm(Request):
    expected_revision: int = Field(ge=1)
    outline_hash: str = Field(min_length=1)


class ResearchSelection(Request):
    reading_ids: list[str] = Field(max_length=2000)
    expected_revision: int = Field(ge=1)
    expected_updated_at: str | None = None


class ResearchRetry(Request):
    node_ids: list[str] | None = None
    extra_rounds: int = Field(0, ge=0, le=10)
    retry_downloads: bool = False


class WriteConfirmation(Request):
    plan_hash: str = Field(min_length=1)


class PlanAmendmentRequest(Request):
    request_id: str = Field(min_length=1,max_length=300)
    reason: str = Field(min_length=1,max_length=2000)


def mount_reader_api(app, lab, service=None):
    from .service import ReaderService
    service = service or lab.reader
    app.state.reader = service
    router = APIRouter(prefix="/api/v1/reader", tags=["reader"])
    from .knowledge_api import mount as mount_knowledge
    mount_knowledge(router,service)
    from .workspace_api import mount as mount_workspace
    mount_workspace(router,service)
    from .citation_api import mount as mount_citations
    mount_citations(router,service)
    from .local_recovery import mount as mount_local_recovery
    mount_local_recovery(router,service)

    @router.get("/interrupted")
    def interrupted():
        from .interrupted import pending
        with service.lock:
            return {'tasks':[row for _,_,row in pending(service)]}

    @router.post("/interrupted")
    def resolve_interrupted(body:ResumeRequest):
        from .interrupted import resolve
        return resolve(service,set(body.tokens),body.resume)

    @router.get("/zotero/search")
    def zotero_search(q: str = Query("", max_length=1000), offset: int = Query(0, ge=0),
                      limit: int = Query(25, ge=1, le=100),snapshot_id:str|None=None,allow_cached:bool=False):
        from litgraph.zotero_selection import search
        return search(lab, q, offset, limit,snapshot_id,allow_cached=allow_cached)

    @router.post("/zotero/read", status_code=202)
    def zotero_read(body: ZoteroSelection):
        from litgraph.zotero_selection import submit
        return submit(lab, body.keys)

    @router.get("/status")
    def status():
        return service.status()

    @router.get('/queue')
    def queue():
        state=service.scheduler.queue_state()
        # Lab jobs run on a separate executor. Expose them to the UI without
        # feeding them back into the writing scheduler as dispatch candidates.
        with lab.store.tx() as db:
            rows=db.execute("""SELECT id,json_extract(data,'$.kind') AS kind,
                     json_extract(data,'$.graph_id') AS graph_id,
                     json_extract(data,'$.status') AS status,json_extract(data,'$.progress') AS progress
                FROM records WHERE kind='jobs' AND json_extract(data,'$.status') IN ('queued','running','pausing')
                ORDER BY CASE WHEN json_extract(data,'$.status')='running' THEN 0 ELSE 1 END,rowid""").fetchall()
        return {**state,"jobs":[dict(r) for r in rows]}

    @router.post('/maintenance/reload-generation')
    def reload_generation():
        from .generation_maintenance import reload_generation as reload_components
        return reload_components(service)

    @router.post("/search")
    def search(body: SearchRequest):
        result = service.search(**body.model_dump(exclude={"compact"}))
        # All uncertain matches are already included inline in the paged results.
        if body.compact:
            result.pop("screened_out", None)
        return result

    @router.post("/index/rebuild")
    def rebuild():
        return service.search_engine.ensure_index(force=True)

    @router.get("/papers")
    def papers(q: str = "", status: str = "", offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=200),
               fulltext: Literal["available", "missing", "unverified", "all"] = "available",
               compact: bool = False, first_page: bool = False):
        if compact:
            from .catalog import paper_page
            return paper_page(service, q, status, offset, limit, fulltext, compact=True, first_page=first_page)
        return service.papers(q, status, offset, limit, fulltext)

    @router.post("/process")
    def process(body: ProcessRequest):
        return service.process(**body.model_dump())

    @router.get("/batches")
    def batches(summary:bool=False,offset:int=Query(0,ge=0),limit:int=Query(50,ge=1,le=200)):
        return service.batch_summaries(offset,limit) if summary else {"batches": service.batches()}

    @router.post('/processing/preview')
    def processing_preview(body:SelectionPreview):return service.selection_preview(**body.model_dump())

    @router.get('/processing/selection')
    def processing_selection(scope: Literal['latest', 'all', 'zotero'], source_id: str | None = None):
        from .catalog import selection_preview
        if scope == 'all':
            return selection_preview(service)
        if scope == 'zotero':
            source = {'id': source_id, 'title': '已关联的 Zotero 个人文库',
                      'ids': lab.zotero_paper_ids(source_id)}
        else:
            source = service.expansion.latest_added()
        if source is None:
            raise ValueError('暂无新增成功的扩充批次。')
        result = selection_preview(service, source['ids'])
        return {**result, 'source':source}

    @router.get("/batches/{batch_id}")
    def batch(batch_id: str):
        return service.batch(batch_id)

    @router.get('/processing/diagnostics/{task_id}')
    def processing_diagnostic(task_id: str):
        return service.processing_diagnostic(task_id)

    @router.post("/batches/{batch_id}/{action}")
    def control(batch_id: str, action: Literal["pause", "resume", "resume_pending", "cancel"]):
        return service.control(batch_id, action)

    @router.post('/batches/{batch_id}/items/retry')
    def retry_items(batch_id:str,body:ProcessRequest):
        return service.retry_items(batch_id,body.paper_ids)

    @router.post("/translate")
    def translate(body: TranslationRequest):
        return service.translation.translate(**body.model_dump())

    @router.post("/translation/install")
    def install_translation():
        with service.lock:
            for batch in service.batches():
                if batch["kind"] == "install_translation" and batch["status"] in {"queued", "running"}:
                    return batch
            return service._new_batch("install_translation", [])

    @router.post("/candidates")
    def candidates(body: CandidateRequest):
        return service.candidates(**body.model_dump())

    @router.post("/download")
    def download(body: DownloadRequest):
        return service.download(**body.model_dump())

    @router.post("/graph")
    def graph(body: GraphRequest):
        return service.graph(body.paper_id)

    @router.get("/readings/{reading_id}/pdf")
    def pdf(reading_id: str):
        return FileResponse(service.reading_pdf(reading_id), media_type="application/pdf")

    @router.get("/readings/{reading_id}/source-map")
    def source_map(reading_id: str):
        return service.source_map(reading_id)

    @router.get("/institution")
    def institution():
        from .platform_access import institution_profile
        return institution_profile(lab.config)

    @router.put("/institution")
    def update_institution(body: InstitutionRequest):
        from .platform_access import save_institution
        return save_institution(lab, **body.model_dump())

    @router.get("/config")
    def configuration():
        from .novelty.configuration import defaults as novelty_defaults
        from .profiles import default_profile
        return {**service.profiles.get(),'extensions':{'novelty':novelty_defaults(),'planning':default_profile()['planning']}}

    @router.put("/config")
    def configure(body: ConfigRequest):
        snapshot = service.profiles.update(body.profile, body.expected_revision)
        if service.scheduler.paper_workers:
            service.scheduler.paper_workers.resize(snapshot['profile']['defaults']['concurrency'])
        return snapshot

    @router.post("/config/validate")
    def validate_configuration(body: ConfigRequest):
        from .profiles import validate_profile
        return {"profile":validate_profile(body.profile)}

    @router.post("/config/reset")
    def reset(body: RevisionRequest):
        snapshot = service.profiles.reset(body.expected_revision)
        if service.scheduler.paper_workers:
            service.scheduler.paper_workers.resize(snapshot['profile']['defaults']['concurrency'])
        return snapshot

    @router.get("/codex/status")
    def codex_status():
        return service.executor.status()

    @router.post("/codex/login")
    def login():
        existing = getattr(service, "login_process", None)
        if existing and existing.poll() is None:
            return {"status": "pending", "message": "登录已启动，请完成浏览器中的登录。"}
        command = service.executor._command() if hasattr(service.executor,"_command") else None
        if not command and (installed:=shutil.which("codex")):
            command=[installed]
        if not command:
            raise ValueError("CODEX_NOT_INSTALLED")
        log = service.root / ".state" / "reader" / "codex-login.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("a", encoding="utf-8") as stream:
            service.login_process = subprocess.Popen([*command, "login"], cwd=service.root, stdin=subprocess.DEVNULL,
                                                       stdout=stream, stderr=stream, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return {"status": "pending", "message": "请在打开的浏览器中完成 Codex 登录，然后刷新连接状态。"}

    @router.get("/reviews")
    def reviews():
        return {"sessions": service.dual_review.history()+service.reviews.list()}

    @router.post("/reviews/prepare")
    def prepare(body: PrepareReviewRequest):
        return service.dual_review.create(body.topic,body.target_papers,body.min_chars,body.max_chars,uuid.uuid4().hex,body.scope_in,body.scope_out,language=body.language)

    @router.get("/reviews/{session_id}")
    def review(session_id: str):
        if session_id.startswith("dualrag_review_"):return service.dual_review.view(session_id)
        return service.reviews.get(session_id)

    @router.get("/reviews/{session_id}/progress")
    def progress(session_id: str):
        if session_id.startswith("dualrag_review_"):return service.dual_review.summary(service.dual_review.get(session_id))
        return service.reviews.progress(session_id)

    @router.post("/reviews/outline-prepare")
    def outline_prepare(body: ResearchPrepare):
        if body.initial_outline:raise ValueError("新版先依据原文组织目录，可在确认前编辑。")
        if body.source_reading_ids or body.evidence_trace_id:
            return service.dual_review.from_contract({"question":body.topic,"min_papers":body.target_papers,
                "target_min_chars":body.min_chars,"target_max_chars":body.max_chars,"scope_in":body.scope_in or [body.topic],
                "scope_out":body.scope_out,"language":body.language},body.source_reading_ids,evidence_trace_id=body.evidence_trace_id)
        return prepare(body)

    @router.post("/reviews/{session_id}/adopt-outline")
    def adopt_outline(session_id: str):
        return service.research.adopt(session_id)

    @router.put("/reviews/{session_id}/research-outline")
    def research_edit(session_id: str, body: ResearchEdit):
        return service.research.edit(session_id, **body.model_dump())

    @router.post("/reviews/{session_id}/research-outline/confirm")
    def research_confirm(session_id: str, body: ResearchConfirm):
        return service.research.confirm(session_id, **body.model_dump())

    @router.post("/reviews/{session_id}/section-search")
    def section_search(session_id: str, body: ResearchRetry):
        return service.research.retry(session_id, **body.model_dump())

    @router.get("/reviews/{session_id}/sections/{node_id}/materials")
    def section_materials(session_id: str, node_id: str):
        return service.research.materials(session_id, node_id)

    @router.put("/reviews/{session_id}/sections/{node_id}/materials")
    def section_selection(session_id: str, node_id: str, body: ResearchSelection):
        return service.research.selection(session_id, node_id, **body.model_dump())

    @router.post("/reviews/{session_id}/research/{action}")
    def research_control(session_id: str, action: Literal["pause", "cancel", "resume"]):
        return service.research.control(session_id, action)

    @router.post("/reviews/{session_id}/write")
    def write_review(session_id: str, body: WriteConfirmation):
        return service.research.write(session_id, body.plan_hash)

    @router.post('/reviews/{session_id}/amend-plan')
    def amend_plan(session_id: str,body: PlanAmendmentRequest):
        return service.reviews.amend_plan(session_id,body.request_id,body.reason)

    @router.post('/reviews/{session_id}/repair-proposal')
    def repair_proposal(session_id: str,body: RepairProposalRequest):
        return service.reviews.repair_proposal(session_id,**body.model_dump(exclude={'source_policy'}))

    @router.get('/reviews/{session_id}/source-images/{image_id}')
    def local_review_image(session_id: str,image_id: str):
        return FileResponse(service.reviews.local_source_image(session_id,image_id),media_type='image/png')

    @router.post("/reviews/{session_id}/evidence-plan")
    def available_evidence_plan(session_id: str):
        return service.research.use_available(session_id)

    @router.post("/reviews/{session_id}/outline")
    def edit_outline(session_id: str, body: OutlineEdit):
        return service.reviews.edit_outline(session_id, **body.model_dump())

    @router.post("/reviews/{session_id}/outline/regenerate")
    def regenerate_outline(session_id: str, body: OutlineRegeneration):
        return service.reviews.regenerate_outline(session_id, **body.model_dump())

    @router.post("/reviews/{session_id}/start")
    def start(session_id: str, body: ReadingSelection):
        return service.reviews.start(session_id, body.reading_ids)

    @router.post("/reviews/{session_id}/replenish")
    def replenish(session_id: str):
        return service.reviews.replenish(session_id)

    @router.post("/reviews/{session_id}/include")
    def include(session_id: str, body: ReadingSelection):
        return service.reviews.include_ready(session_id, body.reading_ids)

    @router.put("/reviews/{session_id}/materials")
    def select_materials(session_id: str, body: MaterialSelection):
        return service.reviews.select_materials(session_id, **body.model_dump())

    @router.post("/reviews/{session_id}/apply-profile")
    def apply_profile(session_id: str, body: ProfileApplication):
        return service.reviews.apply_profile(session_id, **body.model_dump())

    @router.post("/reviews/{session_id}/resume")
    def resume(session_id: str):
        return service.reviews.resume(session_id)

    @router.post("/reviews/{session_id}/export")
    def export(session_id: str):
        return service.reviews.export(session_id)

    @router.get("/exports/{export_id}/{filename}")
    def export_file(export_id: str, filename: str):
        record = service.lab.store.get("reader_exports", export_id)
        path = Path(record["paths"][filename]).resolve()
        export_root=service.root / ('novelty_runs' if record.get('kind')=='novelty' else 'review_runs')
        if not export_root.resolve().is_relative_to(service.root.resolve()) or not path.is_relative_to(export_root.resolve()) or not path.is_file():
            raise ValueError("INVALID_EXPORT_PATH")
        return FileResponse(path, filename=filename)

    from .novelty.api import mount as mount_novelty
    mount_novelty(router,service)
    from .expansion_api import mount as mount_expansion
    mount_expansion(router,service)
    from .evidence_api import mount as mount_evidence
    mount_evidence(router, service)
    from .dualrag.api import mount as mount_dual_reviews
    mount_dual_reviews(router,service)
    app.include_router(router)
    web = Path(__file__).resolve().parents[1] / "web" / "reader"
    web.mkdir(exist_ok=True)
    app.mount("/reader", StaticFiles(directory=web, html=True), name="reader-ui")
    return service

