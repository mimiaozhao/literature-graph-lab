"""Recover a repeatedly invalid large plan part in small, fully validated groups.

This never edits a rejected claim or invents a missing role. Every subgroup is
generated from its complete original source records; the assembled parent is
validated against the unchanged parent contract before its checkpoint is saved.
"""
from copy import deepcopy
import json
from math import ceil
from pathlib import Path

from review_writing.store import digest
from .model_inputs import encoded_size, partition_model_inputs
from .review_partition import _part, _write, validate_part, assemble, ReviewPartPending, ReviewPartValidationError

POLICY='bounded-plan-recovery-v1'
MAX_READINGS=12
MAX_INPUT_BYTES=180_000


def applies(part, state):
    return (part['stage']=='plan' and state.get('attempts',0)>=3
            and len(part['inputs']['corpus']['readings'])>MAX_READINGS)


def split(part, max_readings=MAX_READINGS, max_bytes=MAX_INPUT_BYTES):
    source=part['inputs'];readings=source['corpus']['readings']
    ids=[r['reading_id'] for r in readings];required=set(part['required_reading_ids'])
    if not required.issubset(ids):raise ValueError('RECOVERY_REQUIRED_READING_UNKNOWN')
    count=ceil(len(ids)/max_readings);bins=[[] for _ in range(count)]
    # Balance mandatory sources first. Optional sources and all their original
    # quotations stay in the groups; no paper is filtered out to meet a budget.
    for rid in [r for r in ids if r in required]+[r for r in ids if r not in required]:
        target=min(range(count),key=lambda i:(len(bins[i]),i));bins[target].append(rid)
    section=source['research_context']['sections'][0];children=[]
    def pack(group):
        chosen=set(group);records=[r for r in source['evidence']['records'] if r['reading_id'] in chosen]
        child=_part(part,section,group,records,part['review_partition']['index'])
        child['global_outline']=deepcopy(part.get('global_outline',child['global_outline']))
        child['required_reading_ids']=[rid for rid in part['required_reading_ids'] if rid in chosen]
        if encoded_size(partition_model_inputs(child))>max_bytes-6000:
            if len(group)<2:raise ValueError('RECOVERY_SINGLE_PAPER_TOO_LARGE: original quotations were not truncated')
            middle=len(group)//2;pack(group[:middle]);pack(group[middle:]);return
        children.append(child)
    for group in bins:
        if group:pack(group)
    allocated=0;parent_count=len(ids)
    for i,child in enumerate(children):
        size=len(child['inputs']['corpus']['readings'])
        child['review_partition']={**part['review_partition'],'recovery_policy':POLICY,'subpart_index':i,'subpart_total':len(children)}
        for field in ('target_min_chars','target_max_chars'):
            budget=source['contract'][field]
            child['inputs']['contract'][field]=budget*(allocated+size)//parent_count-budget*allocated//parent_count
        allocated+=size
        child['inputs']['contract']['min_papers']=len({r['paper_id'] for r in child['inputs']['corpus']['readings'] if r['reading_id'] in child['required_reading_ids']})
        child['instructions']+=('\nSMALL-GROUP RECOVERY: This is one source-complete group within a larger confirmed section. '
            'Use its own exact quotations and required reading IDs. Keep claims local and source-supported; do not claim this group '
            'represents the whole literature. Do not reuse IDs from a rejected larger plan. Build and validate all local premise, '
            'sentence and paper-role links. Other groups are processed separately and the unchanged parent contract is checked after merging.')
        if child['inputs']['contract']['target_min_chars']<1 or encoded_size(partition_model_inputs(child))>max_bytes:
            raise ValueError('RECOVERY_GROUP_BUDGET_INVALID')
    original={r['id']:r for r in source['evidence']['records']}
    supplied={r['id']:r for child in children for r in child['inputs']['evidence']['records']}
    if supplied!=original or len([r for c in children for r in c['inputs']['evidence']['records']])!=len(original):
        raise ValueError('RECOVERY_SOURCE_COVERAGE_CHANGED')
    return children


def step(executor, parent, directory, completed, total):
    children=split(parent);root=Path(directory);path=root/'manifest.json'
    hashes=[digest({k:v for k,v in child.items() if k!='revision'}) for child in children]
    parent_hash=digest({k:v for k,v in parent.items() if k!='revision'})
    if path.exists():
        state=json.loads(path.read_text(encoding='utf8'))
        if state['policy']!=POLICY or state['parent_hash']!=parent_hash or state['input_hashes']!=hashes:
            raise ValueError('RECOVERY_FROZEN_INPUT_CHANGED')
    else:
        state={'policy':POLICY,'parent_hash':parent_hash,'input_hashes':hashes,
               'parts':[{'status':'pending','attempts':0} for _ in children]}
        _write(root/'frozen_parent.json',parent);_write(path,state)
    def progress(done,error=None):
        return {'task_id':parent['task_id'],'stage':'plan','completed':completed,'total':total,
                'title':parent['review_partition']['title'],'repairing':True,'failed':bool(error),
                'validation_error':error,'subparts_completed':done,'subparts_total':len(children),
                'checkpoint':str(root.parent/'manifest.json'),'recovery_checkpoint':str(path)}
    results=[]
    for i,item in enumerate(state['parts']):
        if item['status']=='completed':
            value=json.loads((root/f'part-{i}.json').read_text(encoding='utf8'))
            if digest(value)!=item['result_hash']:raise ValueError('RECOVERY_CHECKPOINT_HASH_MISMATCH')
            results.append(validate_part(value,children[i]));continue
        child=deepcopy(children[i]);proposal=None
        if item.get('error'):
            from .review_part_feedback import partition_feedback
            transport=item.get('feedback_kind')=='transport' or item['error'].startswith('CODEX_INVALID_RESULT:')
            child['validation_feedback']={'error':item['error'],
                'instruction':'Use the frozen original evidence and current schema; a rejected wire representation is not a scientific plan.'}
            if not transport:
                child['validation_feedback'].update(previous_result=item.get('previous_result',{}),
                    binding_diagnostics=partition_feedback(item.get('previous_result',{}),children[i]))
        from .review_plan_bindings import start_attempt
        start_attempt(item)
        try:
            proposal=executor._generate(child)
            value=validate_part(proposal,children[i])
        except Exception as exc:
            if not isinstance(exc,ValueError) and getattr(exc,'code',None)!='CODEX_INVALID_RESULT':raise
            item.update(error=str(exc),previous_result=getattr(exc,'result',None) or proposal or {},
                        feedback_kind='transport' if getattr(exc,'code',None)=='CODEX_INVALID_RESULT' else 'semantic');_write(path,state)
            if item['contract_attempts']>=3:raise ReviewPartValidationError('RECOVERY_GROUP_VALIDATION: '+str(exc),progress(len(results),str(exc))) from exc
            raise ReviewPartPending(progress(len(results),str(exc))) from exc
        _write(root/f'part-{i}.json',value)
        item.update(status='completed',result_hash=digest(value));item.pop('error',None);item.pop('previous_result',None);item.pop('feedback_kind',None)
        _write(path,state);results.append(value)
        if len(results)<len(children):raise ReviewPartPending(progress(len(results)))
        break
    result=validate_part(assemble(parent,children,results),parent)
    _write(root/'assembled_parent.json',result)
    return result
