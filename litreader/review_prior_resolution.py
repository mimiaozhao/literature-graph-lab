"""Original-model resolution of baseline issues, backed by current local audits."""
from copy import deepcopy
import json
from pathlib import Path

from review_writing.quality import PriorResolution
from review_writing.prior_findings import validate_resolutions
from review_writing.store import digest
from .model_inputs import encoded_size,partition_model_inputs
from .review_generation_errors import ReviewPartPending,ReviewPartValidationError


def resolution_parts(bundle,current_audit):
    data=bundle['inputs'];baseline=data.get('repair_proposal_request')
    if not baseline:return []
    original={s['id']:s for s in data['base_draft']['sentences']};draft={s['id']:s for s in data['draft']['sentences']}
    planned={s['id']:s for p in data['plan']['paragraphs'] for s in p['sentences']};claims={c['id']:c for c in data['plan']['claims']}
    outcomes={s['sentence_id']:s for s in current_audit['sentences']}
    evidence={e['id']:e for e in data['evidence']['records']};readings={r['reading_id']:r for r in data['corpus']['readings']}
    def sources(eids):
        return [{k:readings[rid].get(k) for k in ('reading_id','paper_id','title','doi')}
                for rid in dict.fromkeys(evidence[eid]['reading_id'] for eid in eids)]
    targets=[a for a in baseline['issue_snapshot']['sentences'] if a['verdict']!='supported'];parts=[]
    removed={sid:r for r in data['plan'].get('removed_units',[]) for sid in r['source_unit_ids']}
    def pack(rows):
        oldids={a['sentence_id'] for a in rows};oldclaims={cid for uid in oldids for cid in baseline.get('unit_claim_lineage',{}).get(uid,[])}
        sids=list(dict.fromkeys(sid for sid,s in planned.items() if set(s['source_unit_ids'])&oldids
             or oldclaims&{origin for cid in s['claim_ids'] for origin in claims[cid]['source_claim_ids']}))
        units={f'u{i+1}':sid for i,sid in enumerate(sids)};facts={}
        for sid in sids:
            for cid in draft[sid]['claim_ids']:
                for f in claims[cid]['numerical_facts']:facts[f['id']]=f
        fact_map={f'f{i+1}':fid for i,fid in enumerate(facts)};mapping={f'b{i+1}':a['sentence_id'] for i,a in enumerate(rows)}
        answer={'type':'object','properties':{'status':{'type':'string','enum':['resolved','pending','not_applicable']},
          'sentence_keys':{'type':'array','items':{'type':'string','enum':list(units)}} if units else {'type':'array','maxItems':0,'items':{'type':'string'}},
          'fact_keys':{'type':'array','items':{'type':'string','enum':list(fact_map)}} if fact_map else {'type':'array','maxItems':0,'items':{'type':'string'}},
          'category':{'type':'string','enum':['structure','local_evidence_gap','numerical_binding','semantic_contradiction','overgeneralization','citation_attribution','redundancy','process_note','human_judgment']},
          'reason':{'type':'string','minLength':1}},'required':['status','sentence_keys','fact_keys','category','reason'],'additionalProperties':False}
        schema={'type':'object','properties':{'resolutions':{'type':'object','properties':{k:deepcopy(answer) for k in mapping},'required':list(mapping),'additionalProperties':False}},'required':['resolutions'],'additionalProperties':False}
        part={k:deepcopy(v) for k,v in bundle.items() if k not in {'inputs','blocking_findings','required_judgments','validation_feedback'}}
        part.update(output_schema=schema,review_partition={'version':'prior-issue-resolution-v1','index':len(parts),'section_id':'prior-'+str(len(parts)),'title':'核对历史未解决问题的处理证据'})
        part['inputs']={'corpus':{'readings':[]},'evidence':{'records':[]},'quality_policy':data['quality_policy'],
          'prior_issue_targets':[{'key':key,'finding':{k:v for k,v in rows[i].items() if k!='evidence_ids'},
                                 'source_papers':sources(rows[i]['evidence_ids']),'original_text':original[sid]['text'],
                                 'removed_record':removed.get(sid)} for i,(key,sid) in enumerate(mapping.items())],
          'current_units':[{'key':key,'text':draft[sid]['text'],'source_unit_ids':planned[sid]['source_unit_ids'],
                            'source_claim_ids':list(dict.fromkeys(origin for cid in planned[sid]['claim_ids'] for origin in claims[cid]['source_claim_ids'])),
                            'local_audit':{k:v for k,v in outcomes[sid].items() if k not in {'evidence_ids','paper_contributions'}}} for key,sid in units.items()],
          'current_fact_targets':[{'key':key,'fact':{k:v for k,v in facts[fid].items() if k!='evidence_ids'},'source_papers':sources(facts[fid]['evidence_ids'])} for key,fid in fact_map.items()]}
        part['instructions']='''RESOLVE PRIOR FINDINGS, not new scientific generation. The original audit and original prose are historical diagnoses. Current units, source-bound numerical facts and completed current local audit outcomes are supplied as resolution evidence, not permission to override those audits. Resolve every b-key. A resolved finding needs current sentence_keys that explicitly retain its source_unit_id, and all selected units must have passed their local evidence/content audit. Numeric issues additionally require fact_keys covering the flagged numbers and units, and those facts must actually be mentioned in the selected prose; simply omitting a number never resolves it. not_applicable is allowed only for a non-numeric verification-process unit explicitly removed in the newly confirmed plan. Otherwise keep pending with its real category and concrete reason. Do not reinterpret pending as passed, clear a conflict by adding a caveat, fabricate human decisions or use external sources.'''
        if encoded_size(partition_model_inputs(part))>440000:
            if len(rows)==1:raise ValueError('PRIOR_RESOLUTION_INPUT_TOO_LARGE')
            middle=len(rows)//2;pack(rows[:middle]);pack(rows[middle:]);return
        parts.append((part,mapping,units,fact_map,rows))
    for i in range(0,len(targets),6):pack(targets[i:i+6])
    return parts


def step(executor,bundle,current_audit,root,completed_base):
    from .review_partition import _write
    from .review_quality_audit import cache_key
    pieces=resolution_parts(bundle,current_audit)
    if not pieces:return []
    path=root/'manifest.json';hashes=[digest({k:v for k,v in p.items() if k!='revision'}) for p,*_ in pieces]
    if path.exists():
        state=json.loads(path.read_text(encoding='utf-8'))
        if state['input_hashes']!=hashes:raise ValueError('PRIOR_RESOLUTION_FROZEN_INPUT_CHANGED')
    else:state={'task_id':bundle['task_id'],'input_hashes':hashes,'parts':[{'status':'pending','attempts':0} for _ in pieces]};_write(path,state)
    results=[]
    for i,item in enumerate(state['parts']):
        part,mapping,units,facts,rows=pieces[i];key=cache_key(part,executor)
        cache=Path(executor.root)/'.state/reader/quality_audit_cache'/(key+'.json')
        def validate(value):
            value=[PriorResolution.model_validate(x).model_dump() for x in value]
            validate_resolutions({**current_audit,'prior_resolutions':value},bundle['inputs']['draft'],bundle['inputs']['plan'],
                {'issue_snapshot':{'sentences':rows},'unit_claim_lineage':bundle['inputs']['repair_proposal_request'].get('unit_claim_lineage',{})})
            return value
        if item['status']=='completed':
            value=json.loads((root/f'part-{i}.json').read_text(encoding='utf-8'))
            if digest(value)!=item['result_hash']:raise ValueError('PRIOR_RESOLUTION_CHECKPOINT_HASH_MISMATCH')
            results+=validate(value);continue
        if cache.exists():
            saved=json.loads(cache.read_text(encoding='utf-8'))
            if saved['key']!=key or digest(saved['result'])!=saved['result_hash']:raise ValueError('PRIOR_RESOLUTION_CACHE_HASH_MISMATCH')
            value=validate(saved['result']);item['reused_exact_input']=True
        else:
            item['attempts']+=1;wire=deepcopy(part)
            if item.get('error'):wire['validation_feedback']={'error':item['error'],'instruction':'Supply concrete resolution evidence or retain pending; do not fabricate a successful resolution.'}
            try:
                raw=executor._generate(wire)
                if set(raw)!={'resolutions'} or set(raw['resolutions'])!=set(mapping):raise ValueError('PRIOR_RESOLUTION_KEYS')
                value=validate([{'source_unit_id':sid,'status':raw['resolutions'][k]['status'],
                  'category':raw['resolutions'][k]['category'],'reason':raw['resolutions'][k]['reason'],
                  'current_sentence_ids':[units[x] for x in raw['resolutions'][k]['sentence_keys']],
                  'fact_ids':[facts[x] for x in raw['resolutions'][k]['fact_keys']]} for k,sid in mapping.items()])
            except Exception as exc:
                if not isinstance(exc,(ValueError,KeyError)) and getattr(exc,'code',None)!='CODEX_INVALID_RESULT':raise
                item['error']=str(exc);_write(path,state)
                detail={'task_id':bundle['task_id'],'stage':'audit','completed':completed_base+i,'total':completed_base+len(pieces),'checkpoint':str(path),'prior_resolution':True,'validation_error':str(exc),'failed':item['attempts']>=3}
                if item['attempts']>=3:raise ReviewPartValidationError('PRIOR_RESOLUTION_VALIDATION: '+str(exc),detail) from exc
                raise ReviewPartPending(detail) from exc
            actual=cache_key(wire,executor)
            _write(cache.parent/(actual+'.json'),{'key':actual,'result':value,'result_hash':digest(value)})
        _write(root/f'part-{i}.json',value);item.update(status='completed',result_hash=digest(value));item.pop('error',None);_write(path,state);results+=value
        if i+1<len(pieces):raise ReviewPartPending({'task_id':bundle['task_id'],'stage':'audit','completed':completed_base+i+1,'total':completed_base+len(pieces),'checkpoint':str(path),'prior_resolution':True})
    return results
