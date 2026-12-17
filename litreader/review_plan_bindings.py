"""Compile model-selected claim uses into redundant application bindings.

The model still chooses scientific prose, source evidence, premise edges, roles,
scores, citation intentions and comparison relations. Only required identity
unions and exact condition copies are derived here. Unknown, cyclic, foreign or
ambiguous choices are rejected; no scientific decision is supplied by the code.
"""
from copy import deepcopy

INTENTS={'background','method','support','contrast','limitation'}
VERSION='explicit-relation-closure-v4'


def start_attempt(item):
    """A changed wire contract gets one new bounded window; total history stays."""
    from .review_part_feedback import VERSION as feedback_version
    if item.get('binding_contract_version')!=VERSION or item.get('repair_feedback_version')!=feedback_version:
        if item.get('attempts'):
            item.setdefault('retry_windows',[]).append({'version':item.get('binding_contract_version','legacy'),
                'attempts_total':item['attempts'],'error':item.get('error')})
        item['binding_contract_version']=VERSION;item['contract_attempts']=0
        item['repair_feedback_version']=feedback_version
    item['attempts']=item.get('attempts',0)+1
    item['contract_attempts']=item.get('contract_attempts',0)+1


def unique(values,label):
    if not isinstance(values,list) or any(not isinstance(v,str) or not v for v in values):raise ValueError('PLAN_BINDING_IDS_INVALID: '+label)
    if len(values)!=len(set(values)):raise ValueError('PLAN_BINDING_DUPLICATE: '+label)
    return values


def union(*groups):
    return list(dict.fromkeys(v for group in groups for v in group))


def source_destination_refs(value,bundle):
    from review_writing.source_selectors import catalog
    result=deepcopy(value);choices=catalog(bundle)
    destinations=result.pop('source_field_destinations',None)
    if destinations is not None:
        owners=set(bundle['inputs']['repair_proposal_context'].get('required_source_claim_ids',[]))
        byid={c['id']:c for c in result['claims']}
        if len(byid)!=len(result['claims']):raise ValueError('REPAIR_DUPLICATE_DESTINATION_CLAIM')
        if set(destinations)!={'conditions','limitations','facts'}:raise ValueError('REPAIR_FIELD_DESTINATION_COVERAGE')
        for name,field in [('conditions','source_condition_refs'),('limitations','source_limitation_refs'),('facts','source_fact_refs')]:
            required={ref for ref,item in choices[name].items() if item['owner'] in owners}
            if set(destinations[name])!=required:raise ValueError('REPAIR_FIELD_DESTINATION_COVERAGE: '+name)
            for ref,cid in destinations[name].items():
                if cid not in byid:raise ValueError('REPAIR_FIELD_DESTINATION_UNKNOWN: '+ref+' -> '+str(cid))
                selected=byid[cid].setdefault(field,[])
                if ref not in selected:selected.append(ref)
    return result


def restore_function_groups(value):
    result=deepcopy(value)
    for paragraph in result['paragraphs']:
        groups=paragraph['sentences']
        if not isinstance(groups,dict):continue
        if result.get('quality_contract_version')!='review-quality-1':raise ValueError('FUNCTION_GROUP_CONTRACT_REQUIRED')
        units=[];seen=set()
        for function,rows in groups.items():
            if not isinstance(rows,list):raise ValueError('FUNCTION_GROUP_FORMAT')
            for row in rows:
                position=row.get('order')
                if type(position) is not int or position<0 or position in seen:raise ValueError('FUNCTION_GROUP_ORDER_INVALID')
                if row['function']!=function:raise ValueError('FUNCTION_GROUP_SELECTION_MISMATCH')
                seen.add(position);units.append(row)
        paragraph['sentences']=[{k:v for k,v in row.items() if k!='order'} for row in sorted(units,key=lambda x:x['order'])]
    return result


def compile_plan(value,bundle,role_aliases):
    result=restore_function_groups(value)
    if bundle['inputs'].get('repair_proposal_context'):
        from review_writing.source_selectors import restore
        result=restore(source_destination_refs(result,bundle),bundle)
    records={r['id']:r for r in bundle['inputs']['evidence']['records']}
    reading_ids={r['reading_id'] for r in bundle['inputs']['corpus']['readings']}
    ids=unique([c['id'] for c in result['claims']],'claims');claims=dict(zip(ids,result['claims']))
    active=set();resolved={}
    def evidence(cid):
        if cid not in claims:raise ValueError('PLAN_BINDING_UNKNOWN_CLAIM: '+cid)
        if cid in active:raise ValueError('PLAN_BINDING_CYCLIC_PREMISE: '+cid)
        if cid in resolved:return resolved[cid]
        active.add(cid);claim=claims[cid]
        direct=unique(claim['direct_evidence_ids'],cid+'.direct_evidence_ids')
        if result.get('quality_contract_version')=='review-quality-1':
            # A fact's sources are explicit model selections belonging to this
            # claim, just like explicitly selected premise/relationship sources.
            direct=union(direct,*(unique(fact['evidence_ids'],fact['id']+'.evidence_ids') for fact in claim['numerical_facts']))
        if not set(direct).issubset(records):raise ValueError('PLAN_BINDING_UNKNOWN_EVIDENCE: '+cid)
        premises=unique(claim['premise_claim_ids'],cid+'.premises')
        if claim['kind'] in {'system_synthesis','system_inference'} and not premises:raise ValueError('PREMISES_REQUIRED: '+cid)
        resolved[cid]=union(direct,*(evidence(p) for p in premises));active.remove(cid)
        if not resolved[cid]:raise ValueError('PLAN_BINDING_EMPTY_EVIDENCE: '+cid)
        return resolved[cid]
    for cid in claims:evidence(cid)
    for cid,claim in claims.items():
        claim['evidence_ids']=resolved[cid];claim.pop('direct_evidence_ids')
    relation_ids=unique([row['id'] for row in result['relations']],'relations')
    relations=dict(zip(relation_ids,result['relations']))
    for relation in result['relations']:
        source,target=relation['source_claim_id'],relation['target_claim_id']
        if source==target:raise ValueError('RELATION_SELF_REFERENCE: '+relation['id'])
        if source not in claims or target not in claims:raise ValueError('PLAN_BINDING_UNKNOWN_RELATION_CLAIM: '+relation['id'])
        if 'evidence_ids' in relation:raise ValueError('PLAN_BINDING_REDUNDANT_RELATION_EVIDENCE: '+relation['id'])
        # The model selected the relation, both claims, its rationale and limits.
        # Bind the exact source closure of both endpoints, without another copy.
        relation['evidence_ids']=union(resolved[source],resolved[target])
    result['paper_roles']=[]
    assessment_errors=[]
    for paragraph in result['paragraphs']:
        cited={}
        for sentence in paragraph['sentences']:
            cids=unique(sentence['claim_ids'],sentence['id']+'.claim_ids')
            chosen_relations=unique(sentence['relation_ids'],sentence['id']+'.relation_ids')
            if any(rid not in relations for rid in chosen_relations):
                raise ValueError('PLAN_BINDING_UNKNOWN_RELATION: '+sentence['id'])
            # Explicitly selecting a relationship also selects both of its model-
            # chosen endpoints. The application restores that required closure.
            cids=union(cids,*(
                [relations[rid]['source_claim_id'],relations[rid]['target_claim_id']]
                for rid in chosen_relations))
            if not cids:raise ValueError('PLAN_BINDING_EMPTY_CLAIM_USES: '+sentence['id'])
            selected=union(*(evidence(cid) for cid in cids))
            # One explicit model choice applies to the sentence's bound sources;
            # per-source exceptions remain explicit. Shared premise paths cannot
            # introduce a second, conflicting choice for the same citation.
            intent=sentence.pop('citation_intent')
            if not isinstance(intent,str) or intent not in INTENTS:raise ValueError('PLAN_BINDING_INTENT_INVALID')
            intents={eid:intent for eid in selected}
            overrides={}
            for row in sentence.pop('evidence_intent_overrides'):
                eid,intent=row['evidence_id'],row['citation_intent']
                if eid not in intents or eid in overrides or intent not in INTENTS:raise ValueError('PLAN_BINDING_INTENT_OVERRIDE_INVALID')
                overrides[eid]=intent
            intents.update(overrides)
            sentence.update(claim_ids=cids,evidence_ids=selected,citation_intents=intents,
                required_conditions={cid:deepcopy(claims[cid]['conditions']) for cid in cids})
            for eid in selected:cited.setdefault(records[eid]['reading_id'],[]).append(eid)
        roles=paragraph.pop('paper_roles')
        if not isinstance(roles,dict) or set(roles)!=set(role_aliases):raise ValueError('PLAN_ROLE_KEYS_MISMATCH')
        for alias,role in roles.items():
            rid=role_aliases[alias]
            if rid not in reading_ids:raise ValueError('PLAN_ROLE_READING_UNKNOWN')
            if not isinstance(role,dict):
                assessment_errors.append('PLAN_ROLE_ASSESSMENT_REQUIRED: '+paragraph['id']+': '+rid)
                continue
            if 'inclusion' in role:
                raise ValueError('PLAN_BINDING_REDUNDANT_INCLUSION: '+paragraph['id']+': '+rid)
            assessment=unique(role.pop('assessment_evidence_ids'),paragraph['id']+'.'+rid)
            if any(eid not in records or records[eid]['reading_id']!=rid for eid in assessment):raise ValueError('PAPER_ROLE_EVIDENCE_MISMATCH')
            # A model assessment is not a citation. Keep roles only for papers
            # actually selected by the model's explicit claim IDs in this paragraph.
            if rid not in cited:continue
            result['paper_roles'].append({**role,'reading_id':rid,'paragraph_id':paragraph['id'],
                                         'inclusion':'included','evidence_ids':union(assessment,cited[rid])})
    # These omissions are independent scientific choices for the model to make.
    # Report all of them in one repair turn; never invent a default role/intent,
    # and never return the partially compiled plan as an acceptable result.
    if assessment_errors:
        raise ValueError('PLAN_BINDING_ASSESSMENT_ERRORS: '+'; '.join(assessment_errors))
    return result
