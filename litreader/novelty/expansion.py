"""Map explicit proposition gaps to existing citation/topic discovery and jobs."""
from copy import deepcopy
from litgraph.store import now
from review_writing.store import digest
from ..research_discovery import ResearchDiscovery
from .models import SearchNeed,coverage,aspect_hash,actionable_gaps
from .retrieval import in_years


def options(s):return s['novelty']['profile_snapshot']['profile']['novelty']['options']


def needs_for(flow,s,round_number):
    aspects={a['id']:a for a in s['decomposition']['aspects']};rows=flow.effective(s)
    gaps=actionable_gaps(s,rows)
    gaps.sort(key=lambda r:r['status']!='missing')
    seeds=[]
    for row in rows:
        if row.get('excluded') or row['coverage']=='irrelevant' or not row['evidence_ids']:continue
        pid=flow.service.lab.canonical_paper_id(flow.service.lab.reading.get(row['reading_id'])['paper_id'])
        if pid not in seeds:seeds.append(pid)
    seeds=seeds[:options(s)['max_seeds']]
    result=[]
    advice={a['aspect_id']:a for a in (s.get('advice') or {}).get('items',[])}
    for gap in gaps:
        a=aspects[gap['aspect_id']]
        item=advice.get(a['id']);description=item['issue'] if item and item['basis']=='evidence_gap' else a['description']
        result.append(SearchNeed(request_id='novelty-search:'+digest([s['id'],s['revision'],aspect_hash(s,a),round_number]),
            session_id=s['id'],revision=s['revision'],aspect_id=a['id'],gap=description,
            queries_zh=a['queries_zh'],queries_en=a['queries_en'],scope_in=s['scope_in'],scope_out=s['scope_out'],
            year_from=s['year_from'],year_to=s['year_to'],seed_paper_ids=seeds,budget_id=s['id'],round=round_number).model_dump())
    return result


def section_for(s,state,need=None):
    needs=state['needs'];need=need or needs[0]
    return {'id':'novelty-discovery:'+s['id'],'revision':state.get('request_revision',s['revision']),'query':(need['queries_en'] or need['queries_zh'])[0],
            'seen_candidates':state['seen'],'year_from':s['year_from'],'year_to':s['year_to'],
            'requirement':{'queries_en':need['queries_en'],'queries_zh':need['queries_zh']}}


def candidates_for(flow,s,state,papers,limit):
    ready=ResearchDiscovery(flow.service).candidates(papers,seen=state['seen'],limit=limit,is_active=lambda:active(flow,s))
    return [p for p in ready if in_years(s,p)]


def active(flow,s):
    current=flow.get(s['id'])
    return current['revision']==s['revision'] and current['phase']=='discovering'


def check_discovery(flow,s,logs):
    if active(flow,s):return
    for log in logs:
        if log.get('job_id') and flow.service.lab.job(log['job_id'])['status'] in {'running','queued'}:
            flow.service.lab.pause(log['job_id'])
    with flow.service.lock:
        current=flow.get(s['id'])
        if current['revision']==s['revision'] and current['phase'] in {'paused','cancelled'}:
            flow.save(s['id'],source_log=current['source_log']+[log for log in logs if log not in current['source_log']])
    raise ValueError('STALE_NOVELTY_CONTROL')


def start_round(flow,s):
    number=s['round']+1;needs=needs_for(flow,s,number)
    if not needs or number>s['max_rounds']:
        flow.save(s['id'],s['revision'],phase='advising',after_advice='completed');return
    seen=list(dict.fromkeys([p['paper_id'] for h in s['candidate_history'] for p in h['candidates']]+list(s['ledger'])))
    state={'round':number,'request_revision':s['revision'],'phase':'graph','needs':needs,'seen':seen,'screened_ids':[], 'cursor':0,'candidates':[],'decisions':[],
           'screen_cursor':0,'pending_ids':[],'batches':[],'seeds':needs[0]['seed_paper_ids']}
    flow.save(s['id'],s['revision'],round=number,needs=s['needs']+needs,discovery=state)


def discover(flow,s):
    state=deepcopy(s.get('discovery'))
    if not state:return start_round(flow,s)
    remaining=options(s)['candidate_limit']-len(state['screened_ids'])
    if state['phase']=='next' or remaining<=0:
        flow.save(s['id'],s['revision'],discovery=None,phase='advising',after_advice='discovering');return
    discovery=ResearchDiscovery(flow.service)
    if state['phase']=='graph':
        papers,logs,pending=discovery.graph_candidates(section_for(s,state),state['seeds'],state['round'],is_active=lambda:active(flow,s)) if state['seeds'] else ([],[],False)
        check_discovery(flow,s,logs)
        log=s['source_log']+[x for x in logs if not any(all(old.get(k)==x.get(k) for k in ('kind','job_id','seed','status')) for old in s['source_log'])]
        if pending:
            flow.save(s['id'],s['revision'],source_log=log);return
        # Leave room for topic search if graph neighbours do not fill the gap.
        candidates=candidates_for(flow,s,state,papers,min(remaining,max(1,options(s)['candidate_limit']//2)))
        state['phase']='topic';state['source']='graph'
    else:
        if state['cursor']>=len(state['needs']):
            state['phase']='next';flow.save(s['id'],s['revision'],discovery=state);return
        need=state['needs'][state['cursor']];state['cursor']+=1
        papers,logs=discovery.topic_candidates(section_for(s,state,need),state['round'],limit=min(20,remaining))
        check_discovery(flow,s,logs)
        log=s['source_log']+[{**x,'request_id':need['request_id'],'aspect_id':need['aspect_id']} for x in logs]
        candidates=candidates_for(flow,s,state,papers,remaining);state['source']='topic'
    if candidates:
        state.update(candidates=candidates,decisions=[],screen_cursor=0)
        flow.save(s['id'],s['revision'],discovery=state,source_log=log,phase='candidate_screening')
    else:flow.save(s['id'],s['revision'],discovery=state,source_log=log)


def screen_candidates(flow,s):
    state=deepcopy(s['discovery']);cursor=state['screen_cursor'];batch=state['candidates'][cursor:cursor+options(s)['batch_size']]
    if batch:
        gaps={need['aspect_id']:need['gap'] for need in state['needs']}
        requirement={'proposition':s['proposition'],'scope_in':s['scope_in'],'scope_out':s['scope_out'],
            'needs':[{'id':a['id'],'description':gaps.get(a['id'],a['description']),'kind':'method' if a['kind']=='method' else 'performance','min_papers':1}
                     for a in s['decomposition']['aspects'] if a['searchable']]}
        result=flow.generate(s,'candidate_screen',{'candidates':batch,'requirement':requirement})
        if result is None:return
        state['decisions'].extend(result['decisions']);state['screen_cursor']+=len(batch)
        flow.save(s['id'],s['revision'],discovery=state);return
    history=s['candidate_history']+[{'round':state['round'],'source':state['source'],'candidates':state['candidates'],'decisions':state['decisions']}]
    ids=[p['paper_id'] for p in state['candidates']]
    state['screened_ids']=list(dict.fromkeys(state['screened_ids']+ids));state['seen']=list(dict.fromkeys(state['seen']+ids))
    from .downloads import dispatch
    aids={a['id']:a for a in s['decomposition']['aspects']}
    accepted=[d for d in state['decisions'] if d['classification']=='direct' or (d['classification']=='background'
              and any(aids[n]['kind'] in {'object','method','mechanism','condition'} for n in d['need_ids']))]
    required={g['aspect_id'] for g in actionable_gaps(s,flow.effective(s))}
    accepted=[{**d,'need_ids':[nid for nid in d['need_ids'] if nid in required]} for d in accepted if set(d['need_ids'])&required]
    bids,ready=dispatch(flow,s,accepted)
    # dispatch persists reservations; merge only into the fresh state.
    state.update(batches=bids,pending_ids=[d['paper_id'] for d in accepted],accepted=accepted,ready=ready)
    flow.save(s['id'],s['revision'],discovery=state,candidate_history=history,phase='downloading')


def step_expansion(flow,s):
    if s['phase']=='discovering':discover(flow,s)
    elif s['phase']=='candidate_screening':screen_candidates(flow,s)
    elif s['phase']=='downloading':
        from .downloads import collect_downloads
        collect_downloads(flow,s)
