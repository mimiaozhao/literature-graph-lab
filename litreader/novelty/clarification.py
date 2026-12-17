"""User-owned definitions, generated through the existing leased task queue."""
from copy import deepcopy
from typing import Literal

from pydantic import Field
from litgraph.store import now
from review_writing.schemas import StrictModel, NonEmpty
from review_writing.store import digest
from .configuration import snapshot
from .models import aspect_hash, decomposition


class RemainingCondition(StrictModel):
    target_id: NonEmpty
    conditions: list[NonEmpty] = Field(min_length=1, max_length=10)


class Option(StrictModel):
    id: NonEmpty
    label: str = Field(min_length=1, max_length=100)
    explanation: str = Field(min_length=1, max_length=800)
    value: str = Field(min_length=1, max_length=1500)
    remaining_conditions: list[RemainingCondition] = Field(default_factory=list, max_length=8)


class Question(StrictModel):
    id: NonEmpty
    title: str = Field(min_length=1, max_length=240)
    why: str = Field(min_length=1, max_length=1000)
    target_ids: list[NonEmpty] = Field(min_length=1, max_length=8)
    focus: str = Field(default='', max_length=160)
    unasked_conditions: list[RemainingCondition] = Field(default_factory=list, max_length=8)
    options: list[Option] = Field(min_length=2, max_length=3)
    recommended_option_id: str | None
    recommendation_reason: str = Field(max_length=800)


class Questions(StrictModel):
    questions: list[Question] = Field(min_length=1, max_length=3)


class Answer(StrictModel):
    question_id: NonEmpty
    kind: Literal['option', 'custom', 'defer']
    option_id: str | None = None
    text: str = Field(default='', max_length=1500)


def targets(s, *, include_deferred=False):
    decisions = s.get('clarification_decisions', {})
    rows = []
    for aspect in (s.get('decomposition') or {}).get('aspects', []):
        for missing in dict.fromkeys(aspect['unspecified_conditions']):
            # A missing research result is not a definition the user can supply.
            if any(marker in missing for marker in ('需由证据核实', '需由原文核实', '需由文献核实')):
                continue
            key = 'input_' + digest([aspect['id'], missing])[:20]
            if not include_deferred and decisions.get(key, {}).get('kind') == 'defer':
                continue
            rows.append({'id': key, 'aspect_id': aspect['id'], 'aspect_title': aspect['title'],
                         'missing_condition': missing})
    return rows


def validate_questions(value, inputs):
    value = Questions.model_validate(value).model_dump()
    known = {t['id'] for t in inputs['targets']}
    ids, used = set(), set()
    for q in value['questions']:
        if not q['title'].strip() or not q['why'].strip():raise ValueError('CLARIFICATION_QUESTION_EMPTY')
        if q['id'] in ids:
            raise ValueError('DUPLICATE_CLARIFICATION_QUESTION')
        ids.add(q['id'])
        assigned = set(q['target_ids'])
        if len(assigned) != len(q['target_ids']) or not assigned <= known or assigned & used:
            raise ValueError('CLARIFICATION_TARGET_MISMATCH')
        used |= assigned
        unasked = {r['target_id']: r['conditions'] for r in q['unasked_conditions']}
        if len(unasked) != len(q['unasked_conditions']) or not set(unasked) <= assigned:
            raise ValueError('CLARIFICATION_REMAINING_TARGET_MISMATCH')
        atomic = inputs.get('clarification_protocol') == 2
        if atomic and (len(assigned) != 1 or not q['focus'].strip()):
            raise ValueError('ONE_CLARIFICATION_DECISION_REQUIRED')
        option_ids = [o['id'] for o in q['options']]
        if len(set(option_ids)) != len(option_ids) or len({o['value'].strip() for o in q['options']})!=len(option_ids):
            raise ValueError('DUPLICATE_CLARIFICATION_OPTION')
        if q['recommended_option_id'] is not None and (
                q['recommended_option_id'] not in option_ids or not q['recommendation_reason'].strip()):
            raise ValueError('CLARIFICATION_RECOMMENDATION_INVALID')
        for option in q['options']:
            if not all(option[k].strip() for k in ('label','explanation','value')) or any(marker in option['value'] for marker in ('____', '待填写', '<填写')):
                raise ValueError('CLARIFICATION_OPTION_INCOMPLETE')
            residual=[item['target_id'] for item in option['remaining_conditions']]
            if len(residual)!=len(set(residual)) or not set(residual)<=assigned:
                raise ValueError('CLARIFICATION_REMAINING_TARGET_MISMATCH')
            if any(marker in option['value'] for marker in ('预先规定','指定方向','须统一','另定','另行确定')) and not residual:
                raise ValueError('CLARIFICATION_REMAINING_PARAMETERS_REQUIRED')
            if atomic:
                if any(marker in option['value'] for marker in ('预先规定','待定','待确定','未确定','未说明','另定','另行确定','须统一','指定区间','指定应变区间','规定的范围','规定的大变形','规定保持时段')):
                    raise ValueError('CLARIFICATION_VALUE_MUST_RESOLVE_FOCUS')
                if {r['target_id']:r['conditions'] for r in option['remaining_conditions']} != unasked:
                    raise ValueError('CLARIFICATION_UNASKED_CONDITIONS_MISMATCH')
                original = {t['id']:t.get('missing_condition') for t in inputs['targets']}
                if any(original[tid] in conditions for tid,conditions in unasked.items()):
                    raise ValueError('CLARIFICATION_MUST_MAKE_PROGRESS')
    return value


def begin(flow, sid, expected_revision=None, *, automatic=False):
    with flow.service.lock:
        s = flow.get(sid)
        if expected_revision is not None and s['revision'] != expected_revision:
            raise ValueError('STALE_NOVELTY_REVISION')
        from .clarification_rounds import MAX_ROUNDS, rounds_used, finish_at_limit
        if rounds_used(s)>=MAX_ROUNDS:
            if (s.get('clarification') or {}).get('status') in {'generating','pending','review'}:
                finish_at_limit(s);flow.store.put('reader_novelty',s);flow.service.scheduler.wake()
            return flow.public(s)
        current = s.get('clarification') or {}
        if s['phase'] in {'clarifying', 'awaiting_clarification'}:
            return flow.public(s)
        paused_analysis=s['phase']=='paused' and s.get('resume_phase') in {'collecting','comparing','advising'}
        if not automatic and s['phase'] not in {'completed', 'completed_with_gaps'} and not paused_analysis:
            raise ValueError('FINISH_CURRENT_ANALYSIS_BEFORE_CLARIFYING')
        pending = targets(s)
        if not pending and not automatic:pending=targets(s,include_deferred=True)
        if not pending:
            if automatic:
                flow.save(sid, s['revision'], phase='retrieving', execution_status='queued')
                return flow.public(flow.get(sid))
            raise ValueError('NO_PENDING_INPUT_CONDITIONS')
        frozen = snapshot(flow.service.profiles)
        prior = {k: s.get(k) for k in ('phase', 'execution_status', 'task_id', 'error', 'resume_phase')}
        if automatic:
            prior.update(phase='retrieving', execution_status='queued', error=None, resume_phase=None)
        rounds = deepcopy(current.get('rounds', [])) if current.get('status')=='answered' else []
        if current.get('status')=='answered' and not rounds and current.get('summaries'):
            rounds=[{k:deepcopy(current[k]) for k in ('id','questions','answers','summaries')}]
            rounds[0]['mode']=None
        from .clarification_rounds import questionnaire as make_questionnaire
        questionnaire = make_questionnaire(s, s, frozen, prior, rounds, pending)
        if current.get('id') == questionnaire['id'] and current.get('questions'):
            questionnaire.update(status='pending', questions=current['questions'])
        flow.save(sid, s['revision'], clarification=questionnaire,
                  phase='awaiting_clarification' if questionnaire['questions'] else 'clarifying',
                  execution_status='waiting_user' if questionnaire['questions'] else 'queued', error=None)
    flow.service.scheduler.wake()
    return flow.public(flow.get(sid))


def step(flow, s):
    from .clarification_rounds import MAX_ROUNDS, rounds_used, finish_at_limit
    if rounds_used(s)>=MAX_ROUNDS:
        with flow.service.lock:
            current=flow.get(s['id'])
            if current['revision']==s['revision'] and current['phase']=='clarifying':
                finish_at_limit(current);flow.store.put('reader_novelty',current)
        return
    c = s['clarification']
    result = flow.generate(s, 'novelty_clarify', c['inputs'])
    if result is not None:
        with flow.service.lock:
            current=flow.get(s['id'])
            if current['phase']!='clarifying' or current.get('clarification',{}).get('id')!=c['id']:
                return
            flow.save(s['id'], s['revision'], clarification={**c, 'status':'pending', **result},
                      phase='awaiting_clarification', execution_status='waiting_user', error=None)


def skip(flow, sid, expected_revision=None):
    with flow.service.lock:
        s = flow.get(sid); c = s.get('clarification')
        if expected_revision is not None and s['revision'] != expected_revision:
            raise ValueError('STALE_NOVELTY_REVISION')
        if not c or c['status'] not in {'generating', 'pending', 'review'}:
            raise ValueError('NO_PENDING_CLARIFICATION')
        if getattr(flow.service.scheduler, 'active_novelty_id', None) == sid:
            flow.service.executor.cancel()
        changes = {**c['return_state'], 'clarification':{**c, 'status':'skipped'}}
        # Explicit skip is allowed even if the user paused question generation.
        s.update(changes, updated_at=now());flow.store.put('reader_novelty', s)
    flow.service.scheduler.wake()
    return flow.public(s)


def apply(flow, sid, expected_revision, clarification_id, answers, mode=None):
    with flow.service.lock:
        s = flow.get(sid); c = s.get('clarification') or {}
        parsed = [Answer.model_validate(a).model_dump() for a in answers]
        receipt = next((r for r in c.get('rounds', []) if r['id'] == clarification_id), None)
        if receipt and c['revision'] == expected_revision and receipt['answers'] == parsed and receipt['mode'] == mode:
            return flow.public(s)
        # Network retries return the same committed revision without another run.
        if c.get('id') == clarification_id and c.get('status') == 'answered' and c.get('answers') == parsed and c.get('revision')==expected_revision:
            return flow.public(s)
        if s['revision'] != expected_revision:
            raise ValueError('STALE_NOVELTY_REVISION')
        if c.get('id') != clarification_id or c.get('status') != 'pending' or s['phase'] != 'awaiting_clarification':
            raise ValueError('STALE_CLARIFICATION')
        qs = {q['id']:q for q in c['questions']}
        if len(parsed) != len(qs) or {a['question_id'] for a in parsed} != set(qs):
            raise ValueError('ANSWER_EVERY_CLARIFICATION_QUESTION')
        from .clarification_rounds import workspace, stage
        working = workspace(s)
        catalog = {t['id']:t for t in targets(working, include_deferred=True)}
        if any(tid not in catalog for q in qs.values() for tid in q['target_ids']):
            raise ValueError('STALE_CLARIFICATION_TARGET')
        values = deepcopy(working['decomposition']['aspects']); by_id = {a['id']:a for a in values}
        decisions = deepcopy(working.get('clarification_decisions', {})); summaries = []
        for answer in parsed:
            q = qs[answer['question_id']]
            if answer['kind'] == 'option':
                chosen = next((o for o in q['options'] if o['id'] == answer['option_id']), None)
                if not chosen or answer['text']:
                    raise ValueError('INVALID_CLARIFICATION_OPTION')
                text = chosen['value']
                remaining={item['target_id']:item['conditions'] for item in chosen.get('remaining_conditions',[])}
            elif answer['kind'] == 'custom':
                if answer['option_id'] is not None or not answer['text'].strip():
                    raise ValueError('CUSTOM_CLARIFICATION_REQUIRED')
                text = answer['text'].strip()
                remaining={item['target_id']:item['conditions'] for item in q.get('unasked_conditions',[])}
            else:
                if answer['option_id'] is not None or answer['text']:
                    raise ValueError('INVALID_DEFERRED_CLARIFICATION')
                text = ''
                remaining={}
            summaries.append({'question':q['title'], 'kind':answer['kind'], 'text':text,
                              'remaining_conditions':list(dict.fromkeys(v for items in remaining.values() for v in items))})
            for target_id in q['target_ids']:
                t = catalog[target_id]; a = by_id[t['aspect_id']]
                decisions[target_id] = {**t, **answer, 'value':text, 'clarification_id':c['id'],
                                        'remaining_conditions':remaining.get(target_id,[])}
                unasked = next((r['conditions'] for r in q.get('unasked_conditions',[]) if r['target_id']==target_id), [])
                if answer['kind']=='defer' and unasked and q.get('focus'):
                    missing=q['focus']+'未确定'
                    a['unspecified_conditions'].remove(t['missing_condition'])
                    a['unspecified_conditions']=list(dict.fromkeys(a['unspecified_conditions']+[missing]+unasked))
                    key='input_'+digest([a['id'],missing])[:20]
                    decisions[key]={**decisions[target_id],'id':key,'missing_condition':missing}
                if answer['kind'] != 'defer':
                    a['conditions'].append((q.get('focus') or t['missing_condition']) + '：' + text)
                    a['unspecified_conditions'].remove(t['missing_condition'])
                    a['unspecified_conditions']=list(dict.fromkeys(a['unspecified_conditions']+remaining.get(target_id,[])))
        confirmed={d['aspect_id'] for d in decisions.values() if d['kind']!='defer'}
        parsed_aspects = decomposition({'aspects':values}, s['proposition'], confirmed)
        if mode:
            stage(s, c, parsed, parsed_aspects, decisions, summaries, mode)
        else:
            commit(s, {**c, 'answers':parsed}, parsed_aspects, decisions, summaries)
        flow.store.put('reader_novelty', s)
    flow.service.scheduler.wake()
    return flow.public(s)


def commit(s, c, aspects, decisions, summaries):
    s['clarification_rounds_used']=max(s.get('clarification_rounds_used',0),len(c.get('rounds',[])),
                                      c.get('round_number',1) if c.get('answers') else 0)
    candidate = {**s, 'decomposition':aspects}
    old = {a['id']:a for a in s['decomposition']['aspects']}
    affected = [a['id'] for a in aspects['aspects'] if aspect_hash(s,old[a['id']]) != aspect_hash(candidate,a)]
    answered = {**c, 'status':'answered', 'summaries':summaries, 'affected_aspect_ids':affected}
    if not affected:
        s.update(**c['return_state'], clarification=answered, clarification_decisions=decisions, updated_at=now())
    else:
        prior = deepcopy({k:v for k,v in s.items() if k!='history'})
        prior.update(c['return_state'])
        s.update(revision=s['revision']+1, history=s['history']+[prior], decomposition=aspects,
                 clarification=answered, clarification_decisions=decisions, task_id=None, error=None, resume_phase=None,
                 phase='collecting' if s['matches'] else 'retrieving', execution_status='queued', advice=None,
                 comparisons=[row for row in s['comparisons'] if row['aspect_id'] not in affected],
                 after_compare='completed' if s['matches'] else 'discovering', updated_at=now())


def public(s):
    c = s.get('clarification')
    view = None if not c else {k:deepcopy(c[k]) for k in
        ('id','status','questions','answers','summaries','affected_aspect_ids','round_number','limit_reached') if k in c}
    from .clarification_rounds import workspace, MAX_ROUNDS, rounds_used
    working=workspace(s)
    if view is not None:
        view['targets'] = deepcopy(c['inputs']['targets'])
        view['profile_hash'] = c['profile_snapshot']['hash']
        view['all_summaries'] = [deepcopy(row) for r in c.get('rounds',[]) for row in r['summaries']]
        view['remaining_targets'] = targets(working)
        view['deferred_targets'] = [t for t in targets(working,include_deferred=True) if t not in view['remaining_targets']]
    pending=len(targets(working));deferred=len(targets(working,include_deferred=True))-pending
    return {'clarification':view, 'pending_input_count':pending, 'deferred_input_count':deferred,
            'clarification_round_limit':MAX_ROUNDS,'clarification_rounds_used':rounds_used(s),
            'clarification_decisions':deepcopy(s.get('clarification_decisions', {}))}
