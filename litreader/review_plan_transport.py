"""Short, enumerated references for bounded plans; restore exact frozen identities."""
from copy import deepcopy
import re


def wire_error(message,mapping):
    for alias,original in sorted(mapping.items(),key=lambda pair:-len(pair[1])):
        message=re.sub(r'(?<!\w)'+re.escape(original)+r'(?!\w)',lambda _:alias,message)
    return message


def translate(value, mapping, field='', record_ids=True):
    if field in {'source_exact_span','conditions','required_conditions','text','summary','reason','supports','cannot_support'}:
        return deepcopy(value)
    if isinstance(value,list):return [translate(v,mapping,field,record_ids) for v in value]
    if isinstance(value,dict):
        evidence_error=isinstance(value.get('code'),str) and any(token in value['code'] for token in ('EVIDENCE','CITATION_INTENT'))
        return {(mapping.get(k,k) if field=='citation_intents' else k):
                translate(v,mapping,'evidence_ids' if evidence_error and k in {'missing','extra','ids'} else k,record_ids)
                for k,v in value.items()}
    if isinstance(value,str) and (field in {'reading_id','evidence_id','required_citation_intent_keys'} or field.endswith('reading_ids')
                                 or field.endswith('evidence_ids') or (record_ids and field=='id')):
        return mapping.get(value,value)
    return value


def prepare(bundle, schema):
    evidence=bundle['inputs']['evidence']['records'];readings=bundle['inputs']['corpus']['readings']
    forward={r['id']:f'e{i+1}' for i,r in enumerate(evidence)}
    forward.update({r['reading_id']:f'r{i+1}' for i,r in enumerate(readings)})
    if len(forward)!=len(evidence)+len(readings):raise ValueError('PLAN_REFERENCE_COLLISION')
    wire=deepcopy(schema);eids=[forward[r['id']] for r in evidence];rids=[forward[r['reading_id']] for r in readings]
    if 'VisualQuantitySource' in wire.get('$defs',{}):
        images=bundle['inputs'].get('local_source_rechecks',{}).get('images',[])
        if images:wire['$defs']['VisualQuantitySource']['properties']['image_id']={'type':'string','enum':[x['image_id'] for x in images]}
        else:
            wire['$defs']['NumericalFact']['properties']['kind']['enum']=['reported','derived']
            wire['$defs']['NumericalFact']['properties']['visual_source']={'type':'null'}
    for definition in wire.get('$defs',{}).values():
        props=definition.get('properties',{})
        if 'evidence_ids' in props:props['evidence_ids']['items']={'type':'string','enum':eids}
        if 'reading_id' in props:props['reading_id']={'type':'string','enum':rids}
        if 'citation_intents' in props:
            props['citation_intents']['properties']['entries']['items']['properties']['key']={'type':'string','enum':eids}
    claim=wire['$defs']['Claim'];claim['properties']['direct_evidence_ids']=claim['properties'].pop('evidence_ids')
    lineage=bundle['inputs'].get('repair_proposal_context')
    if lineage and 'source_claim_ids' not in claim['properties']:raise ValueError('QUALITY_REPAIR_SCHEMA_REQUIRED')
    if lineage and 'source_claim_ids' in claim['properties']:
        ids=[c['id'] for c in lineage['original_claims']]
        if ids:claim['properties']['source_claim_ids']['items']={'type':'string','enum':ids}
        else:claim['properties']['source_claim_ids']['maxItems']=0
        from review_writing.source_selectors import catalog
        inherited=catalog(bundle)
        required_owners=set(lineage.get('required_source_claim_ids',[]))
        mandatory={name:{ref:item for ref,item in inherited[name].items() if item['owner'] in required_owners}
                   for name in ('conditions','limitations','facts')}
        destination_properties={name:{'type':'object','properties':{ref:{'type':'string','minLength':1} for ref in values},
                                     'required':list(values),'additionalProperties':False} for name,values in mandatory.items()}
        wire['properties']['source_field_destinations']={'type':'object','properties':destination_properties,
                'required':list(destination_properties),'additionalProperties':False}
        wire['required'].append('source_field_destinations')
        for name,field in [('conditions','source_condition_refs'),('limitations','source_limitation_refs'),('facts','source_fact_refs')]:
            refs=list(inherited[name]);claim['properties'][field]={'type':'array','items':{'type':'string','enum':refs}} if refs else {'type':'array','maxItems':0,'items':{'type':'string'}}
            claim['required'].append(field)
        refs=list(inherited['facts'])
        from review_writing.quantities import source_values
        annotations=[]
        for ref in refs:
            parsed=source_values(inherited['facts'][ref]['value']);descriptor={'type':'null'}
            if parsed:
                descriptor=deepcopy(wire['$defs']['QuantityContext'])
                descriptor['properties']['form']={'type':'string','enum':[parsed['form'],*(['ratio'] if parsed['form']=='scalar' else [])]}
                descriptor['properties']['approximate']={'type':'boolean','enum':[parsed['approximate']]}
                descriptor['properties']['values']={'type':'array','items':{'type':'string','enum':list(dict.fromkeys(parsed['values']))},
                    'minItems':len(parsed['values']),'maxItems':len(parsed['values'])}
                descriptor={'anyOf':[descriptor,{'type':'null'}]}
            annotations.append({'type':'object','properties':{'ref':{'type':'string','enum':[ref]},'quantity':descriptor},
                                'required':['ref','quantity'],'additionalProperties':False})
        annotation={'anyOf':annotations} if annotations else {'type':'object','properties':{},'required':[],'additionalProperties':False}
        claim['properties']['source_fact_annotations']={'type':'array','items':annotation,**({} if refs else {'maxItems':0})}
        claim['required'].append('source_fact_annotations')
    claim['required']=[('direct_evidence_ids' if k=='evidence_ids' else k) for k in claim['required']]
    reported=deepcopy(claim);derived=deepcopy(reported)
    reported['properties']['kind']={'type':'string','enum':['author_report','author_hypothesis']}
    derived['properties']['kind']={'type':'string','enum':['system_synthesis','system_inference']}
    derived['properties']['premise_claim_ids']['minItems']=1
    derived['properties']['direct_evidence_ids']['minItems']=0
    wire['$defs']['Claim']={'anyOf':[reported,derived]}
    relation=wire['$defs']['Relation']
    relation['properties'].pop('evidence_ids');relation['required'].remove('evidence_ids')
    sentence=wire['$defs']['SentencePlan'];intent_schema=deepcopy(sentence['properties']['citation_intents']['properties']['entries']['items']['properties']['value'])
    if lineage:
        ids=lineage['required_source_unit_ids']
        if ids:sentence['properties']['source_unit_ids']['items']={'type':'string','enum':ids}
        else:sentence['properties']['source_unit_ids']['maxItems']=0
        if lineage['required_source_unit_ids']:wire['$defs']['UnitDisposition']['properties']['source_unit_ids']['items']={'type':'string','enum':lineage['required_source_unit_ids']}
        else:wire['properties']['removed_units']['maxItems']=0
    for field in ('evidence_ids','citation_intents','required_conditions'):
        sentence['properties'].pop(field);sentence['required'].remove(field)
    sentence['properties']['citation_intent']=intent_schema
    sentence['properties']['evidence_intent_overrides']={'type':'array','items':{'type':'object',
        'properties':{'evidence_id':{'type':'string','enum':eids},'citation_intent':intent_schema},
        'required':['evidence_id','citation_intent'],'additionalProperties':False}}
    sentence['required']+=['citation_intent','evidence_intent_overrides']
    role=deepcopy(wire['$defs']['PaperRole'])
    for field in ('reading_id','paragraph_id','min_chars','max_chars','inclusion'):
        role['properties'].pop(field)
        if field in role['required']:role['required'].remove(field)
    role['properties']['assessment_evidence_ids']=role['properties'].pop('evidence_ids')
    role['required']=[('assessment_evidence_ids' if k=='evidence_ids' else k) for k in role['required']]
    wire['$defs']['PartitionPaperRole']=role
    paragraph=wire['$defs']['Paragraph']
    role_properties={}
    for reading in readings:
        body=deepcopy(role);own=[forward[e['id']] for e in evidence if e['reading_id']==reading['reading_id']]
        if own:body['properties']['assessment_evidence_ids']['items']={'type':'string','enum':own}
        else:body['properties']['assessment_evidence_ids']['maxItems']=0
        role_properties[forward[reading['reading_id']]]=body
    paragraph['properties']['paper_roles']={'type':'object','properties':role_properties,'required':list(role_properties),'additionalProperties':False}
    paragraph['required'].append('paper_roles')
    # The transport must enforce the same template/function relationship as
    # the original validator, before spending a whole generation on a conflict.
    templates=bundle['inputs'].get('templates',{})
    templates=templates.values() if isinstance(templates,dict) else templates
    variants=[]
    for template in templates:
        variant=deepcopy(paragraph)
        variant['properties']['template_id']={'type':'string','enum':[template['id']]}
        sentence=deepcopy(wire['$defs']['SentencePlan'])
        sentence['properties']['function']={'type':'string','enum':list(template['functions']),
            'description':'This paragraph must include every required function: '+', '.join(template['required_functions'])}
        if 'compare' in template['functions']:
            comparison=deepcopy(sentence)
            comparison['properties']['function']['enum']=['compare']
            comparison['properties']['relation_ids']['minItems']=1
            ordinary=deepcopy(sentence)
            ordinary['properties']['function']['enum']=[f for f in template['functions'] if f!='compare']
            ordinary['properties']['comparison_mode']={'type':'string','enum':['qualitative']}
            variant['properties']['sentences']['items']={'anyOf':[ordinary,comparison]}
        else:
            sentence['properties']['comparison_mode']={'type':'string','enum':['qualitative']}
            variant['properties']['sentences']['items']=sentence
        if bundle['inputs'].get('quality_policy'):
            functions={}
            for function in template['functions']:
                definition='QualityFunction_'+function
                if definition not in wire['$defs']:
                    unit=deepcopy(wire['$defs']['SentencePlan'])
                    unit['properties']['function']={'type':'string','enum':[function]}
                    unit['properties']['order']={'type':'integer','minimum':0};unit['required'].append('order')
                    if function=='compare':unit['properties']['relation_ids']['minItems']=1
                    else:unit['properties']['comparison_mode']={'type':'string','enum':['qualitative']}
                    wire['$defs'][definition]=unit
                functions[function]={'type':'array','items':{'$ref':'#/$defs/'+definition},
                                     'minItems':1 if function in template['required_functions'] else 0}
            variant['properties']['sentences']={'type':'object','properties':functions,'required':list(functions),'additionalProperties':False}
        variants.append(variant)
    if not variants:raise ValueError('PLAN_TEMPLATES_REQUIRED')
    wire['$defs']['Paragraph']={'anyOf':variants}
    for field in ('outline','paper_roles'):
        wire['properties'].pop(field,None)
        if field in wire['required']:wire['required'].remove(field)
    model=translate(bundle,forward)
    if lineage:
        model['inputs']['repair_proposal_context']['source_field_options']=translate(inherited,forward,record_ids=False)
        model['inputs']['repair_proposal_context']['required_field_destinations']={name:list(values) for name,values in mandatory.items()}
        model['instructions']+='\nSOURCE PRESERVATION MAP: source_field_destinations maps each required original condition/limitation/fact selector to an existing claim ID in your new claims array. Every required key has exactly one destination. You choose each destination; the program restores the original field unchanged. Do not duplicate these selections in per-claim source_*_refs. Use separate destination claims for incompatible values of the same condition key; connect source claims as premises of a synthesis when appropriate. Original limitations stay in claim metadata and the review log; only scientifically relevant limitations belong in prose, with a specific purpose, never as generic tails.'
        condition_groups={}
        for ref,item in inherited['conditions'].items():condition_groups.setdefault(item['key'],[]).append((ref,item))
        model['inputs']['repair_proposal_context']['distinct_condition_scopes']=[
            {'key':key,'selectors':[ref for ref,_ in rows],
             'instruction':'These selectors have different values for the same condition key. Retain them on separate source claims; a synthesis may link those claims as premises. Do not select incompatible scopes on a single claim.'}
            for key,rows in condition_groups.items() if len({str(item['value']) for _,item in rows})>1]
        for old in model['inputs']['repair_proposal_context']['original_claims']:
            for field in ('conditions','limitations','numerical_facts'):old.pop(field,None)
        model['instructions']+='\nEXACT SOURCE FIELD SELECTORS: choose source_condition_refs/source_limitation_refs/source_fact_refs from source_field_options to retain existing fields. Do not retype selected values: the program restores their exact original bytes and source bindings. conditions/limitations/numerical_facts in your output contain only additional model-proposed fields. source_fact_annotations may supply a quantity descriptor for a selected fact without changing its literal value/unit. Selecting a field also records its original claim in source_claim_ids. Conflicting conditions require separate claims, not an invented merged value. Include dependent source facts together when selecting an existing derived fact. These are identity/field restorations only; you still choose all scientific claims and placements.'
    if model.get('validation_feedback'):
        model['validation_feedback']['error']=wire_error(str(model['validation_feedback'].get('error','')),{v:k for k,v in forward.items()})
        diagnostics=model['validation_feedback'].get('binding_diagnostics',{})
        # Keep concise measured omissions, not the rejected legacy plan graph.
        # These IDs were already mapped to the current frozen wire references.
        for field in ('character_budget','citation_coverage','paragraph_templates','comparison_structure','quantity_descriptors'):
            if field in diagnostics:model['validation_feedback'][field]=deepcopy(diagnostics[field])
        model['validation_feedback'].pop('previous_result',None)
        model['validation_feedback'].pop('binding_diagnostics',None)
        model['validation_feedback']['instruction']=('Rebuild this group from its frozen original evidence using the current binding schema. '
            'PLAN_BINDING_ASSESSMENT_ERRORS lists all detected independent missing roles and conflicting citation intentions; '
            'resolve all listed items, then recheck every directly or transitively cited paper in every paragraph. '
            'Make those judgments from the supplied sources; do not remove a supported citation just to hide a missing assessment. '
            'Do not copy legacy redundant fields from a rejected plan.')
    model['instructions'] += ('\nPLAN REFERENCE TRANSPORT: evidence IDs are short e1/e2/etc references; reading IDs are r1/r2/etc. '
        'Use only these supplied evidence references and the supplied reading keys in paper_roles. '
        'They are scoped to this part and restored to exact frozen identifiers before validation. '
        'Do not invent a reference or substitute another paper to pass a check. Original quotation text and scientific conditions are unchanged. '
        'Use the exact local target_min_chars and target_max_chars in inputs.contract when allocating sentence ranges. '
        'The sum of max_chars must reach target_min_chars and the sum of min_chars must not exceed target_max_chars; 300 is not a ceiling. '
        'Every compare sentence must bind at least one real relation whose two distinct claim endpoints are included in that sentence. '
        'A relation from a claim to itself does not compare two alternatives. If one quotation reports two alternatives, '
        'form distinct source-supported claims before comparing them; never invent endpoints or relabel an unsupported comparison to escape validation. '
        'Claims select direct_evidence_ids and premise_claim_ids once; the program computes the required evidence closure of those exact choices. '
        'Relations explicitly select two distinct source_claim_id/target_claim_id endpoints and their scientific rationale and conditions. '
        'Omit relation evidence_ids: the application binds the unchanged evidence closure of those two chosen claims. '
        'Selecting a relation_id in a sentence also binds both of that relation\'s explicit claim endpoints; these are restored into claim_ids before validation. '
        'Each sentence selects claim_ids and one explicit citation_intent applying to its bound sources. '
        'Use evidence_intent_overrides for any bound source with a different intended use in that sentence. '
        'The model makes that choice once, even when multiple selected claims share a premise or source. '
        'Do not emit sentence evidence_ids/citation_intents/required_conditions: their exact unions and condition copies are restored. '
        'Put paper_roles INSIDE each paragraph as an object keyed by every supplied reading reference. Assess EVERY reading; null is not allowed. '
        'The model chooses the role, scores and evidence_status for each assessment. An assessment alone never selects or cites a paper. '
        'Selection comes only from explicit claim_ids and their source closure: the application keeps roles only for those actually cited readings. '
        'Omit role inclusion: it is the same already-made citation choice, not a second independent selection. '
        'assessment_evidence_ids may add same-paper sources for that assessment; the program also assigns that paragraph\'s already-selected citations to their own reading. '
        'No role, score, evidence selection or scientific claim is invented by this binding compilation. '
        'Omit role min_chars/max_chars: their exact feasible ranges are calculated from the sentence budgets and citation shares by the application. '
        'Do not output top-level paper_roles or outline. The application restores role membership from its containing paragraph and binds '
        'all proposed paragraphs to this exact confirmed section. Only deterministic bindings of explicit model choices are restored; '
        'no scientific prose, source text, role, score, citation intention or comparison decision is invented.')
    if bundle['inputs'].get('quality_policy'):
        model['instructions']=model['instructions'].replace(
            'Use the exact local target_min_chars and target_max_chars in inputs.contract when allocating sentence ranges. The sum of max_chars must reach target_min_chars and the sum of min_chars must not exceed target_max_chars; 300 is not a ceiling. ',
            'Use paragraph target_min_chars/target_max_chars for the local contract. Sentence minima and citation-share allocations are disabled. ')
        model['instructions']=model['instructions'].replace(
            'Omit role min_chars/max_chars: their exact feasible ranges are calculated from the sentence budgets and citation shares by the application. ',
            'Omit role min_chars/max_chars; no discussion length is assigned by citation shares. ')
        model['instructions']=model['instructions'].replace('Sentence budgets and role budgets must agree. ','')
        model['instructions']+='\nQUALITY BUDGET OVERRIDE: all sentence min_chars=0. Use paragraph target_min_chars/target_max_chars for meaningful discussion; role character ranges are disabled and are not a required allocation. Never fill a sentence with caveats. Preserve lineage source_unit_ids/source_claim_ids exactly as supplied; these refer to old units, not new IDs.'
        model['instructions']+='\nFUNCTION-GROUP TRANSPORT: paragraph sentences are grouped by scientific function only for structural coverage. Return empty arrays for unused optional functions, especially qualify. Choose a unique integer order for every unit within the paragraph to express your intended reading sequence; the compiler restores that order without adding content. The required non-qualify functions of the selected template must be present; they need no filler introductions or per-unit minimum length.'
        model['instructions']+='\nA claim also inherits the exact evidence_ids of numerical_facts you explicitly put in that claim. Choose those sources carefully; this binding does not establish support or waive numerical/source checks.'
    return model,wire,{v:k for k,v in forward.items()}


def prompt_override():
    """One reloadable definition of the executor's final plan wire contract."""
    return ('\nPARTITION WIRE OVERRIDE: Follow the supplied schema. Claims choose direct_evidence_ids and premise_claim_ids. '
        'Sentences choose claim_ids plus one citation_intent for the bound source set and optional explicit evidence_intent_overrides for individual sources. '
        'The application derives premise evidence closures, sentence evidence unions and exact per-claim condition copies. '
        'Relations choose two distinct claim endpoints plus their rationale and conditions; omit relation evidence_ids, which are bound from those endpoints. '
        'Each selected sentence relation_id also binds both chosen endpoints into that sentence\'s claim_ids and evidence closure. '
        'Each paragraph paper_roles object must contain a non-null model assessment for EVERY supplied reading key, including currently uncited readings. '
        'An assessment is not a citation: only readings actually selected through sentence claim_ids enter the final paragraph roles. '
        'The model still chooses every role, score, evidence_status, claim, evidence reference, premise and citation intention. '
        'Omit role inclusion: the application derives it from the model\'s actual citation choices and drops unused assessments without adding citations. '
        'assessment_evidence_ids may contain only same-paper assessment sources; existing citations are bound to their own reading automatically. '
        'Do not emit top-level outline/paper_roles, role reading_id/paragraph_id/character ranges, or redundant sentence binding fields. '
        'The original evidence, numeric, scope, count and approval validators still run after restoration.')


def restore(value, mapping, bundle=None):
    result=translate(value,mapping,record_ids=False)
    if bundle is not None:
        from .review_plan_bindings import compile_plan
        readings={r['reading_id'] for r in bundle['inputs']['corpus']['readings']}
        try:
            result=compile_plan(result,bundle,{k:v for k,v in mapping.items() if v in readings})
        except ValueError as exc:
            raise ValueError(wire_error(str(exc),mapping)) from exc
        node=bundle['inputs']['research_context']['outline']['nodes'][0]
        result['outline']=[{**{k:node[k] for k in ('id','level','title','summary')},
                            'paragraph_ids':[p['id'] for p in result['paragraphs']]}]
        # Discussion allocations are derived bookkeeping, not a second set of
        # independently guessed model numbers. The original budget validator
        # still checks the restored plan, as does the final approved prose.
        from math import floor,ceil
        from review_writing.budgets import role_ranges
        if result.get('quality_contract_version')=='review-quality-1':
            for role in result['paper_roles']:role.update(min_chars=0,max_chars=bundle['inputs']['contract']['target_max_chars'])
        else:
            ranges=role_ranges(result,bundle['inputs']['evidence']['records'])
            for role in result['paper_roles']:
                low,high=ranges.get((role['paragraph_id'],role['reading_id']),(0,0))
                role.update(min_chars=floor(low),max_chars=max(1,ceil(high)))
    return result
