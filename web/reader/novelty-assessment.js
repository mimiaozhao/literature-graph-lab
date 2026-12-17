import {el,action} from './ui.js';

const verdicts={substantial_overlap:'已有明显重合',possible_distinction:'存在待验证差异',insufficient_basis:'证据不足以判断'};
const kinds={established_overlap:'已有研究已做到',candidate_difference:'可能值得验证的差异',evidence_gap:'本次证据缺口',input_limit:'影响判断的输入限制'};
const conditionStates={specified:'已指定',open_scope:'明确不限制，按文献记录',deferred:'保留未明确',conflict:'记录存在冲突',missing:'缺少定义'};

export function renderAssessment(root,a,onEvidence){
  root.replaceChildren();
  const summary=el('section','assessment-summary');summary.append(el('strong','assessment-verdict',verdicts[a.verdict]),el('p','',a.summary));
  summary.append(el('p','assessment-claim','候选研究表述：'+a.proposed_claim),el('p','help','判断范围：'+a.limits));root.append(summary);
  const papers=new Map(a.papers.map(p=>[p.reading_id,p])),locations=new Map(a.evidence_locations.map(e=>[e.id,e]));
  const proof=(host,ids)=>{
    if(!ids.length)return;const grouped=new Map();ids.forEach(id=>{const e=locations.get(id);if(!grouped.has(e.reading_id))grouped.set(e.reading_id,new Set());grouped.get(e.reading_id).add(e.page);});
    const labels=[...grouped].map(([rid,pages])=>`${papers.get(rid)?.title||''} · PDF p.${[...pages].sort((a,b)=>a-b).join('、')}`);
    const button=el('button','text-button assessment-proof','查看原文依据');button.title=labels.join('\n');
    button.onclick=()=>action(button,()=>onEvidence(ids));host.append(button,el('p','help assessment-pages',labels.join('；')));
  };
  root.append(el('h3','','最接近的已有工作'));
  const works=el('div','assessment-works');
  a.closest_work.forEach((work,index)=>{
    const paper=papers.get(work.reading_id),card=el('article','assessment-work');
    card.append(el('h4','',`${index+1}. ${paper.title}`),el('p','help',[paper.year,paper.doi].filter(Boolean).join(' · ')));
    for(const [label,key] of [['已实现','established'],['与你的重合','overlap'],['关键差异','difference'],['对本命题的影响','implication']]){
      const row=el('p');row.append(el('strong','',label+'：'),document.createTextNode(work[key]));card.append(row);
    }
    proof(card,work.evidence_ids);works.append(card);
  });root.append(works,el('h3','','哪些已知，哪些仍有研究空间'));
  a.findings.forEach(f=>{const row=el('article','assessment-finding');row.append(el('strong','',kinds[f.kind]),el('p','',f.statement));proof(row,f.evidence_ids);root.append(row);});
  root.append(el('h3','','能改变判断的下一步'));
  a.next_steps.forEach((step,index)=>{const row=el('article','assessment-step');row.append(el('strong','',`${index+1}. ${step.action}`),el('p','','目的：'+step.purpose),el('p','','判据：'+step.criterion));root.append(row);});
  if(a.conditions.length){const details=el('details','assessment-conditions');details.append(el('summary','','本次如何采用已填条件'));
    a.conditions.forEach(c=>details.append(el('p','',conditionStates[c.status]+'：'+c.interpretation)));root.append(details);}
}
