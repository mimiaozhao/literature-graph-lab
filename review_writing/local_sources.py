"""Local-only evidence context recovery using the established reading gateway."""
from copy import deepcopy

from .store import now,digest
from .validation import validate_evidence

CONTEXT_VERSION='local-neighbours-and-quantity-search-v3'


def collect_repair_context(service, project, on_progress=None):
    corpus=service._data(project,'corpus');evidence=service._data(project,'evidence')
    plan=service._data(project,'plan');draft=service._data(project,'draft')
    audit=service._data(project,'audit',{'sentences':[]})
    bad={a['sentence_id'] for a in audit['sentences'] if a['verdict']!='supported'}
    target={eid for s in draft['sentences'] if s['id'] in bad for eid in s['evidence_ids']}
    target.update(e['id'] for e in evidence['records'] if len(e['source_exact_span'].strip())<80)
    old={e['id']:e for e in evidence['records']};requests={};frozen={r['reading_id']:r for r in corpus['readings']}
    for eid in target:
        e=old[eid]
        if e['source_type']!='reference':requests.setdefault(e['reading_id'],set()).add(e['node_id'])
    merged=deepcopy(old);images={};notes=[];extensions={}
    for image in service._data(project,'local_source_rechecks',{}).get('images',[]):
        image={**image,'image_id':image.get('image_id') or 'img_'+digest([image['reading_id'],image['page'],image['sha256']])[:24]}
        images[image['image_id']]=deepcopy(image)
    import re
    from .validation import _QUANTITY,_NUMBER
    terms={}
    explicit_pages={}
    for issue in service._data(project,'review_issues',{'issues':[]})['issues']:
        rid=issue.get('local_reading_id')
        if issue.get('status')!='open' or issue.get('action')!='local_recheck' or not rid:continue
        if rid not in frozen:raise ValueError('LOCAL_RECHECK_OUTSIDE_FROZEN_CORPUS')
        requests.setdefault(rid,set());explicit_pages.setdefault(rid,set()).update(issue.get('local_pages',[]))
        terms.setdefault(rid,set()).update(issue.get('local_terms',[]))
    for sentence in draft['sentences']:
        if sentence['id'] not in bad:continue
        values={m.group() for q in _QUANTITY.finditer(sentence['text']) for m in re.finditer(_NUMBER,q['value'])}
        for rid in {old[eid]['reading_id'] for eid in sentence['evidence_ids']}:terms.setdefault(rid,set()).update(values)
    for index,(rid,node_ids) in enumerate(requests.items(),1):
        try:
            if frozen[rid].get("source_kind")=="pdf":
                from .pdf_sources import collect_pdf
                question=" ".join(sorted(terms.get(rid,[])))
                base=collect_pdf(service.lab,frozen[rid],{"node_ids":sorted(node_ids)})
                extra=collect_pdf(service.lab,frozen[rid],{"question":question}) if question else []
                gathered={r["id"]:r for r in base+extra}
                for record in validate_evidence(list(gathered.values()),corpus):
                    merged[record["id"]]=record
                    extensions.setdefault(rid,[]).append(record["id"])
                notes.append({"reading_id":rid,"status":"local_context_collected","source_kind":"pdf","source_policy":"local_only"})
                if on_progress:on_progress(index,len(requests))
                continue
            packet=service.lab.reading.source_context(rid,sorted(node_ids),adjacent_pages=1,search_terms=sorted(terms.get(rid,[])),requested_pages=sorted(explicit_pages.get(rid,[])))
            actual=packet['reading'];expected=frozen[rid]
            for field in ('reading_paper_id','pdf_sha256','source_version_id','source_map_sha256','knowledge_sha256','processing_version'):
                if actual.get(field)!=expected.get(field):raise ValueError('LOCAL_SOURCE_VERSION_MISMATCH: '+field)
            ids=packet['node_ids'];gathered=service.gateway.collect_local_context(corpus,rid,packet)
            if gathered['gaps']:
                notes.extend({'reading_id':rid,'status':'local_gap','reason':str(x),'next_action':'local_recheck'} for x in gathered['gaps'])
            for record in validate_evidence(gathered['records'],corpus):
                if record['id'] in merged and merged[record['id']]!=record:raise ValueError('EVIDENCE_ID_COLLISION')
                merged[record['id']]=record
                extensions.setdefault(rid,[]).append(record['id'])
            for image in packet['images']:
                image={**image,'image_id':'img_'+digest([rid,image['page'],image['sha256']])[:24]}
                images[image['image_id']]=image
            notes.append({'reading_id':rid,'status':'local_context_collected','original_nodes':sorted(node_ids),
                          'selected_nodes':ids,'source_policy':'local_only','local_match_counts':packet.get('local_match_counts',{})})
        except (OSError,ValueError,KeyError) as exc:
            # No provider, browser, download, import or replacement fallback.
            notes.append({'reading_id':rid,'status':'local_gap','reason':str(exc),'next_action':'local_recheck'})
        if on_progress:on_progress(index,len(requests))
    context=deepcopy(service._data(project,'research_context'))
    if context:
        for section in context['sections']:
            section['evidence_ids']=list(dict.fromkeys(section['evidence_ids']+[eid for rid in section['selected_reading_ids'] for eid in extensions.get(rid,[])]))
            for decision in section.get('decisions',[]):
                decision['evidence_ids']=list(dict.fromkeys(decision['evidence_ids']+extensions.get(decision['reading_id'],[])))
    return {**deepcopy(evidence),'records':list(merged.values())},context,{
        'source_policy':'local_only','context_version':CONTEXT_VERSION,'updated_at':now(),'records':notes,'images':list(images.values()),
        'new_record_ids':sorted(set(merged)-set(old)),'old_records_unchanged':all(merged[k]==v for k,v in old.items())}


def attach_images(bundle):
    """Bind verified page images only to the current local source set."""
    import hashlib
    from pathlib import Path
    data=bundle.get('inputs',{});report=data.get('local_source_rechecks') or {}
    if not report:return bundle
    pages={(e['reading_id'],e['page']) for e in data.get('evidence',{}).get('records',[])}
    selected=[{**x,'image_id':x.get('image_id') or 'img_'+digest([x['reading_id'],x['page'],x['sha256']])[:24]}
              for x in report.get('images',[]) if (x['reading_id'],x['page']) in pages]
    for item in selected:
        path=Path(item['path'])
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest()!=item['sha256']:
            raise ValueError('LOCAL_PAGE_ASSET_CHANGED: '+item['reading_id'])
    bundle=deepcopy(bundle)
    bundle['page_images']=selected
    bundle['local_review_images']=True
    # Keep asset identities, not unrelated page paths, in the model input.
    bundle['inputs']['local_source_rechecks']={**report,'images':selected,
        'new_record_ids':[eid for eid in report.get('new_record_ids',[]) if eid in {e['id'] for e in data.get('evidence',{}).get('records',[])}],
        'records':[{k:v for k,v in x.items() if k not in {'original_nodes','selected_nodes'}}
                   for x in report.get('records',[]) if x['reading_id'] in {r for r,_ in pages}]}
    return bundle
