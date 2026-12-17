"""Reader progress describes completed work, not guessed model completion time."""
from datetime import datetime, timezone


def review_progress(session, project=None, artifacts=None, task=None):
    artifacts = artifacts or {}
    evidence = session.get("evidence_progress") or {}
    total = evidence.get("total", len(session.get("reading_ids", [])))
    done = min(total, evidence.get("completed", 0))
    phase, percent, message, step = "materials", 0, "选择文献后生成大纲。", 2
    active = False
    if project:
        status = project["status"]
        plan = artifacts.get("plan", {})
        paragraphs = plan.get("paragraphs", [])
        draft = artifacts.get("draft", artifacts.get("draft_progress", {}))
        written = {s["id"] for s in draft.get("sentences", [])}
        drafted = sum(bool(p.get("sentences")) and all(s["id"] in written for s in p["sentences"]) for p in paragraphs)
        if status == "completed":
            phase, percent, message, step = "completed", 100, "综述已完成，可以阅读正文和导出。", 4
        elif status == "awaiting_contract_approval":
            phase, message = "scope", "确认主题与研究范围后继续。"
        elif not plan and status in {"needs_evidence", "awaiting_plan"} and not evidence.get("complete", False):
            phase, percent, message, step = "evidence", round(5 + 20 * done / max(total, 1)), f"正在整理原文证据：{done}/{total} 篇。", 3
            active = True
        elif status == "needs_evidence":
            phase, percent, message = "needs_evidence", 25, "尚无可用原文证据，请补充或处理文献后继续。"
        elif status == "awaiting_plan":
            phase, percent, message, step, active = "plan", 25, "正在生成大纲，完成后可直接修改。", 3, True
        elif status == "awaiting_plan_approval":
            phase, percent, message, step = "outline", 45, "大纲已生成。可修改大纲，再点击“确认大纲并生成综述”。", 3
        elif status in {"awaiting_draft", "awaiting_repair"}:
            phase = "repair" if status == "awaiting_repair" else "draft"
            percent = 90 if phase == "repair" else round(45 + 35 * drafted / max(len(paragraphs), 1))
            message = "正在按审核意见修订正文。" if phase == "repair" else f"正在生成综述：已完成 {drafted}/{len(paragraphs)} 段。"
            step, active = 4, True
        elif status == "awaiting_audit":
            phase, percent, message, step, active = "audit", 85, "正文已生成，正在逐句审核引用和表述。", 4, True
        elif status == "awaiting_judgment_approval":
            phase, percent, message, step = "judgment", 95, "审核已完成，请核读并确认下方必要判断。", 4
        elif status == 'needs_attention' and written:
            phase,percent,message,step='attention',94,f'正文已保存 {drafted}/{len(paragraphs)} 段；仍有未解决的审核问题，需要处理后继续。',4
        else:
            phase, message = "attention", "任务需要处理，请查看下方原因。"
        if session.get('research', {}).get('phase') == 'writing':
            if 'evidence' in project.get('heads', {}):
                total = done = len(session.get('reading_ids', []))
            if phase == 'draft':
                percent = round(70 + 15 * drafted / max(len(paragraphs), 1))
            elif phase == 'audit':
                percent = 90
            elif phase == 'repair':
                percent = 92
    execution = session.get("execution_status")
    error = session.get("error") or (project or {}).get("error") or (task or {}).get("error")
    if (task or {}).get('status')=='awaiting_generation' and error=='分批生成结果已通过校验并保存，下一轮继续':error=None
    if execution in {"queued", "running"} and (task or {}).get("status") == "leased":
        # release() retains the last failure for recovery. It is historical
        # once a fresh lease is active, not a failure of the current attempt.
        error = session.get("error") or (project or {}).get("error")
    if execution in {"paused", "cancelled", "waiting_user", "failed"}:
        active = False
        if not (execution=='waiting_user' and phase=='attention'):
            phase = execution
            message = {"paused": "任务已暂停，点击继续可恢复已有进度。", "cancelled": "任务已取消。",
                       "waiting_user": "生成暂未完成，请处理原因后继续。", "failed": "生成失败，可检查原因后重试。"}[execution]
    if active and execution == "queued":
        message += " 已排队，将按顺序执行。"
    started = session.get("execution_started_at") or (task or {}).get("updated_at") or session.get("updated_at")
    elapsed = 0
    if started:
        try:
            elapsed = max(0, int((datetime.now(timezone.utc) - datetime.fromisoformat(started)).total_seconds()))
        except (TypeError, ValueError):
            pass
    return {"phase": phase, "percent": percent, "step": step, "message": message, "active": active,
            "error": error, "elapsed_seconds": elapsed, "evidence_completed": done, "evidence_total": total,
            "task_stage": (task or {}).get("stage"), "task_status": (task or {}).get("status"),
            "updated_at": session.get("updated_at")}
