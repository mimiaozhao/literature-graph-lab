"""Read exact saved hits through the established evidence gateway; never reparse."""
from copy import deepcopy
from ..section_evidence import SectionEvidence
from ..selection_evidence import selected_request, reading_binding
from review_writing.store import digest
from .models import aspect_hash


def in_years(s,paper):
    year=paper.get('year')
    return (s['year_from'] is None and s['year_to'] is None) or (isinstance(year,int)
        and (s['year_from'] is None or year>=s['year_from']) and (s['year_to'] is None or year<=s['year_to']))


def recall(flow,s):
    cache=deepcopy(s['retrieval_cache']);ranked={};logs=list(s['source_log'])
    queries=list(dict.fromkeys(q for a in s['decomposition']['aspects'] if a['searchable'] and aspect_hash(s,a) not in cache
                              for q in a['queries_zh']+a['queries_en']))
    batch_search=getattr(flow.service.search_engine,'search_many',None)
    prefetched=batch_search(queries,limit=100,screening='section') if queries and callable(batch_search) else {}
    for aspect in s['decomposition']['aspects']:
        if not aspect['searchable']:continue
        key=aspect_hash(s,aspect)
        if key not in cache:
            queries=list(dict.fromkeys(aspect['queries_zh']+aspect['queries_en']))
            found={}
            for query in queries:
                current=flow.get(s['id'])
                if current['revision']!=s['revision'] or current['phase']!='retrieving':raise ValueError('STALE_NOVELTY_CONTROL')
                result=prefetched[query] if query in prefetched else flow.service.search(query,limit=100,screening='section')
                for position,row in enumerate(result['results']):
                    if not in_years(s,row.get('paper',row)):continue
                    entry=found.setdefault(row['reading_id'],{**deepcopy(row),'score':0,'matches':[]})
                    entry['score']+=1/(60+position)
                    for hit in row.get('matches',[]):
                        if hit not in entry['matches']:entry['matches'].append(hit)
            cache[key]=list(found.values())
            logs.append({'kind':'local','aspect_id':aspect['id'],'queries':queries,'found':len(found)})
        for row in flow.store.payload(cache[key]):
            entry=ranked.setdefault(row['reading_id'],{**deepcopy(row),'aspect_ids':[],'score':0,'matches':[]})
            entry['score']+=row['score'];entry['aspect_ids'].append(aspect['id'])
            for hit in row.get('matches',[]):
                if hit not in entry['matches']:entry['matches'].append(hit)
    limit=s['novelty']['profile_snapshot']['profile']['novelty']['options']['local_limit']
    rows=[];papers={}
    for row in sorted(ranked.values(),key=lambda r:(-r['score'],r['reading_id'])):
        pid=flow.service.lab.canonical_paper_id(row['paper_id'])
        if pid in papers:
            papers[pid]['aspect_ids']=list(dict.fromkeys(papers[pid]['aspect_ids']+row['aspect_ids']))
            continue
        if len(rows)<limit:papers[pid]=row;rows.append(row)
    return rows,cache,logs


def source(service,match):
    rid=match['reading_id'];stamps=SectionEvidence(service);stamp=stamps.stamp(rid)
    key='novelty-source:'+digest([stamp,match.get('matches',[]),match.get('reading_binding')])
    try:return load_source(service,key)
    except KeyError:pass
    gateway=service.lab.review.gateway
    corpus=gateway.snapshot([rid]);reading=corpus['readings'][0]
    bound={**match,'reading_binding':match.get('reading_binding') or reading_binding(reading)}
    request=selected_request(reading,bound)
    collected=gateway.collect(corpus,[request])
    records=[e for e in collected['records'] if e.get('source_type')!='reference']
    ids=list(dict.fromkeys(e['card_id'] for e in records if e.get('card_id')))
    cards=[]
    for offset in range(0,len(ids),200):
        cards.extend(service.lab.reading.cards(rid,card_ids=ids[offset:offset+200],limit=200).get('cards',[]))
    cards=[{k:c.get(k) for k in ('id','title','claim','review_summary','origin','conditions')} for c in cards if c['id'] in ids]
    if stamps.stamp(rid)!=stamp:raise ValueError('READING_VERSION_CHANGED')
    result={'id':key,'reading_id':rid,'stamp':stamp,'snapshot':reading,'records':records,'cards':cards,'gaps':collected.get('gaps',[])}
    service.lab.store.put('reader_novelty_sources',result)
    return result


def load_source(service,key):
    value=service.lab.store.get('reader_novelty_sources',key)
    if SectionEvidence(service).stamp(value['reading_id'])!=value['stamp']:raise ValueError('READING_VERSION_CHANGED')
    return value


def comparison_key(s,aspect,source):
    # An equivalent source selection keeps its per-aspect comparison across revisions.
    return digest([aspect_hash(s,aspect),source['reading_id'],source['stamp'],[e['id'] for e in source['records']]])


def comparison_inputs(flow,s):
    aspects={a['id']:a for a in s['decomposition']['aspects']};papers=[];records={};source_keys=[];reuse=[];keys={}
    size=s['novelty']['profile_snapshot']['profile']['novelty']['options']['batch_size']
    pairs=0;context_bytes=0
    from ..model_inputs import encoded_size
    for match in s['matches']:
        if flow.service.lab.canonical_paper_id(match['paper_id']) in s.get('excluded_paper_ids',[]):
            reuse.extend(c for c in s['comparisons'] if c['reading_id']==match['reading_id'] and c['aspect_id'] in aspects)
            continue
        item=load_source(flow.service,s['sources'][match['reading_id']]);pending=[]
        for aid in match['aspect_ids']:
            key=comparison_key(s,aspects[aid],item);keys[(match['reading_id'],aid)]=key
            if key in s['comparison_cache']:reuse.append(s['comparison_cache'][key])
            else:pending.append(aid)
        cost=encoded_size(item['records'])+encoded_size(item['cards'])
        if pending and len(papers)<size and pairs<10 and (not papers or context_bytes+cost<=240000):
            pending=pending[:10-pairs];pairs+=len(pending);context_bytes+=cost
            papers.append({'reading_id':item['reading_id'],'title':item['snapshot']['title'],'aspect_ids':pending,'cards':item['cards']})
            records.update({e['id']:e for e in item['records']});source_keys.append(item['id'])
    ids={aid for p in papers for aid in p['aspect_ids']}
    def include(aid):
        for child in aspects[aid]['components']:
            if child not in ids:ids.add(child);include(child)
    for aid in list(ids):include(aid)
    inputs={'proposition':s['proposition'],'scope_in':s['scope_in'],'scope_out':s['scope_out'],
            'aspects':[a for a in aspects.values() if a['id'] in ids],'papers':papers,'evidence':list(records.values()),'source_keys':source_keys}
    if s.get('clarification_decisions'):inputs['user_decisions']=deepcopy(s['clarification_decisions'])
    return inputs,reuse,keys


def evidence_for(flow,s,comparisons):
    ids={eid for c in comparisons for eid in c['evidence_ids']};records={};keys=[]
    rids={c['reading_id'] for c in comparisons}
    for rid in rids:
        item=load_source(flow.service,s['sources'][rid]);keys.append(item['id'])
        records.update({e['id']:e for e in item['records'] if e['id'] in ids})
    return list(records.values()),keys
