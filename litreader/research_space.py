"""A research context links tasks; only a frozen working set can grant access to a source."""
from __future__ import annotations
from copy import deepcopy
import json,re
from typing import Literal
from pydantic import BaseModel,ConfigDict,Field
from litgraph.store import dumps,now
from review_writing.store import digest
from litreading.rag_engine import search_terms

CONTEXT="reader_research_context"
SETS="reader_evidence_sets"
LINKS={'dualrag_review':'review','reader_grant_proposals':'proposals','reader_evidence_traces':'trace','reader_novelty':'novelty','reader_expansions':'expansion'}
BUDGETS={'quick':(12,2),'deep':(30,3),'writing':(60,4),'intensive':(120,6)}


class GuideChoice(BaseModel):
    model_config=ConfigDict(extra='forbid',str_strip_whitespace=True)
    key:str=Field(min_length=1,max_length=48,pattern=r'^[A-Za-z][A-Za-z0-9_-]*$')
    focus:str=Field(min_length=1,max_length=100)
    choice:str=Field(min_length=1,max_length=240)


class ReviewGuide(BaseModel):
    """A single submitted writing brief, without a server-side conversation loop."""
    model_config=ConfigDict(extra='forbid',str_strip_whitespace=True)
    thesis:str=Field(min_length=1,max_length=900)
    turns:int=Field(ge=0,le=19)
    answers:list[GuideChoice]=Field(default_factory=list,max_length=19)

    def model_post_init(self,context):
        if len(self.answers)>self.turns or len({x.key for x in self.answers})!=len(self.answers):
            raise ValueError('引导记录重复或超过已完成的提问次数')


class Options(BaseModel):
    model_config=ConfigDict(extra='forbid')
    context_id:str|None=Field(None,max_length=100)
    set_id:str|None=Field(None,max_length=100)
    directions:list[str]=Field(default_factory=list,max_length=400)
    mode:Literal['quick','deep','writing','intensive','custom']='writing'
    papers:int=Field(60,ge=1,le=500)
    rounds:int=Field(4,ge=1,le=10)
    external:bool=True
    structure:Literal['auto','mechanism','route','timeline','problem']='auto'
    grant_type:Literal['science','engineering','general']='science'
    novelty_id:str|None=Field(None,max_length=120)
    review_id:str|None=Field(None,max_length=120)
    guide:ReviewGuide|None=None


def settings(options,minimum=1):
    obj=Options.model_validate(options).model_dump()
    if obj['guide'] is None:obj.pop('guide')
    n,r=BUDGETS.get(obj['mode'],(obj['papers'],obj['rounds']))
    if obj['mode']=='custom' and n<minimum:raise ValueError('自定义核查上限小于最低实际引用要求')
    obj.update(papers=n if obj['mode']=='custom' else max(n,minimum*2),rounds=r)
    return obj


def _get(db,kind,key):
    row=db.execute('SELECT data FROM records WHERE kind=? AND id=?',(kind,key)).fetchone()
    if not row:raise ValueError('记录已不存在，请刷新后重试')
    return json.loads(row[0])


def save_record(service,kind,key,expected,changes,*,create=False):
    with service.lock,service.lab.store.tx() as db:
        db.execute('BEGIN IMMEDIATE')
        if create:
            old=db.execute('select data from records where kind=? and id=?',(kind,key)).fetchone()
            if old:
                data=json.loads(old[0])
                if data['request_hash']!=digest(changes):raise ValueError('同一请求不可使用不同参数')
                return data
            record={'id':key,'revision':0,'created_at':now(),'request_hash':digest(changes)}
        else:record=_get(db,kind,key)
        if record['revision']!=expected:raise ValueError('研究范围已更新，请刷新后再操作')
        record.update(changes,revision=expected+1,updated_at=now())
        db.execute('INSERT OR REPLACE INTO records VALUES(?,?,?)',(kind,key,dumps(record)))
        return record


def create_context(service,question,request_id,**fields):
    question=question.strip()
    if not question:raise ValueError('请填写研究问题')
    key='context_'+digest(request_id)[:24]
    return save_record(service,CONTEXT,key,0,dict(question=question,**fields),create=True)


def bind_context(db,s,kind):
    """Called inside the same immediate transaction as the new workflow record."""
    opts=s.get("options",{})
    cid=opts.get('context_id') or 'context_'+digest(s['id'])[:24]
    if not opts.get('context_id'):
        context={'id':cid,'question':s['question'],'created_at':now(),'revision':0,'links':[],'sets':[],
                 'scope_in':s.get('scope_in',[]),'scope_out':s.get('scope_out',[]),'directions':opts.get('directions',[]),
                 'external':opts.get('external',True)}
    else:context=_get(db,CONTEXT,cid)
    links=context.setdefault('links',[])
    for link in [{'kind':kind,'id':s['id']},*(
            {'kind':target,'id':key} for target,key in [
                ('reader_novelty',opts.get('novelty_id')),('dualrag_review',opts.get('review_id')),
                ('reader_evidence_traces',s.get('trace_id') or s.get('evidence_trace_id'))] if key)]:
        if link['id']!=s['id']:_get(db,link['kind'],link['id'])
        if link not in links:links.append(link)
    if opts.get('set_id'):
        _get(db,SETS,opts['set_id'])
        if opts['set_id'] not in context.setdefault('sets',[]):context['sets'].append(opts['set_id'])
    context.update(updated_at=now(),revision=context['revision']+1)
    db.execute('INSERT OR REPLACE INTO records VALUES(?,?,?)',(CONTEXT,cid,dumps(context)))
    s['context_id']=cid


def current_map(service):
    tree=service.corpus_tree
    sid=tree.head().get('published_id')
    if not sid:return {}
    return tree._load_published(sid)['summary']


def preferred_directions(scope,query,primary=()):
    """Use meaningful overlap and independent hits, not single Chinese characters."""
    if scope['selected']:return scope['selected']
    common={'研究','模型','分析','比较','材料','方法','技术','技术路线','结构','设计','性能','应用','实验',
            '存在','条件','对比','影响','进展','如何','可以','不同','测试','基于','the','of','with','in','on','for','a','and'}
    def terms(text):
        return {w for w in search_terms(text) if len(w)>1 and w not in common
                and not re.search('[的与和及是在]',w)}
    query_terms=terms(query)
    scores=[]
    rows=list(primary)[:40]
    for key,n in scope['nodes'].items():
        count=sum(key in scope['papers'].get(pid,{}).get('paths',[]) for pid in rows)
        semantic=4*len(terms(n['title'])&query_terms)+1.5*len(terms(n.get('description') or '')&query_terms)
        eligibility=count>=max(2,len(rows)*.18)
        if not eligibility and (rows or semantic<1.5):continue
        scores.append((semantic+20*count/max(len(rows),1),key))
    return [k for _,k in sorted(scores,reverse=True)[:6]]


def map_scope(service,question,chosen=()):
    """Titles, membership and reading versions only. Classifications are not evidence."""
    current=current_map(service)
    nodes={n['id']:{k:n.get(k) for k in ('id','title','parent_id','count','level','description')} for n in current.get('directions',[])}
    selected=list(dict.fromkeys(chosen))
    if set(selected)-nodes.keys():raise ValueError('所选研究方向已失效，请刷新研究地图')
    papers={}
    for row in current.get('papers',[]):
        paths=set()
        for leaf in row['direction_ids']:
            while leaf in nodes and leaf not in paths:
                paths.add(leaf);leaf=nodes[leaf]['parent_id']
        papers[row['id']]={'version':row['reading_id'],'paths':sorted(paths)}
    scope={'id':current.get('id'),'nodes':nodes,'papers':papers,'selected':selected}
    return {**scope,'preferred':preferred_directions(scope,question)}


def filter_scope(snapshot,scope):
    targets=set(scope['selected'])
    if not targets:return snapshot
    ids={pid for pid,row in scope['papers'].items() if targets.intersection(row['paths'])}
    return {key:{pid:r for pid,r in snapshot[key].items() if pid in ids} for key in ('readings','pdfs')}


def coverage(scope,eligible,checked=(),cited=(),candidates=None):
    sets=[set(eligible),set(eligible if candidates is None else candidates),set(checked),set(cited)]
    keys=('eligible','candidates','checked','cited')
    rows={n:{**node,**dict.fromkeys(keys,0),'preferred':n in scope['preferred']} for n,node in scope['nodes'].items()}
    other=dict.fromkeys(keys,0)
    for key,ids in zip(keys,sets):
        for pid in ids:
            path=scope['papers'].get(pid,{}).get('paths',[])
            if not path:other[key]+=1
            for node in path:rows[node][key]+=1
    return {'snapshot_id':scope['id'],'selected':scope['selected'],'directions':list(rows.values()),
            'unmapped':other,**dict(zip(keys,map(len,sets)))}


def evidence_set(service, title, entries, request_id):
    """Freeze only checked references and version identities. Revalidate when consumed."""
    items=[]
    seen=set()
    for e in entries:
        rid=e['reading_id']
        if rid.startswith('pdf:'):
            from review_writing.pdf_sources import snapshot_pdf
            snap=snapshot_pdf(service.lab,rid)
            item={k:snap.get(k) for k in ('paper_id','reading_id','pdf_sha256','title','file_id')}
        else:
            rec=service.lab.reading.get(rid)
            if rec['status']!='ready' or not rec.get('validation',{}).get('ok'):raise ValueError('只能添加已核验的阅读版本')
            pid=service.lab.canonical_paper_id(rec['paper_id'])
            item={'paper_id':pid,'reading_id':rid,'title':service.lab.paper(pid).get('title') or pid,
                  **{k:rec[k] for k in ('pdf_sha256','source_map_sha256','knowledge_sha256','source_version_id')}}
        item.update({k:e[k] for k in ('card_id','node_id','page','quote','note') if e.get(k)})
        key=digest(item)
        if key not in seen:items.append(item);seen.add(key)
    if not items:raise ValueError('证据集合不可为空')
    if len({r['paper_id'] for r in items})!=len({r['reading_id'] for r in items}):
        raise ValueError('同一篇论文只能使用一个阅读版本')
    return save_record(service,SETS,'set_'+digest(request_id)[:24],0,{'title':title.strip(),'items':items},create=True)


def pinned(service,sid):
    items=service.lab.store.get(SETS,sid)['items']
    for e in items:
        if e.get('file_id'):
            from .evidence_sources import file_version
            f,_=file_version(service.lab,e['file_id'],e['pdf_sha256'])
            if service.lab.canonical_paper_id(f['paper_id'])!=e['paper_id']:raise ValueError('集合中的论文身份已变化')
        else:
            rec=service.lab.reading.get(e['reading_id'])
            if service.lab.canonical_paper_id(rec['paper_id'])!=e['paper_id']:raise ValueError('集合中的论文身份已变化')
            if rec['status']!='ready' or not rec.get('validation',{}).get('ok') or any(
                    e.get(k)!=rec.get(k) for k in ('pdf_sha256','knowledge_sha256','source_map_sha256','source_version_id')):
                raise ValueError('集合中有阅读版本已变更，请重新核对原文')
    return items


def coerce_budget(params):
    if not params:return {}
    opts=settings(params)
    return {'options':opts,'workflow_version':2}
