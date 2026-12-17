"""Per-paper keyed selectors, following the existing screening wire pattern.

The model cannot move a paper identity or select an index outside that paper's
frozen cards/logic. Decoding restores the original list contract without making
or repairing semantic choices. The service still validates every membership.
"""
from copy import deepcopy


def _resolved(schema, node):
    if '$ref' in node:
        return deepcopy(schema['$defs'][node['$ref'].rsplit('/',1)[-1]])
    return deepcopy(node)


def _selector(refs):
    allowed=sorted(set(refs))
    if any(type(ref) is not int for ref in refs) or len(allowed)!=len(refs):
        raise ValueError('CORPUS_FROZEN_SELECTOR_INVALID')
    if not allowed:return {'type':'integer'},True
    # Collection numbers are contiguous integer selectors. Bounds describe the
    # exact finite set without consuming the provider's global enum budget.
    if allowed==list(range(allowed[0],allowed[-1]+1)):
        return {'type':'integer','minimum':allowed[0],'maximum':allowed[-1]},False
    return {'type':'integer','enum':allowed},False


def outline_correction_schema(affected):
    """Constrain each replacement to the card and logic ids actually in its own projection."""
    def obj(fields):
        return {'type':'object','properties':fields,'required':list(fields),'additionalProperties':False}
    def choices(items,key):
        ids=[item[key] for item in items]
        return {'type':'array','items':{'type':'integer',**({'enum':ids} if ids else {})},
                'maxItems':min(len(ids),30)}
    return obj({key:obj({'supported':{'type':'boolean'},
                         'card_refs':choices(row['paper']['cards'],'card_ref'),
                         'logic_refs':choices(row['paper']['logic'],'logic_ref'),
                         'reason':{'type':'string','minLength':1}}) for key,row in affected.items()})


def prepare_assignment(bundle,schema):
    papers=bundle['inputs']['papers'];expected=[p['paper_ref'] for p in papers]
    if any(type(ref) is not int for ref in expected) or len(set(expected))!=len(expected):
        raise ValueError('CORPUS_FROZEN_PAPER_REFS_INVALID')
    base=_resolved(schema,schema['properties']['papers']['items'])
    placement=_resolved(schema,base['properties']['placements']['items'])
    direction=_resolved(schema,placement['properties']['direction_id'])
    properties={};mapping=[]
    for paper in papers:
        refs=[c['card_ref'] for c in paper['cards']];logic=[n['logic_ref'] for n in paper.get('logic',[])]
        card_item,no_cards=_selector(refs);logic_item,no_logic=_selector(logic)
        item=deepcopy(base);item['properties'].pop('paper_ref');item['required'].remove('paper_ref')
        local_placement=deepcopy(placement)
        local_placement['properties']['direction_id']={'$ref':'#/$defs/CorpusDirectionId'}
        for key,definition,empty in [('card_refs',card_item,no_cards),('logic_refs',logic_item,no_logic)]:
            local_placement['properties'][key]['items']=deepcopy(definition)
            if empty:local_placement['properties'][key]['maxItems']=0
        item['properties']['placements']['items']=local_placement
        item['properties']['uncertain_card_refs']['items']=deepcopy(card_item)
        if no_cards:item['properties']['uncertain_card_refs']['maxItems']=0
        properties[str(paper['paper_ref'])]=item
        mapping.append({'paper_ref':paper['paper_ref'],'title':paper.get('title',''),
                        'card_refs':refs,'logic_refs':logic})
    wire=deepcopy(schema)
    wire['$defs']={'CorpusDirectionId':direction}
    wire['properties']['papers']={'type':'object','properties':properties,
        'required':list(properties),'additionalProperties':False}
    def enum_count(value):
        if isinstance(value,dict):return len(value.get('enum',[]))+sum(enum_count(v) for k,v in value.items() if k!='enum')
        if isinstance(value,list):return sum(enum_count(v) for v in value)
        return 0
    if enum_count(wire)>1000:raise ValueError('CORPUS_SELECTOR_SCHEMA_TOO_LARGE: split this frozen batch before generation')
    model=deepcopy(bundle);model['output_schema']=wire
    model['inputs']['papers']={str(p['paper_ref']):deepcopy(p) for p in papers}
    model['corpus_assignment_transport']={'version':'keyed-paper-selectors-1','papers':mapping,
        'instruction':'Inputs.papers and output papers are keyed by the same frozen paper_ref strings. Each key retains that paper\'s complete unchanged cards and logic and has its own permitted card_refs and logic_refs. Do not return a papers list or a paper_ref field inside each output value. Reassess the actual content of this paper; matching a permitted number alone does not establish relevance. The application restores the original paper_ref/list and applies the unchanged semantic/evidence validator.'}
    feedback=model.get('validation_feedback')
    if isinstance(feedback,dict) and 'previous_result' in feedback:
        # A cross-paper proposal is not evidence. Keeping its prose next to the
        # corrected bounds encourages changing numbers while retaining another
        # paper's findings. Preserve it in task_bundle/rejected-result audit,
        # but regenerate from this paper's complete frozen cards and logic.
        feedback.pop('previous_result')
        feedback['previous_result_omitted']=True
        feedback['instruction']='The prior proposal failed validation and is not an evidence source; its prose may mix content between papers. Its rejected text is retained in the application audit but intentionally omitted here. Reconstruct every paper assignment and every placement reason freshly from that paper\'s own complete frozen cards and logic. Do not repair a reason merely by choosing permitted numbers. Each reason must describe the actual object, method, condition or contribution present in its selected own evidence; do not borrow nearby papers\' findings. Keep the original hierarchy and uncertainty rules.'
        model['corpus_assignment_transport']['repair_feedback_policy']='regenerate_assignment_from_frozen_evidence_omit_rejected_proposal'
    return model,wire,mapping


def restore_assignment(value,mapping):
    expected=[str(p['paper_ref']) for p in mapping]
    rows=value.get('papers') if isinstance(value,dict) else None
    if not isinstance(rows,dict) or set(rows)!=set(expected):
        raise ValueError('CORPUS_COMPLETE_PAPER_COVERAGE_REQUIRED: wire papers must contain exactly the frozen keys')
    result=[]
    for paper in mapping:
        row=deepcopy(rows[str(paper['paper_ref'])])
        if not isinstance(row,dict) or 'paper_ref' in row:
            raise ValueError('CORPUS_PAPER_REF_OVERRIDE_FORBIDDEN')
        groups=[row.get('uncertain_card_refs',[])]+[p.get('card_refs',[]) for p in row.get('placements',[])]
        logic_groups=[p.get('logic_refs',[]) for p in row.get('placements',[])]
        for field,groups,allowed in [('card_refs',groups,set(paper['card_refs'])),('logic_refs',logic_groups,set(paper['logic_refs']))]:
            for refs in groups:
                if not isinstance(refs,list) or any(type(ref) is not int or ref not in allowed for ref in refs):
                    raise ValueError(f'CORPUS_{"CARD" if field=="card_refs" else "LOGIC"}_REF_MISMATCH: paper_ref={paper["paper_ref"]}; {field}={refs}; allowed={sorted(allowed)}')
        result.append({'paper_ref':paper['paper_ref'],**row})
    return {'papers':result}
