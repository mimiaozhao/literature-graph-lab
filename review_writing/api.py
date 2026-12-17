"""HTTP transport for the application's shared review-writing service."""
from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, FastAPI, Query
from pydantic import BaseModel, ConfigDict, Field

Identifier = Annotated[str, Field(min_length=1, max_length=4000)]
Version = Annotated[int, Query(ge=1)]


class ReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class CreateReviewRequest(ReviewRequest):
    contract: dict
    reading_ids: list[Identifier] = Field(min_length=1)
    graph_id: Identifier | None = None
    allow_multiple_versions: bool = False


class EvidenceRequest(ReviewRequest):
    requests: list[dict] = Field(min_length=1, max_length=10)
    request_id: Identifier


class DecisionRequest(ReviewRequest):
    kind: Literal["contract", "plan", "judgment"]
    artifact_hash: Identifier
    verdict: Literal["confirmed", "rejected"]
    notes: str = ""
    item_ids: list[Identifier] = Field(default_factory=list)
    decision_id: Identifier
    confirmed_by: Identifier = "user"
    collect_evidence: bool = True


class RevisionRequest(ReviewRequest):
    contract: dict | None = None
    reading_ids: list[Identifier] | None = Field(default=None, min_length=1)
    plan: dict | None = None
    reason: str = ""
    revision_id: Identifier


class TemplatesRequest(ReviewRequest):
    templates: list[dict] = Field(min_length=1)
    revision_id: Identifier
    reason: str = ""


class ExpandGapRequest(ReviewRequest):
    request_id: Identifier
    graph_id: Identifier | None = None
    paper_id: Identifier | None = None
    download_limit: int = Field(10, ge=0, le=10, strict=True)
    backward_depth: int = Field(3, ge=0, le=20, strict=True)
    forward_depth: int = Field(1, ge=0, le=10, strict=True)
    max_nodes: int = Field(300, ge=1, le=5000, strict=True)
    max_requests: int = Field(200, ge=1, le=5000, strict=True)
    max_seconds: int = Field(300, ge=1, le=3600, strict=True)


class TraceReviewRequest(ReviewRequest):
    sentence_id: Identifier
    version: int | None = Field(None, ge=1, strict=True)


class ExportReviewRequest(ReviewRequest):
    version: int | None = Field(None, ge=1, strict=True)
    allow_draft: bool = True


class ReauditRequest(ReviewRequest):
    request_id: Identifier
    reason: Identifier


class ClaimReviewTaskRequest(ReviewRequest):
    task_id: Identifier | None = None
    owner: Identifier = "codex"
    lease_seconds: int = Field(1800, ge=30, le=86400, strict=True)


class SubmitReviewTaskRequest(ReviewRequest):
    lease_token: Identifier
    revision: int = Field(ge=0, strict=True)
    submission_id: Identifier
    input_hash: Identifier
    result: dict


def mount_review_api(app: FastAPI, lab) -> None:
    """Reuse origin/error policy; no second LiteratureLab or executor is created."""
    router = APIRouter(prefix="/api/v1", tags=["review-writing"])

    @router.get("/review-projects")
    def projects():
        return {"projects": lab.review.list()}

    @router.post("/review-projects")
    def create(body: CreateReviewRequest):
        modern=getattr(getattr(lab,"reader",None),"dual_review",None)
        if modern:return modern.from_contract(**body.model_dump())
        return lab.review.create(**body.model_dump())

    @router.get("/review-projects/{pid}")
    def project(pid: str):
        return lab.review.get(pid)

    @router.get("/review-projects/{pid}/artifacts")
    def artifacts(pid: str, version: Version | None = None):
        return lab.review.artifacts(pid, version=version)

    @router.get("/review-projects/{pid}/evidence")
    def evidence(pid: str):
        return lab.review.evidence(pid)

    @router.post("/review-projects/{pid}/evidence")
    def collect_evidence(pid: str, body: EvidenceRequest):
        return lab.review.evidence(pid, **body.model_dump())

    @router.post("/review-projects/{pid}/decisions")
    def decide(pid: str, body: DecisionRequest):
        values = body.model_dump()
        if "collect_evidence" not in body.model_fields_set:
            values.pop("collect_evidence")
        return lab.review.decide(pid, **values)

    @router.post("/review-projects/{pid}/revisions")
    def revise(pid: str, body: RevisionRequest):
        return lab.review.revise(pid, **body.model_dump())

    @router.get("/review-projects/{pid}/templates")
    def templates(pid: str):
        return lab.review.templates(pid)

    @router.post("/review-projects/{pid}/templates")
    def import_templates(pid: str, body: TemplatesRequest):
        return lab.review.templates(pid, **body.model_dump())

    @router.post("/review-projects/{pid}/gaps/{gap_id}/expand")
    def expand_gap(pid: str, gap_id: str, body: ExpandGapRequest):
        return lab.review.expand_gap(pid, gap_id, **body.model_dump())

    @router.post("/review-projects/{pid}/trace")
    def trace(pid: str, body: TraceReviewRequest):
        return lab.review.trace(pid, **body.model_dump())

    @router.post("/review-projects/{pid}/export")
    def export(pid: str, body: ExportReviewRequest | None = None):
        if pid.startswith("dualrag_review_"):
            from fastapi.responses import RedirectResponse
            from litreader.dualrag.render import require_exportable
            if body and body.version is not None:
                raise ValueError("新版综述导出只支持当前交付版本。")
            allow_draft=body is None or body.allow_draft
            require_exportable(lab.reader.dual_review.get(pid),allow_draft)
            query="?format=docx" if allow_draft else "?format=docx&allow_draft=false"
            return RedirectResponse("/api/v1/reader/dual-reviews/"+pid+"/export"+query,status_code=303)
        return lab.review.export(pid, **(body or ExportReviewRequest()).model_dump())

    @router.post('/review-projects/{pid}/re-audit')
    def reaudit(pid: str, body: ReauditRequest):
        return lab.review.reaudit(pid, **body.model_dump())

    @router.get("/review-tasks")
    def tasks(project_id: str | None = None, status: str | None = None):
        return {"tasks": lab.review.tasks(project_id=project_id, status=status)}

    @router.post("/review-tasks/claim")
    def claim(body: ClaimReviewTaskRequest | None = None):
        return lab.review.claim(**(body or ClaimReviewTaskRequest()).model_dump())

    @router.get("/review-tasks/{tid}")
    def task(tid: str):
        return lab.review.task(tid)

    @router.post("/review-tasks/{tid}/submit")
    def submit(tid: str, body: SubmitReviewTaskRequest):
        return lab.review.submit(tid, **body.model_dump())

    @router.post("/review-tasks/{tid}/resume")
    def resume(tid: str):
        return lab.review.resume(tid)

    @router.post("/review-tasks/{tid}/cancel")
    def cancel(tid: str):
        return lab.review.cancel(tid)

    app.include_router(router)
