"""Idempotent, local-only repair versions; model authors the revised plan."""
from copy import deepcopy
import time

from .store import digest,now
from .quality import policy,enabled


def prepare(service,project_id,request_id,base_version,plan_hash,draft_hash):
    if not isinstance(request_id,str) or not request_id.strip() or type(base_version) is not int or base_version<1:
        raise ValueError('REPAIR_REQUEST_ID_AND_VERSION_REQUIRED')
    expected={'base_version':base_version,'plan_hash':plan_hash,'draft_hash':draft_hash,'source_policy':'local_only'}
    marker='repair_proposal_'+digest([project_id,request_id]);signature=digest(expected)
    try:
        saved=service.store.get('repair_proposals',marker)
        if saved['payload_hash']!=signature:raise ValueError('IDEMPOTENCY_CONFLICT')
        return service.get(project_id)
    except KeyError:pass
    old=service.get(project_id)
    if old['version']!=base_version or old['heads'].get('plan',{}).get('sha256')!=plan_hash or old['heads'].get('draft',{}).get('sha256')!=draft_hash:
        raise ValueError('STALE_REPAIR_BASELINE')
    if old['status'] not in {'needs_attention','awaiting_judgment_approval','completed'}:
        raise ValueError('REPAIR_PROPOSAL_REQUIRES_SAVED_BOUNDARY')
    with service.store.tx() as db:
        live=db.execute("SELECT id FROM records WHERE kind='tasks' AND json_extract(data,'$.project_id')=? AND json_extract(data,'$.status')='leased' AND json_extract(data,'$.lease.expires_at')>? LIMIT 1",(project_id,time.time())).fetchone()
        if live:raise ValueError('REPAIR_PROPOSAL_TASK_BUSY')
    from .local_sources import collect_repair_context
    evidence,context,rechecks=collect_repair_context(service,old)
    from .quality_profile import snapshot
    profile=snapshot(service._data(old,'profile'))
    request={**expected,'request_id':request_id,'created_at':now(),'base_heads':deepcopy(old['heads']),
        'issue_snapshot':deepcopy(service._data(old,'audit',{})),'unresolved_notes':deepcopy(service._data(old,'plan_amendment_report',{}))}
    base_plan=service._data(old,'plan');old_claims={c['id']:c for c in base_plan['claims']};unit_claims={}
    for paragraph in base_plan['paragraphs']:
        for unit in paragraph['sentences']:
            cids=set(unit['claim_ids']);pending=list(cids)
            while pending:
                for cid in old_claims[pending.pop()]['premise_claim_ids']:
                    if cid not in cids:cids.add(cid);pending.append(cid)
            unit_claims[unit['id']]=sorted(cids)
    request['unit_claim_lineage']=unit_claims
    if context:
        from litreader.review_repair_proposal import proposal_parts
        from .generation import instructions
        from .quality import plan_schema
        preview={'task_id':'repair-preview','project_id':project_id,'version':base_version+1,'revision':0,'input_hash':'preview',
          'stage':'plan','source_policy':'local_only','instructions':instructions('plan',profile),'output_schema':plan_schema(),
          'profile_snapshot':profile,'inputs':{'base_plan':service._data(old,'plan'),'base_draft':service._data(old,'draft'),
          'quality_policy':policy(),'repair_proposal_request':request,'research_context':context,'corpus':service._data(old,'corpus'),
          'evidence':evidence,'contract':service._data(old,'contract'),'templates':{x['id']:x for x in profile['profile']['templates']}}}
        pieces=proposal_parts(preview);request['part_count']=len(pieces)
    with service.store.tx() as db:
        existing=db.execute("SELECT data FROM records WHERE kind='repair_proposals' AND id=?",(marker,)).fetchone()
        if existing:
            import json
            if json.loads(existing[0])['payload_hash']!=signature:raise ValueError('IDEMPOTENCY_CONFLICT')
            return service.store.read(db,'projects',project_id)
        current=service.store.read(db,'projects',project_id)
        if current['version']!=old['version'] or current['heads']!=old['heads']:raise ValueError('STALE_REPAIR_BASELINE')
        service._fork(db,current,'Local-only comprehensive review repair',('plan','draft','audit','model_audit','draft_progress',
            'base_plan','base_draft','plan_amendment_request','plan_amendment_report','repair_proposal_request','repair_proposal_report','quality_report','citation_contributions','review_issues'))
        for kind,value in {'base_plan':service._data(old,'plan'),'base_draft':service._data(old,'draft'),
            'draft_progress':service._data(old,'draft'),'repair_proposal_request':request,'quality_policy':policy(),
            'local_source_rechecks':rechecks,'evidence':evidence,'profile':profile,
            'templates':{x['id']:x for x in profile['profile']['templates']}}.items():service._put(current,kind,value)
        if context:service._put(current,'research_context',context)
        current.update(source_policy='local_only',profile_hash=profile['hash'],profile_revision=profile['revision'])
        current.pop('blocking_findings',None);current.pop('required_judgments',None)
        service._ensure_plan(db,current);service._save(db,current)
        service.store.write(db,'repair_proposals',{'id':marker,'payload_hash':signature,'project_id':project_id,
                                                  'version':current['version'],'task_id':current.get('task_id'),'created_at':now()})
    return current


def verify_lineage(base,plan,required_unit_ids=None,required_claim_ids=None):
    if not enabled(plan):raise ValueError('QUALITY_PLAN_REQUIRED')
    old_units={s['id']:s for p in base['paragraphs'] for s in p['sentences']}
    old_claims={c['id']:c for c in base['claims']};new_units={s['id']:s for p in plan['paragraphs'] for s in p['sentences']}
    required_units=set(old_units) if required_unit_ids is None else set(required_unit_ids)
    if required_claim_ids is None:
        required_claims={cid for s in old_units.values() for cid in s['claim_ids']};pending=list(required_claims)
        while pending:
            for cid in old_claims[pending.pop()]['premise_claim_ids']:
                if cid not in required_claims:required_claims.add(cid);pending.append(cid)
    else:required_claims=set(required_claim_ids)
    lineage={};removed={}
    for s in new_units.values():
        if not set(s['source_unit_ids'])<=set(old_units):raise ValueError('REPAIR_UNKNOWN_SOURCE_UNIT')
        if required_unit_ids is not None and not set(s['source_unit_ids'])<=required_units:raise ValueError('REPAIR_TEXT_LINEAGE_OUTSIDE_PART')
        for sid in s['source_unit_ids']:lineage.setdefault(sid,[]).append(s['id'])
    for entry in plan['removed_units']:
        if not set(entry['source_unit_ids'])<=set(old_units) or not set(entry['retained_in_unit_ids'])<=set(new_units):
            raise ValueError('REPAIR_REMOVAL_MAPPING_INVALID')
        if entry['kind']=='redundancy' and not entry['retained_in_unit_ids']:raise ValueError('REPAIR_SUBSTANCE_DESTINATION_REQUIRED')
        for sid in entry['source_unit_ids']:
            if sid not in required_units:raise ValueError('REPAIR_REMOVAL_OUTSIDE_OWNED_UNITS')
            if sid in removed:raise ValueError('REPAIR_DUPLICATE_REMOVAL')
            removed[sid]=entry
    if not required_units<=(set(lineage)|set(removed)):raise ValueError('REPAIR_LINEAGE_COVERAGE')
    if set(lineage)&set(removed):raise ValueError('REPAIR_UNIT_BOTH_REMOVED_AND_RETAINED')
    claim_map={}
    for c in plan['claims']:
        if not set(c['source_claim_ids'])<=set(old_claims):raise ValueError('REPAIR_UNKNOWN_SOURCE_CLAIM')
        for cid in c['source_claim_ids']:claim_map.setdefault(cid,[]).append(c)
    # A process-note removal cannot silently remove scientific facts, conditions
    # or counterevidence from the source claims it used.
    for cid,old in old_claims.items():
        if cid not in required_claims:continue
        mapped=claim_map.get(cid,[])
        if (old['numerical_facts'] or old['conditions'] or old['limitations'] or old['risk_flags']) and not mapped:
            raise ValueError('REPAIR_PROTECTED_CLAIM_UNMAPPED: '+cid)
        for fact in old['numerical_facts']:
            fields=('kind','value','unit','source_value','source_unit','evidence_ids','calculation')
            signature={k:fact.get(k) for k in fields}
            if not any({k:f.get(k) for k in fields}==signature for c in mapped for f in c['numerical_facts']):
                raise ValueError('REPAIR_ORIGINAL_FACT_DROPPED: '+fact['id'])
        for key,value in old['conditions'].items():
            if not any(c['conditions'].get(key)==value for c in mapped):raise ValueError('REPAIR_CONDITION_DROPPED: '+cid+'.'+key)
        for value in old['limitations']:
            if not any(value in c['limitations'] for c in mapped):raise ValueError('REPAIR_LIMITATION_DROPPED: '+cid)
    return {'source_unit_mapping':lineage,'removed_units':deepcopy(plan['removed_units']),
            'source_claim_mapping':{k:[c['id'] for c in v] for k,v in claim_map.items()},
            'unreferenced_base_claim_ids':sorted(set(old_claims)-required_claims),
            'requires_new_plan_confirmation':True,'old_scientific_fields_preserved':True}


def proposal_report(service,project,plan):
    base=service._data(project,'base_plan');report=verify_lineage(base,plan)
    draft={s['id']:s for s in service._data(project,'base_draft')['sentences']}
    report['moved_verification_records']=[{**entry,'original_texts':[draft[sid]['text'] for sid in entry['source_unit_ids']]}
                                          for entry in plan['removed_units']]
    report['base_plan_hash']=project['heads']['base_plan']['sha256']
    report['new_plan_hash']=digest(plan)
    report['new_paragraph_budgets']=[{k:p[k] for k in ('id','target_min_chars','target_max_chars')} for p in plan['paragraphs']]
    report['base_unit_budget']={key:sum(s[key] for p in base['paragraphs'] for s in p['sentences']) for key in ('min_chars','max_chars')}
    report['new_paragraph_budget']={key:sum(p[key] for p in plan['paragraphs']) for key in ('target_min_chars','target_max_chars')}
    records={e['id']:e for e in service._data(project,'evidence')['records']}
    def papers(unit):return sorted({service.gateway._canonical(records[e]['paper_id']) for e in unit['evidence_ids']})
    current={s['id']:s for p in plan['paragraphs'] for s in p['sentences']}
    removed={sid:r for r in plan['removed_units'] for sid in r['source_unit_ids']}
    report['citation_migration']=[]
    for p in base['paragraphs']:
        for s in p['sentences']:
            targets=report['source_unit_mapping'].get(s['id'],removed.get(s['id'],{}).get('retained_in_unit_ids',[]))
            report['citation_migration'].append({'source_unit_id':s['id'],'source_paper_ids':papers(s),
                'current_unit_ids':targets,'current_paper_ids':sorted({rid for sid in targets for rid in papers(current[sid])}),
                'removal_kind':removed.get(s['id'],{}).get('kind')})
    from collections import Counter
    report['paragraph_end_functions']=dict(Counter(p['sentences'][-1]['function'] for p in plan['paragraphs']))
    report['preserved_unresolved']=service._data(project,'repair_proposal_request')['unresolved_notes']
    return report


def reusable_paragraphs(service,project):
    base=service._data(project,'base_plan');old={s['id']:s for s in service._data(project,'base_draft')['sentences']}
    original={s['id']:s for p in base['paragraphs'] for s in p['sentences']}
    plan=service._data(project,'plan');oldc={c['id']:c for c in base['claims']};newc={c['id']:c for c in plan['claims']}
    audit=service._data(project,'repair_proposal_request')['issue_snapshot'];passed={a['sentence_id'] for a in audit.get('sentences',[]) if a['verdict']=='supported'}
    result=[]
    def scientific(c):return {k:c[k] for k in ('text','kind','conditions','limitations','risk_flags')}
    for paragraph in plan['paragraphs']:
        kept=[]
        for s in paragraph['sentences']:
            ids=s['source_unit_ids']
            if not s['reuse_source_text'] or len(ids)!=1 or ids[0] not in passed:break
            source=original[ids[0]];text=old[ids[0]]['text']
            if s['function']!=source['function'] or s['evidence_ids']!=source['evidence_ids'] or s['citation_intents']!=source['citation_intents']:break
            if len(''.join(text.split()))>s['max_chars']:break
            mapped={cid for k in s['claim_ids'] for cid in newc[k]['source_claim_ids']}
            if mapped!=set(source['claim_ids']):break
            if any(not any(scientific(newc[k])==scientific(oldc[cid]) for cid in newc[k]['source_claim_ids']) for k in s['claim_ids']):break
            kept.append({**{k:deepcopy(s[k]) for k in ('id','claim_ids','evidence_ids','citation_intents')},'text':text})
        else:result.extend(kept)
    return {'sentences':result}
