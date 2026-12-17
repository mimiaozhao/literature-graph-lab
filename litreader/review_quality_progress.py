"""Quality state from durable artifacts, with explicit monitor staleness."""
from collections import Counter
from datetime import datetime,timezone
import json


def describe(service,session):
    if not session.get('project_id'):return {}
    review=service.lab.review;project=review.get(session['project_id'])
    if 'quality_policy' not in project['heads']:return {}
    issues=review._data(project,'review_issues',{'issues':[]})
    unresolved=[x for x in issues['issues'] if x['status']=='open']
    pending_audit='quality_report' not in project['heads']
    prior=review._data(project,'repair_proposal_request',{}).get('issue_snapshot',{}).get('sentences',[])
    prior_unresolved=[x for x in prior if x['verdict']!='supported']
    quality=review._data(project,'quality_report',{})
    task=review.task(project['task_id']) if project.get('task_id') else {}
    partition=dict(session.get('partition_progress') or {})
    if partition.get('task_id')!=task.get('id'):partition={}
    resumed=task.get('status') in {'leased','completed'} or (task.get('status')=='awaiting_generation' and session.get('execution_status') in {'queued','running'})
    if partition.get('failed') and resumed:
        partition['previous_validation_error']=partition.pop('validation_error',None)
        partition.update(failed=False,repairing=task.get('status')!='completed')
    monitor={'status':'unknown','stale':True,'last_observed_at':None}
    path=service.root/'reports/review_watch_state.json'
    try:
        saved=json.loads(path.read_text(encoding='utf-8'))
        if saved.get('project_id')==project['id']:
            observed=saved.get('observed_at');age=(datetime.now(timezone.utc)-datetime.fromisoformat(observed)).total_seconds()
            monitor={'status':saved.get('automation_status','unknown') if age<=1800 else 'unknown',
                     'last_reported_status':saved.get('automation_status','unknown'),'last_observed_at':observed,'stale':age>1800}
    except (OSError,ValueError,TypeError):pass
    actions={'awaiting_plan_approval':'confirm_repair_plan','awaiting_plan':'generate_repair_proposal',
             'awaiting_draft':'generate_body','awaiting_audit':'audit','awaiting_repair':'prose_repair',
             'awaiting_judgment_approval':'human_judgment','completed':'export'}
    failed=task.get('status')=='needs_attention' or partition.get('failed')
    return {'source_policy':project.get('source_policy'),'version':project['version'],'stage':task.get('stage'),
            'project_status':project['status'],'task_status':task.get('status'),'audit_pending':pending_audit,
            'revision_round':project.get('repair_count',0),'partition':partition,
            'issue_counts':dict(Counter(x['category'] for x in unresolved)),
            'unresolved_count':len(prior_unresolved) if pending_audit and prior else None if pending_audit else len(unresolved),
            'issue_count_scope':'preserved_baseline' if pending_audit and prior else 'not_yet_audited' if pending_audit else 'current_audit',
            'quality':quality,'last_activity':task.get('updated_at') or project['updated_at'],
            'next_action':'diagnose' if failed else project.get('next_action') or actions.get(project['status'],'diagnose'),
            'body_saved':bool(project['heads'].get('draft')),'historical_body_saved':bool(project['heads'].get('base_draft')),
            'final_ready':project['status']=='completed' and bool(quality.get('length_met') and quality.get('paper_count_met')),
            'monitor':monitor}
