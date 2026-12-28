"""Copy-on-write manuscript history. A rejected proposal never changes the last verified text."""
from copy import deepcopy
from . import manuscript as lang
from .writing_guard import require_complete, check_change
from .evidence_sources import unique
from review_writing.store import digest
from litgraph.store import now

EDITABLE={'completed','draft'}
KIND='reader_writing_versions'


def rows(flow,s,*,paragraphs=False):
    result=[]
    review=lang.is_review(flow)
    for i,chapter in enumerate(lang.sections(flow,s)):
        title=chapter['title'] if review else s['sections'][i]['title']
        for j,p in enumerate(chapter.get('paragraphs',[])):
            if paragraphs:
                if review and p.get('statements'):
                    result.append({'pos':[i,j,-1],'title':title,'kind':'literature','text':p['text'],'refs':p['refs'],
                                   'hash':digest(p),'paragraph':True})
                continue
            for k,part in enumerate((p.get('statements') or [p]) if review else p):
                result.append({'pos':[i,j,k],'title':title,'kind':part.get('kind','literature'),
                               'text':part['text'],'refs':part['refs'],'hash':digest(part),
                               'statement':part.get('id') if review else None,'verdict':part.get('verdict')})
    return result


def archive(flow,s):
    key=digest([s['id'],s['revision'],s.get('version'),s.get('drafts'),s.get('language_audit')])
    state={k:v for k,v in s.items() if k not in ('versions','history','edit','language_work','task_id')}
    flow.store.put(KIND,{'id':key,'sid':s['id'],'state':state,'hash':digest(state)})
    return [*s.get('versions',[]),{'id':key,'at':now(),'revision':s['revision'],'status':s['execution_status']}]


def historical(flow,s,key):
    if key not in {v['id'] for v in s.get('versions',[])}:raise ValueError('未找到本任务的历史稿')
    value=flow.store.get(KIND,key)
    if value['sid']!=s['id'] or value['hash']!=digest(value['state']):raise ValueError('稿件版本校验失败')
    return value['state']


def grant_history(s):
    fields=('version','matrix','drafts','audits','revision','updated_at','execution_status',
            'missing','whole_checks','language_audit','source_plan','assets','recent_assets','recent_sections','support_checks')
    return [*s.get('history',[]),{k:s.get(k) for k in fields}]


def available(flow,s):
    if lang.is_review(flow):
        pool=flow.data(s['pool'])
        labels={r:p['meta']['title'] for p in pool.values() for r in p['records']}
    else:
        trace=flow.service.evidence_trace.get(s['trace_id'])
        labels={r:trace['papers'][e['paper_id']]['title'] for r,e in trace['evidence'].items()}
    result=[{'id':k,'title':labels[k],'role':'literature','page':r['page'],'preview':r['source_exact_span'][:160]}
            for k,r in lang.evidence(flow,s).items()]
    if not lang.is_review(flow):
        result.extend({'id':m['id'],'title':m['name'],'role':'team' if m['role']=='data' else m['role'],
                       'page':m['location'],'preview':m['text'][:160]}
                      for m in flow.inputs(s)[1] if m['role']!='example')
    return result


def verify_state(flow,s):
    if s['execution_status'] not in EDITABLE or s['phase'] not in ('complete','delivered'):
        raise ValueError('请在成稿或已交付草稿上操作')
    if not s.get('drafts'):raise ValueError('任务没有正文')


def request(flow,sid,revision,request_id,action,pos=None,text=None,refs=None,row_hash=None,version_id=None,changes=None):
    if pos is not None:pos=list(pos)
    with flow.service.lock:
        s=flow.get(sid)
        intent=digest([revision,action,pos,text,refs,row_hash,version_id]+([changes] if changes else []))
        if (action=='batch')!=bool(changes):raise ValueError('请提交要共同核对的段落')
        prior=s.get('change_requests',{}).get(request_id)
        if prior:
            if intent!=prior:raise ValueError('同一修订请求参数已变化')
            return flow.summary(s)
        if revision!=s['revision']:raise ValueError('稿件已有更新，请对照最新版本')
        verify_state(flow,s)
        options={'change_requests':{**s.get('change_requests',{}),request_id:intent},
                 'task_id':None,'revision':revision+1,'error':None,'last_edit_error':None}
        if action=='restore':
            old=historical(flow,s,version_id)
            verify_state(flow,old)
            lang.original_sources(flow,old,unique(r for p in rows(flow,old) for r in p['refs']))
            values={k:v for k,v in old.items() if k not in ('id','revision','history','versions','change_requests','version')}
            values.update(edit=None,language_work=None,edit_log=old.get('edit_log',[]),last_rejected_edit=None)
            if lang.is_review(flow):values.update(claim_report=old.get('claim_report'),claim_work=None)
            else:
                values.update(recent_assets=old.get('recent_assets') or [],recent_sections=old.get('recent_sections') or [],
                              support_checks=old.get('support_checks') or [],supplement_requests=s.get('supplement_requests',{}))
            values.update(options,versions=archive(flow,s))
            if not lang.is_review(flow):values.update(history=grant_history(s),version=s['version']+1)
            return flow.summary(flow.save(sid,revision,**values))
        if action=='batch':
            if not lang.is_review(flow) or not s.get('claim_report'):raise ValueError('仅支持已逐句核对的综述段落')
            index={tuple(r['pos']):r for r in rows(flow,s,paragraphs=True)}
            allowed=set(lang.evidence(flow,s));items=[]
            for item in changes:
                row=index.pop(tuple(item['pos']),None)
                if not row or item['row_hash']!=row['hash']:raise ValueError('段落重复或已变化，请核对原稿')
                new=item['text'].strip()
                require_complete(new)
                selected=unique(item['refs'])
                if not selected or not set(selected)<=allowed:raise ValueError('请为每段选择本任务已核验的原文依据')
                items.append({'before':row,'after':new,'refs':selected})
            before=''.join(x['before']['text'] for x in items)
            after=''.join(x['after'] for x in items)
            if not lang.length_ok(flow,s,items[0]['before']['pos'],before,after):raise ValueError('修改后的正文超出篇幅要求')
            change={'items':items,'return_status':s['execution_status'],'return_phase':s['phase']}
            options.update(versions=archive(flow,s),edit=change,execution_status='queued',phase='edit_audit')
        elif action in ('audit','suggest'):
            if action=='suggest' and (not lang.is_review(flow) or not s.get('claim_report')):
                raise ValueError('只有已绑定逐句原文的综述可生成修订建议')
            # Refresh the reviewer's rules without accumulating writing prompts
            # or permanently changing the author's selected editing mode.
            profile=deepcopy(s['profile_snapshot'])
            profile['language_policy']=lang.policy(flow.service)
            profile.setdefault('writing_prompts',{}).update(lang.STAGES)
            profile['hash']=digest([profile['hash'],profile['language_policy'],lang.STAGES])
            options.update(phase='reaudit',profile_snapshot=profile,versions=archive(flow,s),workflow_version=2,
                           recheck_mode='suggest' if action=='suggest' else 'report',
                           recheck_return={'phase':s['phase'],'execution_status':s['execution_status']},execution_status='queued')
        else:
            row=next((x for x in rows(flow,s,paragraphs=bool(pos and pos[-1]==-1)) if x['pos']==pos),None)
            if not row or row['hash']!=row_hash:raise ValueError('原句或引文已改变，请重新定位')
            new=(text or '').strip()
            if row.get('statement'):new=row['text'][:len(row['text'])-len(row['text'].lstrip())]+new
            if not new or len(new)>12000:raise ValueError('请填写完整的正文，单次最多 12000 字')
            require_complete(new)
            if action in ('accept','undo'):
                history=(s.get('language_audit') or {}).get('changes',[])
                before,after=('before','after') if action=='accept' else ('after','before')
                found=next((c for c in history if c['pos']==pos and c[before]==row['text'] and c[after]==new and
                            c['status']==('suggested' if action=='accept' else 'applied')),None)
                if not found:raise ValueError('该修改已失效')
                check_change(row['text'],new,lang.policy(flow.service)['rules']['terms'])
                refs=row['refs']
            if refs is None:refs=row['refs']
            refs=unique(refs)
            allowed={v['id']:v['role'] for v in available(flow,s)}
            if not set(refs)<=allowed.keys():raise ValueError('引用必须来自本任务已核验材料')
            actual={allowed[r] for r in refs}
            if row['kind'] in ('literature','team') and actual!={row['kind']}:raise ValueError('请提供与句子类型对应的原文依据')
            if row['kind']=='gap':raise ValueError('请通过补充材料及重新生成相应栏目处理缺口')
            if not lang.length_ok(flow,s,pos,row['text'],new):raise ValueError('修改会超出稿件或栏目篇幅要求')
            change={'before':row,'after':new,'refs':refs,'return_status':s['execution_status'],'return_phase':s['phase']}
            options.update(versions=archive(flow,s),edit=change,execution_status='queued',phase='edit_audit')
        result=flow.save(sid,revision,**options)
    flow.service.scheduler.wake()
    return flow.summary(result)


def advance(flow,s):
    if s['phase']=='reaudit':return lang.start(flow,s,'reaudit_done')
    if s['phase']=='reaudit_done':
        return flow.commit(s,**s['recheck_return'],recheck_return=None,recheck_mode=None)
    edit=s['edit']
    if lang.is_review(flow) and s.get('claim_report'):
        from .dualrag import claim_audit
        from .dualrag.publication import validate
        validate(s,lang.sections(flow,s))
        items=edit.get('items') or [edit]
        lang.original_sources(flow,s,unique(r for item in items for r in item['refs']))
        candidate=s['drafts']
        for item in items:
            candidate=lang.replace_unit(flow,{**s,'drafts':candidate},item['before']['pos'],item['after'],item['refs'])
        # Keep the last verified manuscript visible until the new citations pass.
        return claim_audit.begin(flow,s,candidate)
    old=edit['before']
    sources=lang.original_sources(flow,s,edit['refs'])
    i,j,k=old['pos']
    if lang.is_review(flow):
        payload={'audit_scope':'仅核对本次提交的正文与其原文。研究主题和跨章相关性另行检查。',
                 'paragraphs':[{'index':0,'text':edit['after'],
                 'originals':[dict(e,id=r) for e,r in zip(sources,edit['refs'])]}]}
        result=flow.generate(s,'dr_check',payload)['judgments'][0]
    else:
        payload={'topic':s['question'],'section':s['sections'][i],'matrix':s['matrix'],
                 'sentences':[{'kind':old['kind'],'text':edit['after'],'refs':edit['refs']}],
                 'sources':[dict(e,id=r) for e,r in zip(sources,edit['refs'])]}
        result=flow.generate(s,'grant_audit',payload)['judgments'][0]
    if not result['supported']:
        return flow.commit(s,phase=edit['return_phase'],execution_status=edit['return_status'],
                           last_edit_error='原文核验未通过，保留原文。'+result['reason'],edit=None,
                           last_rejected_edit={'pos':old['pos'],'row_hash':old['hash'],'text':edit['after'],'refs':edit['refs']})
    drafts=lang.replace_unit(flow,s,old['pos'],edit['after'],edit['refs'])
    log=[*s.get('edit_log',[]),{**edit,'verdict':result,'updated_at':now()}]
    updates={'drafts':drafts,'edit_log':log,'edit':None,'last_rejected_edit':None,
             'language_audit':None,'manual_check':True,'execution_status':'queued'}
    if lang.is_review(flow):
        updates.update(phase='coherence',coherence_cursor=0,global_revised=True,global_problems=[],claim_report=None)
    else:
        updates.update(history=grant_history(s),version=s['version']+1,phase='whole_audit',whole_retry=True,whole_checks=[],support_checks=[])
        if not s.get('options'):
            updates.update(phase='complete',execution_status=edit['return_status'])
    flow.commit(s,**updates)
