"""Only session-specific endpoints; library/download/config APIs remain shared."""
from typing import Literal
from pydantic import BaseModel,ConfigDict,Field,model_validator
from fastapi import Request as HttpRequest
from .models import Coverage,Direction
from .presentation import progress,graph,materials


class Request(BaseModel):
    model_config=ConfigDict(extra='forbid')


class Create(Request):
    request_id:str|None=Field(None,min_length=1,max_length=200)
    clarify_first:bool=False
    proposition:str=Field(min_length=1,max_length=20000)
    scope_in:list[str]=Field(default_factory=list,max_length=100)
    scope_out:list[str]=Field(default_factory=list,max_length=100)
    year_from:int|None=Field(None,ge=1000,le=9999)
    year_to:int|None=Field(None,ge=1000,le=9999)


class Revise(Request):
    expected_revision:int=Field(ge=1)
    clarify_first:bool|None=None
    proposition:str|None=Field(None,min_length=1,max_length=20000)
    aspects:list[dict]|None=None
    scope_in:list[str]|None=None
    scope_out:list[str]|None=None
    year_from:int|None=Field(None,ge=1000,le=9999)
    year_to:int|None=Field(None,ge=1000,le=9999)
    clarification_id:str|None=None
    clarification_answers:list[dict]|None=Field(None,min_length=1,max_length=3)
    clarification_action:Literal['continue','defer_remaining','finish']|None=None

    @model_validator(mode='after')
    def clarification_target(self):
        if self.clarification_action=='finish':
            if not self.clarification_id or self.model_fields_set-{'expected_revision','clarification_id','clarification_action'}:
                raise ValueError('Finish clarification separately from other edits')
        elif self.clarification_answers is not None:
            if not self.clarification_id or self.model_fields_set-{'expected_revision','clarification_id','clarification_answers','clarification_action'}:
                raise ValueError('Submit clarification answers separately from other edits')
        elif self.clarification_id is not None or self.clarification_action is not None:raise ValueError('Clarification answers required')
        return self


class Annotation(Request):
    expected_revision:int=Field(ge=1)
    comparison_id:str|None=None
    paper_id:str|None=None
    note:str=Field('',max_length=8000)
    excluded:bool=False
    coverage:Coverage|None=None
    direction:Direction|None=None

    @model_validator(mode='after')
    def target(self):
        if bool(self.comparison_id)==bool(self.paper_id):raise ValueError('Choose a comparison or paper')
        return self


def mount(router,service):
    flow=service.novelty

    @router.post('/novelty')
    def create(body:Create):return flow.create(**body.model_dump())

    @router.get('/novelty')
    def sessions():
        return {'sessions':flow.store.project('reader_novelty',('id','revision','proposition','phase','created_at','updated_at'))}

    @router.get('/novelty/{sid}/history/{index}')
    def history(sid:str,index:int):
        s=flow.get(sid)
        if not 0<=index<len(s['history']):raise ValueError('UNKNOWN_HISTORY_VERSION')
        return flow.store.payload(s['history'][index])

    @router.get('/novelty/{sid}')
    def session(sid:str,view:Literal['full','progress','graph','materials']='full',comparison_id:str|None=None):
        s=flow.get(sid)
        if view=='progress':return {'id':sid,'revision':s['revision'],'progress':progress(s),'updated_at':s['updated_at']}
        if view=='graph':return graph(flow,s)
        if view=='materials':
            row=None
            if comparison_id:
                row=next((c for c in s['comparisons'] if c['id']==comparison_id),None)
                if row is None:raise ValueError('UNKNOWN_COMPARISON')
            data=materials(flow,s,reading_id=row['reading_id'] if row else None)
            if row:
                data['evidence']=[e for e in data['evidence'] if e['id'] in row['evidence_ids']]
                data['papers']=[p for p in data['papers'] if p['reading_id']==row['reading_id']]
                data['cards']={row['reading_id']:data['cards'].get(row['reading_id'],[])}
                ids={e.get('card_id') for e in data['evidence']}
                data['cards'][row['reading_id']]=[c for c in data['cards'][row['reading_id']] if c['id'] in ids]
            return data
        return {**flow.public(s),'graph':graph(flow,s)}

    @router.put('/novelty/{sid}')
    def revise(sid:str,body:Revise):
        if body.clarification_action=='finish':
            from .clarification_rounds import finish
            return finish(flow,sid,body.expected_revision,body.clarification_id)
        if body.clarification_answers is not None:
            from .clarification import apply
            return apply(flow,sid,body.expected_revision,body.clarification_id,body.clarification_answers,body.clarification_action)
        return flow.revise(sid,**body.model_dump(exclude_unset=True,exclude={'clarification_id','clarification_answers','clarification_action'}))

    @router.put('/novelty/{sid}/annotations')
    def annotation(sid:str,body:Annotation):
        values=body.model_dump()
        if values.pop('paper_id'):
            return flow.exclude_paper(sid,body.paper_id,body.expected_revision,body.excluded,body.note)
        return flow.annotate(sid,**values)

    @router.post('/novelty/{sid}/control/{action}')
    def control(sid:str,action:Literal['pause','resume','cancel','enrich','use_available','clarify','skip_clarification','refresh_assessment'],expected_revision:int|None=None):
        return flow.control(sid,action,expected_revision)

    @router.post('/novelty/{sid}/export')
    def export(sid:str,request:HttpRequest):
        from .exporting import export_session
        return export_session(flow,flow.get(sid),str(request.base_url).rstrip('/'))
