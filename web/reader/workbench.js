import {readerAPI} from './api.js';
import {el,action,enc,notice,list,remember,recalled} from './ui.js';
import {go,post,control,choice,box,dialog,button,uid} from './research_tools.js?v=20261218';
import {basket} from './reading_tools.js?v=20261218';

const stages={collect:'选文核对',collecting:'整理资料',terms:'提取检索词',retrieve:'检索',hydrate:'定位原文',discover:'归纳方向',
  round_review:'核对本轮结果',round_strategy_review:'确认下一轮策略',partial:'部分完成',strategy_review:'确认检索策略',
  claim_prepare:'准备核对原文',claim_check:'逐句核对',claim_language:'检查文稿措辞',edit_audit:'核对本次修改',
  interpret:'复核证据',outline:'拟定目录',outline_review:'确认目录',chapter:'准备章节',chapter_plan:'章节论证',notes:'整理引文',
  write:'写作',compress:'篇幅调整',audit:'原文审核',coherence:'跨章核查',language:'语言审查',delivered:'已交付',
  evidence:'收集证据',sections:'按栏写作',section_audit:'栏目审核',map:'梳理目标',framework_review:'框架确认',
  whole_audit:'全文核查',final_check:'交付检查',complete:'完成',completed:'完成',discovery:'外部候选',waiting_sources:'等待数据源',
  paused:'暂停',cancelled:'取消',downloading:'下载',screening:'筛选',decompose:'拆解问题',assess:'证据核对',answer:'整理回答'};
const states={running:'执行中',queued:'排队',awaiting_confirmation:'待确认',waiting_user:'待处理',failed:'失败',
              paused:'暂停',partial:'部分完成',draft:'草稿',cancelled:'已取消',completed:'已完成',completed_with_gaps:'已完成，有缺口',idle:'空闲'};
const labels={dualrag_review:'综述',reader_grant_proposals:'申报书',reader_evidence_traces:'追查',reader_novelty:'查新',reader_expansions:'扩充'};
const views={dualrag_review:'review',reader_grant_proposals:'proposals',reader_evidence_traces:'trace',reader_novelty:'novelty',reader_expansions:'expansion'};
const time=v=>v?new Date(v).toLocaleString('zh-CN'):'';

export function taskDialog(navigate){
  const {d,body}=dialog('任务与异常处理');
  const section=choice('任务状态',[['active','进行中'],['decision','待我确认'],['action','需要处理'],['archive','已结束'],['','所有任务']]);
  const type=choice('任务类型',[['','全部类型']]),day=el('input');day.type='date';day.setAttribute('aria-label','更新日期');
  const bar=el('div','ux-toolbar'),listBox=el('section','ux-stack'),summary=el('p','ux-muted'),selection=new Set();
  const retry=button('继续所选',()=>perform(items.filter(t=>selection.has(t.id)),'resume'),'button primary');
  let items=[],pending=false,first=true,epoch=0;
  function sync(){
    retry.disabled=!selection.size;retry.textContent='继续所选（'+selection.size+'）';
  }
  function show(){
    listBox.replaceChildren();
    const subset=items.filter(t=>(!section.value||section.value===t.category)&&(!type.value||type.value===t.kind)&&
      (!day.value||new Date(t.updated_at).toLocaleDateString('sv-SE')===day.value));
    const active=items.filter(t=>t.category==='active').length,needs=items.filter(t=>t.category==='action').length;
    summary.textContent='进行中 '+active+' 项 · 待我确认 '+items.filter(t=>t.category==='decision').length+' 项 · 需要处理 '+needs+' 项 · 当前显示 '+subset.length+' 项';
    if(!subset.length)listBox.append(el('p','quiet-empty','这里暂时没有任务。'));
    for(const t of subset){
      const row=el('article','ux-item'),line=el('div','ux-toolbar');
      if(t.operations.includes('resume')){
        const b=el('input');b.type='checkbox';b.checked=selection.has(t.id);b.setAttribute('aria-label','选择 '+t.title);
        b.onchange=()=>{b.checked?selection.add(t.id):selection.delete(t.id);sync();};line.append(b);
      }
      line.append(el('strong','',t.task_label||t.label),el('span','tag',states[t.status]||t.status));
      if(t.stage)line.append(el('span','ux-muted',stages[t.stage]||t.stage));
      line.append(el('small','ux-muted',time(t.updated_at)));row.append(line,el('p','',t.title));
      const progress=[];
      if(t.chapter!=null)progress.push('章节 '+(t.chapter+1));
      if(t.batch_index!=null)progress.push('本阶段已完成 '+t.batch_index+' 批');
      if(t.total)progress.push('已完成 '+(t.completed||0)+' / '+t.total);
      if(t.due&&t.due*1000>Date.now())progress.push('下次尝试 '+time(t.due*1000));
      if(t.failed_count)progress.push('失败 '+t.failed_count+' 篇');
      if(progress.length&&(t.category==='active'||t.name==='batch'))row.append(el('small','ux-muted',progress.join(' · ')));
      if(t.diagnosis||t.advice)row.append(el('p','ux-error',[t.diagnosis,t.advice].filter(Boolean).join('。')));
      if(t.error){const details=box('技术详情');details.append(el('p','',t.error));row.append(details);}
      const actions=el('div','ux-toolbar');
      actions.append(button(t.name==='batch'?'查看逐篇进度':t.category==='decision'?'去确认':'打开工作区',()=>{
        d.close();if(t.name==='suggestions')go('contexts',{id:t.context_id});else navigate(t.view,{push:true,taskID:t.id});
      }));
      for(const op of t.operations)actions.append(button(({pause:'暂停',resume:'继续',cancel:'取消任务'})[op],()=>perform([t],op),'text-button'));
      row.append(actions);listBox.append(row);
    }
    sync();
  }
  async function reload(){
    if(pending||!d.open)return;
    const ticket=++epoch;pending=true;
    try{
      const data=await readerAPI('/diagnostics');
      if(!d.open||ticket!==epoch)return;
      items=data.items;
      if(first){
        if(!items.some(t=>t.category==='active'))section.value=items.some(t=>t.category==='decision')?'decision':items.some(t=>t.category==='action')?'action':'archive';
        first=false;
      }
      for(const t of items)if(![...type.options].some(o=>o.value===t.kind))type.add(new Option(t.label,t.kind));
      for(const id of selection)if(!items.some(t=>t.id===id&&t.operations.includes('resume')))selection.delete(id);
      show();
    }catch(e){summary.textContent=e.message;}
    finally{pending=false;}
  }
  async function perform(tasks,op){
    if(!tasks.length)return;
    if(op==='cancel'&&!confirm('确定取消任务？已完成的部分会保留。'))return;
    const response=await post('/diagnostics/control',{request_id:uid(),action:op,tasks:tasks.map(t=>({id:t.id,kind:t.kind,expected_revision:t.revision}))});
    const failed=response.results.filter(r=>!r.ok);
    selection.clear();await reload();
    if(failed.length)summary.textContent+=' · '+failed[0].error;
  }
  for(const field of [type,section,day])field.onchange=()=>{selection.clear();show();};
  bar.append(section,type,day,button('刷新',reload),retry);body.append(bar,summary,listBox);reload();
  const timer=setInterval(()=>{if(!document.hidden&&section.value==='active'&&!listBox.querySelector('details[open]'))reload();},4500);
  d.addEventListener('close',()=>clearInterval(timer));
}

export async function contextDialog(id){
  const {d,body}=dialog('研究记录与证据集合');
  const top=el('div','ux-toolbar'),host=el('div','ux-stack');
  top.append(button('查看证据清单',basket),button('新建研究记录',async()=>{
    const q=prompt('填写你想持续追踪的研究问题');if(!q?.trim())return;
    const created=await post('/research-contexts',{question:q.trim(),request_id:uid()});d.close();go('contexts',{id:created.id});
  }));body.append(top,host);
  const data=await readerAPI('/research-contexts'),sets=await readerAPI('/evidence-sets');
  if(!d.open)return;
  const listBox=el('div','ux-stack'),find=el('input');find.type='search';find.placeholder='按研究问题或集合名称查找';
  host.append(find,el('p','ux-muted','新写作任务会自动保存研究记录，日常阅读无需先建项目。'),listBox);
  const route=(where,params)=>{d.close();go(where,params);};
  const actions=params=>{
    const tool=el('div','ux-toolbar');
    for(const [v,name] of [['trace','深度追查'],['review','写综述'],['proposals','写申报书']])tool.append(button(name,()=>route(v,params)));
    return tool;
  };
  const draw=()=>{
    listBox.replaceChildren();
    const q=find.value.trim().toLowerCase();
    const contexts=data.items.filter(c=>c.question.toLowerCase().includes(q));
    if(!contexts.length&&!sets.items.length)listBox.append(el('p','quiet-empty','暂无记录，可以先从阅读页收藏一条原文。'));
    for(const c of contexts){
      const b=box(c.question,c.id===id);
      b.append(el('p','ux-muted',time(c.updated_at)+' · 已关联 '+list(c.links).length+' 个任务'),actions({context_id:c.id,question:c.question}));
      const links=el('div','ux-toolbar');b.append(links);
      for(const item of list(c.links))links.append(button('打开'+labels[item.kind],()=>route(views[item.kind],{taskID:item.id}),'text-button'));
      const load=async()=>{
        if(b.dataset.loaded||!b.open)return;
        b.dataset.loaded='1';
        try{
          const {coverageSummary,discoveryPanel}=await import('./research_tools.js?v=20261218');
          b.append(discoveryPanel(c.id));
          const res=await readerAPI('/research-contexts/'+enc(c.id)+'/coverage');
          for(const r of res.items){
            const scope=box(labels[r.kind]+'方向覆盖'+(r.stale?'（历史地图）':''));
            scope.append(coverageSummary(r.coverage));b.append(scope);
          }
        }catch(e){b.dataset.loaded='';b.append(el('p','ux-error',e.message));}
      };
      b.ontoggle=load;listBox.append(b);if(b.open)load();
    }
    for(const s of sets.items.filter(s=>s.title.toLowerCase().includes(q))){
      const b=box('证据集合 · '+s.title+'（'+s.items.length+'）');b.append(actions({set_id:s.id}));
      b.addEventListener('toggle',()=>{
        if(!b.open||b.dataset.loaded)return;b.dataset.loaded='1';
        for(const x of s.items){
          const row=el('article','ux-item');
          row.append(button(x.title+(x.page?' · 第 '+x.page+' 页':''),()=>route('reading',{entry:x}),'text-button'));
          if(x.quote)row.append(el('blockquote','',x.quote));b.append(row);
        }
      });
      listBox.append(b);
    }
  };
  find.oninput=draw;draw();
}

export function languageSettings(){
  const root=box('写作语言与审查规则');
  root.id='ux-language';root.classList.add('page-card');
  const body=el('div','ux-stack');root.append(body);
  let loaded=false;
  const load=async()=>{
    if(loaded||!root.open)return;loaded=true;
    try{
      const response=await readerAPI('/language-rules'),saved=recalled('language-draft');
      const rules=saved?.revision===response.revision?saved.rules:response.rules;
      const status=el('p','ux-muted','本页独立保存。新任务使用当前版本，历史稿保留原有依据。');
      const fields=el('div','ux-fields'),mode=choice('修订权限',[['auto','局部修订，保留对照'],['suggest','只建议，作者确认'],['report','只审查，不生成改写']],rules.mode);
      const strictness=choice('审查强度',[['standard','标准'],['light','精简'],['strict','严格']],rules.strictness);
      fields.append(control('修订权限',mode),control('审查强度',strictness));
      const ext=el('input');ext.type='checkbox';ext.checked=rules.external;
      const label=el('label','ux-check');label.append(ext,document.createTextNode('允许新任务使用脱敏技术词补检外部候选'));
      body.replaceChildren(status,fields,label);
      const controls={};
      const lines=id=>[...new Set(controls[id].value.split('\n').map(x=>x.trim()).filter(Boolean))];
      for(const [id,name] of [['terms','受保护术语'],['restricted','限制表达'],['allow','允许表达']]){
        const text=el('textarea');text.value=rules[id].join('\n');text.rows=4;text.placeholder='每行一条';
        controls[id]=text;body.append(control(name,text));
      }
      for(const [id,name] of Object.entries({review:'综述',science:'自然科学基金',engineering:'重点工程',general:'通用项目',english:'英文写作'})){
        const t=el('textarea');t.value=rules.styles[id];t.rows=3;t.maxLength=1800;controls[id]=t;
        body.append(control(name+'语言规范',t));
      }
      const value=()=>({external:ext.checked,mode:mode.value,strictness:strictness.value,
        terms:lines('terms'),restricted:lines('restricted'),allow:lines('allow'),
        styles:Object.fromEntries(Object.keys(rules.styles).map(k=>[k,controls[k].value]))});
      const persist=()=>{remember('language-draft',{revision:response.revision,rules:value()});status.textContent='修改已暂存，请保存语言规则。';};
      body.oninput=persist;
      const sample=box('从优秀样稿提取表达习惯'),text=el('textarea'),out=el('p','ux-muted');text.rows=5;
      text.placeholder='粘贴你认可的段落，仅在本机统计句长和反复出现的缩写，不保存样稿原文。';
      sample.append(text,button('分析样稿',async()=>{
        const data=await post('/language-rules/sample',{text:text.value});
        out.textContent=data.paragraphs+' 段，'+data.sentences+' 句，平均每句 '+data.average+' 字。';
        for(const t of data.terms)out.append(button('加入 '+t,()=>{controls.terms.value+='\n'+t;persist();},'ux-chip'));
      }),out);
      const terms=box('从知识卡选择术语'),q=el('input'),listBox=el('div','ux-scroll');
      q.placeholder='输入术语或缩写的一部分';
      terms.append(q,button('查看候选',async()=>{
        const result=await readerAPI('/language-rules/terms?q='+enc(q.value));listBox.replaceChildren();
        for(const row of result.terms){
          const line=el('div','ux-toolbar');
          line.append(button('＋ '+row.term,()=>{controls.terms.value+='\n'+row.term;persist();},'ux-chip'),
            button(row.count+' 篇 · 核对来源',()=>go('reading',{entry:row}),'text-button'));listBox.append(line);
        }
        if(!result.terms.length)listBox.textContent='没有该词的知识卡标题。';
      }),listBox);
      const system=box('查看本版核心写作要求');
      for(const text of Object.values(response.active))system.append(el('p','ux-muted',text));
      body.append(terms,sample,system,button('保存语言规则',async()=>{
        try{
          const next=await readerAPI('/language-rules',{method:'PUT',body:{expected_revision:response.revision,rules:value()}});
          remember('language-draft',null);loaded=false;await load();notice('已保存语言规则 · 版本 '+next.revision);
        }catch(e){status.textContent=e.message+'。已保留本页修改。';status.scrollIntoView();throw e;}
      },'button primary'));
    }catch(e){loaded=false;body.replaceChildren(el('p','ux-error',e.message),button('重试',load));}
  };
  root.ontoggle=load;return root;
}
