"""Resumable review generation with bounded, complete per-section evidence.

Parts are proposals only. Original leases, frozen inputs, scientific validators,
minimum citations and user plan approval still govern the assembled result.
"""
from copy import deepcopy
import json
import os
from pathlib import Path

from review_writing.store import digest
from review_writing.validation import validate_plan, validate_audit, validate_draft
from review_writing.outline import validate_research_binding
from .model_inputs import encoded_size, review_model_inputs, partition_model_inputs
from .review_generation_errors import ReviewPartPending, ReviewPartValidationError

VERSION = 'complete-section-parts-v1'
BUDGET = 440_000  # Leaves substantial space below the unchanged 1 MB prompt guard.
AUDIT_TRANSPORT_VERSION = 'frozen-audit-bindings-v1'


def needed(bundle):
    if not isinstance(bundle,dict) or bundle.get('review_partition'):return False
    if bundle.get("stage")=="section_coverage":
        from .coverage_batches import BUDGET as coverage_budget
        return not bundle.get("coverage_part") and encoded_size(bundle)>coverage_budget
    if bundle.get("stage")=="plan" and len((bundle.get("inputs",{}).get("research_context") or {}).get("sections",[]))>1:
        return True
    if bundle.get('stage')=='audit' and bundle.get('inputs',{}).get('plan',{}).get('paragraphs'):
        return True
    return bundle.get('stage') in {'plan','audit','repair'} and encoded_size(review_model_inputs(bundle)) > BUDGET


def audit_transport(part):
    """Ask for scientific findings once; identity and full source coverage are fixed."""
    result=deepcopy(part);draft=part['inputs']['draft']['sentences']
    ids=[s['id'] for s in draft]
    if len(ids)!=len(set(ids)) or not ids:raise ValueError('AUDIT_TARGET_IDS_INVALID')
    mapping={f'a{i+1}':s for i,s in enumerate(draft)}
    text={'type':'string','minLength':1}
    finding={'type':'object','additionalProperties':False,'properties':{
        'verdict':{'type':'string','enum':['supported','unsupported','needs_review']},
        'reason':text,'issues':{'type':'array','items':text},'risk_flags':{'type':'array','items':text}},
        'required':['verdict','reason','issues','risk_flags']}
    result['output_schema']={'type':'object','additionalProperties':False,'properties':{
        'findings':{'type':'object','additionalProperties':False,'properties':{k:deepcopy(finding) for k in mapping},
                    'required':list(mapping)}},'required':['findings']}
    result['inputs']['audit_targets']=[{'key':key,'sentence_id':s['id'],'evidence_ids':deepcopy(s['evidence_ids'])}
                                      for key,s in mapping.items()]
    result['review_partition']={**result['review_partition'],'audit_transport_version':AUDIT_TRANSPORT_VERSION}
    feedback=result.get('validation_feedback')
    if feedback:
        previous=feedback.pop('previous_result',{})
        rows=previous.get('sentences',[]) if isinstance(previous,dict) else []
        by_id={row.get('sentence_id'):row for row in rows if isinstance(row,dict)} if isinstance(rows,list) else {}
        feedback['previous_findings']={key:{k:deepcopy(by_id[s['id']][k]) for k in finding['required'] if k in by_id[s['id']]}
                                      for key,s in mapping.items() if s['id'] in by_id}
        feedback['instruction']='Re-audit the unchanged source records and draft. Correct the scientific finding where necessary; the old reference-copy failure is not an audit verdict.'
    result['instructions']+=('\nAUDIT BINDING TRANSPORT: Return findings keyed by every audit_targets.key, following output_schema. '
        'Assess the complete frozen evidence set listed for each target and its original draft text. '
        'Return only verdict, reason, issues and risk_flags for each target; do not copy sentence IDs or evidence IDs into output. '
        'The application restores the exact target sentence and ALL its unchanged bound evidence IDs, then runs the original audit validator. '
        'This replaces only redundant identity serialization. It does not supply a verdict, clear issues, confirm human review or add evidence. '
        'Preserve every uncertainty and unsupported finding; never mark supported merely to pass validation.')
    return result,mapping


def restore_audit_findings(value,mapping):
    if not isinstance(value,dict) or set(value)!={'findings'} or not isinstance(value['findings'],dict) or set(value['findings'])!=set(mapping):
        raise ValueError('AUDIT_TARGET_COVERAGE_MISMATCH')
    rows=[]
    for key,sentence in mapping.items():
        row=value['findings'][key]
        if not isinstance(row,dict) or set(row)!={'verdict','reason','issues','risk_flags'}:
            raise ValueError('AUDIT_FINDING_FIELDS_INVALID: '+key)
        rows.append({**deepcopy(row),'sentence_id':sentence['id'],'evidence_ids':deepcopy(sentence['evidence_ids'])})
    return {'sentences':rows}


def start_audit_attempt(item):
    if item.get('audit_transport_version')!=AUDIT_TRANSPORT_VERSION:
        if item.get('attempts'):
            item.setdefault('retry_windows',[]).append({'version':item.get('audit_transport_version','legacy-audit'),
                'attempts_total':item['attempts'],'error':item.get('error')})
        item['audit_transport_version']=AUDIT_TRANSPORT_VERSION;item['contract_attempts']=0
    item['attempts']=item.get('attempts',0)+1;item['contract_attempts']=item.get('contract_attempts',0)+1


def _write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary=path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value,ensure_ascii=False,indent=2,allow_nan=False),encoding='utf8')
    os.replace(temporary,path)


def _part(bundle, section, readings, records, index):
    part={k:deepcopy(v) for k,v in bundle.items() if k not in {'inputs','validation_feedback'}}
    original=bundle['inputs'];rids=set(readings);eids={r['id'] for r in records}
    data={k:deepcopy(v) for k,v in original.items() if k not in {'corpus','evidence','research_context'}}
    part['inputs']=data
    data['corpus']={**{k:deepcopy(v) for k,v in original['corpus'].items() if k!='readings'},
                    'readings':deepcopy([r for r in original['corpus']['readings'] if r['reading_id'] in rids])}
    data['evidence']={'records':deepcopy(records)}
    context=original['research_context'];node=next(n for n in context['outline']['nodes'] if n['id']==section['node_id'])
    part['global_outline']=[{k:n[k] for k in ('id','level','title','summary')} for n in context['outline']['nodes']]
    local=deepcopy(section);local['selected_reading_ids']=list(readings);local['evidence_ids']=sorted(eids)
    local['decisions']=[{**d,'evidence_ids':[eid for eid in d['evidence_ids'] if eid in eids]}
                        for d in local.get('decisions',[]) if d['reading_id'] in rids]
    # Coverage is the original section-wide judgment. Its scope is explicit;
    # it must never be recomputed as if a partial batch contains all its proof.
    part['section_coverage_context']=deepcopy(local.pop('coverage',[]))
    data['research_context']={**context,'outline':{'nodes':[{**node,'level':1}]},'sections':[local]}
    part['review_partition']={'version':VERSION,'index':index,'section_id':node['id'],'title':node['title']}
    part['instructions'] += ('\nPARTITION PROCEDURE: Produce a complete argument plan only for this section and these supplied '
        'original quotations. The global_outline provides organization, not evidence. Preserve the single local outline node '
        'exactly; the application restores its original level when assembling the confirmed full outline. '
        'section_coverage_context is a prior whole-section judgment; absent quotations are not supplied proof. '
        'Retain qualifications, counterevidence and scientific conditions. Organize by questions and mechanisms, not a list of papers. '
        'Use only evidence present in this part. A later merge cannot create cross-part scientific claims. '
        'required_reading_ids are the already selected sources allocated here for the whole-review citation floor; '
        'bind them to genuinely supported planned sentences, never pad citations. If any cannot support a statement, expose the gap. '
        'Apply the local character budget; the unchanged global budget and minimum paper count are checked after assembly. '
        'For every paragraph, include an individual paper_role for each reading cited by that paragraph, with its exact evidence IDs. '
        'Role scores use value 0-4 or null with reasons. Sentence budgets and role budgets must agree. '
        'For broad qualitative synthesis, prefer source-backed author_report premises plus explicit synthesis claims; do not invent numerical facts.')
    return part


def plan_parts(bundle, *, budget=BUDGET):
    data=bundle['inputs'];context=data.get('research_context')
    if not context:
        raise ValueError('REVIEW_PARTITION_OUTLINE_REQUIRED: 大型综述需要先确认章节目录；完整证据已保留')
    records={r['id']:r for r in data['evidence']['records']}
    order={n['id']:i for i,n in enumerate(context['outline']['nodes'])}
    sections=sorted(context['sections'],key=lambda s:order[s['node_id']]);parts=[]
    # Assign each selected reading to one eligible section, preferring direct
    # relevance. This is workload allocation, never a new relevance judgment.
    choices={};load={s['node_id']:0 for s in sections}
    for s in sections:
        classes={d['reading_id']:d['classification'] for d in s.get('decisions',[])}
        for eid in s['evidence_ids']:
            if eid not in records: raise ValueError('PARTITION_UNKNOWN_EVIDENCE: '+eid)
            rid=records[eid]['reading_id']
            if rid not in s['selected_reading_ids']: raise ValueError('PARTITION_EVIDENCE_OUTSIDE_SELECTION')
            choices.setdefault(rid,{})[s['node_id']]=classes.get(rid)
    owners={}
    for rid in sorted(choices):
        owner=min(choices[rid],key=lambda sid:(choices[rid][sid]!='direct',load[sid],sid))
        owners[rid]=owner;load[owner]+=1
    for section in sections:
        available=[records[eid] for eid in section['evidence_ids']]
        groups={}
        for record in available: groups.setdefault(record['reading_id'],[]).append(record)
        def pack(rids):
            candidate=_part(bundle,section,rids,[r for rid in rids for r in groups[rid]],len(parts))
            if encoded_size(partition_model_inputs(candidate))<=budget-5000:
                parts.append(candidate);return
            if len(rids)==1:
                raise ValueError('REVIEW_PARTITION_UNIT_TOO_LARGE: 单篇完整章节证据仍超限；保留原始材料，不截断引文')
            middle=len(rids)//2;pack(rids[:middle]);pack(rids[middle:])
        if groups:pack(list(groups))
    if not parts: raise ValueError('REVIEW_PARTITION_EMPTY')
    assigned=set();section_order=list(dict.fromkeys(p['review_partition']['section_id'] for p in parts))
    section_weights={sid:sum(len(p['inputs']['corpus']['readings']) for p in parts if p['review_partition']['section_id']==sid) for sid in section_order}
    used_weights={sid:0 for sid in section_order}
    for i,part in enumerate(parts):
        meta=part['review_partition'];meta['total']=len(parts)
        rids=[r['reading_id'] for r in part['inputs']['corpus']['readings']]
        required=[rid for rid in rids if owners[rid]==meta['section_id'] and rid not in assigned];assigned.update(required)
        part['required_reading_ids']=required
        contract=part['inputs']['contract'];original=data['contract']
        # Allocate per section, then share a split section's range by its source
        # count. A tiny overflow batch must not receive a whole chapter's budget.
        sid=meta['section_id'];si=section_order.index(sid);weight=len(rids);used=used_weights[sid];total=section_weights[sid]
        for field in ('target_min_chars','target_max_chars'):
            section_budget=original[field]*(si+1)//len(section_order)-original[field]*si//len(section_order)
            contract[field]=section_budget*(used+weight)//total-section_budget*used//total
        used_weights[sid]+=weight
        if contract['target_min_chars']<1: raise ValueError('REVIEW_PARTITION_LENGTH_TOO_SMALL')
        papers={r['paper_id'] for r in part['inputs']['corpus']['readings'] if r['reading_id'] in required}
        contract['min_papers']=len(papers)
        if encoded_size(partition_model_inputs(part))>budget: raise ValueError('REVIEW_PARTITION_INPUT_BUDGET')
    if assigned!=set(owners): raise ValueError('REVIEW_PARTITION_READING_COVERAGE')
    return parts


def prose_parts(bundle):
    from review_writing.context import paragraph_context
    data=bundle['inputs'];parts=[]
    for paragraph in data['plan']['paragraphs']:
        pids={s['id'] for s in paragraph['sentences']}
        sentences=[s for s in data['draft']['sentences'] if s['id'] in pids]
        if not sentences: continue
        local=paragraph_context(data['plan'],data['evidence']['records'],data['corpus'],paragraph['id'])
        part=deepcopy(bundle);part.pop('validation_feedback',None)
        part['inputs'].update(plan=local['plan'],corpus=local['corpus'],evidence={'records':local['evidence']},draft={'sentences':sentences})
        part['inputs'].pop('research_context',None)
        for key in ('repair_proposal_request','base_plan','base_draft'):part['inputs'].pop(key,None)
        part['scope']={k:v for k,v in local.items() if k.startswith('allowed_')}
        part['review_partition']={'version':VERSION,'index':len(parts),'section_id':paragraph['id'],'title':paragraph['question']}
        if bundle['stage']=='audit':
            for key in ('blocking_findings','required_judgments'):
                part[key]=[deepcopy(row) for row in bundle.get(key,[]) or [] if row.get('sentence_id') in pids]
            # Source access records are selected for this paragraph, not copied
            # from every paper in the whole-document recovery request.
            if data.get('local_source_rechecks'):
                from review_writing.local_sources import attach_images
                part=attach_images(part)
        if bundle['stage']=='repair':
            audit=data.get('audit')
            if audit is not None:
                part['inputs']['audit']={**deepcopy(audit),'sentences':[
                    deepcopy(row) for row in audit['sentences'] if row['sentence_id'] in pids]}
            for key in ('blocking_findings','required_judgments'):
                part[key]=[deepcopy(row) for row in bundle.get(key,[]) or []
                           if not row.get('sentence_id') or row['sentence_id'] in pids]
            global_findings=[row for row in part.get('blocking_findings',[]) if not row.get('sentence_id')]
            targets=set(pids) if audit is None or global_findings else {
                row['sentence_id'] for row in part['inputs']['audit']['sentences']
                if row['verdict'] in {'unsupported','needs_review'}}
            targets.update(row['sentence_id'] for row in part.get('blocking_findings',[]) if row.get('sentence_id'))
            part['repair_sentence_ids']=[s['id'] for s in paragraph['sentences'] if s['id'] in targets]
        if encoded_size(partition_model_inputs(part))>BUDGET: raise ValueError('REVIEW_PARTITION_UNIT_TOO_LARGE: 单段完整证据超限；未截断')
        parts.append(part)
    for part in parts: part['review_partition']['total']=len(parts)
    if not parts: raise ValueError('REVIEW_PARTITION_EMPTY')
    return parts


def repair_transport(part):
    """Only flagged units are writable; the full local source context stays present."""
    result=deepcopy(part);targets=part['repair_sentence_ids']
    result['scope']['allowed_sentence_ids']=list(targets)
    feedback=result.get('validation_feedback',{})
    previous=feedback.get('previous_result')
    if isinstance(previous,dict) and isinstance(previous.get('sentences'),list):
        feedback['previous_result']={**previous,'sentences':[row for row in previous['sentences'] if row.get('id') in targets]}
    result['inputs']['repair_scope']={'writable_sentence_ids':list(targets),
        'retained_sentence_ids':[s['id'] for s in part['inputs']['draft']['sentences'] if s['id'] not in targets]}
    result['instructions']+=('\nSCOPED REPAIR: Only repair_scope.writable_sentence_ids may be changed. '
        'All other original prose is read-only context and will be retained byte-for-byte by the application. '
        'Use the complete local quotations and relevant audit findings. Correct unsupported claims and clarify uncertain conditions '
        'without adding evidence, changing approved bindings, weakening qualifications or padding length. '
        'The unchanged complete paragraph and final whole draft are validated after merging.')
    return result


def restore_repair_part(value,part):
    if not isinstance(value,dict) or set(value)!={'sentences'} or not isinstance(value['sentences'],list):
        raise ValueError('REPAIR_PATCH_FORMAT')
    ids=[row.get('id') for row in value['sentences'] if isinstance(row,dict)]
    if ids!=part['repair_sentence_ids'] or len(ids)!=len(value['sentences']):
        raise ValueError('REPAIR_PATCH_SCOPE_MISMATCH')
    patches={row['id']:row for row in value['sentences']}
    return {'sentences':[deepcopy(patches.get(row['id'],row)) for row in part['inputs']['draft']['sentences']]}


def validate_part(value, part):
    data=part['inputs']
    if part['stage']=='plan':
        value=validate_plan(value,data['evidence'],data['corpus'],data['contract'],templates=data['templates'])
        if data.get('quality_policy'):
            from review_writing.quality import validate_visual_sources
            validate_visual_sources(value,data.get('local_source_rechecks',{}),data['corpus'],data['evidence']['records'])
        validate_research_binding(value,data['research_context'])
        by_id={r['id']:r for r in data['evidence']['records']}
        cited={by_id[eid]['reading_id'] for p in value['paragraphs'] for sentence in p['sentences'] for eid in sentence['evidence_ids']}
        missing=set(part['required_reading_ids'])-cited
        if missing: raise ValueError('PARTITION_REQUIRED_READINGS_MISSING: '+','.join(sorted(missing)))
        repair=data.get('repair_proposal_context')
        if repair:
            from review_writing.repair_proposal import verify_lineage
            local_claims=deepcopy(repair['original_claims']);allowed={e['id'] for e in data['evidence']['records']}
            for claim in local_claims:claim['numerical_facts']=[f for f in claim['numerical_facts'] if set(f['evidence_ids'])<=allowed]
            verify_lineage({'paragraphs':[{'sentences':repair['original_units']}],'claims':local_claims},value,
                           repair['required_source_unit_ids'],repair['required_source_claim_ids'])
        return value
    if part['stage']=='audit': return validate_audit(value,data['draft'])
    return validate_draft(value,data['plan'],data['evidence'])


def namespace(value, prefix):
    """Rename generated identifiers and references only; never source IDs or prose."""
    v=deepcopy(value);name=lambda key:prefix+key
    for c in v['claims']:
        c['id']=name(c['id']);c['premise_claim_ids']=[name(k) for k in c['premise_claim_ids']]
        for f in c['numerical_facts']:
            f['id']=name(f['id']);f['input_fact_ids']=[name(k) for k in f['input_fact_ids']]
    for r in v['relations']:
        for key in ('id','source_claim_id','target_claim_id'):r[key]=name(r[key])
    for r in v['paper_roles']:r['paragraph_id']=name(r['paragraph_id'])
    for p in v['paragraphs']:
        p['id']=name(p['id'])
        for s in p['sentences']:
            original=set(s['claim_ids']);s['id']=name(s['id'])
            for key in ('claim_ids','relation_ids'):s[key]=[name(k) for k in s[key]]
            s['required_conditions']={name(k) if k in original else k:x for k,x in s['required_conditions'].items()}
    for c in v['contexts']:c['id']=name(c['id'])
    for n in v['outline']:n['paragraph_ids']=[name(k) for k in n['paragraph_ids']]
    for row in v.get('removed_units',[]):row['retained_in_unit_ids']=[name(k) for k in row['retained_in_unit_ids']]
    return v


def assemble(bundle, parts, results):
    data=bundle['inputs']
    if bundle['stage']!='plan':
        combined={'sentences':[s for result in results for s in result['sentences']]}
        if bundle['stage']=='audit':return validate_audit(combined,data['draft'])
        return validate_draft(combined,data['plan'],data['evidence'])
    keys=('claims','relations','paper_roles','paragraphs','contexts')
    if data.get('quality_policy'):keys+=('removed_units',)
    combined={key:[] for key in keys};bindings={}
    for i,(part,result) in enumerate(zip(parts,results)):
        result=namespace(result,f'part{i+1}_')
        for key in keys:combined[key].extend(result[key])
        bindings.setdefault(part['review_partition']['section_id'],[]).extend(p['id'] for p in result['paragraphs'])
    combined['outline']=[{**{k:n[k] for k in ('id','level','title','summary')},'paragraph_ids':bindings.get(n['id'],[])}
                         for n in data['research_context']['outline']['nodes']]
    if data.get('quality_policy'):combined['quality_contract_version']='review-quality-1'
    combined=validate_plan(combined,data['evidence'],data['corpus'],data['contract'],templates=data['templates'])
    validate_research_binding(combined,data['research_context'])
    return combined


def step(executor, bundle):
    """At most one model call per scheduler turn, with immutable, hashed checkpoints."""
    if bundle.get("stage")=="section_coverage":
        from .coverage_batches import step as coverage_step
        return coverage_step(executor,bundle)
    if bundle.get('inputs',{}).get('repair_proposal_request') and bundle['stage']=='plan':
        from .review_repair_proposal import proposal_parts
        parts=proposal_parts(bundle)
    else:parts=plan_parts(bundle) if bundle['stage']=='plan' else prose_parts(bundle)
    # Releasing a lease increments task.revision even though its frozen evidence
    # is unchanged. Checkpoints follow the immutable input fingerprint, not the
    # lease revision; submission still uses the freshly claimed revision.
    identity=digest([VERSION,bundle['task_id'],bundle['input_hash'],bundle.get('version')])
    root=Path(executor.root)/'.state/reader/review_parts'/identity;path=root/'manifest.json'
    hashes=[digest({k:v for k,v in part.items() if k!='revision'}) for part in parts]
    if path.exists():
        state=json.loads(path.read_text(encoding='utf8'))
        if state['part_input_hashes']!=hashes:
            migrated=False
            if bundle.get('inputs',{}).get('repair_proposal_request') and bundle['stage']=='plan':
                from .review_repair_proposal import migrate_pending_layout
                migrated=migrate_pending_layout(state,bundle,parts,path)
            if not migrated:raise ValueError('REVIEW_PARTITION_FROZEN_INPUT_CHANGED')
    else:
        state={'version':VERSION,'task_id':bundle['task_id'],'input_hash':bundle['input_hash'],'part_input_hashes':hashes,
               'parts':[{'status':'pending','attempts':0} for _ in parts]}
        _write(root/'frozen_bundle.json',bundle);_write(path,state)
    results=[]
    for i,item in enumerate(state['parts']):
        if item['status']=='completed':
            result=json.loads((root/f'part-{i}.json').read_text(encoding='utf8'))
            if digest(result)!=item['result_hash']:raise ValueError('REVIEW_PARTITION_CHECKPOINT_HASH_MISMATCH')
            results.append(validate_part(result,parts[i]));continue
        part=deepcopy(parts[i])
        if bundle['stage']=='repair' and not part['repair_sentence_ids']:
            result=validate_part(deepcopy(part['inputs']['draft']),part)
            _write(root/f'part-{i}.json',result)
            item.update(status='completed',result_hash=digest(result),retained_without_generation=True)
            item.pop('previous_result',None);item.pop('error',None);_write(path,state)
            results.append(result);continue
        if item.get('error'):
            transport=item.get('feedback_kind')=='transport' or item['error'].startswith('CODEX_INVALID_RESULT:')
            part['validation_feedback']={'error':item['error'],
                'instruction':'Repair only this part using its unchanged complete original evidence and local contract.'}
            if not transport:part['validation_feedback']['previous_result']=item.get('previous_result',{})
            if bundle['stage']=='plan' and not transport:
                from .review_part_feedback import partition_feedback
                part['validation_feedback']['binding_diagnostics']=partition_feedback(item.get('previous_result',{}),part)
        from .review_plan_recovery import applies, step as recovery_step
        if applies(parts[i],item):
            item['recovery_checkpoint']=str(root/f'part-{i}-recovery'/'manifest.json');_write(path,state)
            result=recovery_step(executor,parts[i],root/f'part-{i}-recovery',len(results),len(parts))
            _write(root/f'part-{i}.json',result)
            item.update(status='completed',result_hash=digest(result),recovery_completed=True)
            item.pop('previous_result',None);item.pop('error',None);_write(path,state);results.append(result)
            if i+1<len(parts):
                raise ReviewPartPending({'task_id':bundle['task_id'],'stage':bundle['stage'],'completed':len(results),
                    'total':len(parts),'title':parts[i]['review_partition']['title'],'repairing':False,'checkpoint':str(path)})
            break
        from .review_plan_bindings import start_attempt
        if bundle['stage']=='audit':start_audit_attempt(item)
        else:start_attempt(item)
        proposal=None
        try:
            if bundle['stage']=='audit':
                transport,mapping=audit_transport(part)
                proposal=restore_audit_findings(executor._generate(transport),mapping)
            elif bundle['stage']=='repair':
                proposal=restore_repair_part(executor._generate(repair_transport(part)),part)
            else:proposal=executor._generate(part)
            result=validate_part(proposal,parts[i])
        except Exception as exc:
            if not isinstance(exc,ValueError) and getattr(exc,'code',None)!='CODEX_INVALID_RESULT':raise
            item.update(error=str(exc),previous_result=getattr(exc,'result',None) or locals().get('proposal',{}),
                        feedback_kind='transport' if getattr(exc,'code',None)=='CODEX_INVALID_RESULT' else 'semantic');_write(path,state)
            if item['contract_attempts']>=3:
                if bundle['stage']=='repair' and item['contract_attempts']<5 and proposal is not None:
                    from .prose_output import length_repair_is_improving
                    if length_repair_is_improving(part,proposal,str(exc)):
                        raise ReviewPartPending({'task_id':bundle['task_id'],'stage':'repair','completed':len(results),
                            'total':len(parts),'title':part['review_partition']['title'],'repairing':True,
                            'validation_error':str(exc),'checkpoint':str(path)}) from exc
                if applies(parts[i],item):
                    raise ReviewPartPending({'task_id':bundle['task_id'],'stage':bundle['stage'],'completed':len(results),
                        'total':len(parts),'title':part['review_partition']['title'],'repairing':True,
                        'recovery_pending':True,'validation_error':str(exc),'checkpoint':str(path)}) from exc
                raise ReviewPartValidationError('REVIEW_PARTITION_VALIDATION: '+part['review_partition']['title']+': '+str(exc),
                    {'task_id':bundle['task_id'],'stage':bundle['stage'],'completed':len(results),'total':len(parts),
                     'title':part['review_partition']['title'],'repairing':False,'failed':True,
                     'validation_error':str(exc),'attempts':item['attempts'],'checkpoint':str(path)}) from exc
            raise ReviewPartPending({'task_id':bundle['task_id'],'stage':bundle['stage'],'completed':len(results),
                'total':len(parts),'title':part['review_partition']['title'],'repairing':True,'validation_error':str(exc),'checkpoint':str(path)})
        _write(root/f'part-{i}.json',result)
        item.update(status='completed',result_hash=digest(result));item.pop('previous_result',None);item.pop('error',None)
        _write(path,state);results.append(result)
        if i+1<len(parts):
            raise ReviewPartPending({'task_id':bundle['task_id'],'stage':bundle['stage'],'completed':len(results),
                'total':len(parts),'title':part['review_partition']['title'],'repairing':False,'checkpoint':str(path)})
        break
    result=assemble(bundle,parts,results)
    _write(root/'assembled.json',result)
    return result
