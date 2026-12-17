"""Original-scheduler proposals for missing numerical bindings and source context."""
from copy import deepcopy
import json
from pathlib import Path
from review_writing.store import digest
from review_writing.validation import validate_plan,_QUANTITY,_bound_material_grade,_bound_symbolic_identifier
from review_writing.outline import validate_research_binding
from .model_inputs import encoded_size,partition_model_inputs
from .review_generation_errors import ReviewPartPending,ReviewPartValidationError

VERSION='evidence-plan-amendment-v1'


def needed(bundle):
    return (isinstance(bundle,dict) and bundle.get('stage')=='plan'
        and bool(bundle.get('inputs',{}).get('plan_amendment_request')) and not bundle.get('plan_amendment_part'))


def parts(bundle):
    data=bundle['inputs'];base=data['base_plan'];request=data['plan_amendment_request']
    records={e['id']:e for e in data['evidence']['records']};claims={c['id']:c for c in base['claims']};result=[]
    for cid in request['target_claim_ids']:
        claim=claims[cid];choices=[]
        for eid in claim['evidence_ids']:
            choices.append({'evidence_id':eid,'anchor_id':eid})
            choices.extend({'evidence_id':extra,'anchor_id':eid} for extra in request['context_extensions'].get(eid,[]))
        mapping={f'e{i+1}':c for i,c in enumerate(choices)};forward={}
        for ref,c in mapping.items():
            if c['evidence_id']==c['anchor_id']:forward[c['evidence_id']]=ref
        uses=[deepcopy(s) for s in data['base_draft']['sentences'] if cid in s['claim_ids']]
        quantities=[]
        for sentence in uses:
            for match in _QUANTITY.finditer(sentence['text']):
                bound=[records[eid] for eid in sentence['evidence_ids']]
                if (_bound_material_grade(match,sentence['text'],[claims[k] for k in sentence['claim_ids']],bound)
                    or _bound_symbolic_identifier(match,sentence['text'],bound)):continue
                row={'value':match['value'],'unit':match['unit']}
                if row not in quantities:quantities.append(row)
        supplied=[]
        for ref,c in mapping.items():
            supplied.append({**deepcopy(records[c['evidence_id']]),'id':ref,'original_anchor_ref':forward[c['anchor_id']]})
        readings={e['reading_id'] for e in supplied};refs=list(mapping)
        context_refs=[ref for ref,c in mapping.items() if c['evidence_id']!=c['anchor_id']]
        context_array={'type':'array','items':{'type':'string','enum':context_refs}} if context_refs else {'type':'array','items':{'type':'string'},'maxItems':0}
        schema={'type':'object','additionalProperties':False,'properties':{
            'additional_context_refs':context_array,
            'numerical_facts':{'type':'array','maxItems':len(quantities),'items':{'type':'object','additionalProperties':False,
                'properties':{'value':{'type':'string','minLength':1},'unit':{'type':'string'},
                    'evidence_refs':{'type':'array','minItems':1,'items':{'type':'string','enum':refs}}},
                'required':['value','unit','evidence_refs']}},
            'unresolved_issues':{'type':'array','items':{'type':'string','minLength':1}}},
            'required':['additional_context_refs','numerical_facts','unresolved_issues']}
        from .review_plan_transport import translate
        part={k:deepcopy(v) for k,v in bundle.items() if k not in {'inputs','output_schema','validation_feedback','blocking_findings','required_judgments'}}
        part.update(plan_amendment_part=True,output_schema=schema,
            review_partition={'version':VERSION,'index':len(result),'total':len(request['target_claim_ids']),
                'section_id':cid,'title':'补全原计划的数值与来源绑定：'+cid})
        part['inputs']={'global_contract':deepcopy(data['contract']),
            'corpus':{**deepcopy(data['corpus']),'readings':[deepcopy(x) for x in data['corpus']['readings'] if x['reading_id'] in readings]},
            'evidence':{'records':supplied},'claim_to_amend':translate(claim,forward,record_ids=False),
            'source_context_options':[{'ref':ref,'original_anchor_ref':forward[c['anchor_id']]}
                for ref,c in mapping.items() if c['evidence_id']!=c['anchor_id']],
            'draft_uses':[{'sentence_id':s['id'],'text':s['text'],'other_claim_ids':[x for x in s['claim_ids'] if x!=cid]} for s in uses],
            'quantities_in_bound_sentences':quantities,
            'findings':[deepcopy(x) for x in request['findings'] if x['sentence_id'] in {s['id'] for s in uses}]}
        part['instructions']+=wire_instructions()
        if encoded_size(partition_model_inputs(part))>440000:raise ValueError('AMENDMENT_CLAIM_INPUT_TOO_LARGE: '+cid)
        result.append((part,mapping))
    if not result:raise ValueError('AMENDMENT_TARGETS_EMPTY')
    return result


def wire_instructions():
    return ('\nEVIDENCE PLAN AMENDMENT OVERRIDE: This is a proposed addendum to one fixed approved claim, not a new outline or prose. '
        'global_contract remains binding for the full unchanged review; its word count and paper minimum are not requirements for this metadata-only patch. '
        'Return only additional_context_refs, numerical_facts and unresolved_issues. Never rewrite claim text, conditions, scope, roles, prose or judgments. '
        'The complete original quotations are supplied with short source selectors. Context entries point to the exact same original source node as original_anchor_ref. '
        'Select a context entry only when it provides relevant original support for this existing claim. '
        'Bind reported quantitative values that this claim actually supports in draft_uses to their exact original quotations. '
        'A draft sentence may contain other claims: do not assign their quantities to this claim merely because a number occurs somewhere. '
        'value and unit must be verbatim source literals; no calculation, guessed conversion, inferred table label or changed source value is allowed. '
        'The application supplies identical source_value/source_unit, kind=reported and stable fact IDs, then runs the original NumericalFact validator. '
        'Keep existing facts; propose only additions needed for the quoted quantitative statements. '
        'If a binding is ambiguous or unsupported, report the exact unresolved issue rather than fabricating a record. '
        'This proposal requires new human plan confirmation before the saved draft can use the new bindings. No approval fields are permitted.')


def decode_patch(value,mapping,cid):
    if not isinstance(value,dict) or set(value)!={'additional_context_refs','numerical_facts','unresolved_issues'}:
        raise ValueError('AMENDMENT_PATCH_FORMAT')
    selected=[]
    def choose(ref):
        if ref not in mapping:raise ValueError('AMENDMENT_UNKNOWN_SOURCE_SELECTOR')
        row=mapping[ref]
        if row not in selected:selected.append(deepcopy(row))
        return row['evidence_id']
    for ref in value['additional_context_refs']:choose(ref)
    facts=[]
    for row in value['numerical_facts']:
        ids=list(dict.fromkeys(choose(ref) for ref in row['evidence_refs']))
        fact={'id':'num_'+digest([cid,row['value'],row['unit'],ids])[:24],
            'kind':'reported','value':row['value'],'unit':row['unit'],'source_value':row['value'],'source_unit':row['unit'],
            'evidence_ids':ids,'calculation':None,'input_fact_ids':[]}
        if fact not in facts:facts.append(fact)
    return {'claim_id':cid,'selected_sources':selected,'facts':facts,'issues':deepcopy(value['unresolved_issues'])}


def compile_proposal(bundle,patches):
    data=bundle['inputs'];base=data['base_plan'];plan=deepcopy(base);claims={c['id']:c for c in plan['claims']}
    anchors={};notes=[]
    for patch in patches:
        claim=claims[patch['claim_id']]
        for source in patch['selected_sources']:
            eid=source['evidence_id'];anchor=source['anchor_id']
            if eid not in claim['evidence_ids']:claim['evidence_ids'].append(eid)
            if eid!=anchor:anchors.setdefault(eid,set()).add(anchor)
        for fact in patch['facts']:
            signature=lambda f:{k:v for k,v in f.items() if k!='id'}
            if not any(signature(f)==signature(fact) for f in claim['numerical_facts']):claim['numerical_facts'].append(deepcopy(fact))
        notes.append({'claim_id':patch['claim_id'],'issues':deepcopy(patch['issues'])})
    done=set();active=set()
    def close(cid):
        if cid in active:raise ValueError('AMENDMENT_CYCLIC_PREMISE')
        if cid in done:return
        active.add(cid);claim=claims[cid]
        for premise in claim['premise_claim_ids']:
            close(premise);claim['evidence_ids']=list(dict.fromkeys(claim['evidence_ids']+claims[premise]['evidence_ids']))
        active.remove(cid);done.add(cid)
    for cid in claims:close(cid)
    for relation in plan['relations']:
        relation['evidence_ids']=list(dict.fromkeys(relation['evidence_ids']+claims[relation['source_claim_id']]['evidence_ids']+claims[relation['target_claim_id']]['evidence_ids']))
    records={e['id']:e for e in data['evidence']['records']}
    for oldp,p in zip(base['paragraphs'],plan['paragraphs']):
        for old,sentence in zip(oldp['sentences'],p['sentences']):
            sentence['evidence_ids']=list(dict.fromkeys(eid for cid in sentence['claim_ids'] for eid in claims[cid]['evidence_ids']))
            for eid in set(sentence['evidence_ids'])-set(old['evidence_ids']):
                options={old['citation_intents'][a] for a in anchors.get(eid,[]) if a in old['evidence_ids']}
                if len(options)!=1:raise ValueError('AMENDMENT_CONTEXT_INTENT_AMBIGUOUS: '+sentence['id'])
                sentence['citation_intents'][eid]=next(iter(options))
        for role in plan['paper_roles']:
            if role['paragraph_id']==p['id']:
                extra=[eid for s in p['sentences'] for eid in s['evidence_ids'] if records[eid]['reading_id']==role['reading_id']]
                role['evidence_ids']=list(dict.fromkeys(role['evidence_ids']+extra))
    value=validate_plan(plan,data['evidence'],data['corpus'],data['contract'],templates=data['templates'])
    validate_research_binding(value,data.get('research_context'))
    return {'plan':value,'notes':notes}


def step(executor,bundle):
    from .review_partition import _write
    pieces=parts(bundle);root=Path(executor.root)/'.state/reader/plan_amendments'/digest([VERSION,bundle['task_id'],bundle['input_hash']]);path=root/'manifest.json'
    hashes=[digest({k:v for k,v in p.items() if k!='revision'}) for p,_ in pieces]
    if path.exists():
        state=json.loads(path.read_text(encoding='utf-8'))
        if state['input_hashes']!=hashes:raise ValueError('AMENDMENT_FROZEN_INPUT_CHANGED')
    else:
        state={'version':VERSION,'task_id':bundle['task_id'],'input_hash':bundle['input_hash'],'input_hashes':hashes,
            'parts':[{'status':'pending','attempts':0} for _ in pieces]};_write(root/'frozen_bundle.json',bundle);_write(path,state)
    patches=[]
    for i,item in enumerate(state['parts']):
        part,mapping=pieces[i]
        if item['status']=='completed':
            patch=json.loads((root/f'part-{i}.json').read_text(encoding='utf-8'))
            if digest(patch)!=item['result_hash']:raise ValueError('AMENDMENT_CHECKPOINT_HASH_MISMATCH')
            patches.append(patch);continue
        part=deepcopy(part)
        if item.get('error'):part['validation_feedback']={'error':item['error'],'previous_patch':item.get('previous_patch'),
            'instruction':'Correct only these proposed bindings using the complete unchanged quotations; never alter source values or invent missing support.'}
        item['attempts']+=1;wire=None
        try:
            wire=executor._generate(part);patch=decode_patch(wire,mapping,part['review_partition']['section_id'])
            compile_proposal(bundle,patches+[patch])
        except Exception as exc:
            if not isinstance(exc,ValueError) and getattr(exc,'code',None)!='CODEX_INVALID_RESULT':raise
            item.update(error=str(exc),previous_patch=wire);_write(path,state)
            progress={'task_id':bundle['task_id'],'stage':'plan','completed':len(patches),'total':len(pieces),
                'title':part['review_partition']['title'],'repairing':True,'validation_error':str(exc),'checkpoint':str(path),'plan_amendment':True}
            if item['attempts']>=3:raise ReviewPartValidationError('AMENDMENT_VALIDATION: '+str(exc),{**progress,'failed':True}) from exc
            raise ReviewPartPending(progress) from exc
        patches.append(patch);_write(root/f'part-{i}.json',patch);item.update(status='completed',result_hash=digest(patch));item.pop('error',None);item.pop('previous_patch',None);_write(path,state)
        if i+1<len(pieces):raise ReviewPartPending({'task_id':bundle['task_id'],'stage':'plan','completed':len(patches),'total':len(pieces),
            'title':part['review_partition']['title'],'repairing':False,'checkpoint':str(path),'plan_amendment':True})
    result=compile_proposal(bundle,patches);_write(root/'assembled.json',result);return result
