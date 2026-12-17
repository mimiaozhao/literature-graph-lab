"""Each invocation advances a small persisted part of the novelty workflow."""
from copy import deepcopy
from review_writing.store import digest
from .models import coverage,actionable_gaps
from .retrieval import recall,source,comparison_inputs,evidence_for


def step_work(flow,s):
    sid,revision=s['id'],s['revision']
    if s['phase']=='retrieving':
        rows,cache,logs=recall(flow,s)
        flow.save(sid,revision,matches=rows,retrieval_cache=cache,source_log=logs,phase='collecting')
    elif s['phase']=='collecting':
        for match in s['matches']:
            if flow.service.lab.canonical_paper_id(match['paper_id']) in s.get('excluded_paper_ids',[]):continue
            signature=digest([match.get('matches',[]),match.get('reading_binding')])
            if s.get('source_selections',{}).get(match['reading_id'])!=signature:
                item=source(flow.service,match)
                flow.save(sid,revision,sources={**s['sources'],match['reading_id']:item['id']},
                          source_selections={**s.get('source_selections',{}),match['reading_id']:signature});return
        flow.save(sid,revision,phase='comparing')
    elif s['phase']=='comparing':
        inputs,reuse,keys=comparison_inputs(flow,s)
        cache=deepcopy(s['comparison_cache'])
        if inputs['papers']:
            result=flow.generate(s,'novelty_compare',inputs)
            if result is None:return
            for row in result['comparisons']:
                key=keys[(row['reading_id'],row['aspect_id'])]
                row={**row,'id':'comparison_'+key[:24]}
                cache[key]=row;reuse.append(row)
            flow.save(sid,revision,comparison_cache=cache,comparisons=list({r['id']:r for r in reuse}.values()))
        else:flow.save(sid,revision,comparisons=list({r['id']:r for r in reuse}.values()),phase='advising',after_advice=s.get('after_compare','discovering'),after_compare=None)
    elif s['phase']=='advising':
        rows=[r for r in flow.effective(s) if not r.get('excluded')]
        records,keys=evidence_for(flow,s,rows)
        inputs={'proposition':s['proposition'],'aspects':s['decomposition']['aspects'],'comparisons':rows,
                'evidence':records,'source_keys':keys,'coverage':coverage(s,rows)}
        if s.get('clarification_decisions'):inputs['user_decisions']=s['clarification_decisions']
        result=flow.generate(s,'novelty_advice',inputs)
        if result is None:return
        result['paragraph']=' '.join(item['text'] for item in result['items'])
        action=s.get('after_advice','discovering')
        needs=actionable_gaps(s,rows)
        unresolved=any(a['status']!='covered' or a['input_missing'] for a in coverage(s,rows)['aspects'])
        if action=='waiting_user':
            flow.save(sid,revision,advice=result,phase='waiting_user',execution_status='waiting_user');return
        continuing=s.get('discovery') and s['discovery']['phase']!='next'
        if action=='completed' or not needs or (s['round']>=s['max_rounds'] and not continuing):
            phase='completed_with_gaps' if unresolved else 'completed'
            flow.save(sid,revision,advice=result,phase=phase,execution_status='completed',error=None)
            if s.get('assessment_enabled'):
                from .assessment import begin
                begin(flow,sid,revision,frozen=s['novelty']['profile_snapshot'])
        else:flow.save(sid,revision,advice=result,phase='discovering',discovery=s.get('discovery') if continuing else None,error=None)
    else:
        from .expansion import step_expansion
        step_expansion(flow,s)
