"""Bind each model judgment to its paper/aspect and exact allowed evidence.

Only CLI transport changes. Frozen tasks, cache keys and published evidence IDs
retain their original identities and still pass the application's validator.
"""
from copy import deepcopy

from ..structured_output import plan_wire_schema


def prepare(bundle):
    stage, inputs = bundle['stage'], bundle['inputs']
    if stage=='novelty_assessment':return prepare_assessment(bundle)
    comparing = stage == 'novelty_compare'
    field, definition = ('comparisons', 'Comparison') if comparing else ('items', 'AdviceItem')
    evidence = {e['id']: e for e in inputs['evidence']}
    references = {index: eid for index, eid in enumerate(evidence, 1)}
    reverse = {eid: index for index, eid in references.items()}
    targets = []
    if comparing:
        for paper in inputs['papers']:
            allowed = [eid for eid, e in evidence.items()
                       if e['reading_id'] == paper['reading_id'] and e.get('source_type') != 'reference']
            targets.extend({'reading_id': paper['reading_id'], 'aspect_id': aid, 'evidence_ids': allowed}
                           for aid in paper['aspect_ids'])
    else:
        for aspect in inputs['aspects']:
            allowed = {eid for row in inputs['comparisons'] if row['aspect_id'] == aspect['id']
                       for eid in row['evidence_ids']}
            targets.append({'aspect_id': aspect['id'], 'evidence_ids': [eid for eid in evidence if eid in allowed]})

    schema = plan_wire_schema(bundle['output_schema'])
    properties, bindings = {}, {}
    for index, target in enumerate(targets, 1):
        key = f'judgment_{index}'
        item = deepcopy(schema['$defs'][definition])
        for identity in ('reading_id', 'aspect_id') if comparing else ('aspect_id',):
            item['properties'].pop(identity)
            item['required'].remove(identity)
        choices = [reverse[eid] for eid in target['evidence_ids']]
        item['properties']['evidence_ids'] = {
            'type': 'array', 'items': {'type': 'integer', 'enum': choices} if choices else {'type': 'integer'}}
        if not choices:
            item['properties']['evidence_ids']['maxItems'] = 0
        properties[key] = item
        bindings[key] = {k: v for k, v in target.items() if k != 'evidence_ids'}
    schema['properties'][field] = {'type': 'object', 'properties': properties,
                                   'required': list(properties), 'additionalProperties': False}
    projected = deepcopy(bundle)
    projected['inputs'] = project_references(inputs, reverse)
    projected['inputs']['judgment_targets'] = {
        key: project_references(target, reverse) for key, target in zip(bindings, targets)}
    if 'validation_feedback' in projected:
        projected['validation_feedback'] = project_references(projected['validation_feedback'], reverse)
    projected['output_schema'] = schema
    return projected, schema, {'field': field, 'bindings': bindings, 'evidence': references}


def project_references(value, reverse, field=None):
    # Only identity fields are projected; quotations and free prose stay intact.
    if isinstance(value, dict):
        return {key: project_references(item, reverse, key) for key, item in value.items()}
    if isinstance(value, list):
        return [project_references(item, reverse, field) for item in value]
    if isinstance(value, str) and field in {'id', 'evidence_ids'}:
        return reverse.get(value, value)
    return value


def restore(value, mapping):
    if mapping.get('mode')=='assessment':
        def restore_refs(item,key=None):
            if key=='evidence_ids':
                if any(type(ref) is not int or ref not in mapping['evidence'] for ref in item):
                    raise ValueError('UNKNOWN_NOVELTY_REFERENCE')
                return [mapping['evidence'][ref] for ref in item]
            if isinstance(item,dict):return {k:restore_refs(v,k) for k,v in item.items()}
            if isinstance(item,list):return [restore_refs(v) for v in item]
            return item
        result=restore_refs(value)
        # Evidence is the authoritative citation. Derive navigation/binding IDs
        # from saved comparisons instead of asking the model to copy both.
        for row in result['closest_work']+result['findings']:
            uncovered=set(row['evidence_ids']);bound=[]
            candidates=[r for r in mapping['comparisons'] if not row.get('reading_id') or r['reading_id']==row['reading_id']]
            while uncovered:
                best=max(candidates,key=lambda r:len(uncovered.intersection(r['evidence_ids'])),default=None)
                covered=uncovered.intersection(best['evidence_ids']) if best else set()
                if not covered:raise ValueError('ASSESSMENT_UNBOUND_PAPER_EVIDENCE')
                bound.append(best['id']);uncovered-=covered
            row['comparison_ids']=bound
        return result
    field = mapping['field']
    rows = value.get(field)
    if set(value) != {field} or not isinstance(rows, dict) or set(rows) != set(mapping['bindings']):
        raise ValueError('NOVELTY_TRANSPORT_TARGET_MISMATCH')
    result = []
    for key, identity in mapping['bindings'].items():
        row = deepcopy(rows[key])
        if any(name in row for name in ('reading_id', 'aspect_id')):
            raise ValueError('NOVELTY_TRANSPORT_ID_OVERRIDE')
        if any(type(ref) is not int or ref not in mapping['evidence'] for ref in row['evidence_ids']):
            raise ValueError('UNKNOWN_NOVELTY_REFERENCE')
        row['evidence_ids'] = [mapping['evidence'][ref] for ref in row['evidence_ids']]
        result.append({**identity, **row})
    return {field: result}


def prepare_assessment(bundle):
    inputs=bundle['inputs'];references={i:e['id'] for i,e in enumerate(inputs['evidence'],1)}
    reverse={eid:i for i,eid in references.items()}
    schema=plan_wire_schema(bundle['output_schema'])
    for name in ('ClosestWork','Finding'):
        props=schema['$defs'][name]['properties']
        props['evidence_ids']['items']={'type':'integer','enum':list(references)} if references else {'type':'integer'}
        props.pop('comparison_ids')
        schema['$defs'][name]['required'].remove('comparison_ids')
        if not references:props['evidence_ids']['maxItems']=0
    if inputs['papers']:schema['$defs']['ClosestWork']['properties']['reading_id']['enum']=[p['reading_id'] for p in inputs['papers']]
    else:schema['properties']['closest_work']['maxItems']=0
    conditions=schema['$defs']['ConditionReview']['properties']
    conditions['aspect_id']['enum']=[a['id'] for a in inputs['aspects']]
    if inputs.get('user_decisions'):conditions['decision_ids']['items']['enum']=list(inputs['user_decisions'])
    else:conditions['decision_ids']['maxItems']=0
    projected=deepcopy(bundle);projected['inputs']=project_references(inputs,reverse);projected['output_schema']=schema
    bindings=[{k:r[k] for k in ('id','reading_id','evidence_ids')} for r in inputs['comparisons']]
    return projected,schema,{'mode':'assessment','evidence':references,'comparisons':bindings}
