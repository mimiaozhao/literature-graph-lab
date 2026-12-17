"""Stage consecutive clarification rounds; commit scientific changes only once."""
from copy import deepcopy

from litgraph.store import now
from review_writing.store import digest

MAX_ROUNDS = 5


def rounds_used(s):
    c=s.get('clarification') or {}
    return max(s.get('clarification_rounds_used',0),len(c.get('rounds',[])),
               1 if c.get('status')=='answered' and c.get('answers') else 0)


def defer_open(working, decisions, clarification_id, reason):
    from .clarification import targets
    for t in targets(working):
        decisions[t['id']]={**t,'kind':'defer','value':'','clarification_id':clarification_id,'reason':reason}


def finish_at_limit(s):
    """The explicit five-round policy supersedes another confirmation/question."""
    from .clarification import commit
    c=s['clarification'];working=workspace(s)
    decisions=deepcopy(working.get('clarification_decisions',{}))
    defer_open(working,decisions,c['id'],'round_limit')
    capped={**c,'limit_reached':True,'status':'review'}
    commit(s,capped,working['decomposition'],decisions,[row for r in c.get('rounds',[]) for row in r['summaries']])
    s['clarification_rounds_used']=rounds_used(s)
    if s['phase'] in {'paused','cancelled'}:
        s.update(phase=s.get('resume_phase') or ('collecting' if s['matches'] else 'retrieving'),
                 resume_phase=None,execution_status='queued',error=None)


def workspace(s):
    c=s.get('clarification') or {}
    if c.get('status') in {'generating','pending','review'} and c.get('draft_aspects'):
        return {**s,'decomposition':c['draft_aspects'],'clarification_decisions':c['draft_decisions']}
    return s


def questionnaire(s, working, frozen, prior, rounds, pending):
    inputs={k:deepcopy(s[k]) for k in ('proposition','scope_in','scope_out','year_from','year_to')}
    inputs.update(aspects=deepcopy(working['decomposition']['aspects']),targets=pending,
                  previous_answers=deepcopy(working.get('clarification_decisions',{})),
                  clarification_protocol=2, round_number=max(rounds_used(s),len(rounds))+1, max_rounds=MAX_ROUNDS,
                  analysis_notes=[{'aspect_id':i['aspect_id'],'issue':i['issue'],'suggestion':i['suggestion']}
                                  for i in (s.get('advice') or {}).get('items',[])])
    key='clarification_'+digest([s['revision'],inputs,frozen['hash']])[:24]
    return {'id':key,'revision':s['revision'],'status':'generating','inputs':inputs,
            'profile_snapshot':frozen,'return_state':prior,'questions':[],'answers':[],
            'round_number':inputs['round_number'],'rounds':rounds,
            'draft_aspects':deepcopy(working['decomposition']),
            'draft_decisions':deepcopy(working.get('clarification_decisions',{}))}


def stage(s, c, answers, aspects, decisions, summaries, mode):
    from .clarification import targets
    if mode not in {'continue','defer_remaining'}:raise ValueError('INVALID_CLARIFICATION_ACTION')
    rounds=c.get('rounds',[])+[{'id':c['id'],'questions':c['questions'],'answers':answers,
                              'summaries':summaries,'mode':mode}]
    working={**s,'decomposition':aspects,'clarification_decisions':decisions}
    s['clarification_rounds_used']=rounds_used(s)+1
    if s['clarification_rounds_used']>=MAX_ROUNDS:
        s['clarification']={**c,'rounds':rounds,'answers':answers,'draft_aspects':aspects,'draft_decisions':decisions}
        finish_at_limit(s)
        return
    if mode=='defer_remaining':
        for t in targets(working):
            decisions[t['id']]={**t,'kind':'defer','value':'','clarification_id':c['id'],'reason':'user_deferred_remaining'}
            summaries.append({'question':t['missing_condition'],'kind':'defer','text':''})
    pending=targets(working)
    if pending:
        next_round=questionnaire(s,working,c['profile_snapshot'],c['return_state'],rounds,pending)
        s.update(clarification=next_round,phase='clarifying',execution_status='queued',task_id=None,error=None,updated_at=now())
    else:
        s.update(clarification={**c,'status':'review','rounds':rounds,'answers':answers,
                               'draft_aspects':aspects,'draft_decisions':decisions},
                 phase='awaiting_clarification',execution_status='waiting_user',error=None,updated_at=now())


def finish(flow,sid,expected_revision,clarification_id):
    from .clarification import commit, targets
    with flow.service.lock:
        s=flow.get(sid);c=s.get('clarification') or {}
        if c.get('id')==clarification_id and c.get('status')=='answered' and c.get('revision')==expected_revision:
            return flow.public(s)
        if s['revision']!=expected_revision or c.get('id')!=clarification_id:
            raise ValueError('STALE_CLARIFICATION')
        if c.get('status')!='review' or s['phase']!='awaiting_clarification' or targets(workspace(s)):
            raise ValueError('UNRESOLVED_CLARIFICATION_ROUNDS')
        commit(s,c,c['draft_aspects'],c['draft_decisions'],[row for r in c['rounds'] for row in r['summaries']])
        flow.store.put('reader_novelty',s)
    flow.service.scheduler.wake()
    return flow.public(s)
