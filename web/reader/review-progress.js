export function progressFor(session) {
  if (session.progress && session.research && session.research.phase !== 'writing') {
    const raw=session.progress,r=session.research,phase=raw.phase||r.phase;
    const blocked=['waiting_user','paused','cancelled','failed'].includes(phase);
    const candidate=session.partition_progress||{};
    const saved=candidate.task_id&&session.project?.task_id&&candidate.task_id!==session.project.task_id?{}:candidate;
    const effective=blocked?(r.resume_phase||(saved.stage==='plan'?'binding':r.confirmed_hash?'searching':'outline_generating')):phase;
    let partition=raw.partition||null;
    if(effective==='binding'&&!partition&&saved.stage==='plan'&&Number.isInteger(saved.completed)&&saved.total>0)partition={...saved};
    // Compatibility with already-running servers: prefer structured counters,
    // otherwise use the exact live counter text produced by the existing API.
    const match=effective==='binding'&&!raw.partition&&String(raw.message||'').match(/(\d+)\/(\d+)\s*批已校验保存/);
    if(match)partition={...partition,completed:Number(match[1]),total:Number(match[2])};
    if(partition&&(partition.completed<0||partition.completed>partition.total||!Number.isInteger(partition.total)))partition=null;
    let percent=raw.percent,message=raw.message;
    if(blocked){
      const done=raw.sections_completed??r.sections?.filter(s=>s.status==='ready').length??0;
      const total=raw.sections_total??r.sections?.length??0;
      percent=({outline_generating:5,outline_review:15,searching:20+Math.floor(25*done/Math.max(1,total)),
        supplementing:45,binding:65,evidence_review:70})[effective]??raw.percent;
      if(effective==='writing')percent=progressFor({...session,research:null,progress:null}).percent;
      const label={waiting_user:'需要处理',paused:'已暂停',cancelled:'已取消',failed:'需要修订'}[phase];
      message=partition?`论证计划${label}：已校验保存 ${partition.completed}/${partition.total} 批，结果未丢失。`:
        `${raw.message||label} 已完成阶段和证据仍保留。`;
    }
    if(partition)percent=65+Math.floor(5*partition.completed/partition.total);
    return {...raw,phase,step:effective.startsWith('outline')?2:effective==='writing'?4:3,percent,message,partition,
      active:!blocked&&raw.active,error:Object.hasOwn(raw,'error')?raw.error:(blocked?r.error:null)};
  }
  if (session.progress) return session.progress;
  const status = session.project?.status;
  const phases = {
    needs_evidence: ['evidence',5,3,'正在整理原文证据。',true],
    awaiting_plan: ['plan',25,3,'正在生成大纲。',true],
    awaiting_plan_approval: ['outline',45,3,'大纲已生成，可修改后确认。',false],
    awaiting_draft: ['draft',45,4,'正在生成综述正文。',true],
    awaiting_audit: ['audit',85,4,'正在审核正文和引文。',true],
    awaiting_repair: ['repair',90,4,'正在修订正文。',true],
    awaiting_judgment_approval: ['judgment',95,4,'审核已完成，请确认必要判断。',false],
    completed: ['completed',100,4,'综述已完成，可以导出。',false],
  };
  const [phase,percent,step,message,active] = phases[status] || ['materials',0,2,'选择文献后生成大纲。',false];
  return {phase,percent,step,message,active,error:session.error || session.project?.error,elapsed_seconds:0};
}

export function elapsedText(seconds) {
  const value = Math.max(0, Math.floor(seconds || 0));
  if (value < 60) return value + ' 秒';
  return Math.floor(value / 60) + ' 分 ' + value % 60 + ' 秒';
}

export function errorSummary(value) {
  const text = typeof value === 'string' ? value : value?.message || JSON.stringify(value);
  const validationMessages=[
    [/PREMISE_EVIDENCE_MISSING/,'综合结论尚未关联齐全的前提证据，本批未通过；已保存批次不受影响。'],
    [/SENTENCE_CLAIM_EVIDENCE_MISMATCH|CITATION_INTENT_MISMATCH/,'句子、主张和引文的对应关系尚未一致，需要修订本批。'],
    [/SENTENCE_ROLE_MISSING/,'部分句子的引用尚未完整登记到本段文献角色，需要修订本批。'],
    [/TEMPLATE_FUNCTIONS_INVALID/,'段落功能与所选写作模板不一致，需要修订本批。'],
    [/COMPARISON_RELATION_REQUIRED|RELATION_SELF_REFERENCE/,'比较句缺少有效的比较关系，需要核对两侧主张与原文证据。'],
    [/PAPER_COUNT_BELOW_MINIMUM|PARTITION_REQUIRED_READINGS_MISSING/,'本批实际引用的文献尚未达到要求，不能用文献列表或重复引用凑数。'],
    [/UNKNOWN_REFERENCE/,'计划引用了不存在的主张或证据编号，需要修订引用关系。'],
    [/DUPLICATE_ID/,'计划中存在重复标识或无效的重复关联，需要核对详细记录。']
  ];
  for(const [pattern,message] of validationMessages)if(pattern.test(text))return message;
  if (/INPUT_TOO_LARGE|input_too_large|maximum length|输入上限/i.test(text)) return '模型输入超过长度上限。原文证据和已完成内容均已保留。';
  if (/OUTPUT_LIMIT|max_output_tokens/i.test(text)) return '模型输出超过单次上限，已保存通过的批次，可继续分批筛选。';
  if (/LOGIN_REQUIRED|NOT_LOGGED_IN/i.test(text)) return 'Codex 尚未完成登录，请在设置中登录后继续。';
  if (/USAGE_LIMIT|quota|usage limit/i.test(text)) return 'Codex 额度暂时不足，任务进度已保存。';
  if (/INVALID_RESULT|校验|VALIDATION/i.test(text)) return '生成结果尚未通过校验，已有证据已保存，可以继续修订。';
  return text.length < 450 ? text : '任务暂未完成，详细原因见下方错误记录。';
}
