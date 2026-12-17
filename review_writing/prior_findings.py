"""Require explicit, evidenced disposition of unresolved baseline findings."""
import re
from .quantities import source_values,number,iter_quantities,matches


def validate_resolutions(audit,draft,plan,baseline):
    from .validation import _NUMBER,_unit_spelling
    old={x['sentence_id']:x for x in baseline['issue_snapshot'].get('sentences',[]) if x['verdict']!='supported'}
    answers=audit.get('prior_resolutions',[])
    if len(answers)!=len(old) or {x['source_unit_id'] for x in answers}!=set(old):raise ValueError('BASELINE_ISSUE_COVERAGE')
    statements={s['id']:s for s in draft['sentences']};planned={s['id']:s for p in plan['paragraphs'] for s in p['sentences']}
    findings={a['sentence_id']:a for a in audit['sentences']};claims={c['id']:c for c in plan['claims']}
    facts={f['id']:f for c in plan['claims'] for f in c['numerical_facts']}
    removed={sid for x in plan.get('removed_units',[]) if x['kind']=='verification_process' for sid in x['source_unit_ids']}
    for answer in answers:
        original=old[answer['source_unit_id']];ids=answer['current_sentence_ids']
        if len(ids)!=len(set(ids)) or not set(ids)<=set(statements) or not set(answer['fact_ids'])<=set(facts):raise ValueError('BASELINE_RESOLUTION_UNKNOWN_TARGET')
        if answer['status']=='pending':continue
        numeric=set(original.get('risk_flags',[]))&{'unstructured_quantity','numerical_fact_mismatch'}
        if answer['status']=='not_applicable':
            if numeric or answer['source_unit_id'] not in removed or answer['category']!='process_note':raise ValueError('BASELINE_ISSUE_CANNOT_BE_DISMISSED')
            continue
        if not ids:raise ValueError('BASELINE_RESOLUTION_EVIDENCE_REQUIRED')
        old_claims=set(baseline.get('unit_claim_lineage',{}).get(answer['source_unit_id'],[]))
        def linked(sid):
            return answer['source_unit_id'] in planned[sid]['source_unit_ids'] or bool(old_claims&{origin for cid in planned[sid]['claim_ids'] for origin in claims[cid]['source_claim_ids']})
        if not all(linked(sid) for sid in ids):raise ValueError('BASELINE_RESOLUTION_LINEAGE_MISMATCH')
        for sid in ids:
            current=findings[sid];content=current['content_assessment']
            if current['verdict']!='supported' or current['issue_details'] or not content['substantive'] or content['process_note'] or content['repetitive']:
                raise ValueError('BASELINE_RESOLUTION_CURRENT_UNIT_NOT_PASSED')
        allowed={f['id'] for sid in ids for cid in statements[sid]['claim_ids'] for f in claims[cid]['numerical_facts']}
        if not set(answer['fact_ids'])<=allowed:raise ValueError('BASELINE_RESOLUTION_FACT_OUTSIDE_TARGET')
        if numeric:
            if not answer['fact_ids']:raise ValueError('BASELINE_NUMERICAL_FACT_REQUIRED')
            proposed=[facts[fid] for fid in answer['fact_ids']]
            for text in original.get('issues',[]):
                for quantity in iter_quantities(text):
                    values={number(m.group()) for m in re.finditer(_NUMBER,quantity['value'])}
                    coverage=set()
                    for fact in proposed:
                        parsed=source_values(fact)
                        ratio=(fact.get('quantity') or {}).get('form')=='ratio' and quantity['unit']=='倍'
                        if parsed and (_unit_spelling(fact['unit'])==_unit_spelling(quantity['unit']) or ratio):coverage.update(parsed['values'])
                    if not values<=coverage:raise ValueError('BASELINE_QUANTITY_OMITTED: '+quantity.group())
            for fact in proposed:
                if not any(any(matches(m,statements[sid]['text'],fact) for m in iter_quantities(statements[sid]['text']))
                           or ratio_mentioned(statements[sid]['text'],fact) for sid in ids):
                    raise ValueError('BASELINE_FACT_NOT_ACTUALLY_MENTIONED: '+fact['id'])


def ratio_mentioned(text,fact):
    q=fact.get('quantity') or {}
    return q.get('form')=='ratio' and q.get('reference') and bool(re.search(re.escape(fact['value'])+r'\s*(?:[×*·]\s*)?'+re.escape(q['reference'])+r'(?![A-Za-z0-9])',text))
