"""Reader HTTP routes shared by the website and the Codex plugin."""
import json
from typing import Literal

from fastapi import Query,UploadFile,File,Form,Response,Request
from pydantic import BaseModel,ConfigDict,Field
from .proposal_documents import MAX_FILE
from .research_space import Options


class Body(BaseModel):
    model_config=ConfigDict(extra="forbid")


class TraceStart(Body):
    options:Options|None=None
    question:str=Field(min_length=1,max_length=20000)
    depth:Literal["standard","deep"]="standard"
    request_id:str=Field(min_length=1,max_length=200)


class Control(Body):
    action:Literal["pause","resume","cancel"]
    expected_revision:int=Field(ge=1)


class Mapping(Body):
    key:str
    title:str=Field(min_length=1,max_length=400)
    instruction:str=Field("",max_length=3000)
    min_chars:int|None=Field(None,ge=1)
    max_chars:int|None=Field(None,ge=1)


class GrantStart(TraceStart):
    idea:str=Field(min_length=1,max_length=20000)
    workspace:str=Field(min_length=1,max_length=100)
    assets:list[str]=Field(default_factory=list,max_length=30)
    mapping:list[Mapping]=Field(default_factory=list,max_length=150)
    trace_id:str|None=None


class GrantEdit(Body):
    expected_revision:int=Field(ge=1)
    objective:int=Field(ge=0)
    changes:dict


class GrantSupplement(Body):
    expected_revision:int=Field(ge=1)
    request_id:str=Field(min_length=1,max_length=200)
    assets:list[str]=Field(min_length=1,max_length=30)
    sections:list[str]=Field(min_length=1,max_length=150)


class ConfirmGrant(Body):
    expected_revision:int
    matrix_hash:str
    matrix:dict
    resolutions:list[str]=Field(default_factory=list)


def download(data,name,media):
    return Response(data,media_type=media,headers={"Content-Disposition":f'attachment; filename="{name}"'})


def mount(router,service):
    trace,grants=service.evidence_trace,service.proposals

    @router.post("/evidence-traces")
    def start(body:TraceStart):
        return trace.create(**body.model_dump())

    @router.get("/evidence-traces")
    def traces():
        return {"sessions":trace.history()}

    @router.get("/evidence-traces/{sid}")
    def get(sid:str,view:Literal["progress","answer","trace","evidence"]="progress",
            offset:int=Query(0,ge=0),limit:int=Query(30,ge=1,le=100)):
        return trace.view(sid,view,offset,limit)

    @router.post("/evidence-traces/{sid}/control")
    def control(sid:str,body:Control):
        return trace.control(sid,body.action,body.expected_revision)

    @router.get("/evidence-traces/{sid}/export")
    def export(sid:str,request:Request,format:Literal["md","json"]="md"):
        s=trace.get(sid)
        if s["execution_status"]!="completed":raise ValueError("追查尚未完成")
        trace.sources.verify(list(s["evidence"].values()))
        if format=="md":return download(trace.markdown(s).replace("](/api/v1/","]("+str(request.base_url)+"api/v1/"),sid+".md","text/markdown")
        fields=("question","depth","needs","coverage","papers","evidence","trace","answer","audit","stop_reason")
        return download(json.dumps({k:s.get(k) for k in fields},ensure_ascii=False,indent=2),sid+".json","application/json")

    @router.post("/proposals/materials")
    async def upload(workspace:str=Form(...),role:str=Form(...),file:UploadFile=File(...)):
        return grants.asset(workspace,file.filename or "",role,await file.read(MAX_FILE+1))

    @router.post("/proposals")
    def create(body:GrantStart):
        return grants.create(**body.model_dump())

    @router.get("/proposals")
    def projects():
        return {"sessions":grants.history()}

    @router.get("/proposals/template")
    def default_template(format:Literal["fields","docx"]="fields",kind:Literal["science","engineering","general"]|None=None):
        from .proposal_documents import basic_template,template_fields,paragraph_catalog
        from .grant_design import template,TITLES
        blob=template(TITLES[kind]+'正文示例',kind) if kind else basic_template("自然科学基金项目正文示例")
        if format=="docx":
            return download(blob,"research-grant-template.docx","application/vnd.openxmlformats-officedocument.wordprocessingml.document")
        return {"fields":template_fields(blob),"paragraphs":paragraph_catalog(blob)}

    @router.get("/proposals/{sid}")
    def proposal(sid:str,version:int|None=Query(None,ge=1)):
        s=grants.version(sid,version)
        return {**grants.summary(s),**{k:s.get(k) for k in ("version","matrix","sections","drafts","trace_id","latest_version",
                "matrix_hash","grant_type","guide_checks","guide_conflicts","guide_resolutions","context_id","options",
                "missing","whole_checks","language_audit","linked","workflow_version","workspace","body_fields","support_checks")},
                "versions":[h["version"] for h in s["history"]]+[s["latest_version"]]}

    @router.post("/proposals/{sid}/confirm")
    def confirm(sid:str,body:ConfirmGrant):
        return grants.confirm(sid,body.expected_revision,body.matrix_hash,body.matrix,body.resolutions)

    @router.post("/proposals/{sid}/control")
    def control_proposal(sid:str,body:Control):
        return grants.control(sid,body.action,body.expected_revision)

    @router.post("/proposals/{sid}/revise")
    def revise(sid:str,body:GrantEdit):
        return grants.revise(sid,body.expected_revision,body.objective,body.changes)

    @router.post("/proposals/{sid}/supplement")
    def supplement(sid:str,body:GrantSupplement):
        return grants.supplement(sid,body.expected_revision,body.assets,body.sections,body.request_id)

    @router.get("/proposals/{sid}/sources/{ref}")
    def grant_source(sid:str,ref:str,version:int|None=Query(None,ge=1)):
        return grants.source(sid,ref,version)

    @router.get("/proposals/{sid}/export")
    def export_proposal(sid:str,format:Literal["docx","md","json"]="docx",version:int|None=Query(None,ge=1),allow_draft:bool=False):
        types={"docx":"application/vnd.openxmlformats-officedocument.wordprocessingml.document",
               "md":"text/markdown","json":"application/json"}
        return download(grants.export(sid,format,version,allow_draft),sid+"."+format,types[format])
