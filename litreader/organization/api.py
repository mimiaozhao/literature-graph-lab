"""Library organization APIs; reuse the existing single LiteratureLab service."""
from typing import Literal
from pydantic import BaseModel,ConfigDict,Field


class Body(BaseModel):model_config=ConfigDict(extra='forbid')
class CatalogueQuery(Body):
    filters:dict=Field(default_factory=dict)
    refresh:bool=False
    offset:int=Field(0,ge=0)
    limit:int=Field(30,ge=1,le=100)
class Tag(Body):
    facet:str
    label:str=Field(min_length=1,max_length=80)
    aliases:list[str]=Field(default_factory=list,max_length=50)
    expected_revision:int=Field(ge=0)
    tag_id:str|None=None
class Merge(Body):
    source_id:str
    target_id:str
    expected_revision:int=Field(ge=0)
class View(Body):
    title:str=Field(min_length=1,max_length=120)
    filters:dict
    expected_revision:int=Field(ge=0)
    view_id:str|None=None
class Batch(Body):
    paper_ids:list[str]=Field(min_length=1,max_length=100)
    action:Literal['accept','reject','restore','accept_suggestions','reading_state','starred','add_topic','remove_topic']
    expected_revision:int=Field(ge=0)
    tag_ids:list[str]=Field(default_factory=list,max_length=50)
    value:str|bool|None=None
    topic_id:str|None=None


def mount(router,service):
    organization=service.knowledge.organization
    @router.post('/library/catalog/query')
    def query(body:CatalogueQuery):return organization.query(**body.model_dump())
    @router.get('/library/catalog/registry')
    def registry():return organization.registry()
    @router.get('/library/catalog/paper')
    def paper(paper_id:str):return organization.paper(paper_id)
    @router.post('/library/catalog/batch')
    def batch(body:Batch):return organization.batch(**body.model_dump())
    @router.post('/library/catalog/tags')
    def tag(body:Tag):return organization.save_tag(**body.model_dump())
    @router.post('/library/catalog/tags/merge')
    def merge(body:Merge):return organization.merge_tags(**body.model_dump())
    @router.post('/library/catalog/views')
    def save_view(body:View):return organization.save_view(**body.model_dump())
    @router.delete('/library/catalog/views/{view_id}')
    def delete_view(view_id:str,expected_revision:int):return organization.delete_view(view_id,expected_revision)
