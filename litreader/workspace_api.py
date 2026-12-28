"""Read and write the thin cross-view context without creating a second paper library."""
from __future__ import annotations
from typing import Literal
from collections import Counter
import json
from datetime import datetime,timezone
import re
from fastapi import Query
from pydantic import BaseModel,ConfigDict,Field

from . import manuscript, revisions
from .research_space import (CONTEXT, SETS, LINKS, create_context, save_record, coverage,
                             evidence_set, map_scope, current_map)
from .source_suggestions import KIND as DISCOVERY
from review_writing.store import digest


class Body(BaseModel):
    model_config=ConfigDict(extra='forbid')


class Request(Body):
    request_id:str=Field(min_length=1,max_length=200)


class Edit(Body):
    expected_revision:int=Field(ge=0)


class ContextCreate(Request):
    question:str=Field(min_length=1,max_length=4000)
    directions:list[str]=Field(default_factory=list,max_length=400)
    external:bool=True


class Link(Edit):
    kind:str
    id:str=Field(min_length=1,max_length=180)


class Entry(Body):
    reading_id:str=Field(min_length=1,max_length=500)
    page:int|None=Field(None,ge=1)
    node_id:str|None=None
    card_id:str|None=None
    quote:str|None=Field(None,max_length=8000)
    note:str|None=Field(None,max_length=2000)


class SetCreate(Request):
    title:str=Field(min_length=1,max_length=200)
    entries:list[Entry]=Field(min_length=1,max_length=5000)


class Discover(Request):
    keywords:list[str]=Field(min_length=1,max_length=12)
    expected_revision:int


class Download(Request,Edit):
    selected:list[str]=Field(min_length=1,max_length=720)


class PolicyChange(Edit):
    rules:manuscript.Rules


class ParagraphChange(Body):
    pos:tuple[int,int,int]
    row_hash:str=Field(min_length=1,max_length=128)
    text:str=Field(min_length=1,max_length=12000)
    refs:list[str]=Field(min_length=1,max_length=500)


class Change(Request,Edit):
    action:Literal['edit','accept','undo','restore','audit','batch','suggest']
    changes:list[ParagraphChange]|None=Field(None,min_length=1,max_length=40)
    pos:tuple[int,int,int]|None=None
    text:str|None=Field(None,max_length=12000)
    refs:list[str]|None=Field(None,max_length=500)
    row_hash:str|None=None
    version_id:str|None=None


class StyleSample(Body):
    text:str=Field(min_length=1,max_length=80000)


class Task(Edit):
    id:str
    kind:str


class BatchRequest(Request):
    tasks:list[Task]=Field(min_length=1,max_length=100)
    action:Literal['pause','resume','cancel']


FLOWS={'dualrag_review':('dual_review','综述','review'),
       'reader_grant_proposals':('proposals','申报书','proposals'),
       'reader_evidence_traces':('evidence_trace','追查','trace'),
       'reader_novelty':('novelty','查新','novelty'),
       'reader_expansions':('expansion','扩充','expansion'),
       'reader_corpus_trees':('corpus_tree','研究地图','research-map'),
       'reader_batches':('batch','处理与下载','processing'),
       DISCOVERY:('suggestions','外部补检','library')}


def explain(reason):
    patterns=[
      (r'PROTECTED|PROSE_INCOMPLETE|残句|截断','改写改变了受保护内容或句子未写完','保留原文，核对该段后重试'),
      (r'INPUT_TOO_LARGE|超出字节|材料过长|OVERSIZE','该批材料超出模型容量','已保留已完成的批次，按更小的批次重试'),
      (r'LIMIT|quota|429|冷却','模型或数据源额度暂不可用','等待额度恢复后继续，已有结果保留'),
      (r'LOGIN|AUTH|401|403|权限','登录或访问权限需要核对','检查账号或校园访问权限，再继续'),
      (r'VERSION_CHANGED|STALE|来源变化','原文、模板或任务版本已变化','核对版本并重新选择对应材料'),
      (r'PDF|FILE|原文|附件','原始文件或证据未通过核对','核对关联文献的正文与页码'),
      (r'TIMEOUT|NETWORK|连接|超时','网络或模型响应超时','网络恢复后从上一次成功步骤继续'),
      (r'INVALID|FORMAT|JSON|SCHEMA','模型返回格式或内容未通过校验','查看该批次的具体问题，保留有效输入再试')]
    for pattern,title,action in patterns:
        if re.search(pattern,reason or '',re.I):return title,action
    return ('此步骤尚未完成','打开对应工作区，查看详情后继续')


def batch_revision(row):
    # Old batch records do not have a revision counter. Use a stable positive
    # 48-bit value so a browser cannot resume a batch changed since it was shown.
    return int(digest([row['id'],row['updated_at'],row['status']])[:12],16)


def batch_information(service,row):
    def array(key):
        data=row.get(key) or []
        return json.loads(data) if isinstance(data,str) else data
    ids=array('paper_ids')
    detail=array('items')
    errors=array('errors')
    failed=[item for item in detail if item.get('status')=='failed']
    focus=[x.get('paper_id') for x in failed+errors if isinstance(x,dict) and x.get('paper_id')] or ids
    label=''
    if focus:
        with service.lab.store.tx() as db:
            found=db.execute("SELECT json_extract(data,'$.title') FROM papers WHERE id=?",(focus[0],)).fetchone()
        label=(found[0] if found and found[0] else focus[0])
    if len(ids)>1:label+=f'　共 {len(ids)} 篇'
    count=len({v['paper_id'] for v in detail if v.get('status') in ('completed','skipped') and v.get('paper_id')})
    error=next((str(v['error']) for v in failed+errors if isinstance(v,dict) and v.get('error')),'')
    return {'title':label,'total':len(ids),'completed':count,'failed':len(failed),'detail_error':error,
            'process':row['kind']=='process' or bool(row.get('process')),'revision':batch_revision(row),
            'task_label':('仅下载正文' if not row.get('process') else '下载与解读') if row['kind']=='download' else '文献解读'}


def diagnose(service):
    items=[]
    store=service.lab.store
    for kind,(name,label,view) in FLOWS.items():
        fields=('id','revision','phase','execution_status','status','updated_at','created_at','error',
                'question','proposition','prompt','chapter','cursor','total','completed','batch_index','task_id','due','context_id')
        if name=='batch':fields+=('paper_ids','items','errors','kind','process')
        if name=='expansion':fields+=('stop_reason',)
        for row in store.project(kind,fields):
            state=row['execution_status'] or row['status']
            if not state:continue
            updated=row['updated_at'] or row['created_at'] or ''
            category='action' if state in ('failed','partial','waiting_user','needs_attention','awaiting_confirmation','draft','paused') else (
                     'active' if state in ('running','queued') else 'archive')
            extra=batch_information(service,row) if name=='batch' else {}
            reason=str(row['error'] or extra.get('detail_error') or '')
            diagnosis,advice=explain(reason) if reason else ('','')
            if state=='draft' and not reason:advice='查看缺口和审核意见，按需修订'
            if state=='awaiting_confirmation':advice='确认框架后继续写作'
            operations=[]
            if state in ('running','queued'):operations=['pause','cancel']
            if state in ('paused','failed'):operations=['resume','cancel']
            if state in ('waiting_user','partial') and kind in ('reader_batches',DISCOVERY,'reader_expansions'):
                operations=['resume','cancel']
            if kind=='reader_grant_proposals' and row['phase']=='framework_review':operations=['cancel']
            if state=='awaiting_confirmation':operations=['cancel']
            if name=='expansion' and state in ('waiting_user','idle','partial') and row['phase'] in ('round_review','round_strategy_review','partial','strategy_review'):
                category='decision'
                operations=['cancel'] if row['phase']!='partial' else []
                advice={'round_review':'请核对本轮候选或下载结果，再决定是否继续补检。',
                        'partial':'扩充已部分完成。请在原任务中核对额度、候选和下载结果。',
                        'strategy_review':'请核对本次检索策略。',
                        'round_strategy_review':'请确认下一轮检索策略。'}[row['phase']]
            if state=='awaiting_confirmation':category='decision'
            if name=='batch':
                if state in ('partial','paused','failed','waiting_user') and extra['process']:
                    operations=['cancel']
                    if not reason:advice='打开逐篇进度，核对是否需要下载或继续解读。'
                    elif '没有已核验的可用 PDF' in reason:
                        advice='缺少已核验的正文。请先补充对应 PDF，核对后仅重试缺少的条目。'
                    else:advice+='。在原批次中确认是否继续下载和解读。'
                row.update(total=extra['total'],completed=extra['completed'],revision=extra['revision'])
            items.append({'id':row['id'],'kind':kind,'name':name,'label':label,'view':view,'status':state,
                  'category':category,'title':(extra.get('title') or row['question'] or row['proposition'] or row['prompt'] or label)[:140],
                  'task_label':extra.get('task_label') or label,'failed_count':extra.get('failed',0),
                  'updated_at':updated,'stage':row['phase'],'revision':row['revision'] or 0,
                  'error':reason[:800],'diagnosis':diagnosis,'advice':advice,'operations':operations,
                  **{k:row[k] for k in ('chapter','cursor','batch_index','total','completed','task_id','due','context_id')}})
    return sorted(items,key=lambda r:r['updated_at'],reverse=True)


def control_tasks(service,body):
    result=[]
    for task in body.tasks:
        try:
            if task.kind not in FLOWS:raise ValueError('未知任务类型')
            name=FLOWS[task.kind][0]
            if task.kind=='reader_batches':
                with service.lock:
                    current=service.lab.store.get(task.kind,task.id)
                    if batch_revision(current)!=task.expected_revision:raise ValueError('批次状态已变化，请刷新')
                    if body.action=='resume' and (current['kind']=='process' or current.get('process')):
                        raise ValueError('本批可能启动解读，请进入逐篇进度确认重试范围')
                    service.control(task.id,body.action)
            elif name=='expansion' and body.action=='resume' and service.expansion.get(task.id)['phase'] not in ('paused','waiting_user','failed'):
                raise ValueError('请在扩充工作区确认下一轮范围和候选')
            else:getattr(service,name).control(task.id,body.action,task.expected_revision)
            result.append({'id':task.id,'ok':True})
        except (ValueError,KeyError,RuntimeError) as exc:
            result.append({'id':task.id,'ok':False,'error':str(exc)})
    return {'results':result}


def mount(router,service):
    store=service.lab.store
    @router.get('/language-rules')
    def rules():
        return {**manuscript.policy(service),'active':{
            'review':service.dual_review.prompts['dr_write'],'proposal':service.proposals.prompts['grant_section']}}
    @router.put('/language-rules')
    def configure(body:PolicyChange):
        return manuscript.save_policy(service,body.expected_revision,body.rules)
    @router.post('/language-rules/sample')
    def sample(body:StyleSample):
        sentences=[s.strip() for s in re.split(r'[。！？\n]+',body.text) if s.strip()]
        acronyms=Counter(re.findall(r'(?<![A-Za-z])[A-Z]{2,10}(?![A-Za-z])',body.text))
        return {'sentences':len(sentences),'average':round(sum(map(len,sentences))/max(1,len(sentences))),
                'paragraphs':len([s for s in body.text.splitlines() if s.strip()]),
                'terms':[a for a,n in acronyms.most_common(25) if n>1]}
    @router.get('/language-rules/terms')
    def terms(q:str=Query('',max_length=100)):
        with service.knowledge.db() as db:
            rows=db.execute("SELECT reading_id,card_id,json_extract(data,'$.title') title FROM cards").fetchall()
        chosen={}
        for rid,card,title in rows:
            if not title:continue
            for term in re.findall(r'[A-Z]{2,9}(?:-[A-Z]+)?|[\u3400-\u9fff]{2,10}(?:模量|应力|吸能|屈曲|刚度|效应|强度|方法|试验|模型)',title):
                if q.casefold() not in term.casefold():continue
                value=chosen.setdefault(term,{'term':term,'reading_id':rid,'card_id':card,'ids':set()})
                value['ids'].add(rid)
        return {'terms':sorted([{'count':len(x['ids']),**{k:v for k,v in x.items() if k!='ids'}} for x in chosen.values()],
                                key=lambda x:-x['count'])[:80]}
    @router.get('/research-contexts')
    def contexts():
        nodes=current_map(service)
        return {'items':store.list(CONTEXT),'map_id':nodes.get('id'),'directions':nodes.get('directions',[]),
                'novelty':store.project('reader_novelty',('id','proposition','execution_status')),
                'reviews':store.project('dualrag_review',('id','question','phase','execution_status'))}
    @router.post('/research-contexts')
    def create(body:ContextCreate):
        return create_context(service,**body.model_dump())
    @router.post('/research-contexts/{cid}/link')
    def link(cid:str,body:Link):
        if body.kind not in (*LINKS,SETS):raise ValueError('未知关联类型')
        store.get(body.kind,body.id)
        ctx=store.get(CONTEXT,cid)
        if body.kind==SETS:changes={'sets':list(dict.fromkeys([*ctx.get('sets',[]),body.id]))}
        else:
            row={'kind':body.kind,'id':body.id}
            links=ctx.get('links',[])
            changes={'links':links if row in links else [*links,row]}
        return save_record(service,CONTEXT,cid,body.expected_revision,changes)
    @router.get('/research-contexts/{cid}/coverage')
    def covered(cid:str):
        context=store.get(CONTEXT,cid)
        rows=[]
        for link in context.get('links',[]):
            record=store.get(link['kind'],link['id'])
            signal=record.get('map_coverage') if link['kind']=='reader_evidence_traces' else record.get('coverage')
            if isinstance(signal,dict) and 'directions' in signal:
                rows.append({**link,'coverage':signal,'stale':signal.get('snapshot_id')!=service.corpus_tree.head().get('published_id')})
        return {'context':context,'items':rows}
    @router.get('/evidence-sets')
    def sets():
        return {'items':store.list(SETS)}
    @router.post('/evidence-sets')
    def add_set(body:SetCreate):
        return evidence_set(service,**body.model_dump())
    @router.get('/research-contexts/{cid}/discovery')
    def results(cid:str):
        store.get(CONTEXT,cid)
        return {'items':[service.suggestions.view(s) for s in store.list(DISCOVERY) if s['context_id']==cid]}
    @router.post('/research-contexts/{cid}/discovery')
    def discover(cid:str,body:Discover):
        if body.expected_revision!=store.get(CONTEXT,cid)['revision']:raise ValueError('研究记录已更新')
        entry=service.suggestions.enqueue(cid,body.keywords,'指定问题补检')
        if not entry:raise ValueError('已关闭本项目或全局外部补检')
        return service.suggestions.view(entry)
    @router.post('/discovery/{key}/downloads')
    def download(key:str,body:Download):
        return service.suggestions.download(key,body.selected,body.expected_revision,body.request_id)

    def writing(prefix,flow):
        @router.get(prefix+'/{sid}/language-audits')
        def inspect(sid:str):
            s=flow.get(sid)
            if not s.get('drafts'):return {'ready':False}
            packet=manuscript.inspect(flow,s)
            status=manuscript.report_state(flow,s,packet)
            report=s.get('language_audit') or {}
            return {'ready':True,'report':report,'review_status':status,
                    'current':report.get('remaining',[]) if status['matched'] else packet['findings'],
                    'revision':s['revision'],'digest':packet['revision'],'last_edit_error':s.get('last_edit_error')}
        @router.get(prefix+'/{sid}/revisions')
        def versions(sid:str,version_id:str|None=None):
            latest=flow.get(sid)
            s=revisions.historical(flow,latest,version_id) if version_id else latest
            return {'versions':latest.get('versions',[]),'revision':latest['revision'],
                    'rows':revisions.rows(flow,s) if s.get('drafts') else [],
                    'paragraphs':revisions.rows(flow,s,paragraphs=True) if s.get('drafts') else [],
                    'rejected':s.get('last_rejected_edit'),
                    'history':s.get('edit_log',[]),'last_edit_error':s.get('last_edit_error')}
        @router.get(prefix+'/{sid}/revision-sources')
        def source_choices(sid:str,q:str=Query('',max_length=200),offset:int=Query(0,ge=0)):
            s=flow.get(sid)
            if not s.get('drafts'):return {'total':0,'items':[]}
            items=[x for x in revisions.available(flow,s) if q.casefold() in (' '.join([x['title'],x['preview'],x['id']])).casefold()]
            return {'total':len(items),'items':items[offset:offset+50]}
        @router.post(prefix+'/{sid}/revisions')
        def change(sid:str,body:Change):
            return revisions.request(flow,sid,body.expected_revision,**body.model_dump(exclude={'expected_revision'}))
    writing('/dual-reviews',service.dual_review)
    writing('/proposals',service.proposals)

    @router.get('/diagnostics')
    def diagnostics():
        return {'items':diagnose(service),'queue':service.scheduler.queue_state(),'index':service.search_engine.status()}
    @router.post('/diagnostics/control')
    def control(body:BatchRequest):
        key='tasks_'+digest(body.request_id)
        with service.lock:
            try:
                saved=store.get('reader_control_receipts',key)
            except KeyError:saved=None
            if saved:
                if saved['hash']!=digest(body.model_dump()):raise ValueError('重复提交的批量参数不一致')
                return saved['result']
            result=control_tasks(service,body)
            store.put('reader_control_receipts',{'id':key,'result':result,'hash':digest(body.model_dump())})
            return result
