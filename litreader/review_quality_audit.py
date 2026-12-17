"""Cached local content/source audits plus a separate whole-document check."""
from copy import deepcopy
import json
from pathlib import Path

from review_writing.quality import VERSION, ContentAssessment, IssueDetail, validate_quality_audit
from review_writing.store import digest
from review_writing.validation import validate_audit
from .model_inputs import encoded_size,partition_model_inputs
from .review_generation_errors import ReviewPartPending,ReviewPartValidationError

AUDIT_VERSION='quality-audit-local-and-global-v1'


def needed(bundle):
    return bundle.get('stage')=='audit' and bundle.get('inputs',{}).get('quality_policy') and not bundle.get('review_partition')


def local_transport(part):
    from .review_partition import audit_transport
    wire,mapping=audit_transport(part)
    mapping=deepcopy(mapping)
    records={e['id']:e for e in part['inputs']['evidence']['records']}
    claims={c['id']:c for c in part['inputs']['plan']['claims']}
    usage={'type':'object','properties':{'used_in_prose':{'type':'boolean'},'reason':{'type':'string','minLength':1}},
           'required':['used_in_prose','reason'],'additionalProperties':False}
    detail=IssueDetail.model_json_schema()
    for key,row in mapping.items():
        rid=list(dict.fromkeys(records[eid]['reading_id'] for eid in row['evidence_ids']))
        row['_paper_aliases']={f'p{i+1}':v for i,v in enumerate(rid)}
        visual=[f for cid in row['claim_ids'] for f in claims[cid]['numerical_facts'] if f['kind']=='visual_reported']
        row['_visual_aliases']={f'f{i+1}':f['id'] for i,f in enumerate(visual)}
        visual_schema={'type':'object','properties':{'verdict':{'type':'string','enum':['matched','unreadable','conflict']},
                       'reason':{'type':'string','minLength':1}},'required':['verdict','reason'],'additionalProperties':False}
        spec=deepcopy(wire['output_schema']['properties']['findings']['properties'][key])
        local_detail=deepcopy(detail)
        local_detail['properties']['local_reading_id']={'type':'string','enum':['',*row['_paper_aliases']]}
        spec['properties'].update(content_assessment=ContentAssessment.model_json_schema(),
            paper_usage={'type':'object','properties':{alias:deepcopy(usage) for alias in row['_paper_aliases']},
                         'required':list(row['_paper_aliases']),'additionalProperties':False},
            issue_details={'type':'array','items':local_detail},
            visual_checks={'type':'object','properties':{alias:deepcopy(visual_schema) for alias in row['_visual_aliases']},
                           'required':list(row['_visual_aliases']),'additionalProperties':False})
        spec['required']+=['content_assessment','paper_usage','issue_details','visual_checks']
        wire['output_schema']['properties']['findings']['properties'][key]=spec
        target=next(x for x in wire['inputs']['audit_targets'] if x['key']==key)
        target['paper_targets']=[{'key':alias,'reading_id':rid,'evidence_ids':[eid for eid in row['evidence_ids'] if records[eid]['reading_id']==rid]}
                                  for alias,rid in row['_paper_aliases'].items()]
        target['visual_quantity_targets']=[{'key':alias,**deepcopy(f)} for (alias,_),f in zip(row['_visual_aliases'].items(),visual)]
    wire['instructions']+='\nQUALITY AUDIT: assess content and explicit paper usage for every target. A paper counts only when its actual contribution is present in the prose. A process disclaimer is not a contribution. Every negative content/paper assessment needs a concrete issue_detail and action. For local_recheck select local_reading_id from the target paper key (p1 etc.) and specify local_pages and/or local_terms to retrieve from that same frozen PDF; distinguish not extracted, missing local file, source conflict and unsupported claim. Unsupported source claims cannot be waived by human_judgment. Global consistency is checked separately: do not add requirements about unrelated sections or unavailable sources that are unnecessary for the current claim.'
    return wire,mapping


def restore_local(value,mapping,part):
    if not isinstance(value,dict) or set(value)!={'findings'} or set(value['findings'])!=set(mapping):raise ValueError('QUALITY_AUDIT_TARGET_COVERAGE')
    rows=[]
    for key,target in mapping.items():
        row=deepcopy(value['findings'][key]);usage=row.pop('paper_usage')
        for issue in row.get('issue_details',[]):
            ref=issue.get('local_reading_id','')
            if ref:
                if ref not in target['_paper_aliases']:raise ValueError('LOCAL_RECHECK_READING_SELECTOR_INVALID')
                issue['local_reading_id']=target['_paper_aliases'][ref]
        visual=row.pop('visual_checks',{})
        if set(visual)!=set(target['_visual_aliases']):raise ValueError('VISUAL_QUANTITY_AUDIT_COVERAGE')
        if set(usage)!=set(target['_paper_aliases']):raise ValueError('QUALITY_PAPER_USAGE_COVERAGE')
        row.update(sentence_id=target['id'],evidence_ids=deepcopy(target['evidence_ids']),
            paper_contributions=[{'reading_id':rid,**usage[alias]} for alias,rid in target['_paper_aliases'].items()],
            visual_checks=[{'fact_id':fid,**visual[alias]} for alias,fid in target['_visual_aliases'].items()])
        rows.append(row)
    result=validate_audit({'quality_contract_version':VERSION,'sentences':rows,'consistency_checked':False,'global_findings':[]},part['inputs']['draft'])
    return validate_quality_audit(result,part['inputs']['draft'],part['inputs']['plan'],part['inputs']['evidence']['records'],require_consistency=False)


def consistency_transport(bundle):
    data=bundle['inputs'];plan=data['plan'];sentences=data['draft']['sentences']
    sections={pid:node['id'] for node in plan['outline'] for pid in node['paragraph_ids']}
    owners={s['id']:sections.get(p['id'],p['id']) for p in plan['paragraphs'] for s in p['sentences']}
    mapping={f'u{i+1}':s['id'] for i,s in enumerate(sentences)}
    schema={'type':'object','properties':{'findings':{'type':'array','items':{
        'type':'object','properties':{'sentence_keys':{'type':'array','minItems':1,'items':{'type':'string','enum':list(mapping)}},
        'category':{'type':'string','enum':['semantic_contradiction','overgeneralization','citation_attribution','redundancy']},
        'reason':{'type':'string','minLength':1}},'required':['sentence_keys','category','reason'],'additionalProperties':False}}},
        'required':['findings'],'additionalProperties':False}
    part={k:deepcopy(v) for k,v in bundle.items() if k not in {'inputs','blocking_findings','required_judgments','validation_feedback'}}
    part.update(output_schema=schema,review_partition={'version':AUDIT_VERSION,'index':len(plan['paragraphs']),
        'total':len(plan['paragraphs'])+1,'section_id':'whole-document-consistency','title':'全文一致性与重复度审核'})
    part['inputs']={'contract':deepcopy(data['contract']),'quality_policy':deepcopy(data['quality_policy']),
        'corpus':{'readings':[]},'evidence':{'records':[]},
        'outline':[{k:n[k] for k in ('id','level','title','summary')} for n in plan['outline']],
        'whole_document':[{'key':key,'section_id':owners[sid],'text':sentences[i]['text']} for i,(key,sid) in enumerate(mapping.items())]}
    part['instructions']='''WHOLE-DOCUMENT CONSISTENCY ONLY. All supplied text is the current proposed manuscript, not an external source. Local source entailment, numeric and paper contribution audits are separate and cannot be overridden here. Check internal consistency of response quantities, comparison baselines, conditions, attribution and qualifications between sections; identify needless repeated conclusions or process disclaimers. Do not create new scientific claims or judge a paper from material not provided. Return concrete affected sentence_keys and reasons; an empty findings array means you found no cross-document inconsistency, not that the review has passed its source audits. Do not require a generic disclaimer at paragraph/section endings. Return only the supplied schema.'''
    if encoded_size(partition_model_inputs(part))>440000:raise ValueError('QUALITY_GLOBAL_INPUT_TOO_LARGE: whole manuscript retained; no truncation')
    return part,mapping


def cache_key(part,executor):
    import hashlib
    import review_writing.validation as validation
    import review_writing.quality as quality
    import review_writing.quantities as quantities
    import review_writing.prior_findings as prior_findings
    projection=partition_model_inputs(part)
    for k in ('task_id','project_id','version','revision','input_hash'):projection.pop(k,None)
    rules={Path(m.__file__).name:hashlib.sha256(Path(m.__file__).read_bytes()).hexdigest() for m in (validation,quality,quantities,prior_findings)}
    return digest([AUDIT_VERSION,rules,projection,{'model':'gpt-6-luna','effort':getattr(executor,'reasoning_effort',None)}])


def step(executor,bundle):
    from .review_partition import prose_parts,_write
    parts=prose_parts(bundle);global_part,global_map=consistency_transport(bundle)
    root=Path(executor.root)/'.state/reader/quality_audits'/digest([AUDIT_VERSION,bundle['task_id'],bundle['input_hash']])
    path=root/'manifest.json';hashes=[digest({k:v for k,v in part.items() if k!='revision'}) for part in parts]+[digest(global_part['inputs'])]
    if path.exists():
        manifest=json.loads(path.read_text(encoding='utf-8'))
        if manifest['input_hashes']!=hashes:raise ValueError('QUALITY_AUDIT_FROZEN_INPUT_CHANGED')
    else:
        manifest={'version':AUDIT_VERSION,'task_id':bundle['task_id'],'input_hashes':hashes,
                  'parts':[{'status':'pending','attempts':0} for _ in hashes]}
        _write(root/'frozen_bundle.json',bundle);_write(path,manifest)
    results=[];global_result=None;generated=False
    for index,item in enumerate(manifest['parts']):
        is_global=index==len(parts)
        part=global_part if is_global else parts[index]
        if not is_global:wire,mapping=local_transport(part)
        else:wire,mapping=part,global_map
        key=cache_key(wire,executor);cached=Path(executor.root)/'.state/reader/quality_audit_cache'/(key+'.json')
        def validate(result):
            if is_global:
                from review_writing.quality import ConsistencyFinding
                return {'global_findings':[ConsistencyFinding.model_validate(x).model_dump() for x in result['global_findings']]}
            validate_audit(result,part['inputs']['draft'])
            return validate_quality_audit(result,part['inputs']['draft'],part['inputs']['plan'],part['inputs']['evidence']['records'],require_consistency=False)
        if item['status']=='completed':
            result=json.loads((root/f'part-{index}.json').read_text(encoding='utf-8'))
            if digest(result)!=item['result_hash']:raise ValueError('QUALITY_AUDIT_CHECKPOINT_HASH_MISMATCH')
            result=validate(result)
        elif cached.exists():
            record=json.loads(cached.read_text(encoding='utf-8'))
            if record['key']!=key or digest(record['result'])!=record['result_hash']:raise ValueError('QUALITY_AUDIT_CACHE_HASH_MISMATCH')
            result=validate(record['result']);item['reused_exact_input']=True
        else:
            if item.get('error'):wire['validation_feedback']={'error':item['error'],'instruction':'Correct the malformed finding. Preserve real scientific/content problems; do not manufacture a pass.'}
            item['attempts']+=1
            try:
                raw=executor._generate(wire)
                generated=True
                if is_global:
                    if not isinstance(raw,dict) or set(raw)!={'findings'}:raise ValueError('GLOBAL_AUDIT_FORMAT')
                    result={'global_findings':[{'sentence_ids':[mapping[k] for k in x['sentence_keys']],
                                'category':x['category'],'reason':x['reason']} for x in raw['findings']]}
                    result=validate(result)
                else:result=restore_local(raw,mapping,part)
            except Exception as exc:
                if not isinstance(exc,(ValueError,KeyError)) and getattr(exc,'code',None)!='CODEX_INVALID_RESULT':raise
                item['error']=str(exc);_write(path,manifest)
                detail={'task_id':bundle['task_id'],'stage':'audit','completed':index,'total':len(hashes),
                        'quality_audit':True,'checkpoint':str(path),'validation_error':str(exc),'failed':item['attempts']>=3}
                if item['attempts']>=3:raise ReviewPartValidationError('QUALITY_AUDIT_VALIDATION: '+str(exc),detail) from exc
                raise ReviewPartPending(detail) from exc
            actual_key=cache_key(wire,executor)
            actual_cache=cached.parent/(actual_key+'.json')
            _write(actual_cache,{'key':actual_key,'result':result,'result_hash':digest(result),'contract_version':AUDIT_VERSION})
            _write(root/f'part-{index}.json',result);item.update(status='completed',result_hash=digest(result));item.pop('error',None);_write(path,manifest)
            if index+1<len(hashes):raise ReviewPartPending({'task_id':bundle['task_id'],'stage':'audit','completed':index+1,
                'total':len(hashes),'quality_audit':True,'checkpoint':str(path),'repairing':False})
        _write(root/f'part-{index}.json',result);item.update(status='completed',result_hash=digest(result));item.pop('error',None);_write(path,manifest)
        if is_global:global_result=result
        else:results.extend(result['sentences'])
    combined={'quality_contract_version':VERSION,'sentences':results,'consistency_checked':True,'global_findings':global_result['global_findings']}
    from review_writing.validation import merge_audit_findings
    current=merge_audit_findings(combined,bundle['inputs']['draft'],bundle['inputs']['plan'],bundle['inputs']['evidence'])
    from .review_prior_resolution import step as prior_step,resolution_parts
    prior_count=len(resolution_parts(bundle,current))
    if generated and prior_count:
        manifest['prior_resolution_total']=prior_count;_write(path,manifest)
        raise ReviewPartPending({'task_id':bundle['task_id'],'stage':'audit','completed':len(parts)+1,
            'total':len(parts)+1+prior_count,'quality_audit':True,'checkpoint':str(path),'next_phase':'prior_resolution'})
    combined['prior_resolutions']=prior_step(executor,bundle,current,root/'prior_resolutions',len(parts)+1)
    value=validate_quality_audit(validate_audit(combined,bundle['inputs']['draft']),bundle['inputs']['draft'],bundle['inputs']['plan'],bundle['inputs']['evidence']['records'],baseline=bundle['inputs'].get('repair_proposal_request'))
    _write(root/'assembled.json',value);return value
