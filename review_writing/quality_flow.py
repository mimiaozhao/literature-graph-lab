"""Route validated quality findings without weakening publication checks."""
from .store import now


def finish_audit(service,db,project):
    quality=service._data(project,'quality_report');ledger=service._data(project,'review_issues')
    open_issues=[x for x in ledger['issues'] if x['status']=='open']
    contract=service._data(project,'contract')
    project['length_check']={'chars':quality['substantive_chars'],'minimum':contract['target_min_chars'],'maximum':contract['target_max_chars'],'scope':'substantive_body_only'}
    project['paper_count_check']={'cited':quality['actual_papers'],'minimum':quality['minimum_papers'],
                                'gap':max(0,quality['minimum_papers']-quality['actual_papers']),'met':quality['paper_count_met'],'scope':'model_assessed_actual_contributions'}
    if quality['substantive_chars']>contract['target_max_chars'] and quality['paper_count_met']:
        gap=quality['substantive_chars']-contract['target_max_chars'];previous=project.get('length_repair_progress',{})
        stagnant=previous.get('stagnant',0)+1 if previous and gap>=previous['gap'] else 0
        project['length_repair_progress']={'gap':gap,'stagnant':stagnant}
        project['blocking_findings']=[*open_issues,{'reason':'SUBSTANTIVE_LENGTH_ABOVE_MAX','chars':quality['substantive_chars']}]
        if stagnant>=2:project.update(status='needs_attention',error='QUALITY_NO_PROGRESS: 压缩正文未取得进展',next_action='diagnose_no_progress')
        else:service._new_task(db,project,'repair');project.update(error=None,next_action='prose_repair')
        return
    if not quality['length_met'] or not quality['paper_count_met']:
        project.update(status='needs_attention',error='SUBSTANTIVE_COVERAGE_REQUIRED: 有效正文或实质引用尚未满足约定，不能用核查说明补足',
                       next_action='repair_proposal',blocking_findings=open_issues)
        return
    blocked=[x for x in open_issues if x['action']!='human_judgment']
    if blocked:
        project['blocking_findings']=blocked
        if any(x['next_action']=='diagnose_no_progress' for x in blocked):
            project.update(status='needs_attention',error='QUALITY_NO_PROGRESS: 同一问题连续两次未解决，须查看诊断',next_action='diagnose_no_progress')
        elif any(x['action'] in {'local_recheck','plan_proposal','format_repair'} for x in blocked):
            action='local_recheck' if any(x['action']=='local_recheck' for x in blocked) else 'repair_proposal'
            project.update(status='needs_attention',error='QUALITY_SOURCE_OR_BINDING_REQUIRED: 问题需本地补查或计划修订，不能仅改正文',next_action=action)
        else:
            service._new_task(db,project,'repair');project.update(error=None,next_action='prose_repair')
        return
    decisions=[d for d in service.store.rows(db,'decisions') if d['project_id']==project['id'] and d['version']==project['version']
               and d['kind']=='judgment' and d['artifact_hash']==project['heads']['draft']['sha256']
               and d.get('approval_context')==service._approval_context(project,'judgment')]
    judged={item:d['verdict'] for d in decisions for item in d['item_ids']}
    pending=[x for x in open_issues if judged.get(x.get('sentence_id'))!='confirmed']
    project['required_judgments']=[{'sentence_id':x['sentence_id'],'risk_flags':[x['category']],'reason':x['reason']} for x in pending]
    project.pop('blocking_findings',None)
    project.update(status='awaiting_judgment_approval' if pending else 'completed',error=None,
                   next_action='human_judgment' if pending else 'export')
    if not pending:
        for item in ledger['issues']:
            if item['status']=='open':item.update(status='resolved_by_human',resolved_at=now())
        service._put(project,'review_issues',ledger)
