"""Shared organization, raw PDF reading and evidence-network endpoints."""
from typing import Literal
from fastapi import Query
from pydantic import BaseModel,ConfigDict,Field

class Body(BaseModel):model_config=ConfigDict(extra='forbid')
class Topic(Body):
    title:str=Field(min_length=1,max_length=300)
    parent_id:str|None=None
    description:str=Field('',max_length=8000)
    topic_id:str|None=None
    expected_revision:int=Field(0,ge=0)
    node_type:Literal['topic','question','concept','method','condition']='topic'
class Note(Body):
    paper_id:str
    data:dict
    expected_revision:int=Field(0,ge=0)
class Papers(Body):paper_ids:list[str]=Field(min_length=1,max_length=20)
class Relation(Body):
    source:str
    target:str
    kind:Literal['supports','refutes','comparable','different_conditions']
    reason:str=Field(min_length=1,max_length=8000)
    conditions:str=Field('',max_length=8000)
class CorpusBuild(Body):
    expected_revision:int=Field(ge=0)
    request_id:str=Field(min_length=1,max_length=200)
class CorpusControl(Body):
    expected_revision:int=Field(ge=1)
    action:Literal['pause','resume','cancel','review_outline']

def mount(router,service):
    library=service.knowledge
    from .organization.api import mount as mount_organization
    mount_organization(router,service)
    @router.get('/library')
    def papers(q:str='',topic:str='',tag:str='',state:str='',starred:bool=False,fulltext:Literal['available','missing','all']='available',offset:int=Query(0,ge=0),limit:int=Query(30,ge=1,le=200),field:str='',batch:str=''):
        return library.library(q,topic,tag,state,starred,offset,limit,fulltext,field=field,batch=batch)
    @router.get('/library/detail')
    def detail(paper_id:str):return library.detail(paper_id)
    @router.get('/library/inventory')
    def inventory(fulltext:Literal['available','missing','all']='available'):
        return library.inventory(fulltext)
    @router.get('/knowledge/corpus-tree')
    def corpus_tree(summary:bool=False):return service.corpus_tree.public(summary=summary)
    @router.get('/knowledge/corpus-tree/evidence')
    def corpus_tree_evidence(snapshot_id:str,paper_id:str|None=None,direction_id:str|None=None):
        return service.corpus_tree.evidence(snapshot_id,paper_id=paper_id,direction_id=direction_id)
    @router.post('/knowledge/corpus-tree/build')
    def corpus_tree_build(body:CorpusBuild,summary:bool=False):return service.corpus_tree.create(**body.model_dump(),summary=summary)
    @router.post('/knowledge/corpus-tree/{sid}/control')
    def corpus_tree_control(sid:str,body:CorpusControl,summary:bool=False):return service.corpus_tree.control(sid,**body.model_dump(),summary=summary)
    @router.put('/library/annotation')
    def annotate(body:Note):return library.annotate(**body.model_dump())
    @router.get('/knowledge/topics')
    def topics():return {'topics':library.topics()}
    @router.post('/knowledge/topics')
    def topic(body:Topic):return library.save_topic(**body.model_dump())
    @router.get('/knowledge/network')
    def network(topic:str='',paper_id:str|None=None,offset:int=Query(0,ge=0),limit:int=Query(30,ge=1,le=100),include_citations:bool=False):
        return library.network(topic,paper_id,offset,limit,include_citations)
    @router.post('/knowledge/compare')
    def compare(body:Papers):return library.compare(body.paper_ids)
    @router.post('/knowledge/relations')
    def relation(body:Relation):return library.relation(**body.model_dump())
