"""Reader entry points for citation rounds and explicitly selected full-text expansion."""
from __future__ import annotations

import csv
import io
import math
import re
from typing import Literal

from fastapi import Query
from pydantic import BaseModel,ConfigDict,Field
from litgraph.store import now
from litgraph.providers import normalize_doi
from review_writing.store import digest
from .citation_map import CitationMap,JOURNALS,jname,factor_key
from .expansion import KIND

Direction=Literal['references','citations','both']


class Strict(BaseModel):
    model_config=ConfigDict(extra='forbid',str_strip_whitespace=True)


class Seed(Strict):
    seed:str=Field(min_length=1,max_length=1000)
    direction:Direction='references'
    depth:int=Field(default=3,ge=0,le=20)


class Selection(Seed):
    request_id:str=Field(min_length=1,max_length=180)
    snapshot:str=Field(min_length=64,max_length=64)
    paper_ids:list[str]=Field(min_length=1,max_length=50000)


class Factors(Strict):
    text:str=Field(min_length=5,max_length=6000000)
    save:bool=False


def parse_journals(raw):
    raw=raw.lstrip('\ufeff').strip()
    if not raw:raise ValueError('请提供期刊指标表及列名')
    columns=csv.DictReader(io.StringIO(raw),delimiter='\t' if '\t' in raw.splitlines()[0] else ',')
    titles={'journal','title','journal name','journal title','期刊','期刊名','期刊名称'}
    keys={'journal':titles,'year':{'year','年份','年度','jcr year','jif year'},'issn':{'issn','eissn','e-issn'},
          'value':{'jif','impact factor','影响因子','journal impact factor'}}
    entries=[];seen={}
    for index,src in enumerate(columns,2):
        row={k.strip().casefold():(v or '').strip() for k,v in src.items() if k}
        get=lambda key:next((v for k,v in row.items() if k in keys[key] and v),'')
        if not any(row.values()):continue
        venue=get('journal');issn=get('issn')
        if not (venue or issn) or len(venue)>500 or issn and not re.fullmatch(r'\d{4}-?\d{3}[xX0-9]',issn):
            raise ValueError(f'第 {index} 行请填写期刊名或有效 ISSN')
        try:year=int(get('year'));value=float(get('value'))
        except ValueError:raise ValueError(f'第 {index} 行的年份或影响因子无效') from None
        if not (1900<=year<=2100 and math.isfinite(value) and 0<=value<=10000):
            raise ValueError(f'第 {index} 行的年份或影响因子超出范围')
        for key in filter(None,[factor_key(None,venue),factor_key(issn,'')]):
            if (key,year) in seen and value!=seen[key,year]:raise ValueError(f'第 {index} 行与同年记录冲突')
            seen[key,year]=value
        entries.append(dict(journal=venue,issn=issn,year=year,value=value))
        if len(entries)>50000:raise ValueError('一次最多导入 50000 行')
    if not entries:raise ValueError('没有可识别的数据行')
    return entries


def search(service,q,limit):
    word=q.strip().casefold();doi=normalize_doi(word)
    with service.lab.store.tx() as db:
        rows=db.execute("""WITH live(pid) AS MATERIALIZED (
                SELECT DISTINCT coalesce(a.paper_id,json_extract(r.data,'$.paper_id'))
                FROM records r LEFT JOIN aliases a ON a.alias=json_extract(r.data,'$.paper_id')
                WHERE r.kind='readings' AND json_extract(r.data,'$.status')='ready')
            SELECT p.id,coalesce(json_extract(p.data,'$.title'),p.id) AS title,
                   json_extract(p.data,'$.doi') AS doi, json_extract(p.data,'$.year') AS year,
                   live.pid IS NOT NULL AS ready
            FROM papers p LEFT JOIN live ON live.pid=p.id
            WHERE ?='' OR lower(json_extract(p.data,'$.doi'))=?
                OR instr(lower(json_extract(p.data,'$.title')),?)>0
            ORDER BY coalesce(lower(json_extract(p.data,'$.doi'))=?,0) DESC,
                     ready DESC,p.rowid DESC LIMIT ?""",(word,doi or word,word,doi or word or ' ',limit)).fetchall()
    return [dict(row) for row in rows]


def mount(router,service):
    maps=CitationMap(service)
    service.citation_map=maps
    lab=service.lab

    @router.get('/citation-map/search')
    def lookup(q:str=Query('',max_length=600),limit:int=Query(18,ge=1,le=60)):
        return {'items':search(service,q,limit)}

    @router.get('/citation-map')
    def view(seed:str,direction:Direction='references',depth:int=Query(3,ge=0,le=20),refresh:bool=False):
        return maps.build(seed,direction,depth,refresh)

    @router.post('/citation-map/factors')
    def factors(body:Factors):
        entries=parse_journals(body.text)
        if body.save:
            service.lab.store.put(JOURNALS,{'id':'local','rows':entries,'updated_at':now()})
            maps.invalidate()
        return {'count':len(entries),'sample':entries[:4],'saved':body.save}

    @router.post('/citation-map/grow')
    def grow(body:Seed):
        """Reuse graph job budgets and durable provider cursors. Do not start a PDF job."""
        p=lab.paper(body.seed)
        if not (p.get('doi') or any((p.get('ids') or {}).get(k) for k in ('semantic_scholar','openalex'))):
            raise ValueError('该题录没有可用于在线追溯的 DOI 或文献平台标识，可继续查看本地引用')
        pid=p['id']
        steps=body.depth or (10 if body.direction=='citations' else 20)
        if body.direction=='citations':steps=min(steps,10)
        # Separate graphs for each mode prevent a resumed, older traversal
        # from silently using the opposite direction or an automatic download.
        gid='g_chain_'+digest([pid,body.direction,steps])[:22]
        with service.lock:
            try:lab.store.get('graphs',gid)
            except KeyError:
                title=p.get('title') or p.get('doi') or pid
                label={'references':'溯源','citations':'后续','both':'双向关联'}[body.direction]
                lab.store.put('graphs',{'id':gid,'seed_id':pid,'title':label+' · '+title,
                    'topic':title,'exclude':'','created_at':now(),'updated_at':now(),'schema_version':1})
            lab.store.add_node(gid,pid)
            previous=next((v for v in lab.jobs(gid,kind='expand') if v['status'] in {'running','queued','pausing','partial','paused'}),None)
            if previous and previous['status'] in {'running','queued','pausing'}:job=previous
            else:
                job=lab.expand(gid,paper_id=pid,backward_depth=steps if body.direction!='citations' else 0,
                    forward_depth=min(steps,10) if body.direction!='references' else 0,
                    max_nodes=250,max_requests=32,max_seconds=70,download_limit=0)
        return {'id':job['id'],'graph_id':gid,'status':job['status'],'depth':steps}

    @router.get('/citation-map/tasks/{jid}')
    def task(jid:str):
        j=lab.job(jid)
        if j['kind']!='expand' or not str(j.get('graph_id')).startswith('g_chain_'):raise KeyError(jid)
        if j['status'] not in ('running','queued','pausing'):maps.invalidate()
        result=j.get('result') or {}
        return {'id':jid,'status':j['status'],'message':j.get('message'),'error':j.get('error'),
                'added':result.get('added_nodes',0),'warnings':result.get('warnings',[])[:4],
                'remaining':result.get('remaining_branches',0),'metadata':result.get('remaining_metadata',0),
                'reason':result.get('stop_reason')}

    @router.post('/citation-map/download')
    def download(body:Selection):
        request='citation-selection:'+body.request_id
        ids=list(dict.fromkeys(body.paper_ids))
        intent=digest([body.seed,body.direction,body.depth,body.snapshot,sorted(ids)])
        with service.lock:
            for item in lab.store.project(KIND,('id','request_id','selection_hash')):
                if item['request_id']!=request:continue
                if item['selection_hash']!=intent:raise ValueError('相同请求的下载范围已变化')
                return {'id':item['id'],'count':len(ids),'reused':True}
        data=maps.build(body.seed,body.direction,body.depth)
        if body.snapshot!=data['snapshot']:raise ValueError('引用关系已有变化，请刷新并重新核对选文')
        candidates={p['id']:p for p in data['papers'] if p['round']>0}
        if not set(ids)<=candidates.keys():raise ValueError('只可下载当前引用关系中的文献')
        seed=lab.paper(data['seed'])
        result=service.expansion.from_map(seed,body.direction,[candidates[k] for k in ids],request,intent)
        return {'id':result['id'],'count':len(ids),'reused':False}
