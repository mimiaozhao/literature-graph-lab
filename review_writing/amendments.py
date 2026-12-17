"""Versioned, model-owned evidence-plan amendments; never silently approve them."""
from copy import deepcopy
import json
from pathlib import Path
import time
from .store import digest,now
from .validation import validate_evidence,validate_plan,validate_draft,deterministic_findings
from .outline import validate_research_binding


def model_audit_snapshot(service,project):
    """Recover legacy raw model findings only from an accepted, hash-checked submission."""
    task=service.task(project['task_id']) if project.get('task_id') else None
    if not task or task['stage']!='audit' or task['status']!='completed':return None
    for key in ('plan','draft','evidence','corpus'):
        if task['input_refs'].get(key)!=project['heads'].get(key):return None
    saved=service._data(project,'model_audit')
    if saved is not None:
        from .validation import validate_audit
        return validate_audit(saved,service._data(project,'draft'))
    store=getattr(service.lab,'store',None)
    if store is None:return None
    with store.tx() as db:
        rows=db.execute("SELECT json_extract(data,'$.last_submission') FROM records WHERE kind='reader_reviews' AND json_extract(data,'$.project_id')=?",(project['id'],)).fetchall()
    root=(Path(service.lab.root)/'.state/reader/submissions').resolve()
    for row in rows:
        if not row[0]:continue
        path=Path(row[0]).resolve()
        if not path.is_relative_to(root) or not path.is_file():continue
        payload=json.loads(path.read_text(encoding='utf-8'))
        if payload.get('task_id')!=task['id'] or payload.get('input_hash')!=task['input_hash'] or payload.get('validation_error'):continue
        receipt=service.store.get('submissions','submission_'+digest([task['id'],payload['submission_id']]))
        if receipt['payload_hash']!=digest([payload['revision'],payload['input_hash'],payload['result']]):
            raise ValueError('AMENDMENT_AUDIT_SUBMISSION_HASH_MISMATCH')
        from .validation import validate_audit
        return validate_audit(payload['result'],service._data(project,'draft'))
    return None


def rebind_draft(draft,plan):
    planned={s['id']:s for p in plan['paragraphs'] for s in p['sentences']}
    if list(planned)!=[s['id'] for s in draft['sentences']]:raise ValueError('AMENDMENT_DRAFT_LAYOUT_CHANGED')
    return {'sentences':[{**deepcopy(s),**{k:deepcopy(planned[s['id']][k]) for k in
        ('claim_ids','evidence_ids','citation_intents')}} for s in draft['sentences']]}


def prepare(service,project_id,request_id,reason):
    if not request_id or not reason.strip():raise ValueError('AMENDMENT_REQUEST_REQUIRED')
    receipt='amendment_'+digest([project_id,request_id]);payload=digest([request_id,reason])
    try:
        saved=service.store.get('plan_amendments',receipt)
        if saved['payload_hash']!=payload:raise ValueError('IDEMPOTENCY_CONFLICT')
        return service.get(project_id)
    except KeyError:pass
    old=service.get(project_id)
    if old['status']!='needs_attention':raise ValueError('AMENDMENT_REQUIRES_SAVED_ATTENTION_BOUNDARY')
    with service.store.tx() as db:
        if db.execute("SELECT id FROM records WHERE kind='tasks' AND json_extract(data,'$.project_id')=? AND json_extract(data,'$.status')='leased' AND json_extract(data,'$.lease.expires_at')>? LIMIT 1",(project_id,time.time())).fetchone():
            raise ValueError('AMENDMENT_TASK_BUSY')
    plan=service._data(old,'plan');draft=service._data(old,'draft');audit=service._data(old,'audit')
    if not plan or not draft or not audit:raise ValueError('AMENDMENT_REQUIRES_PLAN_DRAFT_AUDIT')
    corpus=service._data(old,'corpus');evidence=service._data(old,'evidence')
    original_model_audit=model_audit_snapshot(service,old)
    if original_model_audit is not None:
        from .validation import merge_audit_findings
        audit=merge_audit_findings(original_model_audit,draft,plan,evidence)
    records={e['id']:e for e in evidence['records']};sentences={s['id']:s for s in draft['sentences']}
    bad={a['sentence_id'] for a in audit['sentences'] if a['verdict'] in {'unsupported','needs_review'}}
    bad.update(x['sentence_id'] for x in deterministic_findings(draft,plan,evidence) if 'unstructured_quantity' in x['risk_flags'])
    targets={cid for sid in bad for cid in sentences[sid]['claim_ids']}
    if not targets:raise ValueError('AMENDMENT_NO_TARGETS')
    # A clipped sentence can exceed 80 characters and still omit the required
    # number or qualification. Completeness comes from the original node span,
    # not an arbitrary excerpt-length threshold. Keep old anchors unchanged.
    anchors={eid for c in plan['claims'] if c['id'] in targets for eid in c['evidence_ids']
             if records[eid]['source_type']!='reference'}
    requests={}
    for eid in sorted(anchors):
        e=records[eid];requests.setdefault(e['reading_id'],set()).add(e['node_id'])
    additions={};links={}
    if requests:
        gathered=service.gateway.collect(corpus,[{'reading_id':rid,'node_ids':sorted(nodes)[offset:offset+200]}
            for rid,nodes in requests.items() for offset in range(0,len(nodes),200)])
        if gathered['gaps']:raise ValueError('AMENDMENT_SOURCE_CONTEXT_UNAVAILABLE: '+str(gathered['gaps']))
        for e in gathered['records']:
            if e['source_type']=='reference':continue
            for eid in anchors:
                original=records[eid]
                if (e['reading_id'],e['node_id'])!=(original['reading_id'],original['node_id']):continue
                start,end=original['node_char_span'];left,right=e['node_char_span']
                if (left<=start<end<=right and (left<start or end<right)
                    and e['source_exact_span'][start-left:end-left]==original['source_exact_span'] and e['id']!=eid):
                    links.setdefault(eid,[]).append(e['id']);additions[e['id']]=e
    merged=deepcopy(records)
    for eid,e in additions.items():
        if eid in merged and merged[eid]!=e:raise ValueError('EVIDENCE_ID_COLLISION')
        merged[eid]=e
    normalized=validate_evidence(list(merged.values()),corpus)
    context=deepcopy(service._data(old,'research_context'))
    if context:
        for section in context['sections']:
            section['evidence_ids']=list(dict.fromkeys(section['evidence_ids']+[new for eid in section['evidence_ids'] for new in links.get(eid,[])]))
            for decision in section.get('decisions',[]):
                decision['evidence_ids']=list(dict.fromkeys(decision['evidence_ids']+[new for eid in decision['evidence_ids'] for new in links.get(eid,[])]))
    request={'request_id':request_id,'reason':reason,'created_at':now(),'base_version':old['version'],
        'base_heads':deepcopy(old['heads']),'target_claim_ids':[c['id'] for c in plan['claims'] if c['id'] in targets],
        'context_extensions':links,'findings':[deepcopy(a) for a in audit['sentences'] if a['sentence_id'] in bad]}
    # Check every complete model input before committing a new project version.
    # This constructs data only and cannot start or call an executor.
    from .generation import instructions
    from litreader.review_plan_amendment import parts as amendment_parts
    from litreader.model_inputs import encoded_size,partition_model_inputs
    preview={'task_id':'amendment-preview','project_id':project_id,'version':old['version']+1,'stage':'plan',
        'revision':0,'input_hash':'preview','instructions':instructions('plan',service._data(old,'profile')),
        'profile_snapshot':service._data(old,'profile'),'profile_hash':old.get('profile_hash'),
        'inputs':{'contract':service._data(old,'contract'),'corpus':corpus,'evidence':{**evidence,'records':normalized},
                  'base_plan':plan,'base_draft':draft,'plan_amendment_request':request}}
    pieces=amendment_parts(preview)
    request['model_part_count']=len(pieces)
    request['max_input_bytes']=max(encoded_size(partition_model_inputs(part)) for part,_ in pieces)
    with service.store.tx() as db:
        existing=db.execute("SELECT data FROM records WHERE kind='plan_amendments' AND id=?",(receipt,)).fetchone()
        if existing:return service.store.read(db,'projects',project_id)
        current=service.store.read(db,'projects',project_id)
        if current['version']!=old['version'] or current['heads']!=old['heads'] or current['status']!='needs_attention':
            raise ValueError('STALE_AMENDMENT_INPUT')
        service._fork(db,current,reason,('plan','draft','audit','model_audit','base_plan','base_draft','plan_amendment_request','plan_amendment_report'))
        service._put(current,'base_plan',plan);service._put(current,'base_draft',draft)
        service._put(current,'draft_progress',draft)  # Saved prose remains visible while proposal is reviewed.
        service._put(current,'evidence',{**deepcopy(evidence),'records':normalized})
        if context:service._put(current,'research_context',context)
        service._put(current,'plan_amendment_request',request)
        current.pop('blocking_findings',None);current.pop('required_judgments',None)
        service._ensure_plan(db,current);service._save(db,current)
        service.store.write(db,'plan_amendments',{'id':receipt,'payload_hash':payload,'project_id':project_id,
            'version':current['version'],'task_id':current.get('task_id'),'created_at':now()})
    return current


def verify_proposal(service,project,result):
    if not isinstance(result,dict) or set(result)!={'plan','notes'}:raise ValueError('AMENDMENT_RESULT_FORMAT')
    base=service._data(project,'base_plan');request=service._data(project,'plan_amendment_request')
    plan=result['plan'];notes=result['notes'];targets=set(request['target_claim_ids']);links=request['context_extensions']
    if not isinstance(notes,list) or any(not isinstance(n,dict) or set(n)!={'claim_id','issues'} or n['claim_id'] not in targets
        or not isinstance(n['issues'],list) or any(not isinstance(x,str) or not x.strip() for x in n['issues']) for n in notes):
        raise ValueError('AMENDMENT_NOTES_INVALID')
    if len(notes)!=len(targets) or {n['claim_id'] for n in notes}!=targets:raise ValueError('AMENDMENT_NOTES_COVERAGE')
    def fixed(before,after,mutable,label):
        if {k:v for k,v in before.items() if k not in mutable}!={k:v for k,v in after.items() if k not in mutable}:
            raise ValueError('AMENDMENT_FIXED_PLAN_CHANGED: '+label)
    fixed(base,plan,{'claims','relations','paragraphs','paper_roles'},'plan')
    for key in ('claims','relations','paragraphs','paper_roles'):
        if len(base[key])!=len(plan[key]):raise ValueError('AMENDMENT_LAYOUT_CHANGED: '+key)
    new_facts=[]
    for before,after in zip(base['claims'],plan['claims']):
        fixed(before,after,{'evidence_ids','numerical_facts'},'claim')
        if before['id'] not in targets and after['numerical_facts']!=before['numerical_facts']:
            raise ValueError('AMENDMENT_UNTARGETED_CLAIM_CHANGED')
        allowed=set(before['evidence_ids'])|{eid for old in before['evidence_ids'] for eid in links.get(old,[])}
        if not set(before['evidence_ids'])<=set(after['evidence_ids'])<=allowed:raise ValueError('AMENDMENT_SOURCE_OUTSIDE_ANCHOR')
        if any(f not in after['numerical_facts'] for f in before['numerical_facts']):raise ValueError('AMENDMENT_ORIGINAL_FACT_CHANGED')
        for fact in after['numerical_facts']:
            if fact not in before['numerical_facts']:
                if fact['kind']!='reported':raise ValueError('AMENDMENT_NEW_DERIVATION_NOT_ALLOWED')
                new_facts.append({'claim_id':after['id'],**deepcopy(fact)})
    for before,after in zip(base['relations'],plan['relations']):
        fixed(before,after,{'evidence_ids'},'relation')
        if not set(before['evidence_ids'])<=set(after['evidence_ids']):raise ValueError('AMENDMENT_ORIGINAL_RELATION_SOURCE_REMOVED')
    for before,after in zip(base['paper_roles'],plan['paper_roles']):
        fixed(before,after,{'evidence_ids'},'role')
        allowed=set(before['evidence_ids'])|{eid for p in plan['paragraphs'] if p['id']==after['paragraph_id'] for s in p['sentences'] for eid in s['evidence_ids']}
        if not set(before['evidence_ids'])<=set(after['evidence_ids'])<=allowed:raise ValueError('AMENDMENT_ROLE_SOURCE_CHANGED')
    for oldp,newp in zip(base['paragraphs'],plan['paragraphs']):
        fixed(oldp,newp,{'sentences'},'paragraph')
        if len(oldp['sentences'])!=len(newp['sentences']):raise ValueError('AMENDMENT_SENTENCES_CHANGED')
        for old,new in zip(oldp['sentences'],newp['sentences']):
            fixed(old,new,{'evidence_ids','citation_intents'},'sentence')
            if any(new['citation_intents'].get(eid)!=intent for eid,intent in old['citation_intents'].items()):
                raise ValueError('AMENDMENT_ORIGINAL_INTENT_CHANGED')
            for eid in set(new['evidence_ids'])-set(old['evidence_ids']):
                options={old['citation_intents'][anchor] for anchor in old['evidence_ids'] if eid in links.get(anchor,[])}
                if new['citation_intents'].get(eid) not in options:raise ValueError('AMENDMENT_CONTEXT_INTENT_NOT_INHERITED')
    value=validate_plan(plan,service._data(project,'evidence'),service._data(project,'corpus'),
        service._data(project,'contract'),templates=service._data(project,'templates'))
    validate_research_binding(value,service._data(project,'research_context'))
    draft=rebind_draft(service._data(project,'base_draft'),value)
    validate_draft(draft,value,service._data(project,'evidence'))
    remaining=deterministic_findings(draft,value,service._data(project,'evidence'))
    return value,{'base_plan_hash':request['base_heads']['plan']['sha256'],'new_reported_facts':new_facts,
        'model_notes':deepcopy(notes),'remaining_quantitative_findings':remaining,
        'prose_unchanged':True,'scope_and_corpus_unchanged':True,'requires_new_plan_confirmation':True}
