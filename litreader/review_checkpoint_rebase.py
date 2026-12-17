"""Carry validated proposals to an additive, verified evidence snapshot.

No old evidence record, corpus, outline, contract, profile or selection may change.
Every reused result is checked again against its new frozen part before copying.
"""
from copy import deepcopy
import json
from pathlib import Path
from review_writing.store import digest
from review_writing.validation import validate_evidence
from .review_partition import VERSION,plan_parts,validate_part,_write
from .review_plan_recovery import POLICY,split


def stable(part):return digest({k:v for k,v in part.items() if k!='revision'})


def bind_collected_context(context,records,assignments):
    """Bind all requested verified nodes, including records already in the corpus."""
    result=deepcopy(context)
    for assignment in assignments:
        section=next(s for s in result['sections'] if s['node_id']==assignment['section'])
        rid=assignment['reading_id'];nodes=set(assignment['node_ids'])
        if rid not in section['selected_reading_ids']:raise ValueError('REBASE_EVIDENCE_OUTSIDE_SELECTION')
        matching=[e for e in records if e['reading_id']==rid and e['node_id'] in nodes]
        if {e['node_id'] for e in matching}!=nodes:raise ValueError('REBASE_REQUESTED_CONTEXT_MISSING')
        ids={e['id'] for e in matching}
        section['evidence_ids']=sorted(set(section['evidence_ids'])|ids)
        for decision in section['decisions']:
            if decision['reading_id']==rid:decision['evidence_ids']=sorted(set(decision['evidence_ids'])|ids)
    return result


def guard_addition(old,new):
    if old.get('project_id')!=new.get('project_id'):raise ValueError('REBASE_PROJECT_CHANGED')
    a,b=old['inputs'],new['inputs']
    for key in ('contract','corpus','profile','templates'):
        if a.get(key)!=b.get(key):raise ValueError('REBASE_FIXED_INPUT_CHANGED: '+key)
    ca,cb=a['research_context'],b['research_context']
    if ca['outline']!=cb['outline'] or ca.get('outline_hash')!=cb.get('outline_hash'):
        raise ValueError('REBASE_CONFIRMED_OUTLINE_CHANGED')
    validate_evidence(b['evidence'],b['corpus'])
    before={r['id']:r for r in a['evidence']['records']};after={r['id']:r for r in b['evidence']['records']}
    if any(after.get(k)!=v for k,v in before.items()):raise ValueError('REBASE_EXISTING_EVIDENCE_CHANGED')
    if [s['node_id'] for s in ca['sections']]!=[s['node_id'] for s in cb['sections']]:raise ValueError('REBASE_SECTIONS_CHANGED')
    for x,y in zip(ca['sections'],cb['sections']):
        if {k:v for k,v in x.items() if k not in {'evidence_ids','decisions'}}!={k:v for k,v in y.items() if k not in {'evidence_ids','decisions'}}:
            raise ValueError('REBASE_SELECTION_CHANGED')
        if not set(x['evidence_ids']).issubset(y['evidence_ids']):raise ValueError('REBASE_EVIDENCE_REMOVED')
        if any(after[eid]['reading_id'] not in y['selected_reading_ids'] for eid in y['evidence_ids']):raise ValueError('REBASE_EVIDENCE_OUTSIDE_SELECTION')
        if len(x.get('decisions',[]))!=len(y.get('decisions',[])):raise ValueError('REBASE_JUDGMENT_CHANGED')
        for dx,dy in zip(x.get('decisions',[]),y.get('decisions',[])):
            if {k:v for k,v in dx.items() if k!='evidence_ids'}!={k:v for k,v in dy.items() if k!='evidence_ids'}:
                raise ValueError('REBASE_JUDGMENT_CHANGED')
            if not set(dx['evidence_ids']).issubset(dy['evidence_ids']):raise ValueError('REBASE_EVIDENCE_REMOVED')


def rebase(old_root,new_root,old_bundle,new_bundle):
    guard_addition(old_bundle,new_bundle)
    old_root,new_root=Path(old_root),Path(new_root)
    if old_root.resolve()==new_root.resolve():raise ValueError('REBASE_REQUIRES_NEW_INPUT_IDENTITY')
    old_parts,new_parts=plan_parts(old_bundle),plan_parts(new_bundle)
    if len(old_parts)!=len(new_parts):raise ValueError('REBASE_LAYOUT_CHANGED')
    state=json.loads((old_root/'manifest.json').read_text(encoding='utf8'))
    if state['part_input_hashes']!=[stable(p) for p in old_parts]:raise ValueError('REBASE_OLD_INPUT_HASH_MISMATCH')
    for a,b in zip(old_parts,new_parts):
        if (a['review_partition']['section_id']!=b['review_partition']['section_id']
                or a['required_reading_ids']!=b['required_reading_ids']
                or a['inputs']['corpus']!=b['inputs']['corpus']
                or a['inputs']['contract']!=b['inputs']['contract']):raise ValueError('REBASE_PART_LAYOUT_CHANGED')
    if (new_root/'manifest.json').exists():
        saved=json.loads((new_root/'manifest.json').read_text(encoding='utf8'))
        if saved['part_input_hashes']!=[stable(p) for p in new_parts]:raise ValueError('REBASE_TARGET_EXISTS_WITH_OTHER_INPUT')
        for i,item in enumerate(saved['parts']):
            if item['status']=='completed':
                value=json.loads((new_root/f'part-{i}.json').read_text(encoding='utf8'))
                if digest(value)!=item['result_hash'] or validate_part(value,new_parts[i])!=value:raise ValueError('REBASE_TARGET_INVALID')
        return {'already_rebased':True,'new_root':str(new_root)}
    copies=[];new_state={'version':VERSION,'task_id':new_bundle['task_id'],'input_hash':new_bundle['input_hash'],
        'part_input_hashes':[stable(p) for p in new_parts],'parts':[],'rebased_from':str(old_root)}
    report={'completed_parts':0,'completed_subparts':0,'new_root':str(new_root),'result_hashes':[]}
    for i,item in enumerate(state['parts']):
        target={'status':'pending','attempts':0}
        if item['status']=='completed':
            value=json.loads((old_root/f'part-{i}.json').read_text(encoding='utf8'))
            if digest(value)!=item['result_hash'] or validate_part(value,new_parts[i])!=value:raise ValueError('REBASE_COMPLETED_PART_INVALID')
            target={k:v for k,v in item.items() if k!='recovery_checkpoint'}
            copies.append((new_root/f'part-{i}.json',value));report['completed_parts']+=1;report['result_hashes'].append(item['result_hash'])
        elif item.get('recovery_checkpoint'):
            source_path=Path(item['recovery_checkpoint']);micro=json.loads(source_path.read_text(encoding='utf8'))
            before,after=split(old_parts[i]),split(new_parts[i])
            if len(before)!=len(after) or micro['input_hashes']!=[stable(p) for p in before]:raise ValueError('REBASE_RECOVERY_LAYOUT_CHANGED')
            destination=new_root/f'part-{i}-recovery'
            new_micro={'policy':POLICY,'parent_hash':stable(new_parts[i]),'input_hashes':[stable(p) for p in after],'parts':[],
                       'rebased_from':str(source_path)}
            for j,child in enumerate(micro['parts']):
                if before[j]['inputs']['corpus']!=after[j]['inputs']['corpus'] or before[j]['required_reading_ids']!=after[j]['required_reading_ids']:
                    raise ValueError('REBASE_RECOVERY_LAYOUT_CHANGED')
                if child['status']=='completed':
                    value=json.loads((source_path.parent/f'part-{j}.json').read_text(encoding='utf8'))
                    if digest(value)!=child['result_hash'] or validate_part(value,after[j])!=value:raise ValueError('REBASE_COMPLETED_GROUP_INVALID')
                    copies.append((destination/f'part-{j}.json',value));new_micro['parts'].append(deepcopy(child));report['completed_subparts']+=1
                else:new_micro['parts'].append({'status':'pending','attempts':0})
            copies.extend([(destination/'frozen_parent.json',new_parts[i]),(destination/'manifest.json',new_micro)])
            target.update(attempts=3,recovery_checkpoint=str(destination/'manifest.json'))
        new_state['parts'].append(target)
    for path,value in copies:_write(path,value)
    _write(new_root/'frozen_bundle.json',new_bundle);_write(new_root/'manifest.json',new_state)
    return report
