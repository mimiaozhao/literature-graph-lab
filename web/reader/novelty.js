import {$,el,action,notice,enc,link,remember,recalled} from './ui.js';
import {readerAPI} from './api.js';
import {NoveltyGraph} from './novelty-graph.js?v=20261212-audit';
import {NoveltyClarification} from './novelty-clarification.js?v=20261212-audit';
import {renderAssessment} from './novelty-assessment.js?v=20261212-audit';

const coverage={covered:'已覆盖',partial:'部分重合',background:'背景／方法',different:'存在实质差异',insufficient:'证据不足',irrelevant:'不相关'};
const direction={supports:'支持',refutes:'反证',mixed:'结果混合',untested:'尚未检验'};
const kinds={object:'研究对象',structure:'结构',method:'方法',mechanism:'机制',performance:'性能',condition:'条件',joint:'联合主张'};
const lines=value=>value.split('\n').map(x=>x.trim()).filter(Boolean);

const phases={decomposing:'拆解命题',clarifying:'准备澄清',awaiting_clarification:'待确认条件',retrieving:'检索中',collecting:'读取证据',comparing:'比对中',assessing:'正在综合',advising:'整理建议',discovering:'补检中',candidate_screening:'初筛中',downloading:'下载中',paused:'已暂停',cancelled:'已取消',waiting_user:'需处理',completed:'已完成',completed_with_gaps:'已完成，仍有缺口'};
const phaseLabel=phase=>phases[phase]||'已保存';
function activeMessage(s){
  if(s.progress.active)return '正在整理证据，核对完成后将在这里显示结论。';
  return phaseLabel(s.phase)+'。当前尚未形成查新结论。';
}
function errorMessage(message){
  if(/^CODEX_(?:NOT_LOGGED_IN|LOGIN_REQUIRED)/.test(message))return '请在设置中检查模型登录状态，然后继续查新。';
  if(/^CODEX_(?:USAGE_LIMIT|RATE_LIMIT)/.test(message))return '模型额度或请求频率受限。恢复后可从断点继续。';
  if(message.includes('READING_VERSION_CHANGED'))return '原文或阅读版本已变化，请重新核对相关文献。';
  return message;
}
function conditionText(value){
  if(Array.isArray(value))return value.join('；');
  if(value&&typeof value==='object')return Object.entries(value).map(([k,v])=>k+'：'+v).join('；');
  return value||'';
}

export class NoveltyWorkspace {
  constructor({reading,openGraph}){
    this.reading=reading;this.openGraph=openGraph;this.session=null;this.token=0;this.historyVersion=0;this.annotationDrafts=new Map();
    $('view-novelty').innerHTML=`<header class="novelty-heading"><div><h1>命题查新</h1><p class="help">寻找已有研究，核对异同与条件，明确下一步需要验证什么。</p></div><div><label for="novelty-history">查新任务</label><select id="novelty-history"><option value="">新建查新</option></select><button class="text-button" id="novelty-new">新建查新</button></div></header>
    <form id="novelty-form" class="novelty-form"><label for="novelty-proposition">研究命题</label><textarea id="novelty-proposition" rows="3" maxlength="20000" required placeholder="描述研究对象、拟采用的结构或方法，以及预期作用。尚不确定的条件可以留待完善。"></textarea>
    <details><summary>研究范围与时间范围（可选）</summary><div class="novelty-scope"><div><label for="novelty-in">纳入范围 · 每行一项</label><textarea id="novelty-in" rows="2"></textarea></div><div><label for="novelty-out">排除范围 · 每行一项</label><textarea id="novelty-out" rows="2"></textarea></div><div><label for="novelty-from">起始年份</label><input id="novelty-from" type="number" min="1000" max="9999"></div><div><label for="novelty-to">截止年份</label><input id="novelty-to" type="number" min="1000" max="9999"></div></div></details>
    <div class="inline-actions"><button id="novelty-start" class="button primary" type="submit">开始查新</button><span class="help">先明确关键条件，再检索文献。证据不足时按本次预算补检。</span></div></form>
    <section id="novelty-recent" class="novelty-recent" hidden></section>
    <section id="novelty-progress" aria-live="polite"></section><div id="novelty-controls" class="inline-actions"></div>
    <section id="novelty-clarification" aria-label="指标与条件澄清" hidden></section>
    <div id="novelty-result" hidden>
    <section class="novelty-advice"><h2>查新结论</h2><div id="novelty-advice"></div><div id="novelty-gaps"></div></section>
    <h2 id="novelty-relation-title">核对文献与证据</h2>
    <div class="novelty-toolbar"><label>覆盖关系 <select id="novelty-coverage"><option value="">全部相关关系</option></select></label><label>证据方向 <select id="novelty-direction"><option value="">全部方向</option></select></label><label class="checkbox-label"><input type="checkbox" id="novelty-excluded">显示已排除／不相关</label><button id="novelty-fit" class="text-button">适应视野</button><button id="novelty-png" class="text-button">导出图像 PNG</button><button id="novelty-export" class="text-button">导出完整结果</button></div>
    <div class="novelty-relation-picker"><select id="novelty-paper" aria-label="按文献查看证据"></select><span class="help" id="novelty-filter-count" role="status"></span><button class="text-button" id="novelty-filter-clear" type="button">重置筛选</button></div>
    <p class="help">选择文献或点击图中连线查看依据。虚线候选尚待核查原文。</p>
    <div class="novelty-layout"><div id="novelty-canvas" role="region" aria-label="命题要点文献关系图"></div><aside id="novelty-detail" aria-label="查新证据详情"></aside></div>
    <section id="novelty-editor"></section><details><summary>搜索来源、任务与历史记录</summary><div id="novelty-logs"></div></details></div>`;
    this.overview=el('section','novelty-overview');
    this.overview.hidden=true;
    $('novelty-form').before(this.overview);
    this.graph=new NoveltyGraph($('novelty-canvas'),value=>this.select(value));
    this.clarification=new NoveltyClarification($('novelty-clarification'),sid=>{
      if(this.session?.id===sid && !this.loading && !$('view-novelty').hidden)return this.load(sid);
    });
    for(const [key,values] of [['coverage',coverage],['direction',direction]]){
      for(const [value,text] of Object.entries(values))$('novelty-'+key).add(new Option(text,value));
    }
    $('novelty-form').onsubmit=e=>{e.preventDefault();action($('novelty-start'),()=>this.submit());};
    $('novelty-form').oninput=()=>this.rememberForm();
    $('novelty-new').onclick=()=>{
      if(!this.session&&$('novelty-proposition').value){
        if(!confirm('清空当前的本机草稿并新建查新？'))return;
        remember(this.draftKey(null),null);
      }
      this.newSession(true);
    };
    $('novelty-history').onchange=()=>action(null,()=>{
      const sid=$('novelty-history').value;
      return sid?this.load(sid,true,true):this.newSession(true);
    });
    for(const k of ['coverage','direction','excluded'])$('novelty-'+k).onchange=()=>this.draw();
    $('novelty-filter-clear').onclick=()=>{this.clearFilters();this.draw();};
    $('novelty-paper').onchange=e=>this.select(this.paperList.get(e.target.value));
    $('novelty-fit').onclick=()=>this.graph.fit();
    $('novelty-png').onclick=()=>{
      const data=this.graph.png();if(!data)return;
      const a=el('a');a.href=data;a.download='命题查新.png';a.click();
    };
    $('novelty-export').onclick=()=>action($('novelty-export'),async()=>{
      const current=this.session;
      const result=await readerAPI('/novelty/'+enc(current.id)+'/export',{method:'POST'});
      if(!this.current(current))return;
      const root=$('novelty-detail');
      root.replaceChildren(el('h3','','完整结果'));
      for(const f of result.files)root.append(link(f.name,f.url),el('br'));
      root.scrollTop=0;root.scrollIntoView({block:'nearest'});
    });
    this.fill(null);
  }
  current(session){
    return !this.loading&&!$('view-novelty').hidden&&this.session?.id===session?.id&&this.session?.revision===session?.revision;
  }
  leave(){
    ++this.token;++this.historyVersion;
    this.loading=false;
    $('novelty-form').inert=false;
    $('novelty-result').inert=false;
    $('novelty-clarification').inert=false;
    this.clarification.reset();
  }
  async init(){
    const sid=new URLSearchParams(location.search).get('novelty');
    const history=this.history();
    await Promise.all([history,sid?this.load(sid,true):Promise.resolve()]);
  }
  async history(){
    const seq=++this.historyVersion;
    let r;
    try{
      r=await readerAPI('/novelty',{signal:AbortSignal.timeout(15000)});
    }catch(e){
      if(seq!==this.historyVersion)return;
      if(!this.session){
        const retry=el('button','text-button','重试读取查新列表');
        retry.onclick=()=>action(retry,()=>this.history());
        $('novelty-recent').replaceChildren(el('p','help','查新列表暂时不可用。'),retry);
        $('novelty-recent').hidden=false;
      }
      throw e;
    }
    if(seq!==this.historyVersion)return;
    const select=$('novelty-history'),recent=$('novelty-recent');
    select.replaceChildren(new Option('新建查新',''));
    recent.replaceChildren(el('h2','','最近的查新'));
    const rows=[...r.sessions].sort((a,b)=>(b.updated_at||b.created_at||'').localeCompare(a.updated_at||a.created_at||''));
    for(const [index,s] of rows.entries()){
      const date=new Date(s.updated_at||s.created_at);
      const label=phaseLabel(s.phase)+(Number.isFinite(+date)?' · '+date.toLocaleDateString('zh-CN'):'');
      select.add(new Option(s.proposition.slice(0,55)+' · '+label,s.id));
      if(index<5){
        const item=el('button','novelty-recent-item');
        item.type='button';item.append(el('strong','',s.proposition),el('span','help',label));
        item.onclick=()=>action(item,()=>this.load(s.id,true,true));recent.append(item);
      }
    }
    select.value=this.loading||this.session?.id||'';
    recent.hidden=!!this.session||!!this.loading||!rows.length;
  }
  setRoute(sid,push){
    const url=new URL(location.href);
    if(url.searchParams.get('view')!=='novelty')return;
    if(sid)url.searchParams.set('novelty',sid);else url.searchParams.delete('novelty');
    if(url.href!==location.href)history[push?'pushState':'replaceState'](history.state,'',url);
  }
  clearFilters(){
    this.graph.collapsed.clear();
    $('novelty-coverage').value='';$('novelty-direction').value='';$('novelty-excluded').checked=false;
  }
  newSession(push=false){
    this.leave();this.session=null;this.editorKey=null;this.selected=null;
    this.clearFilters();this.fill(null);
    $('novelty-result').hidden=true;
    $('novelty-progress').replaceChildren();$('novelty-controls').replaceChildren();
    $('novelty-history').value='';$('novelty-recent').hidden=$('novelty-recent').childElementCount<2;
    this.setRoute(null,push);
  }
  draftKey(s){return 'novelty:form:'+(s?s.id+':'+s.revision:'new');}
  rememberForm(){remember(this.draftKey(this.session),this.form());}
  fill(s){
    const draft=recalled(this.draftKey(s));
    const values=draft||s||{};
    $('novelty-proposition').value=values.proposition||'';
    $('novelty-in').value=(values.scope_in||[]).join('\n');
    $('novelty-out').value=(values.scope_out||[]).join('\n');
    $('novelty-from').value=values.year_from||'';$('novelty-to').value=values.year_to||'';
    $('novelty-form').querySelector('details').open=!!($('novelty-in').value||$('novelty-out').value||values.year_from||values.year_to);
    $('novelty-start').textContent=s?'保存命题并重新分析':'开始查新';
    this.showForm(!s||!!draft);
  }
  showForm(edit){
    const form=$('novelty-form');
    this.overview.hidden=!this.session;
    form.hidden=!edit;
    this.overview.replaceChildren();
    if(!this.session)return;
    const text=el('h2','',this.session.proposition);
    const toggle=el('button','text-button',edit?'收起编辑':'编辑命题与范围');
    toggle.type='button';
    toggle.setAttribute('aria-expanded',String(edit));
    toggle.setAttribute('aria-controls','novelty-form');
    toggle.onclick=()=>{
      this.showForm(!edit);
      if(!edit)$('novelty-proposition').focus({preventScroll:true});
    };
    this.overview.append(text,toggle);
    if(['completed','completed_with_gaps'].includes(this.session.execution_status)){
      const use=el('button','button secondary','将查新结论用于申报书');
      use.type='button';use.onclick=()=>document.dispatchEvent(new CustomEvent('research-open',
        {detail:{where:'proposals',novelty_id:this.session.id,question:this.session.proposition}}));
      this.overview.append(use);
    }
  }
  form(){
    return {proposition:$('novelty-proposition').value,scope_in:lines($('novelty-in').value),scope_out:lines($('novelty-out').value),
      year_from:$('novelty-from').value?Number($('novelty-from').value):null,year_to:$('novelty-to').value?Number($('novelty-to').value):null};
  }
  async submit(){
    const values=this.form();
    if(!values.proposition.trim())throw Error('请先填写研究命题。');
    if(values.year_from&&values.year_to&&values.year_from>values.year_to)throw Error('起始年份不能晚于截止年份。');
    const s=this.session;
    if(s&&Object.entries(values).every(([k,v])=>JSON.stringify(s[k])===JSON.stringify(v))){
      notice('命题和范围均已保存。可直接查看现有结果，或修改后再分析。');return;
    }
    const key=JSON.stringify(values);
    if(!s&&this.request?.key!==key)this.request={key,id:crypto.randomUUID()};
    const token=++this.token;
    this.submitting=true;
    $('novelty-progress').textContent='正在提交命题…';
    $('novelty-form').inert=true;
    try{
      const body={...values,clarify_first:true,...(s?{expected_revision:s.revision}:{request_id:this.request.id})};
      const result=await readerAPI(s?'/novelty/'+enc(s.id):'/novelty',{method:s?'PUT':'POST',body});
      if(token!==this.token){notice('查新已提交，可从已有任务中查看。');return;}
      await this.load(result.id,true,!s);
      if(this.session?.id===result.id){
        this.request=null;
        remember(this.draftKey(s),null);
      }
      await this.history();
    }catch(error){
      if(token===this.token){
        if(s)this.renderProgress();else $('novelty-progress').replaceChildren();
      }
      throw error;
    }finally{this.submitting=false;if(!this.loading)$('novelty-form').inert=false;}
  }
  async load(sid,fill=false,push=false){
    const token=++this.token;
    const previous=this.session;
    const switching=previous?.id!==sid;
    this.loading=sid;
    if(switching){
      $('novelty-progress').textContent='正在读取查新记录…';
      $('novelty-form').inert=true;$('novelty-result').inert=true;$('novelty-clarification').inert=true;
      $('novelty-controls').replaceChildren();
    }
    const controller=new AbortController(),timeout=setTimeout(()=>controller.abort(),30000);
    try{
      const s=await readerAPI('/novelty/'+enc(sid),{signal:controller.signal});
      if(token!==this.token||$('view-novelty').hidden)return;
      if(s.id!==sid||!s.graph)throw Error('查新数据不完整，请重新读取。');
      if(switching){this.clearFilters();this.selected=null;}
      this.session=s;
      if(fill||switching)this.fill(s);
      else if(previous.revision!==s.revision&&recalled(this.draftKey(previous)))this.rememberForm();
      this.setRoute(sid,push);
      $('novelty-history').value=sid;$('novelty-recent').hidden=true;
      this.render();
      if(previous&&previous.id===sid&&previous.phase!==s.phase&&!s.progress.active)this.history().catch(()=>{});
    }catch(error){
      if(token!==this.token)return;
      if(switching){
        $('novelty-history').value=previous?.id||'';
        if(previous){this.session=previous;this.render();this.setRoute(previous.id,false);}
        else{
          const retry=el('button','text-button','重试读取');
          retry.onclick=()=>action(retry,()=>this.load(sid,true,push));
          $('novelty-progress').replaceChildren(el('span','warning-box','暂时无法读取查新记录。'),retry);
          $('novelty-recent').hidden=$('novelty-recent').childElementCount<2;
        }
      }
      throw error;
    }finally{
      clearTimeout(timeout);
      if(token===this.token){
        this.loading=false;$('novelty-form').inert=false;$('novelty-result').inert=false;$('novelty-clarification').inert=false;
      }
    }
  }
  async poll(){
    const session=this.session,token=this.token;
    if(!session||this.polling||this.submitting||this.mutating||!this.current(session))return;
    this.polling=true;
    try{
      const r=await readerAPI('/novelty/'+enc(session.id)+'?view=progress',{signal:AbortSignal.timeout(14000)});
      if(token!==this.token||!this.current(session))return;
      if(r.updated_at!==session.updated_at||r.revision!==session.revision)await this.load(session.id);
      else this.renderProgress(r.progress);
    }catch(e){if(token===this.token&&this.current(session))throw e;}
    finally{this.polling=false;}
  }
  async update(session,path,body,method='POST'){
    if(this.mutating||this.submitting||!this.current(session))return;
    const token=++this.token;this.mutating=true;
    try{
      await readerAPI('/novelty/'+enc(session.id)+path,{method,body});
      if(token!==this.token)return;
      await this.load(session.id);
    }catch(error){
      if(token===this.token&&/STALE_NOVELTY/.test(error.message)){
        await this.load(session.id);
        throw Error('该任务已更新，请核对当前版本后再提交。');
      }
      const reason={
        PROPOSITION_QUOTE_MISMATCH:'对应命题原句必须在当前命题中逐字出现。',
        JOINT_ASPECT_NEEDS_COMPONENTS:'联合主张需要至少两个不同的关联要点。',
        CYCLIC_ASPECT_DEPENDENCY:'关联要点之间存在循环，请检查联合主张。',
        SEARCHABLE_ASPECT_NEEDS_QUOTE_AND_QUERY:'参与检索的要点需要填写命题原句和检索表达。',
        VERIFIED_COMPARABLE_EVIDENCE_REQUIRED:'当前关系缺少可比的原文证据，无法改为已覆盖。',
        DIRECTION_EVIDENCE_REQUIRED:'当前关系缺少原文证据，请选择尚未检验。',
        JOINT_EVIDENCE_REQUIRED:'同一研究尚未给出联合条件证据，无法改为已覆盖。'
      }[error.message.split(':')[0]];
      throw reason?Error(reason):error;
    }finally{this.mutating=false;}
  }
  async control(name){
    if(name==='cancel'&&!confirm('取消本次查新？已保存的结果和处理进度会保留。'))return;
    const s=this.session;
    await this.update(s,'/control/'+name+'?expected_revision='+s.revision);
  }
  renderProgress(p=this.session.progress){const root=$('novelty-progress');root.replaceChildren();const line=el('div','loading-text');if(p.active)line.append(el('span','spinner'));line.append(el('strong','',p.message));root.append(line,
    el('p','help',`召回 ${p.matched_papers} 篇 · 已读取 ${p.collected_papers} 篇 · 已比对 ${p.compared_pairs} 项关系 · 补检 ${p.round}/${p.max_rounds} 轮 · 领取下载或处理名额 ${p.new_papers} 篇`));if(p.error)root.append(el('p','warning-box',errorMessage(p.error)));}
  render(){const s=this.session;if(s.phase==='cancelled'||(s.phase==='paused'&&s.clarification?.status==='pending'))this.clarification.reset();
    else this.clarification.render(s);
    $('novelty-result').hidden=!s.decomposition;
    this.renderProgress();const controls=$('novelty-controls');controls.replaceChildren();
    const button=(label,fn)=>{const b=el('button','button secondary',label);b.onclick=()=>action(b,fn);controls.append(b);};
    if(s.progress.active){button('暂停',()=>this.control('pause'));button('取消',()=>this.control('cancel'));}
    if(['paused','waiting_user','awaiting_clarification'].includes(s.phase))button('取消',()=>this.control('cancel'));
    if(['paused','cancelled','waiting_user'].includes(s.phase))button(s.phase==='cancelled'?'恢复已取消任务':'继续',()=>this.control('resume'));
    if(['completed','completed_with_gaps'].includes(s.phase)&&s.can_enrich)button('继续补检一轮',()=>this.control('enrich'));
    if(['completed','completed_with_gaps'].includes(s.phase))button(s.assessment?'更新查新结论':'生成具体查新结论',()=>this.control('refresh_assessment'));
    if(s.phase==='waiting_user'&&s.decomposition&&s.clarification?.status!=='generating')button('用已有材料整理结果',()=>this.control('use_available'));
    if(!s.decomposition){
      $('novelty-editor').replaceChildren();this.editorKey=null;
      return;
    }
    const jump=el('button','text-button','查看文献与依据 ↓');
    jump.onclick=()=>$('novelty-relation-title').scrollIntoView({block:'start'});
    controls.append(jump);
    if(s.assessment){
      const answer=el('button','text-button','查看查新结论 ↓');
      answer.onclick=()=>$('novelty-advice').scrollIntoView({block:'start'});
      controls.append(answer);
    }
    const advice=$('novelty-advice');advice.replaceChildren();if(s.advice?.items?.length)s.advice.items.forEach(item=>{const b=el('button','novelty-advice-link',item.text);b.title='查看对应要点与证据';b.onclick=()=>this.inspectAspect(item.aspect_id);advice.append(b,document.createTextNode(' '));});else advice.textContent=activeMessage(s);
    if(s.assessment)renderAssessment(advice,s.assessment,async ids=>{const data=await readerAPI('/novelty/'+enc(s.id)+'?view=materials');if(this.current(s))this.reading.evidenceDialog(data.evidence.filter(e=>ids.includes(e.id)),'查新结论的原文依据');});
    const gaps=$('novelty-gaps');gaps.replaceChildren(el('p','help',s.coverage.scope_note));
    const nodes=new Map((s.decomposition?.aspects||[]).map(a=>[a.id,a]));
    s.coverage.aspects.forEach(c=>{{const b=el('button','text-button',(nodes.get(c.aspect_id)?.title||c.aspect_id)+'：'+({covered:'已有对应证据',partial:'部分证据',missing:'缺少证据'}[c.status])+(c.input_missing.length?'；未指定 '+c.input_missing.join('、'):''));b.onclick=()=>this.inspectAspect(c.aspect_id);gaps.append(b);}});
    if(s.coverage.single_study_reading_ids.length)gaps.append(el('p','help','存在单篇研究覆盖全部可检索要点；具体支持或反证方向需逐项查看。'));
    if(s.coverage.distributed_only)gaps.append(el('p','warning-box','当前由多篇论文分别覆盖要点，不能合并为单篇已经验证完整命题。'));
    if(s.assessment){const original=el('details');original.append(el('summary','','查看逐项比对记录与原始缺口标记'),
      el('p','help','已填条件的采用方式见上方综合结论；这里保留逐项比对时的记录。'),...gaps.childNodes);gaps.replaceChildren(original);}
    $('novelty-editor').hidden=s.phase==='cancelled';
    this.draw();this.renderEditor();this.renderLogs();
  }
  inspectAspect(id){
    const node=this.session.graph.nodes.find(n=>n.kind==='aspect'&&n.aspect_id===id);
    if(node)this.select(node,true);
  }
  draw(){
    if(!this.session?.graph)return;
    this.graph.render(this.session.graph,{coverage:$('novelty-coverage').value,direction:$('novelty-direction').value,
      showExcluded:$('novelty-excluded').checked});
    const {nodes,edges}=this.graph.visible;
    this.paperList=new Map(nodes.filter(n=>n.kind==='paper').map(n=>[n.id,n]));
    const options=$('novelty-paper');
    options.replaceChildren(new Option('按文献查看证据',''));
    for(const p of this.paperList.values())options.add(new Option(p.label,p.id));
    options.disabled=!this.paperList.size;
    const compared=edges.filter(e=>e.kind==='comparison');
    this.visibleComparisons=new Set(compared.map(e=>e.comparison_id));
    $('novelty-filter-count').textContent='当前显示 '+this.paperList.size+' 篇文献，'+compared.length+' 项已比对关系';
    $('novelty-fit').disabled=$('novelty-png').disabled=!this.graph.cy;
    const selected=this.selected&&[...nodes,...edges].find(n=>n.id===this.selected.id);
    this.select(selected,false);
  }
  select(node,reveal=true){
    this.selected=node;
    const s=this.session,root=$('novelty-detail');
    const previousScroll=root.scrollTop;
    root.replaceChildren();
    $('novelty-paper').value=node?.kind==='paper'?node.id:'';
    if(!node){
      root.append(el('p','help',this.paperList.size?'选择文献、要点或连线，查看比对内容和原文。':'当前筛选下没有文献，可调整筛选或展开已折叠的要点。'));
      return;
    }
    if(reveal)root.scrollIntoView({block:'nearest'});
    if(node.kind==='proposition'){root.append(el('h2','','原始命题'),el('p','',s.proposition));return;}
    const aspects=s.decomposition?.aspects||[];const a=aspects.find(a=>a.id===node.aspect_id);
    if(a){root.append(el('h2','',a.title),el('p','',a.description),el('p','help','命题原句：'+(a.source_quote||'未指定')),
      el('p','help','适用条件：'+(a.conditions.join('；')||'未指定')),el('p','help','待补充：'+(s.coverage.aspects.find(x=>x.aspect_id===a.id)?.input_missing.join('；')||'当前未列出')));
      const collapse=el('button','text-button',this.graph.collapsed.has(node.id)?'展开本要点文献':'折叠本要点文献');collapse.onclick=()=>{this.graph.collapse(node.id);this.draw();};root.append(collapse);
      const item=s.advice?.items?.find(x=>x.aspect_id===a.id);if(item)root.append(el('p','',item.issue),el('p','',item.suggestion),el('p','help','验证建议：'+item.verification));}
    if(node.kind==='paper'){root.append(el('h2','',node.fullLabel||node.label),el('p','help',node.verified?'已核验阅读版本':'候选材料，尚未完成原文核查'));
      if(node.reading_id){const b=el('button','button secondary','阅读原文');b.onclick=()=>action(b,()=>this.reading.openID(node.reading_id));root.append(b);}
      const graph=el('button','text-button','打开文献引用图');graph.onclick=()=>action(graph,()=>this.openGraph(node.paper_id));root.append(graph);
      const excluded=!!node.excluded;
      const toggle=el('button','text-button',excluded?'恢复本候选':'排除本候选');
      toggle.onclick=()=>action(toggle,()=>this.update(s,'/annotations',{
        expected_revision:s.revision,paper_id:node.paper_id,excluded:!excluded,note:s.paper_annotations?.[node.paper_id]?.note||''
      },'PUT'));if(s.phase!=='cancelled')root.append(toggle);
    }
    const rows=s.comparisons.filter(c=>this.visibleComparisons.has(c.id)).filter(c=>node.comparison_id?c.id===node.comparison_id:a?c.aspect_id===a.id:node.kind==='paper'?s.graph.edges.some(e=>e.comparison_id===c.id&&e.target===node.id):false);
    if(node.kind==='candidate')root.append(el('p','warning-box',node.provenance==='local_retrieval'?'本地检索已命中此文献，异同比对尚未完成。':'此关系仅来自题名／摘要初筛，不能作为已核实的查新证据。'));
    rows.forEach(c=>{const box=el('article','novelty-comparison'),p=s.graph.nodes.find(p=>p.reading_id===c.reading_id);box.append(el('h3','',p?.label||c.reading_id),el('p','help',coverage[c.coverage]+' · '+direction[c.direction]+(c.human_annotation?' · 含人工修正':' · 模型比对')),el('p','','相同：'+c.similarities),el('p','','不同：'+c.differences),el('p','','支持：'+c.supports),el('p','help','不能支持：'+c.cannot_support));
      const proof=el('button','text-button','核对知识卡与原文');proof.disabled=!c.evidence_ids.length;proof.onclick=()=>action(proof,async()=>{const data=await readerAPI('/novelty/'+enc(s.id)+'?view=materials&comparison_id='+enc(c.id));if(!this.current(s)||this.selected?.id!==node.id)return;this.reading.evidenceDialog(data.evidence,'查新关系的知识卡与原文依据');const cards=el('section');(data.cards[c.reading_id]||[]).forEach(card=>cards.append(el('h3','',card.title||'知识卡'),el('p','',card.claim||card.review_summary||''),el('p','help',({author_report:'作者报告',author_hypothesis:'作者假设',system_synthesis:'系统综合',system_inference:'系统推断'}[card.origin]||'')+' · '+conditionText(card.conditions))));$('evidence-dialog-content').prepend(cards);});box.append(proof);
      if(s.phase!=='cancelled')box.append(this.annotation(s,c));root.append(box);
    });
    if(!rows.length&&['paper','aspect'].includes(node.kind)){
      root.append(el('p','help','当前筛选下没有对应的原文关系。可调整筛选或在搜索记录中查看候选和处理进度。'));
    }
    root.scrollTop=reveal?0:previousScroll;
  }
  annotation(s,c){
    const key=[s.id,s.revision,c.id].join(':');
    const previous=this.annotationDrafts.get(key);
    const draft=previous||{coverage:c.coverage,direction:c.direction,note:c.human_annotation?.note||'',
      excluded:c.human_annotation?.excluded??false};
    const details=el('details');
    details.append(el('summary','','人工核对与备注'));
    details.open=!!previous;
    const preserve=()=>this.annotationDrafts.set(key,draft);
    for(const [k,values] of [['coverage',coverage],['direction',direction]]){
      const select=el('select');
      for(const [v,t] of Object.entries(values))select.add(new Option(t,v));
      select.value=draft[k];
      select.setAttribute('aria-label',k==='coverage'?'人工覆盖关系':'人工证据方向');
      select.onchange=()=>{draft[k]=select.value;preserve();};
      details.append(select);
    }
    const note=el('textarea');
    note.rows=2;note.maxLength=8000;note.placeholder='核对说明';note.value=draft.note;
    note.setAttribute('aria-label','人工核对说明');
    note.oninput=()=>{draft.note=note.value;preserve();};
    const exclude=el('input');exclude.type='checkbox';exclude.checked=draft.excluded;
    exclude.onchange=()=>{draft.excluded=exclude.checked;preserve();};
    const label=el('label','checkbox-label','排除此关系');label.prepend(exclude);
    const save=el('button','button secondary','保存人工核对');
    save.onclick=()=>action(save,async()=>{
      await this.update(s,'/annotations',{expected_revision:s.revision,comparison_id:c.id,...draft},'PUT');
      if(this.session?.id===s.id&&this.session.revision!==s.revision)this.annotationDrafts.delete(key);
    });
    details.append(note,label,save);return details;
  }
  renderEditor(){const s=this.session;if(!s.decomposition)return;const key=s.id+':'+s.revision;const holder=$('novelty-editor');
    if(this.editorKey===key){if(!holder.contains(this.editor))holder.replaceChildren(this.editor);return;}
    this.editorKey=key;const values=structuredClone(s.decomposition.aspects),root=el('details');root.append(el('summary','','修改命题要点与检索表达'));
    values.forEach(a=>{const row=el('fieldset','novelty-aspect-editor');row.append(el('legend','',a.title));
      for(const [field,label,array] of [['title','要点名称'],['description','要核对的问题'],['source_quote','对应命题原句'],['conditions','已指定条件 · 每行一项',true],['unspecified_conditions','尚未指定的条件 · 每行一项',true],['queries_zh','中文检索表达 · 最多两行',true],['queries_en','英文检索表达 · 最多两行',true]]){const text=el('textarea');text.rows=field==='description'?2:1;text.value=array?a[field].join('\n'):a[field];text.setAttribute('aria-label',label+' '+a.id);text.oninput=()=>a[field]=array?lines(text.value):text.value;row.append(el('label','',label),text);}
      const select=el('select');
      for(const [v,t] of Object.entries(kinds))select.add(new Option(t,v));
      select.value=a.kind;
      select.onchange=()=>{a.kind=select.value;components.hidden=a.kind!=='joint';};
      select.setAttribute('aria-label','要点类别 '+a.id);row.append(select);
      const check=el('input');check.type='checkbox';check.checked=a.searchable;check.onchange=()=>a.searchable=check.checked;const label=el('label','checkbox-label','作为检索要点');label.prepend(check);row.append(label);
      const components=el('div');
      components.hidden=a.kind!=='joint';components.append(el('p','help','联合主张关联的要点'));
      for(const other of values.filter(x=>x.id!==a.id)){
        const box=el('input');box.type='checkbox';box.checked=a.components.includes(other.id);
        box.onchange=()=>a.components=box.checked?[...new Set([...a.components,other.id])]:a.components.filter(x=>x!==other.id);
        const label=el('label','checkbox-label',other.title);label.prepend(box);components.append(label);
      }
      row.append(components);root.append(row);
    });
    const save=el('button','button secondary','保存要点并更新分析');
    save.onclick=()=>action(save,async()=>{
      const aspects=values.map(a=>({...a,components:a.kind==='joint'?a.components:[]}));
      for(const a of aspects){
        if(!a.title.trim()||!a.description.trim())throw Error('要点名称和要核对的问题均为必填。');
        if(a.queries_en.length>2||a.queries_zh.length>2)throw Error('每个要点的中文、英文检索表达各最多两条。');
      }
      await this.update(s,'',{expected_revision:s.revision,aspects},'PUT');
    });
    root.append(save);this.editor=root;holder.replaceChildren(root);
  }
  renderLogs(){const s=this.session,root=$('novelty-logs');root.replaceChildren();root.append(el('p','help',`本次配置：首批 ${s.options.local_limit} 篇，每批 ${s.options.batch_size} 篇；新文献每轮 ${s.options.max_downloads} 篇，当前最多 ${s.max_rounds} 轮。`));
    s.source_log.forEach(log=>root.append(el('p','help',({local:'本地知识卡',graph:'引用关系',topic:'联网主题'}[log.kind]||log.kind)+' · '+(log.query||(log.queries||[]).join('；')||log.seed||'')+' · '+(log.status||'已检索'))));
    s.warnings.forEach(w=>root.append(el('p','warning-box',typeof w==='string'?w:w.reason)));
    s.candidate_history.forEach(h=>{const d=el('details');d.append(el('summary','',`第 ${h.round} 轮 ${h.source==='graph'?'引用扩展':'主题检索'} · ${h.candidates.length} 篇候选`));h.candidates.forEach(p=>{const verdict=h.decisions.find(x=>x.paper_id===p.paper_id);d.append(el('h4','',p.translated_title||p.title),el('p','help',p.title),el('p','',p.translated_abstract||p.abstract||'摘要缺失，待核查'),el('p','help',verdict?.reason||'尚未初筛'));});root.append(d);});
    for(const bid of s.batch_ids){
      const b=el('button','text-button','查看处理任务 '+bid.slice(-8));
      const status=el('div','novelty-batch-status');
      b.onclick=()=>action(b,async()=>{
        const batch=await readerAPI('/batches/'+enc(bid));
        if(!this.current(s))return;
        status.replaceChildren(el('p','',batch.error||'本批共 '+batch.paper_ids.length+' 篇文献。'));
        for(const row of batch.items||[]){
          const state=({pending:'处理中',completed:'已处理',failed:'处理失败'})[row.status]||row.status;
          status.append(el('p','',[row.paper_id,state,row.error].filter(Boolean).join(' · ')));
        }
      });
      root.append(b,status);
    }
    s.history.forEach(h=>root.append(el('p','help','历史版本 '+h.revision+' · '+h.proposition)));
  }
}
