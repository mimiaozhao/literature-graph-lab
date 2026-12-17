import {el,action,enc,remember,recalled,notice} from './ui.js';
import {readerAPI} from './api.js';

// Answer drafts are separate from analysis. Selection alone commits nothing.
export class NoveltyClarification {
  constructor(host,onChange){this.host=host;this.onChange=onChange;this.signature=null;this.index=0;this.drafts={};}
  reset(){this.signature=null;this.key=null;this.session=null;this.host.replaceChildren();this.host.hidden=true;}
  async control(name){
    const s=this.session;
    await readerAPI(`/novelty/${enc(s.id)}/control/${name}?expected_revision=${s.revision}`,{method:'POST'});
    if(this.session?.id===s.id)await this.onChange(s.id);
  }
  render(s){
    this.session=s;const c=s.clarification,signature=JSON.stringify([s.id,s.revision,s.phase,c,s.pending_input_count]);
    if(signature===this.signature)return;this.signature=signature;
    this.host.hidden=!s.decomposition;this.host.replaceChildren();if(!s.decomposition)return;
    const collapsed=!!s.assessment&&!['pending','generating','review'].includes(c?.status);
    const root=el(collapsed?'details':'section','clarification-panel');this.root=root;this.host.append(root);
    if(collapsed)root.append(el('summary','','查看研究条件与澄清记录'));
    else root.append(el('h2','','明确指标与条件'));
    if(c?.all_summaries?.length&&c.status!=='answered'){const saved=el('details','clarification-decisions');saved.append(el('summary','',`已回答 ${c.all_summaries.length} 项：查看之前的选择`));this.summaries(saved,c.all_summaries);root.append(saved);}
    if(c?.status==='review'){this.finalReview(root);return;}
    if(c?.status==='pending'){
      const key=`clarification:${s.id}:${c.id}`;
      if(this.key!==key){this.key=key;const saved=recalled(key,{});this.drafts=saved.answers||{};this.index=Math.min(saved.index||0,c.questions.length);}
      root.append(el('p','help','最多 5 轮，每轮最多 3 题。第 5 轮提交后，自动汇总已填条件并继续检索或比对；其余细节保留未明确，不再追加问题。选项是研究定义，不是文献结论。'));
      this.queue(root);
      this.body=el('div');root.append(this.body);this.question();return;
    }
    if(c?.status==='generating'){
      const working=s.phase==='clarifying',status=el('div','clarification-loading');if(working)status.append(el('span','spinner'));
      status.append(el('p','',working?`正在准备第 ${c.round_number||1} 轮问题…`:'选项生成已暂停，可从任务控制中继续。'));
      root.append(status,el('p','help','已回答的条件已保存；澄清期间不继续文献比对。全部选择汇总确认后才应用。'));this.queue(root);this.skip(root);return;
    }
    if(c?.status==='answered'&&c.summaries?.length){
      const details=el('details','clarification-decisions');details.append(el('summary','','查看已确认或暂定的条件'));
      c.summaries.forEach(row=>{details.append(el('strong','',row.question),el('p','',row.kind==='defer'?'暂不确定，继续保留缺口':row.text));if(row.remaining_conditions?.length)details.append(el('p','help','仍待明确：'+row.remaining_conditions.join('、')));});root.append(details);
    }
    const pending=s.pending_input_count||0,deferred=s.deferred_input_count||0;
    if((s.clarification_rounds_used||0)>=(s.clarification_round_limit||5)){
      root.append(el('p','help','已达到 5 轮提问上限，后续不再自动提问。已填条件用于查新，剩余缺口随结果保留。'));return;
    }
    root.append(el('p','help',pending?`还有 ${pending} 项条件可以进一步明确。每轮最多 3 个问题，可选择、自定义或暂不确定。`:deferred?`有 ${deferred} 项暂不确定的条件，可以重新考虑。`:'当前没有新的待澄清条件；仍可在下方修改命题要点。'));
    if(pending||deferred){const button=el('button','button secondary',pending?'为待明确指标生成选项':'重新明确暂定条件');button.disabled=!['completed','completed_with_gaps'].includes(s.phase);
      button.onclick=()=>action(button,()=>this.control('clarify'));root.append(button);if(button.disabled)root.append(el('p','help','当前分析完成后可继续补充条件。'));}
  }
  persist(){remember(this.key,{answers:this.drafts,index:this.index});}
  valid(q){const d=this.drafts[q.id];return d?.kind==='defer'||(d?.kind==='custom'&&d.text?.trim())||(d?.kind==='option'&&q.options.some(o=>o.id===d.option_id));}
  question(focus=false){
    const c=this.session.clarification,questions=c.questions,body=this.body;body.replaceChildren();
    const steps=el('nav','clarification-steps');steps.setAttribute('aria-label','澄清问题进度');
    questions.forEach((q,i)=>{const b=el('button',i===this.index?'current':'',`${this.valid(q)?'✓ ':''}${i+1}`);b.type='button';b.title=q.title;if(i===this.index)b.setAttribute('aria-current','step');b.onclick=()=>{this.index=i;this.persist();this.question(true);};steps.append(b);});
    steps.append(el('span','help',`第 ${c.round_number||1} / 5 轮 · `+(this.index<questions.length?`本轮第 ${this.index+1} / ${questions.length} 题`:'核对本轮选择')));body.append(steps);
    if(this.index===questions.length){this.review();return;}
    const q=questions[this.index],title=el('h3','clarification-title',q.title);title.tabIndex=-1;body.append(title,el('p','clarification-why',q.why));
    const catalog=new Map(c.targets.map(t=>[t.id,t]));body.append(el('p','help',q.focus?'本题只决定：'+q.focus:'涉及：'+[...new Set(q.target_ids.map(id=>catalog.get(id)?.aspect_title).filter(Boolean))].join('、')));
    const choices=el('fieldset','clarification-options');choices.append(el('legend','sr-only',q.title));body.append(choices);
    const d=this.drafts[q.id]||{},inputs=[];
    const choose=(kind,optionId)=>{this.drafts[q.id]={...this.drafts[q.id],kind,option_id:optionId||null};this.persist();inputs.forEach(({radio,label})=>label.classList.toggle('selected',radio.checked));custom.hidden=kind!=='custom';next.disabled=!this.valid(q);};
    const option=(kind,id,labelText,explanation,recommended=false,value='',remaining=[])=>{
      const label=el('label','clarification-option'),radio=el('input');radio.type='radio';radio.name='clarify-'+c.id+'-'+q.id;radio.value=id||kind;
      radio.checked=d.kind===kind&&(kind!=='option'||d.option_id===id);radio.setAttribute('aria-label',labelText);label.classList.toggle('selected',radio.checked);
      const text=el('span','clarification-option-text'),line=el('span','clarification-option-label');line.append(el('strong','',labelText));if(recommended)line.append(el('span','clarification-recommended','推荐'));
      text.append(line);if(value)text.append(el('span','clarification-option-value',value));text.append(el('span','clarification-option-description',explanation));
      if(remaining.length)text.append(el('span','clarification-next-questions','后续会单独询问：'+remaining.join('、')));
      label.append(radio,text);choices.append(label);radio.onchange=()=>choose(kind,id);inputs.push({radio,label});
    };
    q.options.forEach(o=>{const remaining=q.unasked_conditions?.length?[]:(o.remaining_conditions||[]).flatMap(r=>r.conditions);option('option',o.id,o.label,o.explanation,o.id===q.recommended_option_id,o.value,remaining);});
    if(q.unasked_conditions?.length)choices.append(el('p','clarification-next-questions','后续会分别询问：'+q.unasked_conditions.flatMap(r=>r.conditions).join('、')));
    if(q.recommendation_reason)choices.append(el('p','help clarification-reason',(q.recommended_option_id?'推荐理由：':'选项依据：')+q.recommendation_reason));
    option('custom',null,'自定义','只填写本题的决定；其他条件会在后续继续询问。');
    const custom=el('textarea','clarification-custom');custom.rows=3;custom.maxLength=1500;custom.placeholder='填写自己的指标定义、单位或适用工况。';custom.setAttribute('aria-label','自定义条件');custom.value=d.text||'';custom.hidden=d.kind!=='custom';choices.append(custom);
    custom.oninput=()=>{this.drafts[q.id]={...this.drafts[q.id],kind:'custom',option_id:null,text:custom.value};this.persist();next.disabled=!this.valid(q);};
    option('defer',null,'暂不确定','保持这一项为未知，不让系统替你设定条件。');
    const nav=el('div','clarification-actions'),back=el('button','text-button','上一步'),next=el('button','button primary',this.index===questions.length-1?'核对选择':'下一题');
    back.type=next.type='button';back.disabled=this.index===0;next.disabled=!this.valid(q);back.onclick=()=>{this.index--;this.persist();this.question(true);};next.onclick=()=>{if(!this.valid(q))return;this.index++;this.persist();this.question(true);};
    nav.append(back,next);body.append(nav);this.skip(body);if(focus)title.focus({preventScroll:true});
  }
  review(){
    const s=this.session,c=s.clarification,body=this.body;body.append(el('h3','clarification-title','确认这次补充的条件'));
    c.questions.forEach((q,i)=>{const d=this.drafts[q.id],card=el('article','clarification-answer');card.append(el('strong','',q.title));
      const chosen=q.options.find(o=>o.id===d?.option_id),text=d?.kind==='defer'?'暂不确定，保留缺口':d?.kind==='custom'?d.text:chosen?.value||'尚未选择';card.append(el('p','',text));
      if(d?.kind==='option'){const remaining=(chosen?.remaining_conditions||[]).flatMap(r=>r.conditions);if(remaining.length)card.append(el('p','help','仍待明确：'+remaining.join('、')));}
      const change=el('button','text-button','修改这一项');change.onclick=()=>{this.index=i;this.persist();this.question(true);};card.append(change);body.append(card);});
    const last=(c.round_number||1)>=5;
    body.append(el('p','help',last?'这是最后一轮。提交后自动整合条件并进入检索或比对，未确定项保留缺口，不再追问。':'提交本轮保存条件草稿。还有未明确的条件时继续下一轮，总计不超过 5 轮。'));
    for(const [mode,label] of [['continue',last?'确认本轮并开始查新':'保存本轮，继续澄清'],...(!last?[['defer_remaining','其余条件暂不确定，查看总览']]:[])]){
      const submit=el('button',mode==='continue'?'button primary':'text-button',label);submit.disabled=!c.questions.every(q=>this.valid(q));
      submit.onclick=()=>action(submit,async()=>{const answerKey=this.key;const answers=c.questions.map(q=>{const d=this.drafts[q.id];return {question_id:q.id,kind:d.kind,option_id:d.kind==='option'?d.option_id:null,text:d.kind==='custom'?d.text.trim():''};});
        const r=await readerAPI('/novelty/'+enc(s.id),{method:'PUT',body:{expected_revision:s.revision,clarification_id:c.id,clarification_answers:answers,clarification_action:mode}});
        remember(answerKey,{});
        if(this.session?.id!==s.id||this.key!==answerKey)return;
        await this.onChange(r.id);notice(r.clarification.status==='answered'?'已整合条件，继续查新，不再追加问题。':r.clarification.status==='review'?'已保存选择，请核对全部条件。':'本轮已保存，正在准备后续问题。');});body.append(submit);
    }this.skip(body);
  }
  summaries(root,rows){rows.forEach(row=>root.append(el('strong','',row.question),el('p','',row.kind==='defer'?'暂不确定，保留缺口':row.text)));}
  queue(root){const c=this.session.clarification,items=c.remaining_targets||c.targets||[],list=el('details','clarification-queue');
    list.append(el('summary','',`待澄清清单：${items.length} 组条件（每组可能拆成多题）`));items.forEach(t=>list.append(el('p','',`${t.aspect_title}：${t.missing_condition}`)));root.append(list);}
  finalReview(root){const s=this.session,c=s.clarification;root.append(el('h3','','核对全部条件，再开始分析'));
    const start=el('div','clarification-actions');root.append(start,el('p','help','使用已填写的条件开始分析；暂缓项继续保留为缺口。'));
    this.summaries(root,c.all_summaries||[]);const deferred=c.deferred_targets||[];
    if(deferred.length){root.append(el('p','help',`你主动暂缓了 ${deferred.length} 项条件，分析时仍保留这些缺口：`));deferred.forEach(t=>root.append(el('p','help',t.missing_condition)));}
    root.append(el('p','help',s.progress?.matched_papers?`确认后复用现有 ${s.progress.matched_papers} 篇阅读包，保留旧结果，只重新核对受影响的要点。`:'确认后开始检索。尚无证据的判断仍需由文献核实。'));
    const submit=el('button','button primary','确认全部条件并开始查新');submit.onclick=()=>action(submit,async()=>{
      const base='/novelty/'+enc(s.id),latest=await readerAPI(base+'?view=progress');
      if(this.session?.id!==s.id||this.session.clarification?.id!==c.id)return;
      if(latest.revision!==s.revision){await this.onChange(s.id);throw new Error('条件版本已更新，已刷新为最新内容，请核对后开始。');}
      // A paused review still shows its confirmation button. Restore that review
      // before submitting; the server keeps its version and evidence guards.
      if(latest.progress.phase==='cancelled'){await this.onChange(s.id);return;}
      if(latest.progress.phase==='paused'){
        const resumed=await readerAPI(base+`/control/resume?expected_revision=${s.revision}`,{method:'POST'});
        if(resumed.phase!=='awaiting_clarification'){await this.onChange(s.id);throw new Error('任务状态已变化，已刷新当前进度。');}
        if(this.session?.id!==s.id||this.session.clarification?.id!==c.id)return;
      }
      const r=await readerAPI(base,{method:'PUT',body:{expected_revision:s.revision,clarification_id:c.id,clarification_action:'finish'}});await this.onChange(r.id);notice('条件已确认，继续查新。');});start.append(submit);this.skip(root);}
  skip(root){const button=el('button','text-button clarification-skip',this.session.clarification?.all_summaries?.length?'放弃本次补充，保留原结果':'暂不补充，保留原结果');button.type='button';button.onclick=()=>action(button,()=>this.control('skip_clarification'));root.append(button);}
}
