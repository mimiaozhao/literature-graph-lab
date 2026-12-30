"""Transfer each verified file to the original expansion's reading batch."""
from .profiles import batch_profile


def deliver(flow, state, ledger):
    if not state.get('auto_read') or state.get('history_recheck') or state['phase'] in ('cancelled','paused'):
        return
    origin = state['id'] + ':' + str(state['round'])
    ready = [pid for pid,row in ledger.items() if row.get('status') in ('success','existing')
             and row.get('file_id') and pid not in state.get('delivered',{})]
    if not ready:
        return
    if getattr(flow.service,'scheduler',None) is None:
        return
    with flow.service.lock:
        latest = flow.get(state['id'])
        if latest['epoch'] != state['epoch']:
            return
        ready = [pid for pid in ready if pid not in latest.get('delivered',{})]
        if not ready:
            return
        batch = flow.service.process(ready, snapshot=state['profile_snapshot'],origin=origin)
        flow.commit(latest,delivered={**latest.get('delivered',{}),**dict.fromkeys(ready,batch['id'])},
                    reading_batch_id=batch['id'])


def choose(flow, state, decision, paper_ids, models):
    """Explicit selections are finite and do not consume automatic screening quotas."""
    if not paper_ids:
        raise ValueError("请勾选要下载的文献")
    aliases=flow.alias_map()
    ids=list(dict.fromkeys(aliases.get(pid,pid) for pid in paper_ids))
    if len(ids)>5000:
        raise ValueError('一次最多选择 5000 篇')
    plan=batch_profile(state['profile_snapshot'],models)
    for candidate in state['candidates'].values():
        if candidate['paper_id'] in decision['paper_ids']:
            candidate.update(classification='direct', reason='用户选定，跳过相关性初筛')
    ledger=dict(state['ledger'])
    receipts=list(state['receipts'])
    for offset in range(0,len(ids),10):
        group=ids[offset:offset+10]
        previous={pid:ledger[pid] for pid in group if pid in ledger}
        for pid in group:
            ledger[pid]=dict(paper_id=pid,status='reserved',round=state['round'])
        receipts.append(dict(request_id='expansion-picked:'+state['id']+':'+decision['payload_hash']+':'+str(offset),
                             paper_ids=group,job_id=None,done=False,previous_results=previous,manual=True))
    decision['manual']=True
    return flow.commit(state,access_selection=decision,access_history=state.get('access_history',[])+[decision],
                       profile_snapshot=plan,auto_read=True,manual_ids=ids,phase='downloading',
                       execution_status='queued',ledger=ledger,candidates=state['candidates'],
                       epoch=state['epoch']+1, receipts=receipts)


def accept_late(reader,job,pid):
    """Only the expansion that actually issued this job may receive a delayed PDF."""
    flow=reader.expansion
    with reader.lock:
        with reader.lab.store.tx() as db:
            refs=db.execute("""SELECT DISTINCT r.id FROM records r, json_each(r.data,'$.receipts') t
                    WHERE r.kind='reader_expansions' AND json_extract(t.value,'$.job_id')=?""",
                    (job['id'],)).fetchall()
        for sid, in refs:
            state=flow.get(sid)
            if state['phase']=='cancelled':
                continue
            ledger=flow.result_ledger(state,[job],force_hash=True)
            if ledger.get(pid,{}).get('status') in ('success','existing'):
                changes={}
                if state.get('manual_ids') and state['phase']=='partial' and all(
                    ledger.get(k,{}).get('status') in ('success','existing') for k in state['manual_ids']
                ):
                    changes.update(phase='completed',execution_status='completed')
                state=flow.commit(state,ledger=ledger,**changes)
                deliver(flow,state,{pid:ledger[pid]})
