"""Gap-driven metadata search. No files or reading jobs are created by discovery."""
from collections import Counter
import json
import re
import time
from litgraph.providers import ProviderError
from litgraph.search_text import doi_query, words
from litgraph.store import now,dumps
from review_writing.store import digest
from .manuscript import policy
from .research_space import CONTEXT, _get

KIND='reader_source_suggestions'
SOURCES=('openalex','crossref','semantic_scholar')
EXCLUDE=set('and are with under from for into between based through using used their new can than the its more paper study effect effects review research analysis approach recent different high performance applications design university laboratory engineering school company institute foundation center centre china state national funded university hospital corporation group department professor doctor project proposal grant private unpublished confidential research team address phone email funding budget confidential internal'.split())
WORD=re.compile(r'(?<![A-Za-z0-9_])[a-z]{3,26}(?![A-Za-z0-9_])')
def tokens(text):
    return list(dict.fromkeys(t for t in WORD.findall((text or '').lower()) if t not in EXCLUDE))


def public_queries(metadata,hints):
    """Only emit English technical tokens occurring across independent public paper titles.
    Do not send input questions, author names, numerical settings or any free-form text.
    """
    vocab=Counter()
    names=set()
    for meta in metadata:
        vocab.update(tokens(meta.get('title')))
        for a in meta.get('authors') or []:
            names.update(tokens(a if isinstance(a,str) else str(a.get('name') or a.get('display_name') or '')))
    safe={w for w,n in vocab.items() if n>=2 and w not in names}
    result=[]
    for hint in hints:
        terms=[w for w in tokens(hint) if w in safe]
        if len(terms)<2:continue
        q=' '.join(terms[:7])
        if q not in result:result.append(q)
        if len(result)==6:break
    return result


class Suggestions:
    def __init__(self,service):
        self.service=service
        self.store=service.lab.store

    def get(self,key):return self.store.get(KIND,key)

    def enqueue(self,cid,hints,reason,owner=None):
        if not policy(self.service)['rules']['external']:return None
        context=self.store.get(CONTEXT,cid)
        if not context.get('external',True):return None
        with self.store.tx() as db:
            meta=[{'title':title,'authors':json.loads(authors or '[]')} for title,authors in db.execute(
                """SELECT json_extract(data,'$.title'),json_extract(data,'$.authors') FROM papers
                   WHERE length(json_extract(data,'$.doi'))>0 AND json_type(data,'$.authors')='array'
                   ORDER BY id LIMIT 30000""")]
        queries=public_queries(meta,hints)
        key='suggest_'+digest([cid,owner] if owner else [cid,queries])[:24]
        state={'id':key,'revision':1,'context_id':cid,'owner':owner,'queries':queries,'reason':reason,
               'branches':[{'provider':p,'query':q,'cursor':None,'round':0,'failures':0,'due':0,'done':False}
                           for q in queries for p in SOURCES],
               'results':{},'log':[],'updated_at':now(),'created_at':now(),'phase':'discovery',
               'execution_status':'queued' if queries else 'waiting_user','due':0,
               'error':None if queries else '未能提取安全的公开技术词，已保留本地结果。'}
        with self.service.lock,self.store.tx() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT OR IGNORE INTO records VALUES(?,?,?)",(KIND,key,dumps(state)))
        self.service.scheduler.wake()
        return self.get(key)

    def control(self,key,action,revision):
        with self.service.lock,self.store.tx() as db:
            db.execute("BEGIN IMMEDIATE")
            state=_get(db,KIND,key)
            if revision!=state['revision']:raise ValueError('补检状态已改变')
            if state['execution_status'] in ('cancelled','completed'):raise ValueError('补检已结束')
            if action=='resume' and state['queries']:
                for b in state['branches']:
                    if b['failures']>=3:b.update(failures=0,done=False)
                status='queued'
            elif action in ('pause','cancel'):status='paused' if action=='pause' else 'cancelled'
            else:raise ValueError('补检条件未满足')
            state.update(revision=revision+1,execution_status=status,updated_at=now(),due=0)
            db.execute("UPDATE records SET data=? WHERE kind=? AND id=?",(dumps(state),KIND,key))
        self.service.scheduler.wake()
        return state

    def step(self,s):
        try:self._advance(s)
        except Exception as exc:
            s.update(execution_status='waiting_user',error='补检暂不可用，已保留本地证据。'+type(exc).__name__)
            self._commit(s)

    def _commit(self,s):
        with self.service.lock,self.store.tx() as db:
            db.execute("BEGIN IMMEDIATE")
            current=_get(db,KIND,s['id'])
            if s['revision']!=current['revision']:return
            s.update(revision=s['revision']+1,updated_at=now())
            db.execute("UPDATE records SET data=? WHERE kind=? AND id=?",(dumps(s),KIND,s['id']))

    def _advance(self,s):
        if (not policy(self.service)['rules']['external'] or
            not self.store.get(CONTEXT,s['context_id']).get('external',True)):
            s.update(execution_status='paused',error='已关闭外部补检')
            return self._commit(s)
        if s.get('owner'):
            kind,sid=s['owner']
            if self.store.get(kind,sid)['execution_status']=='cancelled':
                s.update(execution_status='cancelled')
                return self._commit(s)
        pending=[b for b in s['branches'] if not b['done'] and b['due']<=time.time()]
        if pending:
            b=min(pending,key=lambda b:(b['round'],b['failures']))
            if not re.fullmatch('[a-z]{3,26}(?: [a-z]{3,26}){1,6}',b['query']) or b['provider'] not in SOURCES:
                raise ValueError('unsafe query')
            label={'provider':b['provider'],'query':b['query'],'round':b['round']+1,'at':now()}
            try:
                response=self.service.lab.providers.search_topic_page(b['query'],b['provider'],cursor=b['cursor'],limit=20)
                for item in response['candidates'][:20]:
                    if not isinstance(item,dict) or not item.get('title') or not item.get('id'):continue
                    doi=doi_query(item.get('doi'))
                    if doi:
                        local=self.store.canonical('doi:'+doi)
                        with self.store.tx() as db:
                            if db.execute("SELECT 1 FROM papers WHERE id=?",(local,)).fetchone():continue
                    k='doi:'+doi if doi else 'title:'+digest([words(item['title']),item.get('year')])[:24]
                    record=s['results'].setdefault(k,{'key':k,'paper':item,'sources':[],'queries':[]})
                    if b['query'] not in record['queries']:record['queries'].append(b['query'])
                    if b['provider'] not in record['sources']:record['sources'].append(b['provider'])
                b.update(round=b['round']+1,cursor=response['cursor'],failures=0)
                b['done']=response['exhausted'] or b['round']>=2
                label.update(count=len(response['candidates']))
            except (ProviderError,TimeoutError,OSError,ValueError) as exc:
                b['failures']+=1
                retry=getattr(exc,'blocked_until',None) or 0
                b.update(done=b['failures']>=3,due=max(retry,time.time()+15*2**(b['failures']-1)))
                label.update(error=str(getattr(exc,'code',type(exc).__name__))[:70],retry_at=b['due'])
            s['log'].append(label)
        rest=[b for b in s['branches'] if not b['done']]
        s.update(due=min((b['due'] for b in rest),default=0),error=None)
        if not rest:
            failed=sum(b['failures']>=3 for b in s['branches'])
            s.update(execution_status='waiting_user' if failed else 'completed',phase='result',
                     error=f'{failed} 条来源暂不可用，其余候选可查看。' if failed else None)
        self._commit(s)

    def view(self,s):
        rows=[]
        for item in s['results'].values():
            p=item['paper']
            rows.append({**{k:v for k,v in item.items() if k!='paper'},
                         **{k:p.get(k) for k in ('title','year','doi','id')},
                         'reason':'匹配技术词 '+ '、'.join(item['queries'])})
        rows.sort(key=lambda r:(-len(r['sources']),-len(r['queries']),r['key']))
        return {**{k:s.get(k) for k in ('id','context_id','revision','execution_status','due','error','queries','reason','log')},
                'candidates':rows}

    def download(self,key,chosen,revision,request_id):
        """Explicit user click creates download-only jobs. Never auto-include or read."""
        s=self.get(key)
        if revision!=s['revision'] or not chosen or not set(chosen)<=s['results'].keys():raise ValueError('候选已更新，请核对后再下载')
        ids=list(dict.fromkeys(self.store.upsert_paper(s['results'][k]['paper'])['id'] for k in chosen))
        jobs=[]
        for i in range(0,len(ids),10):
            job=self.service.lab.download(ids[i:i+10],enqueue_reading=False,request_id='candidate:'+digest([key,request_id,i]))
            jobs.append(job['id'])
        return {'jobs':jobs,'paper_ids':ids}


def on_transition(flow,record):
    """This is best-effort auxiliary work. An unavailable provider cannot fail a manuscript."""
    opts=record.get('options')
    if not opts or not opts.get('external') or not record.get('context_id'):return
    if flow.kind=='dualrag_review' and record['phase'] in ('outline_review','delivered','insufficient'):
        pool=flow.data(record['pool']) if record.get('pool') else {}
        gaps=flow.data(record['analysis']).get('gaps',[]) if record.get('analysis') else []
        if not (gaps or record.get('warnings') or len(pool)<record['minimum'] or
                any(ch.get('gap') for ch in (record.get('outline') or {}).get('chapters',[]))):return
        hints=[*record.get('terms',[]),*[p['meta']['title'] for p in list(pool.values())[:5]]]
        reason='综述证据覆盖仍有缺口'
    elif flow.kind=='reader_evidence_traces' and record['phase']=='complete':
        if not any(x['status'] in ('partial','missing') for x in record.get('coverage',[])):return
        hints=[q for n in record.get('needs',[]) for q in n['queries']]+[p['title'] for p in record['papers'].values()]
        reason='追查仍有未充分回答的子问题'
    else:return
    flow.service.suggestions.enqueue(record['context_id'],hints,reason,[flow.kind,record['id']])
