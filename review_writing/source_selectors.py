"""Restore exact legacy fields only after explicit model selector choices."""
from copy import deepcopy


def catalog(bundle):
    context=bundle['inputs'].get('repair_proposal_context') or {}
    allowed={e['id'] for e in bundle['inputs']['evidence']['records']}
    result={'conditions':{},'limitations':{},'facts':{}}
    for claim in context.get('original_claims',[]):
        for key,value in claim['conditions'].items():
            result['conditions']['c'+str(len(result['conditions'])+1)]={'owner':claim['id'],'key':key,'value':deepcopy(value)}
        for value in claim['limitations']:
            result['limitations']['l'+str(len(result['limitations'])+1)]={'owner':claim['id'],'value':value}
        for fact in claim['numerical_facts']:
            if set(fact['evidence_ids'])<=allowed:
                result['facts']['n'+str(len(result['facts'])+1)]={'owner':claim['id'],'value':deepcopy(fact)}
    return result


def restore(value,bundle):
    result=deepcopy(value);choices=catalog(bundle)
    for claim in result['claims']:
        for name,field in [('conditions','source_condition_refs'),('limitations','source_limitation_refs')]:
            selected=claim.pop(field,[])
            if len(selected)!=len(set(selected)):raise ValueError('REPAIR_DUPLICATE_SOURCE_SELECTOR')
            for key in selected:
                if key not in choices[name]:raise ValueError('REPAIR_UNKNOWN_SOURCE_SELECTOR: '+key)
                item=choices[name][key]
                if item['owner'] not in claim['source_claim_ids']:claim['source_claim_ids'].append(item['owner'])
                if name=='conditions':
                    if item['key'] in claim['conditions'] and claim['conditions'][item['key']]!=item['value']:
                        raise ValueError('REPAIR_CONDITION_CONFLICT: '+key)
                    claim['conditions'][item['key']]=deepcopy(item['value'])
                elif item['value'] not in claim['limitations']:claim['limitations'].append(item['value'])
        selected=claim.pop('source_fact_refs',[]);annotations=claim.pop('source_fact_annotations',[])
        if len(selected)!=len(set(selected)) or len({x['ref'] for x in annotations})!=len(annotations):raise ValueError('REPAIR_DUPLICATE_FACT_SELECTOR')
        if not {x['ref'] for x in annotations}<=set(selected):raise ValueError('REPAIR_FACT_ANNOTATION_OUTSIDE_SELECTION')
        annotations={x['ref']:x['quantity'] for x in annotations};copied=[];ids={}
        for key in selected:
            if key not in choices['facts']:raise ValueError('REPAIR_UNKNOWN_FACT_SELECTOR')
            item=choices['facts'][key];fact=deepcopy(item['value']);oldid=fact['id'];fact['id']=claim['id']+'_source_'+key;ids[oldid]=fact['id']
            if key in annotations and annotations[key] is not None:fact['quantity']=deepcopy(annotations[key])
            if item['owner'] not in claim['source_claim_ids']:claim['source_claim_ids'].append(item['owner'])
            claim['direct_evidence_ids']=list(dict.fromkeys(claim['direct_evidence_ids']+fact['evidence_ids']))
            copied.append(fact)
        for fact in copied:
            if not set(fact['input_fact_ids'])<=set(ids):raise ValueError('REPAIR_SOURCE_FACT_INPUT_REQUIRED')
            fact['input_fact_ids']=[ids[x] for x in fact['input_fact_ids']]
        claim['numerical_facts']+=copied
    return result
