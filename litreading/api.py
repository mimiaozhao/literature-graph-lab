"""HTTP adapter for the shared local reading service."""
from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, FastAPI, Query
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field


Identifier = Annotated[str, Field(min_length=1, max_length=4000)]


class ReadingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CreateReadingRequest(ReadingRequest):
    paper_ids: list[Identifier] = Field(min_length=1, max_length=10)
    graph_id: Identifier | None = None
    source_job_id: Identifier | None = None


class RegisterReadingRequest(ReadingRequest):
    path: Identifier
    paper_id: Identifier
    graph_id: Identifier | None = None


class ClaimReadingTaskRequest(ReadingRequest):
    task_id: Identifier | None = None
    owner: Identifier = "codex"
    lease_seconds: int = Field(1800, ge=30, le=86400)


class SubmitReadingTaskRequest(ReadingRequest):
    lease_token: Identifier
    revision: int = Field(ge=0, strict=True)
    submission_id: Identifier
    result: dict


class QueryReadingRequest(ReadingRequest):
    question: str = Field(min_length=1, max_length=20000)
    top_k: int = Field(5, ge=1, le=50)
    level: Identifier = "auto"
    source_only: bool = False


class TraceReadingRequest(ReadingRequest):
    identifier: Identifier


class TraceManyRequest(ReadingRequest):
    identifiers: list[Identifier] = Field(default_factory=list, max_length=200)
    saved_cards: bool = False


class SyncReadingRequest(ReadingRequest):
    reading_id: Identifier | None = None


def mount_reading_api(app: FastAPI, lab) -> None:
    """Use the application's service instance and its origin/error policies."""
    from .backend import ReadingBackendError

    @app.exception_handler(ReadingBackendError)
    async def backend_error(request, exc: ReadingBackendError):
        unavailable = {"MODEL_NOT_FOUND", "PYTHON_NOT_FOUND", "WORKER_START_FAILED", "DEPENDENCY_MISSING"}
        missing = {"PACKAGE_NOT_FOUND", "SOURCE_FILE_NOT_FOUND"}
        if exc.code in unavailable:
            status = 503
        elif exc.code in missing:
            status = 404
        elif exc.code == "WORKER_TIMEOUT":
            status = 504
        elif exc.code in {"INVALID_WORKER_RESPONSE", "WORKER_FAILED"}:
            status = 502
        else:
            status = 422
        return JSONResponse({"detail": {"code": exc.code, "message": exc.message}}, status_code=status)

    router = APIRouter(prefix="/api/v1", tags=["reading"])

    @router.get("/readings")
    def readings(paper_id: str | None = None, graph_id: str | None = None):
        return {"readings": lab.reading.list(paper_id=paper_id, graph_id=graph_id)}

    @router.post("/readings")
    def create_reading(body: CreateReadingRequest):
        return lab.reading.create(**body.model_dump())

    @router.post("/readings/register")
    def register_reading(body: RegisterReadingRequest):
        return lab.reading.register(**body.model_dump())

    @router.get("/readings/{rid}")
    def reading(rid: str):
        record=lab.reading.get(rid)
        # A direct page link can open before the knowledge cards arrive.
        # Supply enough metadata for the heading and the recent-paper switcher.
        if record.get("paper_id") and not (record.get("paper") or record.get("metadata")):
            try:
                source=lab.paper(record["paper_id"])
            except KeyError:
                return record
            meta={key:source[key] for key in ("id","title","authors","year","venue","doi") if source.get(key)}
            if meta.get("title"):
                return {**record,"paper":meta}
        return record

    @router.post("/readings/{rid}/rebuild")
    def rebuild(rid: str):
        return lab.reading.rebuild(rid)

    @router.get("/readings/{rid}/layers")
    def layers(rid: str, level: str | None = None):
        return lab.reading.layers(rid, level=level)

    @router.get("/readings/{rid}/cards")
    def cards(rid: str, card_ids: Annotated[list[Identifier] | None, Query(max_length=200)] = None,
              offset: Annotated[int, Query(ge=0)] = 0, limit: Annotated[int, Query(ge=1, le=200)] = 50):
        return lab.reading.cards(rid, card_ids=card_ids, offset=offset, limit=limit)

    @router.get("/readings/{rid}/assets/{resource_path:path}")
    def asset(rid: str, resource_path: str):
        return FileResponse(lab.reading.asset(rid, resource_path))

    @router.post("/readings/{rid}/query")
    def query(rid: str, body: QueryReadingRequest):
        return lab.reading.query(rid, **body.model_dump())

    @router.post("/readings/{rid}/trace")
    def trace(rid: str, body: TraceReadingRequest):
        return lab.reading.trace(rid, body.identifier)

    @router.post("/readings/{rid}/trace-many")
    def trace_many(rid: str, body: TraceManyRequest):
        return lab.reading.trace_many(rid, body.identifiers, saved_cards=body.saved_cards)

    @router.get("/reading-tasks")
    def tasks(status: str | None = None):
        return {"tasks": lab.reading.tasks(status=status)}

    @router.post("/reading-tasks/claim")
    def claim(body: ClaimReadingTaskRequest | None = None):
        return lab.reading.claim(**(body or ClaimReadingTaskRequest()).model_dump())

    @router.get("/reading-tasks/{tid}")
    def task(tid: str):
        return lab.reading.task(tid)

    @router.post("/reading-tasks/{tid}/submit")
    def submit(tid: str, body: SubmitReadingTaskRequest):
        return lab.reading.submit(tid, **body.model_dump())

    @router.post("/reading-tasks/{tid}/resume")
    def resume(tid: str):
        return lab.reading.resume(tid)

    @router.post("/reading-tasks/{tid}/cancel")
    def cancel(tid: str):
        return lab.reading.cancel(tid)

    @router.get("/graphs/{gid}/readings")
    def graph_readings(gid: str):
        return {"readings": lab.reading.list(graph_id=gid)}

    @router.post("/graphs/{gid}/readings/sync")
    def sync(gid: str, body: SyncReadingRequest | None = None):
        return lab.reading.sync(gid, reading_id=(body or SyncReadingRequest()).reading_id)

    app.include_router(router)
