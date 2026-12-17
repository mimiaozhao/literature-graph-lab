"""Own novelty session state, while existing modules own source data and jobs."""
from copy import deepcopy
import uuid
from litgraph.store import now
from review_writing.store import digest
from .configuration import snapshot
from .models import decomposition, validate_result, aspect_hash, coverage
from .tasks import NoveltyTasks

ACTIVE={'decomposing','clarifying','retrieving','collecting','comparing','advising','assessing','discovering','candidate_screening','downloading'}
UNSET=object()


class NoveltyService:
    def __init__(self, service):
        self.service,self.store=service,service.lab.store
        self.tasks=NoveltyTasks(self)
        # One-time lossless migration. Large immutable snapshots move to a
        # content-addressed table, while all original evidence remains available.
        with self.store.tx() as db:
            ids=[r[0] for r in db.execute("SELECT id FROM records WHERE kind='reader_novelty' AND COALESCE(json_extract(data,'$.storage_version'),0)<1")]
        for sid in ids:self.store.put('reader_novelty',self.store.get('reader_novelty',sid))

    def get(self,sid):return self.store.get('reader_novelty',sid)
    def list(self):return self.store.list('reader_novelty')
    def runnable(self):return self.store.runnable_reader_records('reader_novelty')
    def task_profile(self,s):return s['novelty']['profile_snapshot']

    def save(self,sid,expected_revision=None,**changes):
        with self.service.lock:
            s=self.get(sid)
            if expected_revision is not None and s['revision']!=expected_revision:raise ValueError('STALE_NOVELTY_REVISION')
            if expected_revision is not None and s['phase'] in {'paused','cancelled'} and changes.get('execution_status')!='queued':
                raise ValueError('STALE_NOVELTY_CONTROL')
            if 'clarification' in changes and changes['clarification'] is None:
                from .clarification_rounds import rounds_used
                changes.setdefault('clarification_rounds_used',rounds_used(s))
            s.update(changes,updated_at=now());self.store.put('reader_novelty',s)
            return s

    def create(self,proposition,scope_in=None,scope_out=None,year_from=None,year_to=None,clarify_first=False,request_id=None):
        if not isinstance(proposition,str) or not proposition.strip() or len(proposition)>20000:raise ValueError('PROPOSITION_REQUIRED')
        if year_from is not None and year_to is not None and year_from>year_to:raise ValueError('YEAR_RANGE_INVALID')
        frozen=snapshot(self.service.profiles)
        s={'id':'novelty_'+uuid.uuid4().hex[:20],'revision':1,'proposition':proposition,'scope_in':scope_in or [],'scope_out':scope_out or [],
           'year_from':year_from,'year_to':year_to,'phase':'decomposing','execution_status':'queued','decomposition':None,
           'novelty':{'profile_snapshot':frozen},'matches':[],'sources':{},'source_selections':{},'comparisons':[],'annotations':{},'advice':None,
           'history':[],'retrieval_cache':{},'comparison_cache':{},'excluded_paper_ids':[],'round':0,'max_rounds':frozen['profile']['novelty']['options']['max_rounds'],
           'ledger':{},'batch_ids':[],'needs':[],'source_log':[],'candidate_history':[],'warnings':[],'error':None,
           'task_id':None,'clarify_first':clarify_first,'created_at':now(),'updated_at':now()}
        s['assessment_enabled']=clarify_first
        if request_id:
            import json
            from litgraph.store import dumps
            from litgraph.record_payloads import compact_novelty
            s['id']='novelty_'+digest(request_id)[:24]
            fingerprint=digest([proposition,s['scope_in'],s['scope_out'],year_from,year_to,clarify_first])
            s['request_hash']=fingerprint
            with self.store.tx() as db:
                db.execute('BEGIN IMMEDIATE')
                db.execute("INSERT OR IGNORE INTO records VALUES('reader_novelty',?,?)",
                           (s['id'],dumps(compact_novelty(db,s))))
                s=json.loads(db.execute("SELECT data FROM records WHERE kind='reader_novelty' AND id=?",(s['id'],)).fetchone()[0])
                if s.get('request_hash')!=fingerprint:raise ValueError('IDEMPOTENCY_CONFLICT')
        else:
            self.store.put('reader_novelty',s)
        self.service.scheduler.wake()
        return self.public(s)

    def revise(self,sid,expected_revision,proposition=None,aspects=None,scope_in=None,scope_out=None,year_from=UNSET,year_to=UNSET,clarify_first=None):
        with self.service.lock:
            s=self.get(sid)
            if s['revision']!=expected_revision:raise ValueError('STALE_NOVELTY_REVISION')
            from .clarification_rounds import rounds_used
            clarification_used=rounds_used(s)
            changed_text=proposition is not None and proposition!=s['proposition']
            if changed_text and (not proposition.strip() or len(proposition)>20000):raise ValueError('PROPOSITION_REQUIRED')
            text=proposition if proposition is not None else s['proposition']
            confirmed=set() if changed_text else {d['aspect_id'] for d in s.get('clarification_decisions',{}).values() if d['kind']!='defer'}
            parsed=decomposition({'aspects':aspects},text,confirmed) if aspects is not None else None if changed_text else s['decomposition']
            changes={k:v for k,v in [('scope_in',scope_in),('scope_out',scope_out)] if v is not None}
            changes.update({k:v for k,v in [('year_from',year_from),('year_to',year_to)] if v is not UNSET})
            if (changes.get('year_from',s['year_from']) is not None and changes.get('year_to',s['year_to']) is not None
                    and changes.get('year_from',s['year_from'])>changes.get('year_to',s['year_to'])):raise ValueError('YEAR_RANGE_INVALID')
            # Validate all requested edits before interrupting any running work.
            history=s['history']+[deepcopy({k:v for k,v in s.items() if k!='history'})]
            if s['phase'] in ACTIVE:
                self.control(sid,'pause',expected_revision)
                s=self.get(sid)
            s.update(**changes,proposition=text,revision=expected_revision+1,history=history,decomposition=parsed,
                     phase='retrieving' if parsed else 'decomposing',execution_status='queued',task_id=None,error=None,
                     matches=[],comparisons=[],advice=None,needs=[],candidate_history=[],discovery=None,clarification=None,
                     resume_phase=None,after_compare='discovering',after_advice='discovering',updated_at=now())
            s['clarification_rounds_used']=clarification_used
            if changed_text:s.update(clarification_decisions={},clarification_rounds_used=0)
            if clarify_first is not None:
                s['clarify_first']=clarify_first
                s['assessment_enabled']=clarify_first
            # The budget and original job receipts survive edits: an edit is not a new download allowance.
            self.store.put('reader_novelty',s)
        self.service.scheduler.wake();return self.public(s)

    def effective(self,s):
        rows=deepcopy(s['comparisons']);papers={}
        for row in rows:
            rid=row['reading_id']
            if rid not in papers:papers[rid]=self.service.lab.canonical_paper_id(self.service.lab.reading.get(rid)['paper_id'])
            pid=papers[rid]
            row['excluded']=pid in s.get('excluded_paper_ids',[])
            note=s['annotations'].get(row['id'])
            if note:
                row['human_annotation']=note
                row['excluded']=row['excluded'] or note['excluded']
                if note.get('coverage'):row['coverage']=note['coverage']
                if note.get('direction'):row['direction']=note['direction']
        return rows

    def annotate(self,sid,comparison_id,expected_revision,note='',excluded=False,coverage=None,direction=None):
        s=self.get(sid)
        if s['revision']!=expected_revision:raise ValueError('STALE_NOVELTY_REVISION')
        row=next((c for c in s['comparisons'] if c['id']==comparison_id),None)
        if row is None:raise ValueError('UNKNOWN_COMPARISON')
        if coverage=='covered' and (not row['evidence_ids'] or not row['conditions_comparable']):raise ValueError('VERIFIED_COMPARABLE_EVIDENCE_REQUIRED')
        a=next(a for a in s['decomposition']['aspects'] if a['id']==row['aspect_id'])
        if coverage=='covered' and a['kind']=='joint' and not row['joint_support']:raise ValueError('JOINT_EVIDENCE_REQUIRED')
        if direction not in (None,'untested') and not row['evidence_ids']:raise ValueError('DIRECTION_EVIDENCE_REQUIRED')
        annotations={**s['annotations'],comparison_id:{'note':note,'excluded':excluded,'coverage':coverage,'direction':direction,'updated_at':now()}}
        active=s['phase'] in ACTIVE and s['phase'] not in {'clarifying','assessing'}
        if getattr(self.service.scheduler,'active_novelty_id',None)==sid:self.service.executor.cancel()
        self.save(sid,expected_revision,annotations=annotations,revision=expected_revision+1,advice=None,phase=s['phase'] if active else 'advising',
                  after_advice=s.get('after_advice','discovering') if active else 'completed',execution_status='queued',error=None,
                  clarification=None,history=s['history']+[deepcopy({k:v for k,v in s.items() if k!='history'})])
        self.service.scheduler.wake();return self.public(self.get(sid))

    def exclude_paper(self,sid,paper_id,expected_revision,excluded,note=''):
        s=self.get(sid)
        if s['revision']!=expected_revision:raise ValueError('STALE_NOVELTY_REVISION')
        canonical=self.service.lab.canonical_paper_id
        pid=canonical(paper_id)
        known={canonical(m['paper_id']) for m in s['matches']}|{canonical(p['paper_id']) for h in s['candidate_history'] for p in h['candidates']}
        if pid not in known:raise ValueError('UNKNOWN_NOVELTY_CANDIDATE')
        active=s['phase'] in ACTIVE and s['phase'] not in {'clarifying','assessing'}
        if getattr(self.service.scheduler,'active_novelty_id',None)==sid:self.service.executor.cancel()
        for bid in s['batch_ids']:
            batch=self.service.batch(bid)
            if pid in batch['paper_ids']:
                if excluded and batch['status'] in {'queued','running'}:self.service.control(bid,'pause')
                elif not excluded and active and batch['status']=='paused':self.service.control(bid,'resume')
        ids=set(s.get('excluded_paper_ids',[]))
        if excluded:ids.add(pid)
        else:ids.discard(pid)
        discovery=deepcopy(s.get('discovery'))
        if discovery and excluded:discovery['seeds']=[p for p in discovery.get('seeds',[]) if p!=pid]
        self.save(sid,expected_revision,revision=expected_revision+1,excluded_paper_ids=sorted(ids),discovery=discovery,
            paper_annotations={**s.get('paper_annotations',{}),pid:{'excluded':excluded,'note':note,'updated_at':now()}},
            phase=s['phase'] if active else 'advising',after_advice=s.get('after_advice','discovering') if active else 'completed',execution_status='queued',error=None,advice=None,
            clarification=None,history=s['history']+[deepcopy({k:v for k,v in s.items() if k!='history'})])
        self.service.scheduler.wake();return self.public(self.get(sid))

    def control(self,sid,action,expected_revision=None):
        with self.service.lock:
            return self._control(sid,action,expected_revision)

    def _control(self,sid,action,expected_revision):
        s=self.get(sid)
        if expected_revision is not None and s['revision']!=expected_revision:raise ValueError('STALE_NOVELTY_REVISION')
        if action=='clarify':
            from .clarification import begin
            return begin(self,sid,expected_revision)
        if action=='skip_clarification':
            from .clarification import skip
            return skip(self,sid,expected_revision)
        if action=='refresh_assessment':
            from .assessment import begin
            return begin(self,sid,expected_revision)
        if action in {'pause','cancel'}:
            if s['phase'] in {'completed','completed_with_gaps'}:return self.public(s)
            target='paused' if action=='pause' else 'cancelled'
            if s['phase']!=target:self.save(sid,resume_phase=s.get('resume_phase') or s['phase'],phase=target,execution_status=target)
            if getattr(self.service.scheduler,'active_novelty_id',None)==sid:self.service.executor.cancel()
            for bid in s['batch_ids']:
                if self.service.batch(bid)['status'] in {'queued','running'}:self.service.control(bid,'pause')
            for log in s['source_log']:
                if log.get('job_id') and self.service.lab.job(log['job_id'])['status'] in {'queued','running'}:
                    self.service.lab.pause(log['job_id'])
        elif action=='resume':
            if s['phase']=='awaiting_clarification':raise ValueError('ANSWER_OR_SKIP_CLARIFICATION')
            if s['phase'] not in {'paused','cancelled','waiting_user'}:return self.public(s)
            if s.get('task_id') and getattr(self.service.scheduler,'active_novelty_id',None)!=sid:
                self.service.scheduler.recover_task(self.tasks,s['task_id'])
            for bid in (s.get('discovery') or {}).get('batches',s['batch_ids']):
                batch=self.service.batch(bid)
                if all(pid in s.get('excluded_paper_ids',[]) for pid in batch['paper_ids']):continue
                if batch['status'] in {'paused','failed','waiting_user','partial'}:self.service.control(bid,'resume')
            for log in s['source_log']:
                if log.get('job_id') and self.service.lab.job(log['job_id'])['status']=='paused':self.service.lab.resume(log['job_id'])
            phase=s.get('resume_phase') or 'retrieving'
            self.save(sid,phase=phase,resume_phase=None,execution_status='waiting_user' if phase=='awaiting_clarification' else 'queued',error=None)
        elif action=='enrich':
            if not s['decomposition']:raise ValueError('DECOMPOSITION_REQUIRED')
            if s['phase'] not in {'completed','completed_with_gaps'}:raise ValueError('FINISH_CURRENT_ROUND_FIRST')
            from .models import actionable_gaps
            if not actionable_gaps(s,self.effective(s)):raise ValueError('NO_ACTIONABLE_EVIDENCE_GAP: 请先补充或修改命题条件。')
            self.save(sid,max_rounds=max(s['max_rounds'],s['round']+1),phase='discovering',execution_status='queued',discovery=None,error=None)
        elif action=='use_available':
            if not s['decomposition']:raise ValueError('DECOMPOSITION_REQUIRED')
            self.control(sid,'pause')
            self.save(sid,revision=s['revision']+1,phase='advising',after_advice='completed',execution_status='queued',error=None,clarification=None,
                      history=s['history']+[deepcopy({k:v for k,v in s.items() if k!='history'})])
        else:raise ValueError('INVALID_NOVELTY_ACTION')
        self.service.scheduler.wake();return self.public(self.get(sid))

    def guard_valid(self,task):
        s=self.get(task['session_id'])
        if s['revision']!=task['guard']['revision'] or s['phase'] not in ACTIVE:return False
        if task['stage']=='novelty_clarify' and (s['phase']!='clarifying' or
                (s.get('clarification') or {}).get('id')!=task['guard'].get('clarification_id')):return False
        if task['stage'] in {'novelty_assessment','novelty_assessment_select'} and (s['phase']!='assessing' or
                (s.get('assessment_request') or {}).get('id')!=task['guard'].get('assessment_id') or
                digest(s['comparisons'])!=task['guard'].get('comparison_hash')):return False
        if task['inputs'].get('source_keys'):
            from .retrieval import load_source
            for key in task['inputs']['source_keys']:load_source(self.service,key)
        return True

    def validate_task(self,task,result):
        if task['stage']=='novelty_clarify':
            from .clarification import validate_questions
            return validate_questions(result,task['inputs'])
        if task['stage']=='novelty_assessment':
            from .assessment import validate
            return validate(result,task['inputs'])
        if task['stage']=='novelty_assessment_select':
            from .assessment import validate_selection
            return validate_selection(result,task['inputs'])
        if task['stage']=='candidate_screen':
            from ..research_schema import validate_screen
            return validate_screen(task['stage'],result,task['inputs'])
        return validate_result(task['stage'],result,task['inputs'])

    def generate(self,s,stage,inputs):
        guard={'revision':s['revision']};task_session=s
        if stage=='novelty_clarify':
            task_session={**s,'novelty':{'profile_snapshot':s['clarification']['profile_snapshot']}}
            guard['clarification_id']=s['clarification']['id']
        if stage in {'novelty_assessment','novelty_assessment_select'}:
            task_session={**s,'novelty':{'profile_snapshot':s['assessment_request']['profile_snapshot']}}
            guard.update(assessment_id=s['assessment_request']['id'],comparison_hash=digest(s['comparisons']))
        task=self.tasks.create(task_session,stage,inputs,guard)
        self.save(s['id'],s['revision'],task_id=task['id'])
        if task['status']=='awaiting_generation':
            self.service.scheduler._generate(self.tasks,task,session_id=s['id'],session_api=self)
            task=self.tasks.task(task['id'])
        if self.get(s['id'])['revision']!=s['revision']:raise ValueError('STALE_NOVELTY_REVISION')
        return task.get('result') if task['status']=='completed' else None

    def step(self,s):
        from .engine import step
        try:step(self,s)
        except Exception as exc:
            current=self.get(s['id'])
            if s['phase']=='assessing' and current.get('assessment_request',{}).get('id')!=s.get('assessment_request',{}).get('id'):return
            if s['phase']=='clarifying' and (current['phase']!='clarifying' or
                    current.get('clarification',{}).get('status')!='generating'):return
            if current['revision']==s['revision'] and current['phase'] in ACTIVE:
                if getattr(exc,'code',None)=='CODEX_CANCELLED' and current['execution_status']=='queued':
                    return  # A quick pause/resume leaves the released task ready for the next tick.
                self.save(s['id'],s['revision'],phase='waiting_user',resume_phase=current['phase'],execution_status='waiting_user',error=str(exc))

    def public(self,s):
        from .presentation import public_session
        return public_session(self,s)
