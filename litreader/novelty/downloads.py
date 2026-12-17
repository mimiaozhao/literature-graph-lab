"""Reserve one global budget, then reuse the existing download/process batches."""
from copy import deepcopy
from review_writing.store import digest
from .expansion import options


def ready_readings(flow):
    """Resolve aliases in one snapshot, without reading every package and profile."""
    with flow.store.tx() as db:
        return dict(db.execute("""SELECT COALESCE(a.paper_id,json_extract(r.data,'$.paper_id')),r.id
            FROM records r LEFT JOIN aliases a ON a.alias=json_extract(r.data,'$.paper_id')
            WHERE r.kind='readings' AND json_extract(r.data,'$.status')='ready'
            ORDER BY json_extract(r.data,'$.created_at'),r.rowid"""))


def dispatch(flow,s,decisions):
    with flow.service.lock:
        current=flow.get(s['id'])
        if current['revision']!=s['revision'] or current['phase'] in {'paused','cancelled'}:raise ValueError('STALE_NOVELTY_REVISION')
        ready=ready_readings(flow);ledger=deepcopy(current['ledger']);used=sum(r['round']==s['round'] for r in ledger.values())
        ids=list(dict.fromkeys(flow.service.lab.canonical_paper_id(d['paper_id']) for d in decisions))
        ids=[pid for pid in ids if pid not in s.get('excluded_paper_ids',[])]
        for pid in ids:
            if pid in ready or pid in ledger:continue
            if used>=options(s)['max_downloads']:break
            ledger[pid]={'round':s['round'],'request_id':'novelty-download:'+digest([s['id'],s['round'],pid])};used+=1
        flow.save(s['id'],s['revision'],ledger=ledger)
        bids=[]
        by_request={b['novelty_request_id']:b for b in flow.service.batches() if b.get('novelty_request_id')}
        for pid in ids:
            if pid in ready or pid not in ledger:continue
            marker=ledger[pid]['request_id']
            existing=by_request.get(marker)
            local=not existing and flow.service.lab.primary_file(pid)
            batch=existing or flow.service._new_batch('process' if local else 'download',[pid],process=not bool(local),reprocess=False,
                    novelty_session_id=s['id'],novelty_request_id=marker,profile_snapshot=flow.task_profile(s))
            bids.append(batch['id'])
            ledger[pid]['batch_id']=batch['id']
        flow.save(s['id'],s['revision'],ledger=ledger,batch_ids=list(dict.fromkeys(current['batch_ids']+bids)))
        return bids,{pid:ready[pid] for pid in ids if pid in ready}


def collect_downloads(flow,s):
    state=deepcopy(s['discovery']);ready=ready_readings(flow)
    batches=[flow.service.batch(bid) for bid in state['batches']]
    batches=[b for b in batches if any(pid not in s.get('excluded_paper_ids',[]) for pid in b['paper_ids'])]
    if any(b['status'] in {'queued','running'} for b in batches):return
    blocked=[b for b in batches if b['status'] in {'paused','waiting_user'} and any(pid not in ready for pid in b['paper_ids'])]
    warnings=[{'batch_id':b['id'],'status':b['status'],'reason':b.get('error') or str(b.get('errors',[]))} for b in batches
              if b['status'] in {'paused','waiting_user','failed','partial'}]
    matches=deepcopy(s['matches']);by_paper={flow.service.lab.canonical_paper_id(m['paper_id']):m for m in matches};changed=False
    for decision in state['accepted']:
        pid=flow.service.lab.canonical_paper_id(decision['paper_id'])
        if pid not in ready or pid in s.get('excluded_paper_ids',[]):continue
        if pid not in by_paper:
            match={'reading_id':ready[pid],'paper_id':pid,'matches':[],'aspect_ids':decision['need_ids'],'score':0}
            matches.append(match);by_paper[pid]=match;changed=True
        else:
            match=by_paper[pid];aids=list(dict.fromkeys(match['aspect_ids']+decision['need_ids']))
            if aids!=match['aspect_ids']:match['matches']=[]
            changed|=aids!=match['aspect_ids'];match['aspect_ids']=aids
    changes={'warnings':s['warnings']+[w for w in warnings if w not in s['warnings']]}
    if blocked:
        message=blocked[0].get('error') or '下载或处理需要登录/恢复；已有结果保留。'
        changes.update(resume_phase='downloading',error=message)
        if changed:changes.update(matches=matches,phase='collecting',after_compare='waiting_user')
        else:changes.update(phase='waiting_user',execution_status='waiting_user')
    elif changed:changes.update(matches=matches,phase='collecting',after_compare='discovering',error=None)
    else:changes.update(phase='discovering',error=None)
    flow.save(s['id'],s['revision'],**changes)
