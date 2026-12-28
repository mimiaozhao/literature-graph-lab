from typing import Annotated, Literal
from fastapi import Request, Response
from pydantic import BaseModel, ConfigDict, Field
from .flow import Outline
from .render import export
from ..research_space import Options,pinned


class Body(BaseModel):
    model_config=ConfigDict(extra="forbid")


class Start(Body):
    options:Options|None=None
    question:str=Field(min_length=1,max_length=4000)
    minimum:int=Field(10,ge=1,le=200)
    min_chars:int=Field(1500,ge=30,le=100000)
    max_chars:int=Field(5000,ge=30,le=100000)
    scope_in:list[str]=Field(default_factory=list)
    scope_out:list[str]=Field(default_factory=list)
    language:Literal["zh","en"]="zh"
    request_id:str=Field(min_length=1,max_length=200)
    evidence_trace_id:str|None=None
    reading_ids:list[Annotated[str,Field(min_length=1,max_length=4000)]]|None=Field(None,min_length=1,max_length=5000)


class Confirm(Body):
    revision:int
    outline_hash:str
    outline:Outline
    locks:list[int|None]|None=None


class Control(Body):
    revision:int
    action:Literal["pause","resume","cancel"]


class Reframe(Confirm):
    index:int=Field(ge=0)


class OutlineRevision(Body):
    revision:int
    outline_hash:str


class Revision(Body):
    revision:int


def mount(router,service):
    flow=service.dual_review
    @router.get("/dual-reviews")
    def history():return {"sessions":flow.history()}

    @router.get("/dual-reviews/archive")
    def archive():
        with service.lab.store.tx() as db:
            rows=db.execute("""SELECT id,json_extract(data,'$.topic') topic,
                CASE WHEN json_extract(data,'$.research.phase')='paused' THEN 'paused'
                     ELSE json_extract(data,'$.execution_status') END execution_status,
                json_extract(data,'$.updated_at') updated_at
                FROM records WHERE kind='reader_reviews' ORDER BY updated_at DESC""").fetchall()
        return {"sessions":[dict(row) for row in rows]}

    @router.get("/dual-reviews/archive/{sid}")
    def legacy_preview(sid:str):
        old=service.lab.store.get("reader_reviews",sid)
        contract=old.get("contract") or {}
        result={"id":sid,"topic":old.get("topic"),"project_id":old.get("project_id"),
                "execution_status":"paused" if (old.get("research") or {}).get("phase")=="paused" else old.get("execution_status"),
                "updated_at":old.get("updated_at"),"sentences":[]}
        if old.get("project_id"):
            project=service.lab.review.get(old["project_id"])
            draft=service.lab.review._data(project,"draft",{}) if project.get("heads",{}).get("draft") else {}
            result["sentences"]=[p["text"] for p in draft.get("sentences",[]) if p.get("text")]
            try:
                _,_,rows=flow.legacy_selection(sid)
            except (KeyError,ValueError,FileNotFoundError) as exc:
                result["selection_error"]=str(exc)
            else:
                result["reuse"]={"question":old["topic"],"minimum":old.get("target_papers",10),
                    "min_chars":contract.get("target_min_chars"),"max_chars":contract.get("target_max_chars"),
                    "scope_in":contract.get("scope_in",[]),"scope_out":contract.get("scope_out",[]),
                    "language":contract.get("language","zh"),
                    "selected":[{"reading_id":r["reading_id"],"title":r.get("title") or r["reading_id"]} for r in rows]}
        return result

    @router.post("/dual-reviews")
    def start(body:Start):
        if body.options and body.options.set_id:
            if body.evidence_trace_id or body.reading_ids:raise ValueError('证据集合与其他选文来源不可混用')
            body.reading_ids=list(dict.fromkeys(i['reading_id'] for i in pinned(service,body.options.set_id)))
        if body.evidence_trace_id and body.reading_ids is not None:
            raise ValueError("请选择文献库选文或已完成的证据包，二者只能选一项。")
        if body.evidence_trace_id or body.reading_ids is not None:
            return flow.from_contract({"question":body.question,"min_papers":body.minimum,"target_min_chars":body.min_chars,
                "target_max_chars":body.max_chars,"scope_in":body.scope_in or [body.question],"scope_out":body.scope_out,
                "language":body.language},reading_ids=body.reading_ids,evidence_trace_id=body.evidence_trace_id,
                request_id=body.request_id,defer_selected=True,options=body.options)
        return flow.create(**body.model_dump(exclude={"evidence_trace_id","reading_ids"}))

    @router.post("/dual-reviews/from/{legacy_id}")
    def migrate(legacy_id:str):return flow.migrate(legacy_id)

    @router.get("/dual-reviews/{sid}")
    def detail(sid:str,if_updated_at:str|None=None):
        if if_updated_at:
            rows=flow.store.project(flow.kind,("updated_at",),key=sid)
            if rows and rows[0]["updated_at"]==if_updated_at:
                return {"id":sid,"unchanged":True}
        return flow.view(sid)

    @router.get("/dual-reviews/{sid}/papers/{key}")
    def paper(sid:str,key:str):return flow.evidence(sid,key)

    @router.get("/dual-reviews/{sid}/discovery")
    def discovery(sid:str,offset:int=0):
        s=flow.get(sid)
        if not s.get("analysis"):return {"ready":False}
        a=flow.data(s["analysis"]);refs=a.get("uncollected_references",[])
        if offset<0:raise ValueError("offset 必须非负")
        return {"ready":True,"levels":{k:len(v) for k,v in a["levels"].items()},"gaps":a["gaps"],
                "rounds":len(a["rounds"]),"comparisons":a.get("reviewed_comparisons",[]),
                "uncollected":refs[offset:offset+30],"total_uncollected":len(refs)}

    @router.post("/dual-reviews/{sid}/confirm")
    def confirm(sid:str,body:Confirm):return flow.confirm(sid,body.revision,body.outline_hash,body.outline.model_dump(),body.locks)

    @router.post("/dual-reviews/{sid}/allocations")
    def allocations(sid:str,body:Confirm):
        s=flow.get(sid)
        if s['revision']!=body.revision or s.get('outline_hash')!=body.outline_hash:raise ValueError('目录版本已变化')
        assigned,limits=flow.preview_allocations(s,body.outline.model_dump(),body.locks)
        return {'allocations':limits,'assignments':assigned}

    @router.post("/dual-reviews/{sid}/save-outline")
    def save_outline(sid:str,body:Confirm):
        return flow.save_outline(sid,body.revision,body.outline_hash,body.outline.model_dump(),body.locks)

    @router.post("/dual-reviews/{sid}/reframe")
    def reframe(sid:str,body:Reframe):
        return flow.reframe(sid,body.revision,body.outline_hash,body.outline.model_dump(),body.index,body.locks)

    @router.post("/dual-reviews/{sid}/control")
    def control(sid:str,body:Control):return flow.control(sid,body.action,body.revision)

    @router.post("/dual-reviews/{sid}/refresh-outline")
    def refresh(sid:str,body:OutlineRevision):return flow.refresh_outline(sid,body.revision,body.outline_hash)

    @router.post("/dual-reviews/{sid}/revise")
    def revise(sid:str,body:Revision):return flow.revise(sid,body.revision)

    @router.get("/dual-reviews/{sid}/export")
    def download(sid:str,request:Request,format:Literal["docx","md","html","json"]="docx",allow_draft:bool=True):
        content=export(flow,flow.get(sid),format,str(request.base_url).rstrip("/"),allow_draft=allow_draft)
        media={"docx":"application/vnd.openxmlformats-officedocument.wordprocessingml.document",
               "md":"text/markdown","html":"text/html","json":"application/json"}[format]
        return Response(content,media_type=media,headers={"Content-Disposition":f'attachment; filename="review-{sid}.{format}"'})
