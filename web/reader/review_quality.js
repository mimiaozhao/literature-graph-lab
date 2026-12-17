import {el,richContent} from './ui.js';

export const qualityActions={confirm_repair_plan:'核对新修复提案',generate_repair_proposal:'原模型生成修复提案',
  generate_body:'原模型生成正文',audit:'证据与内容审核',prose_repair:'定向修订正文',
  local_recheck:'本地原文补查',repair_proposal:'准备计划修复提案',human_judgment:'核对必要判断',
  diagnose_no_progress:'检查连续未解决的问题',export:'已通过，可导出',diagnose:'查看具体诊断'};

export function qualitySummary(value={}) {
  const q=value.quality||{},batch=value.partition||{};
  const parts=[`第${value.version||'?'}版 · 修订${value.revision_round||0}轮`];
  if(batch.total)parts.push(`当前批次 ${batch.completed||0}/${batch.total}`);
  if(Number.isFinite(q.substantive_chars))parts.push(`实质正文 ${q.substantive_chars} 字 · 实质引用 ${q.actual_papers} 篇`);
  parts.push(Number.isFinite(value.unresolved_count)?`${value.issue_count_scope==='preserved_baseline'?'原稿待复核':'未解决'} ${value.unresolved_count} 项`:'问题数量待审核');
  parts.push(`下一步：${qualityActions[value.next_action]||value.next_action||'等待任务状态'}`);
  return parts.join(' · ');
}

export function displayReviewArtifacts(artifacts,project) {
  const historical=!!artifacts.repair_proposal_request&&!artifacts.draft&&['awaiting_plan','awaiting_plan_approval'].includes(project.status);
  return {historical,plan:historical?artifacts.base_plan:artifacts.plan,
    draft:historical?artifacts.base_draft:(artifacts.draft||artifacts.draft_progress),
    version:historical?artifacts.repair_proposal_request.base_version:project.version};
}

export function citationLabels(sentences,evidence,identityMap=[]) {
  const records=new Map((evidence||[]).map(e=>[e.id,e]));
  const canonical=new Map(identityMap.map(r=>[r.reading_id,r.current_paper_id]));
  const numbers=new Map(),labels=new Map();
  for(const sentence of sentences||[]){const values=[];
    for(const eid of sentence.evidence_ids||[]){const record=records.get(eid);if(!record)continue;
      const paper=canonical.get(record.reading_id)||record.paper_id;
      if(!numbers.has(paper))numbers.set(paper,numbers.size+1);
      const n=numbers.get(paper);if(!values.includes(n))values.push(n);
    }
    labels.set(sentence.id,values.length?'['+values.join(', ')+']':'证据');
  }
  return labels;
}

export function qualityPanel(session,onProposal) {
  const artifacts=session.artifacts?.artifacts||{},project=session.project||{},progress=session.quality_progress||{};
  const panel=el('section','page-card review-quality');panel.id='review-quality-panel';
  panel.append(el('h3','','内容质量与独立审查'));
  if(progress.source_policy==='local_only')panel.append(el('p','help','仅使用冻结的本地文件；不检索、下载或连接浏览器。'));
  if(Object.keys(progress).length)panel.append(el('p','',qualitySummary(progress)));
  const monitor=progress.monitor;
  if(monitor)panel.append(el('p','help',`定时跟进：${monitor.stale?'记录已过期，当前状态未知':monitor.status==='PAUSED'?'已暂停':monitor.status==='ACTIVE'?'已启用':'未知'} · 最后检查 ${monitor.last_observed_at||'无记录'}`));
  if(artifacts.draft&&['needs_attention','awaiting_judgment_approval','completed'].includes(project.status)){
    const button=el('button','button secondary','整体修复提案 · 仅本地文件');button.onclick=()=>onProposal(button);panel.append(button);
  }
  const reports=[['repair_proposal_report','旧新单元对照与移出的核查记录'],['review_issues','问题类型、解决证据与下一步'],
    ['quality_report','实质内容验收'],['citation_contributions','逐篇引用贡献'],['local_source_rechecks','本地原文补查']];
  for(const [key,label] of reports)if(artifacts[key]){
    const detail=el('details');detail.append(el('summary','',label));
    detail.ontoggle=()=>{if(detail.open&&!detail.dataset.loaded){detail.dataset.loaded='true';
      if(key==='local_source_rechecks'){
        const value=artifacts[key];detail.append(el('p','help',`本地补查 ${value.records?.length||0} 篇 · 可核对页图 ${value.images?.length||0} 张`));
        detail.append(richContent((value.records||[]).filter(x=>x.status==='local_gap')));
        const select=el('select');select.append(new Option('选择一张本地页图核对',''));
        const titles=new Map((artifacts.corpus?.readings||[]).map(r=>[r.reading_id,r.title]));
        for(const image of value.images||[])select.append(new Option(`${titles.get(image.reading_id)||'本地文献'} · 第${image.page}页`,image.image_id));
        const preview=el('img');preview.hidden=true;preview.style.maxWidth='100%';preview.alt='冻结PDF的本地页图';
        select.onchange=()=>{preview.hidden=!select.value;if(select.value)preview.src=`/api/v1/reader/reviews/${encodeURIComponent(session.id)}/source-images/${encodeURIComponent(select.value)}`;};
        detail.append(select,preview);
      }else detail.append(richContent(artifacts[key]));
    }};panel.append(detail);
  }
  return panel;
}
