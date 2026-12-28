"""Resumable dual retrieval. Map membership steers recall, never establishes a fact."""
from __future__ import annotations

from .retrieval import rank, words, hits, merge_packet, analyze_gaps, build_queries, mine_keywords
from .structure import structure_search, original_sections
from ..evidence_trace import select_papers
from ..relevance import screen_paper
from ..research_space import filter_scope, coverage, map_scope, preferred_directions
import re

NOTICE=re.compile(r'^\s*(?:(?:author|publisher)\s+)?(?:correction[:\s]|erratum\b|corrigendum\b|retraction\b|撤稿|勘误|更正通知)',re.I)


def assemble_packs(flow,s):
    pool={}
    for k in s["packs"]:
        for pid,p in flow.data(k).items():
            merge_packet(pool,pid,p['meta'],p['records'].values(),p['layers'])
    return pool


def start_scope(flow,s,terms):
    guide=s['options'].get('guide')
    # Keep the author's thesis inside both budgets even when the model
    # suggests more keywords than will fit in a retrieval pass.
    prompts=[s['question'],*([guide['thesis']] if guide else []),*terms,*s.get('scope_in',[])]
    scope=map_scope(flow.service,' '.join(prompts),s['options']['directions'])
    queries=list(dict.fromkeys(prompts))[:8 if guide else 6]
    return dict(terms=terms,map_scope=flow.artifact(scope),queries=queries,search_passes=[],
                candidate_ids=[],tried=[],phase='collect' if s['fixed'] else 'retrieve')


def candidates(flow,s):
    service=flow.service
    scope=flow.data(s['map_scope'])
    snapshot=filter_scope(flow.data(s['sources']),scope)
    budget=s['options']['papers']
    queries=s['queries']
    warnings=[]
    rows=select_papers(service.search_engine,queries,snapshot,max(32,min(200,budget*2)),warnings)
    combined={row['paper_id']:row for row in rows}
    structured=set()
    for q in queries[:2]:
        for row in structure_search(service,q,snapshot,limit=12):
            pid=row['paper_id'];structured.add(pid)
            if pid in combined:
                combined[pid]['matches'].extend(m for m in row['matches'] if m not in combined[pid]['matches'])
            else:combined[pid]=row
    for q in queries[:3]:
        for pid,pages in service.evidence_trace.sources.raw_candidates(q,snapshot,5,warnings):
            if pid not in combined:
                combined[pid]={'paper_id':pid,'paper':service.lab.paper(pid),'pages':pages}
            elif 'pages' in combined[pid]:
                combined[pid]['pages']=list(dict.fromkeys([*combined[pid]['pages'],*pages]))
    vocab=words(' '.join([s['question'],*s['terms']]))
    if not s['search_passes']:
        scope['preferred']=preferred_directions(scope,' '.join(queries),[r['paper_id'] for r in rows])
    preferred=set(scope['preferred'])
    excluded=[str(x).strip().casefold() for x in s.get('scope_out',[]) if str(x).strip()]
    ranked=[]
    for i,(pid,row) in enumerate(combined.items()):
        if pid in s['tried']:continue
        meta=row['paper'];title=meta.get('title') or ''
        if NOTICE.match(title) or any(x in title.casefold() for x in excluded):continue
        classification=screen_paper(s['question'],meta)
        priority={'direct':4,'background':1,'out_of_scope':-3}.get(classification['status'],0)
        tokens=words(title)
        overlap=len(vocab&tokens)/max(1,len(tokens))**.5
        branch=scope['papers'].get(pid,{})
        linked=preferred.intersection(branch.get('paths',[])) if branch.get('version')==row.get('reading_id') else set()
        # Neither a missing map nor an unmapped paper may suppress an original match.
        score=priority+overlap*2+min(2,len(linked))*.6+1.3*(pid in structured)+30/(20+i)+1.5*('pages' in row)
        ranked.append((score,pid,row))
    ranked.sort(key=lambda x:(-x[0],x[1]))
    initial=len(s['search_passes'])==0
    remaining=budget-s.get('pool_count',0)
    allowance=min(remaining,max(1,round(budget*.68))) if initial and s['options']['rounds']>1 else remaining
    batch=[r for _,_,r in ranked[:max(0,allowance)]]
    event={'round':len(s['search_passes'])+1,'queries':queries,'structured':sorted(structured),
           'candidates':len(combined),'proposed':[x['paper_id'] for x in batch],'warnings':warnings}
    flow.commit(s,phase='hydrate',map_scope=flow.artifact(scope),queue_key=flow.artifact(batch),queue_cursor=0,search_passes=[*s['search_passes'],event],
                candidate_ids=sorted(set(s['candidate_ids'])|set(combined)),tried=s['tried']+event['proposed'])


def hydrate(flow,s):
    rows=flow.data(s['queue_key'])
    chunk=rows[s['queue_cursor']:s['queue_cursor']+6]
    snapshot=flow.data(s['sources'])
    scope=flow.data(s['map_scope'])
    if not chunk:
        pool=assemble_packs(flow,s)
        logs=s['search_passes'];log=logs[-1]
        log['new']=len(set(log['proposed'])&pool.keys())
        material=hits(pool)
        nav=[{'path':l['title'],'paragraphs':[{'text':str(l.get('text','')),'is_primary':True}]}
             for p in pool.values() for l in p['layers'][:4]]
        gaps=analyze_gaps(material,nav,s['question']).get('gaps',[]) if material else []
        log['gaps']=gaps
        used={q for row in logs for q in row['queries']}
        seeds=mine_keywords(material,top_n=10).get('seeds',[]) if material else []
        patterns=build_queries(seeds,material[:8],angles=[g['label'] for g in gaps]) if seeds else {}
        unseen=[n for n in scope['preferred'] if not any(n in scope['papers'].get(pid,{}).get('paths',[]) for pid in pool)]
        queries=[s['terms'][0]+' '+scope['nodes'][n]['title'] for n in unseen[:2]]
        queries+=[s['terms'][1]+' '+str(x) for x in seeds[:3]]
        queries+=[x['query'] for x in patterns.get('queries',[])]
        queries=[q for q in dict.fromkeys(queries) if q not in used and len(q)<=1500][:4]
        reason=('paper_budget' if len(pool)>=s['options']['papers'] else
                'round_budget' if len(logs)>=s['options']['rounds'] else
                'no_new_evidence' if len(logs)>1 and not log['new'] and not logs[-2]['new'] else
                'covered' if len(pool)>=s['minimum'] and not gaps and not unseen and len(logs)>1 else
                'no_new_query' if not queries else '')
        flow.commit(s,phase='discover' if reason else 'retrieve',search_passes=logs,queries=queries,
                    pool_count=len(pool),stop_reason=reason,queue_key=None,
                    coverage=coverage(scope,set(snapshot['readings'])|set(snapshot['pdfs']),pool,candidates=s['candidate_ids']))
        return
    provider=flow.service.evidence_trace.sources
    papers={};errors=[]
    query=' '.join(s['queries'])
    for row in chunk:
        pid=row['paper_id']
        try:
            packet=(provider.raw_packet(pid,snapshot['pdfs'][pid],row['pages'],query) if 'pages' in row
                    else provider.published(row,snapshot,query))
            if not packet or not packet['records']:
                raise ValueError('未找到可追溯到正文的证据')
            provider.verify(packet['records'])
            native=original_sections(flow.service,packet['paper'],packet['records'])
            merge_packet(papers,pid,{**packet['paper'],'reading_id':row.get('reading_id')},
                         packet['records'],packet['layers']+native)
        except (ValueError,RuntimeError,OSError,KeyError) as exc:
            errors.append({'source':pid,'reason':str(exc)[:320]})
    flow.commit(s,queue_cursor=s['queue_cursor']+len(chunk),packs=[*s['packs'],flow.artifact(papers)],
                unavailable=s['unavailable']+errors,cursor=s['cursor']+len(chunk))


def comparison_batches(packets):
    """Pack multiple pairs while retaining both original sides and every pair key."""
    payload={};pairs=[]
    for part in packets:
        if not part['pairs']:
            yield part
            continue
        if len(pairs)>=6:
            yield {'papers':list(payload.values()),'pairs':pairs}
            payload={};pairs=[]
        for paper in part['papers']:
            entry=payload.setdefault(paper['key'],{**paper,'originals':[]})
            for e in paper['originals']:
                if e not in entry['originals']:entry['originals'].append(e)
        pairs.extend(part['pairs'])
    if pairs:yield {'papers':list(payload.values()),'pairs':pairs}
