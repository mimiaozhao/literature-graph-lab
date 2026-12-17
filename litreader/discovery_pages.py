"""Durable topic pagination shared by research and novelty workflows."""
import time
from litgraph.providers import ProviderError
from litgraph.store import now
from review_writing.store import digest

def next_page(lab,section,queries,limit=20):
    key='discovery-pages:'+digest([section['id'],section.get('revision',0),queries,
                                  section.get('year_from'),section.get('year_to')])
    try:state=lab.store.get('reader_discovery_pages',key)
    except KeyError:
        state={'id':key,'next':0,'branches':[{'query':q,'provider':p,'cursor':None,'done':False,'pending':[]}
            for q in queries for p in ('semantic_scholar','openalex','crossref')]}
    branches=state['branches'];logs=[]
    for _ in branches:
        index=state['next']%len(branches);state['next']+=1;b=branches[index]
        if b['done'] or b.get('blocked_until',0)>time.time():continue
        try:
            # Fixed source page size keeps persisted public-page cursors valid
            # when the caller changes its per-round candidate allowance.
            if not b['pending']:
                result=lab.providers.search_topic_page(b['query'],b['provider'],cursor=b['cursor'],limit=20,
                    year_from=section.get('year_from'),year_to=section.get('year_to'))
                b.update(cursor=result['cursor'],pending=result['candidates'],source_exhausted=result['exhausted'])
            seen={lab.canonical_paper_id(pid) for pid in section.get('seen_candidates',[])}
            pending=[p for p in b['pending'] if lab.canonical_paper_id(p['id']) not in seen]
            rows=pending[:limit];b['pending']=pending[limit:]
            b['done']=bool(b.get('source_exhausted') and not b['pending'])
            logs.append({'kind':'topic','query':b['query'],'provider':b['provider'],'cursor':b['cursor'],
                'exhausted':b['done'],'at':now()})
            state['updated_at']=now();lab.store.put('reader_discovery_pages',state)
            return rows,logs
        except ProviderError as exc:
            b['blocked_until']=exc.blocked_until or time.time()+60
            logs.append({'kind':'topic','query':b['query'],'provider':b['provider'],'error':str(exc),
                'cursor':b['cursor'],'exhausted':False,'at':now()})
    lab.store.put('reader_discovery_pages',state)
    return [],logs
