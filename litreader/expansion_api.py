"""Local reader endpoints for version-confirmed library expansion."""
from typing import Literal
from fastapi import Query
from pydantic import Field
from .expansion_models import DocumentScope, StrictModel, Strategy


class Create(StrictModel):
    prompt: str = Field(min_length=1, max_length=20000)
    target_count: int = Field(10, ge=1, strict=True)
    request_id: str | None = Field(None, min_length=1, max_length=200)
    strategy: Strategy | None = None
    access_review: bool = True
    document_scope: DocumentScope = "all"


class Edit(StrictModel):
    expected_revision: int = Field(ge=1, strict=True)
    target_count: int = Field(ge=1, strict=True)
    strategy: Strategy


class Revision(StrictModel):
    expected_revision: int = Field(ge=1, strict=True)


class RetryDownloads(Revision):
    paper_ids: list[str] = Field(min_length=1, max_length=10)
    request_id: str = Field(min_length=1, max_length=200)


class AccessSelection(Revision):
    access_snapshot: str = Field(min_length=64,max_length=64)
    platform_ids: list[str] = Field(min_length=1,max_length=30)
    paper_ids: list[str] | None = Field(None, min_length=1)
    request_id: str = Field(min_length=1,max_length=200)


class OpenPlatforms(Revision):
    platform_ids: list[str] | None = Field(None,max_length=30)


class RoundDecision(Revision):
    action: Literal['same_scope','revise_scope','stop']
    requirements: str = Field('',max_length=12000)
    request_id: str = Field(min_length=1,max_length=200)


def mount(router, service):
    from . import platform_access
    @router.post('/expansions/{sid}/platforms/select')
    def select_platforms(sid:str,body:AccessSelection):return platform_access.select(service.expansion,sid,**body.model_dump())

    @router.post('/expansions/{sid}/platforms/open')
    def open_platforms(sid:str,body:OpenPlatforms):return platform_access.reopen(service.expansion,sid,**body.model_dump())

    @router.get('/expansions/{sid}/platforms/login-status')
    def login_status(sid:str):return platform_access.inspect_logins(service.expansion,sid)

    @router.post('/expansions/{sid}/next-round')
    def next_round(sid:str,body:RoundDecision):return platform_access.next_round(service.expansion,sid,**body.model_dump())
    @router.post("/expansions")
    def create(body: Create):
        return service.expansion.create(**body.model_dump())

    @router.get("/expansions")
    def sessions():
        return {"sessions": [service.expansion.public(s, detail=False) for s in service.expansion.list()]}

    @router.get("/expansions/{sid}")
    def detail(sid: str, offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=200),
               kind: Literal["all","article","book","chapter","thesis","other"] = "all"):
        return service.expansion.public(service.expansion.get(sid), offset=offset, limit=limit, kind=kind)

    @router.put("/expansions/{sid}/strategy")
    def edit(sid: str, body: Edit):
        return service.expansion.edit(sid, **body.model_dump())

    @router.post("/expansions/{sid}/confirm")
    def confirm(sid: str, body: Revision):
        return service.expansion.confirm(sid, **body.model_dump())

    @router.post("/expansions/{sid}/retry-downloads")
    def retry_downloads(sid: str, body: RetryDownloads):
        return service.expansion.retry_downloads(sid, **body.model_dump())

    @router.post("/expansions/{sid}/catalog-downloads")
    def catalog_downloads(sid: str, body: RetryDownloads):
        return service.expansion.retry_downloads(sid, **body.model_dump(), catalog=True)

    @router.post("/expansions/{sid}/control/{action}")
    def control(sid: str, action: Literal["pause", "resume", "cancel", "continue", "remove_request_limit", "remove_candidate_limit"], body: Revision):
        return service.expansion.control(sid, action, **body.model_dump())
