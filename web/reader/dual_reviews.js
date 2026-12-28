import {readerAPI} from './api.js';
import {planView,go} from './research_tools.js?v=20261218';
import {writingPanel} from './writing_tools.js?v=20261218';
import {el,action,enc,link,list,loading,notice,recalled,remember} from './ui.js';
import {button,citationIndex,dateLabel,downloadReview,endpoint,renderArticle,renderClaims,renderSources,showEvidence,statusName} from './review_document.js?v=20261218';
import {draftKey,formKey,newReviewForm,outlineEditor} from './review_editor.js?v=1227';

const phaseNames={terms:'提取检索概念',collect:'核对选文与原文',discover:'检索文献',interpret:'核查证据和分歧',
  retrieve:'检索论文与地图方向',hydrate:'逐篇核对原文',chapter_plan:'建立章节论证表',language:'语言审查与复核',
  edit_audit:'核对修改与原文',reaudit:'重新审查',reaudit_done:'归档审查',reframe:'重拟选中章节',
  claim_prepare:'整理逐句原文',claim_check:'逐句检查论证与数据',claim_language:'检查核验后的文字',
  outline:'整理论点与目录',outline_review:'确认目录',chapter:'准备章节证据',notes:'分批核查原文',
  write:'撰写章节',compress:'精简章节篇幅',repair_units:'逐段修正引文',audit:'核对引文和数据',audit_reduce:'分批核查引用',coherence:'复核跨章一致性',
  finish:'整合引文与配图',delivered:'交付稿件',insufficient:'补充证据'};
const active=s=>['queued','running'].includes(s?.execution_status);
const editable=s=>s?.phase==='outline_review'&&s.execution_status==='awaiting_confirmation'&&s.can_confirm!==false;
const newest=(a,b)=>(b.updated_at||'').localeCompare(a.updated_at||'');
const reviewUrl=id=>endpoint+'/'+enc(id);
const recentKey='last-open-review-v2';
const count=n=>Number(n).toLocaleString('zh-CN');

function friendlyError(e){
  const text=String(e?.message||e||'任务读取失败');
  if(/STALE_|目录状态已变化|版本已变化/.test(text))return '任务已在其他位置更新。请重新载入最新版本，再核对目录。';
  if(/LOGIN_REQUIRED|NOT_LOGGED_IN/.test(text))return '模型需要登录。请到设置检查登录状态，然后从断点继续。';
  if(/USAGE_LIMIT|RATE_LIMIT/.test(text))return '模型额度或请求频率受限。待服务恢复后可从断点继续。';
  if(/Failed to fetch|NetworkError|AbortError/.test(text))return '连接中断，请检查本机文献库服务。';
  return text;
}

function progressText(s){
  const p=s.progress||{},parts=[];
  if(p.chapter&&p.chapters)parts.push('第 '+p.chapter+' / '+p.chapters+' 章');
  if(p.batch&&p.batches)parts.push('第 '+p.batch+' / '+p.batches+' 批');
  if(p.relocated)parts.push('同篇补查 '+p.relocated+' 条原文');
  if(p.checking==='repair')parts.push('缩小缺少支持的论断');
  if(s.phase==='language'&&p.checking)parts.push(({vote:'检查规则并逐段审查',edit:'局部修订',verify:'独立核查修改',rescan:'复审修改后的正文',relations:'复核文献之间的联系和具体措辞',rulings:'核查工况、符号和比较依据',clauses:'分开复核段尾前提与结论'})[p.checking]||'核对中');
  if(['collect','hydrate'].includes(s.phase)&&p.checked_sources!=null)parts.push('已处理 '+p.checked_sources+(p.selected_sources?' / '+p.selected_sources:'')+' 篇');
  if(s.pool_count!=null)parts.push('证据池 '+s.pool_count+' 篇');
  if(p.completed_chapters)parts.push('已写 '+p.completed_chapters+' 章');
  return parts.join(' · ');
}

function statusRow(s){
  const box=el('div','rv-progress'),state=s.execution_status;
  if(active(s)){
    box.setAttribute('role','status');
    const line=el('div','rv-progress-line');
    line.append(el('span','spinner'),el('strong','',phaseNames[s.phase]||'正在处理'));
    box.append(line,el('div','rv-hint',progressText(s)||'后台会保存进度，可以离开此页。'));
    const stages=[['检索',['terms','collect','retrieve','hydrate','discover','interpret']],['目录',['outline','outline_review','reframe']],
      ['写作',['chapter','chapter_plan','notes','write','compress','repair_units','audit','audit_reduce']],
      ['复核',['coherence','claim_prepare','claim_check','claim_language','language','edit_audit','reaudit','reaudit_done','finish']]];
    const at=stages.findIndex(([,steps])=>steps.includes(s.phase));
    const track=el('ol','rv-stage-track');
    stages.forEach(([label],i)=>track.append(el('li',i<at?'done':i===at?'current':'',label)));
    box.append(track);
  }else if(['failed','paused','waiting_user'].includes(state)){
    box.append(el('strong','',(phaseNames[s.phase]||'处理任务')+' · '+statusName(s)),el('p','rv-hint',progressText(s)));
  }
  if(s.progress?.batches&&['queued','running','failed','paused','waiting_user'].includes(state)){
    const batch=s.progress,bar=el('progress','rv-batch-progress');
    const completed=Math.max(0,Math.min(batch.batches,batch.completed_batches??batch.batch-1));
    bar.max=batch.batches;bar.value=completed;
    bar.setAttribute('aria-label','当前阶段已完成批次');
    bar.setAttribute('aria-valuetext',completed+' / '+batch.batches);
    box.append(bar,el('small','rv-hint','已完成 '+completed+' / '+batch.batches+' 批 · '+Math.floor(100*completed/batch.batches)+'%'));
  }
  if(s.error&&state!=='cancelled')box.append(el('p','rv-warning',friendlyError(s.error)));
  const style=s.review_status;
  if(style&&s.phase==='delivered'){
    const counts=style.complete?'文风审查已覆盖 '+style.reviewed+' / '+style.total+' 段':
      style.status==='stale'?'正文或规则已变化，旧文风报告未沿用':'本稿尚未完成逐段文风审查';
    const held=list(s.language_audit?.remaining).filter(f=>f.hold).length;
    const note=style.complete?(held?'，待核对 '+Math.max(0,style.pending-held)+' 处，意见待定 '+held+' 处（保留原文）':
      style.pending?'，待核对 '+style.pending+' 处':'，没有待处理的语言提示')+
      (style.uncertain?'，判断依据不足 '+style.uncertain+' 段':''):'，可在“审查与编辑”中复审';
    box.append(el('p','rv-hint',counts+note+'。'+(style.complete&&style.ruled?'专项核查已给出 '+style.ruled+' 项取舍。':'')));
  }
  if(s.citation_capacity!=null&&s.citation_capacity<s.minimum&&state!=='cancelled'&&s.phase!=='insufficient'){
    box.append(el('p','rv-warning','当前证据最多支持 '+s.citation_capacity+' 篇独立文献，距目标还差 '+(s.minimum-s.citation_capacity)+' 篇。可调整范围另建综述，或在当前范围内继续写草稿。'));
  }
  for(const warning of list(s.warnings))box.append(el('p','rv-warning',warning));
  for(const issue of active(s)?list(s.revision_issues):[]){
    const reason=typeof issue==='string'?issue:issue.reason;
    if(reason&&!s.warnings?.includes(reason))box.append(el('p','rv-warning',reason));
  }
  if(s.unavailable?.length){
    const d=el('details','rv-footnote');
    d.append(el('summary','','查看未能使用的 '+s.unavailable.length+' 条来源'));
    for(const u of s.unavailable)d.append(el('p','',[u.title||u.source,u.reason].filter(Boolean).join(' · ')));
    box.append(d);
  }
  return box;
}

function requirements(s,again){
  const section=el('div','rv-requirements'),dl=el('dl');
  const fields=[['研究问题',s.question],['证据来源',s.legacy?'历史综述选文':s.evidence_trace_id?'深度追查证据包':s.fixed?'已选文献':'本地文献库'],
    ['正文篇幅',count(s.min_chars)+'–'+count(s.max_chars)+' 字'],['引用要求','至少实际引用 '+s.minimum+' 篇'],
    ['正文语言',s.language==='en'?'英语':'中文'],['纳入范围',list(s.scope_in).join('、')],['排除范围',list(s.scope_out).join('、')]];
  const intent=s.options?.guide;
  if(intent)fields.push(['主旨',intent.thesis],...list(intent.answers).map(x=>[x.focus,x.choice]));
  for(const [name,value] of fields)if(value)dl.append(el('dt','',name),el('dd','',value));
  section.append(dl,button('用这些要求新建综述',again));
  if(s.fixed&&!s.reading_ids?.length&&!s.evidence_trace_id)section.append(el('p','rv-hint','历史选文版本只用于原任务，新建时请重新选择证据来源。'));
  return section;
}

function sealedOutline(s){
  const root=el('div','rv-sealed');
  const papers=new Map(list(s.sources).map(p=>[p.key,p]));
  list(s.outline?.chapters).forEach((ch,i)=>{
    const box=el('section','rv-section'),refs=el('details','rv-footnote');
    const ids=s.assignments?.[i]||ch.papers;
    box.append(el('h2','',ch.title),el('p','',ch.claim));
    if(ch.gap)box.append(el('p','rv-hint','证据边界 · '+ch.gap));
    refs.append(el('summary','',(s.assignments?.[i]?'分配文献':'代表文献')+' · '+ids.length+' 篇'));
    for(const id of ids){
      const paper=papers.get(id);
      if(paper)refs.append(button(paper.title,()=>showEvidence(s,paper),'rv-source-title'));
    }
    box.append(refs);root.append(box);
  });
  return root;
}

export class DualReviewWorkspace{
  constructor(chooseLibrary){
    this.chooseLibrary=chooseLibrary;
    this.seq=0;
    this.historySeq=0;
    this.sessions=[];
    this.archives=[];
    this.traces=[];

  }
  build(){
    this.root=document.getElementById('view-review');
    const sidebar=el('aside','rv-sidebar'),top=el('div','rv-sidebar-top');
    top.append(el('h1','','文献综述'),button('＋ 新建综述',()=>{
      if(this.selectedId==='new'&&recalled(formKey)?.question){
        if(!confirm('清空本机暂存的表单，重新填写综述要求？'))return;
        remember(formKey,null);
      }
      this.newReview({},true);
    },'button primary'));
    this.search=el('input','rv-search');this.search.type='search';
    this.search.placeholder='搜索综述';this.search.setAttribute('aria-label','搜索综述');
    this.search.oninput=()=>this.renderHistory();
    this.library=el('div','rv-history');
    this.historyError=el('div','rv-history-error');
    this.listWrap=el('div','rv-list-wrap');
    this.listWrap.append(this.search,this.historyError,this.library);
    this.toggle=button('任务列表',()=>this.toggleHistory(),'button secondary rv-list-toggle');
    this.toggle.setAttribute('aria-expanded','false');
    top.insertBefore(this.toggle,top.lastChild);
    sidebar.append(top,this.listWrap);
    this.panel=el('section','rv-panel');
    this.panel.setAttribute('aria-label','综述工作区');
    this.root.replaceChildren(sidebar,this.panel);
    this.ready=true;
  }
  toggleHistory(open=!this.listWrap.classList.contains('open')){
    this.listWrap.classList.toggle('open',open);this.toggle.setAttribute('aria-expanded',String(open));
  }
  setRoute(id,push=false){
    if(!globalThis.location||this.root?.hidden)return;
    const u=new URL(location.href);u.searchParams.set('view','review');
    u.searchParams.set('review',id||'new');
    if(location.href!==u.href)history[push?'pushState':'replaceState'](history.state,'',u);
  }
  leave(){
    ++this.seq;++this.historySeq;
    this.observer?.disconnect();
    this.pending=false;
    this.controller?.abort();
  }
  async refresh(){
    const seq=++this.historySeq;
    const requests=[endpoint,endpoint+'/archive','/evidence-traces'];
    const results=await Promise.allSettled(requests.map(path=>readerAPI(path,{signal:AbortSignal.timeout(15000)})));
    if(seq!==this.historySeq)return;
    const failures=[];
    results.forEach((result,i)=>{
      if(result.status==='rejected'||!Array.isArray(result.value.sessions)){
        failures.push(['综述列表','历史综述','追查证据包'][i]);return;
      }
      const rows=result.value.sessions.sort(newest);
      if(!i)this.sessions=rows;
      if(i===1)this.archives=rows;
      if(i===2)this.traces=rows.filter(t=>t.execution_status==='completed');
    });
    this.historyError.replaceChildren();
    const current=this.sessions.find(s=>s.id===this.session?.id);
    if(current&&current.updated_at<=this.session.updated_at)Object.assign(current,this.session);
    if(failures.length)this.historyError.append(el('p','rv-warning',failures.join('、')+'读取失败'),button('重试',()=>this.refresh()));
    this.renderHistory();
  }
  renderHistory(){
    if(!this.library)return;
    const q=this.search.value.trim().toLowerCase();
    const matches=p=>(p.question||p.topic||'').toLowerCase().includes(q);
    const rows=this.sessions.filter(matches),old=this.archives.filter(matches);
    const expanded=this.library.querySelector('details')?.open;
    this.library.replaceChildren();
    const item=(s,legacy=false)=>{
      const b=button('',()=>this.open(s.id,true,legacy),'rv-project');
      b.setAttribute('aria-current',String(s.id===this.selectedId));
      const name=s.question||s.topic||'未命名综述';
      b.title=name;
      const meta=el('span','rv-project-meta');
      const label=legacy&&s.execution_status==='queued'?'历史记录':statusName(s);
      meta.append(el('span','rv-state '+s.execution_status,label),el('time','',dateLabel(s.updated_at)));
      b.append(el('strong','',name),meta);
      return b;
    };
    if(rows.length)this.library.append(el('h2','rv-group','我的综述'));
    for(const s of rows)this.library.append(item(s));
    if(old.length){
      const legacy=el('details','rv-legacy');
      legacy.open=!!(q||expanded||old.some(s=>s.id===this.selectedId));
      legacy.append(el('summary','','历史综述（'+old.length+'）'));
      for(const s of old)legacy.append(item(s,true));
      this.library.append(legacy);
    }
    if(!rows.length&&!old.length)this.library.append(el('p','rv-hint',q?'没有匹配的综述。':'还没有综述任务。'));
    if(recalled(formKey)?.question&&this.selectedId!=='new')this.library.prepend(button('继续填写本机草稿',()=>this.newReview({},true),'rv-draft-link'));
  }
  async init({selection,trace,restore=false}={}){
    if(!this.ready)this.build();
    const epoch=++this.seq;
    const requested=new URL(location.href).searchParams.get('review');
    this.panel.replaceChildren(loading(selection?'正在载入已选文献…':'正在加载综述…'));
    const history=this.refresh();
    if(!selection&&!trace&&requested&&requested!=='new'){
      const task=this.open(requested,false,!requested.startsWith('dualrag_review_'));
      await Promise.all([task,history]);return;
    }
    await Promise.all([history,this.profileReady]);
    if(epoch!==this.seq||this.root.hidden)return;
    if(selection||trace){
      const previous=recalled(formKey)||{};
      if(trace&&previous.question&&previous.question!==trace.question&&!confirm('用本次追查问题替换本机暂存的综述主题？')){
        this.newReview(previous);return;
      }
      const input={...previous,source:trace?.id||'selection',selected:selection||[]};
      input.options={...previous.options,set_id:null,directions:[],context_id:trace?.context_id||null};
      if(trace)Object.assign(input,{question:trace.question,evidence_trace_id:trace.id});
      if(selection&&(!previous.minimum||previous.defaultMinimum))input.minimum=Math.min(this.defaults?.target_papers||10,selection.length);
      this.newReview(input);return;
    }
    if(requested==='new'){this.newReview();return;}
    const last=recalled(recentKey);
    if(!requested&&!recalled(formKey)?.question&&last&&this.sessions.some(s=>s.id===last))return this.open(last);
    const latest=this.sessions.find(s=>active(s)||editable(s))||this.sessions.find(s=>s.execution_status!=='cancelled');
    if(latest&&!recalled(formKey)?.question&&!restore)await this.open(latest.id);
    else this.newReview();
  }
  reset(id,push){
    ++this.seq;this.controller?.abort();this.pending=false;
    this.selectedId=id;this.session=null;this.tab=null;this.userTab=null;
    this.observer?.disconnect();this.toggleHistory(false);this.setRoute(id,push);
    this.renderHistory();window.scrollTo(0,0);
  }
  newReview(initial={},push=false){
    this.reset('new',push);
    if(!Object.keys(initial).length)initial=recalled(formKey)||{};
    if(Object.keys(initial).length)remember(formKey,initial);
    const defaults=this.defaults||{};
    initial={language:defaults.language,minimum:defaults.target_papers,defaultMinimum:initial.minimum==null,min_chars:Math.max(30,defaults.min_chars||1500),
      max_chars:Math.max(30,defaults.max_chars||5000),...initial};
    const epoch=this.seq;
    const form=newReviewForm(this.traces,initial,async body=>{
      const key=JSON.stringify(body);
      if(this.request?.key!==key)this.request={key,id:crypto.randomUUID()};
      const created=await readerAPI(endpoint,{method:'POST',body:{...body,request_id:this.request.id}});
      this.request=null;
      if(this.seq!==epoch){notice('综述任务已创建，可在任务列表中打开。');await this.refresh();return;}
      remember(formKey,null);
      await this.open(created.id);await this.refresh();
    },this.chooseLibrary);
    this.panel.replaceChildren(form);
  }
  open(id,push=false,legacy=false){
    this.reset(id,push);
    this.panel.replaceChildren(loading('正在打开综述…'));
    return legacy?this.old(id):this.load(id);
  }
  failure(e){
    this.panel.replaceChildren(el('p','rv-warning',friendlyError(e)),
      button('重新加载',()=>this.open(this.selectedId,false,!this.selectedId.startsWith('dualrag_review_'))));
  }
  async old(id){
    const ticket=this.seq;
    try{
      const s=await readerAPI(endpoint+'/archive/'+enc(id));
      if(this.seq!==ticket)return;
      const head=el('div','rv-head'),actions=el('div','rv-actions');
      head.append(el('h2','',s.topic||'历史综述'),actions);
      const area=el('article','rv-prose');
      if(s.project_id&&s.sentences?.length)actions.append(button('导出历史稿',async()=>{
        const d=await readerAPI('/reviews/'+enc(id)+'/export',{method:'POST',body:{}});
        for(const f of list(d.files))area.prepend(link(f.name,f.url,'button secondary'));
      }));
      if(s.reuse)actions.append(button('复用原选文新建综述',()=>{
        if(recalled(formKey)?.question&&!confirm('用历史选文和要求替换本机暂存的表单？'))return;
        this.newReview(s.reuse,true);
      },'button primary'));
      if(s.selection_error)area.append(el('p','rv-warning',s.selection_error));
      if(s.reuse)area.append(el('p','rv-hint','已选 '+s.reuse.selected.length+' 篇 · 可在新建表单中核对选文和篇幅。'));
      const sentences=list(s.sentences);
      if(!sentences.length)area.append(el('p','muted','历史任务没有可预览的正文。'));
      for(const text of sentences)area.append(el('p','',text));
      this.panel.replaceChildren(head,el('p','muted','历史综述 · '+statusName(s)),area);
    }catch(e){if(this.seq===ticket)this.failure(e);}
  }
  async load(id,route=false,polling=false){
    if(!id)return;
    this.selectedId=id;
    const ticket=++this.seq;
    this.pending=true;
    const controller=this.controller=new AbortController();
    const timeout=setTimeout(()=>controller.abort(),25000);
    try{
      const version=polling&&this.session?.id===id?this.session.updated_at:null;
      const next=await readerAPI(reviewUrl(id)+(version?'?if_updated_at='+enc(version):''),{signal:controller.signal});
      if(ticket!==this.seq||id!==next.id)return;
      if(route)this.setRoute(id);
      const previous=this.session;
      if(this.warning)this.warning.hidden=true;
      if(polling&&(next.unchanged||previous?.updated_at&&next.updated_at===previous.updated_at&&next.execution_status===previous.execution_status))return;
      remember(recentKey,next.id);
      this.session=next;
      const existing=this.sessions.find(row=>row.id===id);
      if(existing)Object.assign(existing,next);
      else this.sessions.unshift(next);
      this.renderHistory();this.render(next,polling);
    }catch(e){
      if(ticket!==this.seq)return;
      if(!polling){this.failure(e);return;}
      if(this.warning){this.warning.hidden=false;this.warning.textContent='进度同步中断，正在重试。'+friendlyError(e);}
    }finally{
      clearTimeout(timeout);if(ticket===this.seq)this.pending=false;
    }
  }
  async send(s,op,fields={}){
    if(this.sending||this.session?.id!==s.id)return;
    if(this.session.revision!==s.revision)throw Error('任务已更新，请核对当前进度后再试。');
    this.sending=true;
    ++this.seq;this.pending=false;this.controller?.abort();
    const ticket=this.seq;
    try{
      await readerAPI(reviewUrl(s.id)+'/'+op,{method:'POST',body:{revision:s.revision,...fields}});
      if(['confirm','save-outline','refresh-outline','reframe'].includes(op))remember(draftKey(s),null);
      if(this.seq!==ticket)return;
      if(op==='save-outline')notice('已保存目录，可稍后继续编辑。');
      if(op==='confirm'||op==='refresh-outline'){this.tab=null;this.userTab=null;window.scrollTo(0,0);}
      await this.load(s.id);
    }catch(e){
      if(this.seq!==ticket)return;
      this.warning.hidden=false;
      this.warning.replaceChildren(el('span','',friendlyError(e)),button('重新加载',()=>this.load(s.id),'text-button'));
      this.warning.scrollIntoView({block:'center'});
    }finally{this.sending=false;}
  }
  async poll(){
    if(this.busy||this.sending||this.pending||this.root?.hidden||!active(this.session)||this.session.id!==this.selectedId)return;
    this.busy=true;
    try{await this.load(this.session.id,false,true);}
    finally{this.busy=false;}
  }
  render(s,polling=false){
    const title=el('div','rv-title'),head=el('div','rv-head');
    const info=el('div','rv-meta'),actions=el('div','rv-actions');
    title.append(el('h2','',s.question),info);
    const completed=s.phase==='delivered'&&['completed','draft'].includes(s.execution_status);
    const current=s.progress||{};
    const stats=completed?s.counts:current;
    info.append(el('span','rv-state '+s.execution_status,statusName(s)));
    if(stats?.characters)info.append(el('span','',count(stats.characters)+' 字'));
    if(stats?.cited)info.append(el('span','','实引 '+stats.cited+' 篇'));
    if(s.updated_at)info.append(el('time','','更新于 '+dateLabel(s.updated_at,true)));
    const limited=s.citation_capacity!=null&&s.citation_capacity<s.minimum;
    if(completed){
      const draft=s.execution_status==='draft'||s.integrity_issues?.length>0;
      if(s.integrity_issues?.length)info.append(el('span','ux-error',s.integrity_issues.length+' 处正文完整性问题 · 仅草稿'));
      if(draft&&s.execution_status!=='draft')s={...s,execution_status:'draft'};
      actions.append(button('用于申报书',()=>go('proposals',{review_id:s.id,context_id:s.context_id,question:s.question})));
      if(draft&&s.can_revise!==false&&(!limited||s.warnings?.some(w=>!w.includes('实际引用'))))
        actions.append(button('修订未达标章节',()=>this.send(s,'revise'),'button primary'));
      const word=button(draft?'导出 Word 草稿':'导出 Word',async()=>{
        const label=word.textContent;
        word.textContent='正在核验并导出…';
        try{await downloadReview(s,'docx');}finally{word.textContent=label;}
      },draft?'button secondary':'button primary rv-word');
      word.setAttribute('aria-label',word.textContent);actions.append(word);
      const menu=el('details','rv-menu'),opts=el('div','rv-popover');
      menu.append(el('summary','button secondary','更多格式 ⌄'),opts);
      for(const [key,name] of [['md','Markdown'],['html','网页 HTML'],['json','证据清单 JSON']]){
        opts.append(button(name,()=>{menu.open=false;return downloadReview(s,key);},'rv-menu-item'));
      }
      menu.onkeydown=e=>{if(e.key==='Escape')menu.open=false;};
      menu.onfocusout=e=>{if(!menu.contains(e.relatedTarget))menu.open=false;};
      actions.append(menu);
    }
    const again=()=>{
      if(recalled(formKey)?.question&&!confirm('使用这篇综述的要求覆盖本机暂存的新建表单？'))return;
      const {question,scope_in,scope_out,minimum,min_chars,max_chars,language,evidence_trace_id,reading_ids,selected}=s;
      this.newReview({question,scope_in,scope_out,minimum,min_chars,max_chars,language,evidence_trace_id,reading_ids,selected},true);
    };
    if(s.execution_status==='cancelled'||s.phase==='insufficient'||limited&&!active(s))actions.append(button('调整要求并新建',again,'button primary'));
    const opButtons=[];
    if(active(s))opButtons.push(['pause','暂停']);
    if(s.can_resume??['paused','failed'].includes(s.execution_status))opButtons.push(['resume','从断点继续']);
    if(s.can_cancel??(active(s)||editable(s)||['paused','failed'].includes(s.execution_status)))opButtons.push(['cancel','取消']);
    for(const [op,label] of opButtons){
      const control=button(label,()=>{
        if(op==='cancel'&&!confirm('取消这篇综述的后续生成？已保存的内容仍可查看，取消后无法继续原任务。'))return;
        return this.send(s,'control',{action:op});
      },op==='resume'?'button primary':op==='cancel'?'button secondary rv-danger':'button secondary');
      actions.append(control);
    }
    head.append(title,actions);
    const progress=statusRow(s);
    this.warning=el('div','rv-warning');this.warning.hidden=true;
    const refs=citationIndex(s);
    const tabs=[];
    if(editable(s))tabs.push(['edit','编辑目录']);
    if(s.drafts?.length)tabs.push(['article','正文']);
    if(s.claim_report?.checked)tabs.push(['claims','逐句核对',s.claim_report.checked]);
    if(s.outline&&!editable(s))tabs.push(['outline','目录']);
    if(refs.size)tabs.push(['cited','实际引用',refs.size]);
    if(s.sources?.length)tabs.push(['pool','证据池',s.sources.length]);
    if(s.coverage||s.context_id)tabs.push(['plan','方向与论证']);
    if(completed)tabs.push(['language','审查与编辑']);
    tabs.push(['settings','写作要求']);
    const nav=el('nav','rv-tabs');nav.setAttribute('aria-label','综述内容');
    const nodes=new Map();
    const same=polling&&this.section&&this.sessionPaneId===s.id;
    if(!same){
      this.section=el('div','rv-content');this.sessionPaneId=s.id;
    }
    const show=(key,pos=null)=>{
      this.tab=key;
      for(const [name,node] of nodes)node.setAttribute('aria-current',String(key===name));
      this.observer?.disconnect();
      if(key==='article'){
        const doc=renderArticle(s,refs);this.section.replaceChildren(doc.article);
        this.observer=doc.observe();
      }else if(key==='claims')this.section.replaceChildren(renderClaims(s,refs,completed?at=>{this.userTab='language';show('language',at);}:null));
      else if(key==='language')this.section.replaceChildren(writingPanel(s,false,()=>this.load(s.id),pos));
      else if(key==='plan')this.section.replaceChildren(planView(s));
      else if(key==='outline')this.section.replaceChildren(sealedOutline(s));
      else if(key==='edit')this.section.replaceChildren(outlineEditor(s,(op,fields)=>this.send(s,op,fields)));
      else if(key==='settings')this.section.replaceChildren(requirements(s,again));
      else this.section.replaceChildren(renderSources(s,refs,key==='pool'));
    };
    for(const [key,label,total] of tabs){
      const tab=button(label,()=>{
        if(this.tab!==key){this.userTab=key;show(key);}
        if(nav.getBoundingClientRect().top<parseInt(getComputedStyle(document.documentElement).getPropertyValue('--header'))+10)nav.scrollIntoView({block:'start'});
      },'rv-tab');
      if(total)tab.append(el('span','',total));nav.append(tab);nodes.set(key,tab);
    }
    const target=nodes.has(this.userTab)?this.userTab:tabs[0][0];
    if(!same||target!==this.tab||!active(s)||['article','cited'].includes(target)&&this.previousDraft!==JSON.stringify(s.drafts)){
      show(target);
    }else{
      for(const [name,node] of nodes)node.setAttribute('aria-current',String(target===name));
    }
    this.previousDraft=JSON.stringify(s.drafts);
    if(same&&this.section.parentNode===this.panel){
      // Leave the active pane attached so polling preserves focus, selections and scrolling.
      this.header.replaceChildren(head,this.warning,progress);
      this.nav.replaceWith(nav);
    }else{
      this.header=el('div','rv-header');
      this.header.append(head,this.warning,progress);
      this.panel.replaceChildren(this.header,nav,this.section);
    }
    this.nav=nav;
  }
}
