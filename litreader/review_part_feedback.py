"""Diagnose all local plan omissions together; never repair scientific content."""
from .plan_feedback import plan_feedback
from review_writing.templates import get_template

VERSION='quality-numeric-terminal-punctuation-v7'


def partition_feedback(proposal, part):
    evidence=part['inputs']['evidence']['records']
    result=plan_feedback(proposal,evidence)
    records={r['id']:r for r in evidence};cited=set();templates=[];missing_relations=[];self_relations=[];budgets=[]
    relations=proposal.get('relations',[]) if isinstance(proposal,dict) else []
    for relation in relations if isinstance(relations,list) else []:
        if not isinstance(relation,dict):continue
        source,target=relation.get('source_claim_id'),relation.get('target_claim_id')
        if isinstance(source,str) and source==target:
            self_relations.append({'relation_id':relation.get('id'),'source_claim_id':source,'target_claim_id':target,
                'error':'RELATION_SELF_REFERENCE','instruction':'Two distinct claims supported by the supplied original quotations are required. Renaming this relation cannot fix a self-comparison.'})
    paragraphs=proposal.get('paragraphs',[]) if isinstance(proposal,dict) else []
    for paragraph in paragraphs if isinstance(paragraphs,list) else []:
        if not isinstance(paragraph,dict):continue
        sentences=paragraph.get('sentences',[])
        sentences=sentences if isinstance(sentences,list) else []
        functions={s.get('function') for s in sentences if isinstance(s,dict) and isinstance(s.get('function'),str)}
        try:
            template=get_template(paragraph.get('template_id'),part['inputs']['templates'])
            templates.append({'paragraph_id':paragraph.get('id'),'template_id':template['id'],
                'allowed_functions':template['functions'],'required_functions':template['required_functions'],
                'missing_functions':sorted(set(template['required_functions'])-functions),
                'disallowed_functions':sorted(functions-set(template['functions']))})
        except (ValueError,KeyError,TypeError):
            templates.append({'paragraph_id':paragraph.get('id'),'error':'UNKNOWN_TEMPLATE'})
        for sentence in sentences:
            if not isinstance(sentence,dict):continue
            if type(sentence.get('min_chars')) is int and type(sentence.get('max_chars')) is int:
                budgets.append((sentence['min_chars'],sentence['max_chars']))
            if sentence.get('function')=='compare' and not sentence.get('relation_ids'):
                missing_relations.append({'sentence_id':sentence.get('id'),'claim_ids':sentence.get('claim_ids',[]),
                    'error':'COMPARISON_RELATION_REQUIRED'})
            ids=sentence.get('evidence_ids',[])
            if isinstance(ids,list):cited.update(records[eid]['reading_id'] for eid in ids if isinstance(eid,str) and eid in records)
    required=set(part.get('required_reading_ids',[]));missing=required-cited
    result['paragraph_templates']=templates
    if part['inputs'].get('quality_policy'):
        from review_writing.quantities import validate_descriptor
        descriptor_errors=[]
        for claim in proposal.get('claims',[]):
            for fact in claim.get('numerical_facts',[]):
                try:validate_descriptor(fact)
                except ValueError as exc:
                    descriptor_errors.append({k:fact.get(k) for k in ('id','source_value','source_unit','quantity','evidence_ids')})
                    descriptor_errors[-1]['error']=str(exc)
        result['quantity_descriptors']={'errors':descriptor_errors,
            'instruction':'Keep original numeric and unit literals. The approximate flag describes approximation of that literal, not an inequality or an upper/lower threshold. A threshold is not an approximate observation. Preserve inequalities and their subject/conditions in the scientific claim; use quantity_name and conditions to identify the threshold rather than relabeling it as approximate. A source qualifier and a computed/converted quantity must not be invented.'}
    contract=part['inputs']['contract'];low=sum(x[0] for x in budgets);high=sum(x[1] for x in budgets)
    result['character_budget']={'sentence_count':len(budgets),'sum_min_chars':low,'sum_max_chars':high,
        'required_min_chars':contract['target_min_chars'],'allowed_max_chars':contract['target_max_chars'],
        'additional_max_capacity_needed':max(0,contract['target_min_chars']-high),
        'minimum_budget_excess':max(0,low-contract['target_max_chars']),
        'instruction':'Choose realistic sentence ranges whose combined capacity reaches the local contract. Prefer combined minima at least the local minimum and combined maxima within the local maximum. 300 is a default, not a universal ceiling. Do not pad or invent unsupported prose.'}
    if part['inputs'].get('quality_policy'):
        lows=sum(p.get('target_min_chars',0) for p in paragraphs if isinstance(p,dict))
        highs=sum(p.get('target_max_chars',0) for p in paragraphs if isinstance(p,dict))
        result['character_budget']={'paragraph_count':len(paragraphs),'sum_target_min_chars':lows,'sum_target_max_chars':highs,
            'required_min_chars':contract['target_min_chars'],'allowed_max_chars':contract['target_max_chars'],
            'additional_max_capacity_needed':max(0,contract['target_min_chars']-highs),
            'minimum_budget_excess':max(0,lows-contract['target_max_chars']),
            'instruction':'Use paragraph target_min_chars/target_max_chars for substantive research content. All sentence min_chars remain zero. Do not impose per-citation or qualification minima; do not restore removed process disclaimers to fill a budget. Replan grounded results, explanations and comparisons if capacity is insufficient.'}
    result['comparison_structure']={'missing_sentence_relations':missing_relations,'self_relations':self_relations,
        'instruction':'Use only genuine source-supported comparison relationships. Do not fabricate a relation or change the scientific function to evade these checks.'}
    result['citation_coverage']={'required_reading_ids':sorted(required),'cited_reading_ids':sorted(cited),
        'missing_reading_ids':sorted(missing),
        'missing_sources':[{'reading_id':rid,'evidence_ids':[r['id'] for r in evidence if r['reading_id']==rid]}
                           for rid in sorted(missing)],
        'instruction':'These are omissions in the rejected proposal, not new scientific evidence. Reassess the full supplied quotations; '
                      'never add unrelated citations or an unsupported statement merely to reach the count.'}
    return result
