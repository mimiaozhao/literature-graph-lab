import {api, readerAPI} from './api.js';
import {$, el, action, notice, safeURL} from './ui.js';
import {ExpansionProgress} from './expansion_progress.js?v=20261210';
import {BrowserStartPrompt} from './browser_start_prompt.js?v=20261103-manual';
import {ExpansionAccessPanel} from './expansion_access.js?v=20261215-search';
import {syncExpansionRoute} from './expansion_route.js?v=20261103-task-route';

const phases = {planning:'生成检索策略',strategy_review:'等待确认策略',needs_input:'需要补充研究主题',discovering:'检索与筛选',
  opening_platforms:'打开平台登录页',access_review:'选择可访问平台',round_review:'等待下一轮要求',round_planning:'评估下一轮策略',round_strategy_review:'核对下一轮策略',
  screening:'判断候选相关性',downloading:'下载并核验 PDF',waiting_sources:'等待数据源恢复',waiting_user:'需要处理',
  paused:'已暂停',cancelled:'已取消',completed:'已完成',partial:'部分完成'};
const categories = {direct:'直接相关',background:'背景 / 方法',uncertain:'待核查',irrelevant:'范围不符'};
const outcomes = {success:'新增成功',existing:'已有正文，不占名额',failed:'未取得有效正文',reserved:'等待下载',waiting_user:'等待处理',cancelled:'已取消'};
const browserWaits={
  publisher_verification_required:['等待网站验证','下载时检测到网站验证页，任务已保留断点。若页面现已显示正文和 PDF 链接，点击“继续原任务”重新检查；仍有验证提示时请在该页面完成。'],
  institution_login_required:['等待机构登录','下载时检测到机构登录页面。请在对应论文页面完成登录，再继续原任务。'],
  download_timeout:['等待页面重试','本次浏览器下载超时，未确认需要登录。页面准备好后可继续原任务。'],
  browser_command_timeout:['等待页面重试','浏览器操作响应超时，未确认需要登录。可继续原任务重试。'],
  browser_evaluation_failed:['等待页面重试','论文页面在读取时发生变化，未确认需要登录。可继续原任务重试。'],
  browser_download_failed:['等待页面重试','浏览器下载未完成，未确认需要登录。可继续原任务重试。'],
  article_pdf_link_not_ready:['等待 PDF 链接','论文页面尚未出现可用 PDF 链接，未确认需要登录。页面准备好后可继续原任务。'],
  pdf_navigation_timeout:['等待 PDF 页面','打开 PDF 页面超时，未确认需要登录。页面准备好后可继续原任务。']
};
const waitInfo=row=>row.error==='institution_login_required'&&!row.diagnostics?.access_checks?.some(c=>c.outcome==='login'&&c.evidence?.confirmed)
  ?['登录状态未核实','这条历史暂停记录未保存明确的登录证据；任务恢复时会自动复核当前页面。']
  :browserWaits[row.error];
const transientBrowserErrors=['download_timeout','browser_command_timeout','browser_evaluation_failed','browser_download_failed','article_pdf_link_not_ready','pdf_navigation_timeout','pdf_document_not_ready','pdf_document_changed','pdf_fetch_timeout','pdf_fetch_failed','pdf_chunk_incomplete','unconfirmed_login_gate','login_prompt_cleared'];
const downloadErrors={doi_required_for_verified_download:'缺少 DOI，尚不能自动核实 PDF 身份；本篇不计入新增，继续以相关候选替补。',expected_doi_required_for_automatic_verification:'PDF 身份待核实，不计入新增。',doi_not_found_in_front_matter:'已取得 PDF，但首页未找到匹配的 DOI，身份仍待核验，不计入新增。',doi_mismatch:'PDF 的 DOI 与目标论文不一致，不计入新增。',...Object.fromEntries(transientBrowserErrors.map(code=>[code,'浏览器页面或传输暂未就绪，未取得有效正文；不能据此判断需要登录。'])),source_access_blocked:'部分来源拒绝访问，暂未取得可核验正文；此项不计入成功篇数。',no_verified_pdf_available:'暂未取得可核验正文。',rate_limited:'下载来源限流，当前尝试未取得正文。',timeout:'下载来源请求超时。',publisher_or_campus_access_required:'下载来源访问失败，尚未确认存在登录要求。'};
const reasons = {target_reached:'已达到目标篇数',download_budget:'本轮下载尝试额度已用完',candidate_budget:'本轮候选筛选额度已用完',
  request_budget:'本轮元数据请求额度已用完',sources_unavailable:'剩余数据源暂不可用',candidates_exhausted:'已确认策略下的候选已检索完'};
const lines = value => value.split('\n').map(x=>x.trim()).filter(Boolean);
const connectionErrors=new Set(['browser_connection_required','browser_disconnected','browser_connection_failed','browser_connection_timeout','browser_worker_unavailable','browser_operation_timeout']);
const connectionMessages={
  browser_status_unavailable:'连接状态暂时无法读取，请手动刷新后再开始检索。',
  browser_connection_timeout:'15 分钟内未建立浏览器连接，尚未打开登录页面。可以重新连接。',
  browser_connection_failed:'浏览器连接失败，尚未打开登录页面。请确认 Edge 已打开，再重新连接。',
  browser_disconnected:'浏览器连接已断开。请重新连接，随后继续原任务。',
  browser_worker_unavailable:'浏览器连接组件暂不可用，请重新连接。',
  browser_operation_timeout:'浏览器连接操作超时，请重新连接。',
  browser_endpoint_file_unavailable:'无法读取 Edge 当前连接地址。请先打开 Edge 并检查浏览器连接设置。',
  browser_endpoint_file_invalid:'Edge 当前连接地址与配置不匹配，请检查校园浏览器配置。'
};

export class ExpansionWorkspace {
  constructor({onProcess,onBrowser,onSettings}) { this.onProcess=onProcess;this.onBrowser=onBrowser;this.onSettings=onSettings;this.session=null;this.initialized=false;this.dirty=false;this.offset=0;this.busy=false; }
  async init() {
    if (this.initialized) return;
    this.initialized=true;
    const root=$('view-expansion');
    root.innerHTML=`<div class="page-heading"><div><span class="eyebrow">从模糊想法到可读原文</span><h1>文献扩充</h1><p class="muted">描述需求 → 核对策略 → 自动检索、筛选与下载</p></div><select id="expansion-history" aria-label="扩充任务历史"><option value="">新建扩充任务</option></select></div>
      <div class="expansion-grid"><aside><form id="expansion-form" class="page-card"><h2>想找哪些文献？</h2><label for="expansion-prompt">研究需求</label><textarea id="expansion-prompt" rows="6" maxlength="20000" required placeholder="例如：想找能反复使用、压缩后恢复形状的蜂窝超材料，重点看吸能和结构设计。"></textarea><label for="expansion-count">新增下载篇数</label><input id="expansion-count" type="number" min="1" step="1" value="10" required><p class="help">已有正文不占名额；失败自动替补。下载后仅入库，解读由你另行选择。</p><button id="expansion-create" class="button primary full">生成检索策略</button></form>
      <section class="page-card expansion-controls"><h2>任务进度</h2><div id="expansion-progress" aria-live="polite">生成并确认策略后开始。</div><div id="expansion-actions" class="inline-actions"></div><button id="expansion-process" class="button secondary full">前往文献处理 ↗</button></section></aside>
      <div class="expansion-main"><section class="page-card"><h2>检索策略</h2><p class="help">确认前只规划策略，不检索或下载。可编辑范围与各组查询。</p><div id="expansion-strategy">在左侧描述你的需求。</div></section><section class="page-card"><h2>下载结果</h2><div id="expansion-results" aria-live="polite"></div></section><section class="page-card"><div class="section-heading"><h2>候选与筛选理由</h2><span id="expansion-candidate-count" class="tag"></span></div><p class="help">相关性来自标题和摘要筛选，不代表已完成全文核读。</p><div id="expansion-candidates"></div><div class="inline-actions"><button id="expansion-prev" class="button secondary">上一页</button><button id="expansion-next" class="button secondary">下一页</button></div></section><details class="page-card"><summary>检索记录与来源状态</summary><div id="expansion-log"></div></details></div></div>`;
    const liveRoot=el('section');liveRoot.id='expansion-live';root.querySelector('.page-heading').after(liveRoot);
    const accessRoot=el('section','page-card expansion-access');accessRoot.id='expansion-access';accessRoot.hidden=true;root.querySelector('.expansion-main').prepend(accessRoot);
    this.accessPanel=new ExpansionAccessPanel(accessRoot,this);
    const main=root.querySelector('.expansion-main');
    this.recent=el('section','page-card expansion-recent');
    this.recent.append(el('h2','','最近的扩充任务'),el('p','help','正在读取任务记录…'));main.prepend(this.recent);
    this.resultSection=$('expansion-results').closest('section');
    this.candidateSection=$('expansion-candidates').closest('section');
    this.strategySection=$('expansion-strategy').closest('section');
    this.strategySection.classList.add('expansion-strategy');
    this.strategyToggle=el('button','text-button','展开策略');this.strategyToggle.type='button';
    this.strategyToggle.onclick=()=>this.showStrategy($('expansion-strategy').hidden);
    this.strategySection.querySelector('h2').append(this.strategyToggle);
    this.resultFilter=el('select');this.resultFilter.setAttribute('aria-label','筛选下载结果');
    for(const [value,label] of [['all','全部结果'],['success','新增成功'],['failed','未取得正文'],['waiting_user','等待处理'],['existing','已有正文'],['reserved','等待下载']]){
      this.resultFilter.append(new Option(label,value));
    }
    this.resultFilter.onchange=()=>this.renderResults(this.session,true);
    this.resultSection.querySelector('h2').append(this.resultFilter);
    this.header=root.querySelector('.page-heading .muted');this.updateSections(null);
    this.live=new ExpansionProgress(liveRoot,()=>this.poll().catch(()=>{}));
    $('expansion-form').onsubmit=event=>{event.preventDefault(); action($('expansion-create'),()=>this.create());};
    $('expansion-process').onclick=()=>action(null,()=>this.onProcess(this.session));
    const connection=el('section','page-card expansion-browser');connection.id='expansion-browser';
    connection.append(el('h2','','开始前：浏览器连接'),el('p','help','每次开始联网检索前，请先手动检查 Edge 连接。生成策略和保存修改不要求连接。'));
    const message=el('p','help');message.id='expansion-browser-message';message.setAttribute('role','status');connection.append(message);
    const buttons=el('div','inline-actions');
    for(const [id,label,callback] of [
      ['expansion-browser-connect','手动连接 Edge',()=>this.connectBrowser(false)],
      ['expansion-browser-reconnect','重新连接',()=>this.connectBrowser(true)],
      ['expansion-browser-refresh','刷新连接状态',()=>this.refreshBrowser()],
      ['expansion-browser-settings','浏览器连接设置 ↗',()=>this.onBrowser?.()]
    ]){const button=el('button','button secondary',label);button.id=id;button.onclick=()=>action(button,callback);buttons.append(button);}
    connection.append(buttons);$('expansion-form').after(connection);
    this.startPrompt=new BrowserStartPrompt({refresh:()=>this.refreshBrowser(),connect:()=>this.connectBrowser(false)});
    this.renderConnection();this.refreshBrowser().catch(()=>notice('浏览器状态暂时无法读取，可手动刷新；仍可先编辑检索策略。',true));
    $('expansion-history').onchange=()=>action(null,async()=>{
      if(this.dirty&&!window.confirm('切换任务将放弃未保存的策略修改。继续切换？')){$('expansion-history').value=this.session.id;return;}
      if ($('expansion-history').value) await this.load($('expansion-history').value,true);
      else this.clear();
    });
    $('expansion-prev').onclick=()=>action(null,()=>this.pageCandidates(-50));
    $('expansion-next').onclick=()=>action(null,()=>this.pageCandidates(50));
    const id=new URLSearchParams(location.search).get('expansion');
    await Promise.all([this.history(),id?this.load(id,true):Promise.resolve()]);
  }
  showStrategy(open){
    $('expansion-strategy').hidden=!open;
    this.strategyToggle.textContent=open?'收起策略':'展开策略';
    this.strategyToggle.setAttribute('aria-expanded',String(open));
  }
  updateSections(s){
    const id=s?.id;
    const editable=['strategy_review','needs_input','round_strategy_review','planning','round_planning'].includes(s?.phase);
    this.header.textContent=s?.prompt||'输入研究需求，确认策略后选择候选文献。';
    this.recent.hidden=!!s;
    this.strategySection.hidden=!s;
    this.resultSection.hidden=!s?.results?.length;
    this.candidateSection.hidden=!s?.candidate_total;
    $('expansion-log').closest('details').hidden=!s?.source_log?.length;
    $('expansion-progress').closest('section').hidden=!s;
    this.strategySection.querySelector('.help').hidden=!editable;
    this.strategyToggle.hidden=editable;
    if(this.sectionID!==id||this.wasEditable!==editable)this.showStrategy(editable);
    if(this.sectionID!==id){this.resultFilter.value='all';this.resultKey=null;this.offset=s?.offset||0;}
    this.sectionID=id;this.wasEditable=editable;
    this.candidateSection.style.order=s?.phase==='access_review'?'-1':'';
    this.accessPanel.root.style.order='-2';
    this.strategySection.style.order=editable?'0':'2';
  }
  async pageCandidates(step){
    if(this.selecting||!this.session)return;
    const id=this.session.id;
    const offset=Math.max(0,this.offset+step);
    await this.load(id,false,offset);
    if(this.session?.id===id&&this.offset===offset)this.candidateSection.scrollIntoView({block:'start'});
  }
  async history() {
    let data;
    try{data=await readerAPI('/expansions');}
    catch(error){
      if(!this.session){
        const retry=el('button','button secondary','重新读取');retry.type='button';retry.onclick=()=>action(retry,()=>this.history());
        this.recent.replaceChildren(el('h2','','最近的扩充任务'),el('p','help','历史任务暂时无法读取。'),retry);
      }
      throw error;
    }
    const select=$('expansion-history'), selected=this.session?.id||'';
    this.knownSessions=[...data.sessions].sort((a,b)=>(b.updated_at||'').localeCompare(a.updated_at||''));
    select.replaceChildren(new Option('新建扩充任务',''));
    this.knownSessions.forEach(s=>select.append(new Option(`${phases[s.phase]||s.phase} · ${s.counts.success}/${s.target_count} · ${s.prompt.slice(0,38)}`,s.id)));
    select.value=selected;
    this.renderRecent();
  }
  renderRecent(){
    this.recent.replaceChildren();
    if(this.session)return;
    this.recent.append(el('h2','','最近的扩充任务'));
    if(!this.knownSessions.length)this.recent.append(el('p','help','还没有扩充记录。提交研究需求后，可以在这里继续任务。'));
    for(const s of this.knownSessions.slice(0,6)){
      const row=el('button','expansion-recent-row');row.type='button';
      row.append(el('strong','',s.prompt),el('span','tag',phases[s.phase]||s.phase),
        el('small','help',`新增 ${s.counts.success} / ${s.target_count} 篇 · ${(s.updated_at||s.created_at||'').slice(0,10)}`));
      row.onclick=()=>action(row,()=>this.load(s.id,true));this.recent.append(row);
    }
  }
  clear(){
    this.loadEpoch=(this.loadEpoch||0)+1;this.selecting=false;this.dirty=false;this.offset=0;this.session=null;
    this.startPrompt?.finish(false);syncExpansionRoute(null);$('expansion-history').value='';this.render();
    if(this.recent&&this.knownSessions)this.renderRecent();
  }
  async create(strategy=null) {
    const prompt=$('expansion-prompt').value.trim(), target_count=Number($('expansion-count').value);
    if(!prompt||!Number.isSafeInteger(target_count)||target_count<1) throw Error('请填写研究需求和正整数篇数。');
    const body={prompt,target_count,strategy};
    const key=JSON.stringify(body);
    if(this.createKey!==key) {this.createKey=key;this.requestID=crypto.randomUUID();}
    this.creating=true;const epoch=this.loadEpoch=(this.loadEpoch||0)+1;
    try{
      const session=await readerAPI('/expansions',{method:'POST',body:{...body,request_id:this.requestID}});
      if(epoch!==this.loadEpoch)return;
      this.session=session;syncExpansionRoute(session.id);
    }finally{this.creating=false;}
    this.requestID=null;this.createKey=null;this.dirty=false;this.offset=0;
    this.render(true);await this.history();
  }
  async load(id,force=false,offset=force?0:this.offset) {
    const epoch=this.loadEpoch=(this.loadEpoch||0)+1;
    if(force||offset!==this.offset)this.selecting=true;
    const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),20000);
    try{
      const session=await readerAPI('/expansions/'+encodeURIComponent(id)+'?offset='+offset,{signal:controller.signal});
      if(epoch!==this.loadEpoch)return;
      this.offset=session.offset??offset;this.session=session;syncExpansionRoute(session.id);this.live?.received();
      if(force)this.recent?.replaceChildren();
      $('expansion-history').value=id;this.render(force);
      if(this.connectionNeeded())await this.refreshBrowser();
    }catch(error){
      if(epoch!==this.loadEpoch)return;
      $('expansion-history').value=this.session?.id||'';this.live?.failed(error);throw error;
    }
    finally{clearTimeout(timer);if(epoch===this.loadEpoch)this.selecting=false;}
  }
  connectionNeeded() { return this.session?.phase==='waiting_user'&&(this.session.results||[]).some(r=>r.status==='waiting_user'&&connectionErrors.has(r.error)); }
  renderConnection() {
    const panel=$('expansion-browser');if(!panel)return;
    panel.hidden=false;
    const state=this.browserState||{status:'disconnected'},status=state.status;
    const message=status==='connected'?(this.connectionNeeded()?'浏览器已连接，可以继续原任务。':'浏览器已连接。核对检索策略后即可开始；无需重复连接。'):status==='connecting'?'正在连接 Edge，尚未打开论文或登录页面。如果 Edge 显示授权提示，请允许本次连接；最多等待 15 分钟。':status==='disabled'?'校园浏览器通道未启用，请先到校园浏览器设置中启用。':connectionMessages[state.error]||'开始联网检索前，请先打开 Edge，再点击“手动连接 Edge”，并在浏览器中允许连接。';
    $('expansion-browser-message').textContent=message;
    $('expansion-browser-connect').textContent=this.connectionNeeded()?'连接并继续原任务':status==='connected'?'已连接':'手动连接 Edge';
    $('expansion-browser-connect').disabled=!!this.browserBusy||['connecting','disabled'].includes(status)||(status==='connected'&&!this.connectionNeeded());
    $('expansion-browser-reconnect').disabled=!!this.browserBusy||!!state.busy||status==='disabled';
    $('expansion-browser-reconnect').hidden=!state.error&&status!=='connecting';
    $('expansion-browser-refresh').disabled=!!this.browserBusy;
  }
  async refreshBrowser() {
    if(this.browserBusy)return this.browserState;
    try{this.browserState=await api('/browser/status');}
    catch(error){this.browserState={status:'unknown',error:'browser_status_unavailable'};this.renderConnection();this.startPrompt?.update(this.browserState);throw error;}
    this.renderConnection();this.startPrompt?.update(this.browserState);
    await this.resumeConnected();
    return this.browserState;
  }
  async connectBrowser(reconnect) {
    if(this.browserBusy)return this.browserState;
    this.browserBusy=true;this.resumeAfterConnection=this.connectionNeeded()&&!this.startPrompt?.open?this.session.id:null;this.renderConnection();
    try{
      let state=await api('/browser/status');
      if(reconnect&&state.busy)throw Error('浏览器正在执行任务，请等待当前操作完成后再重新连接。');
      if(reconnect&&state.status!=='disabled')state=await api('/browser/disconnect',{method:'POST'});
      this.browserState=['connected','connecting','disabled'].includes(state.status)?state:await api('/browser/connect',{method:'POST'});
    }finally{this.browserBusy=false;this.renderConnection();}
    await this.resumeConnected();
    this.startPrompt?.update(this.browserState);return this.browserState;
  }
  async resumeConnected() {
    if(this.browserState?.status!=='connected'||this.resumeAfterConnection!==this.session?.id||!this.connectionNeeded())return;
    const s=this.session;this.resumeAfterConnection=null;
    const epoch=this.loadEpoch=(this.loadEpoch||0)+1;
    const result=await readerAPI(`/expansions/${s.id}/control/resume`,{method:'POST',body:{expected_revision:s.revision}});
    if(epoch!==this.loadEpoch||this.session?.id!==s.id)return;
    this.session=result;
    this.render();await this.history();notice('校园浏览器已连接，原下载任务已继续。');
  }
  async poll() {
    if(!this.initialized||this.busy||$('view-expansion').hidden)return;
    if(this.browserState?.status==='connecting'&&!this.browserBusy)await this.refreshBrowser();
    if(!this.session||this.saving||this.creating||this.controlling||this.accessBusy||this.selecting)return;
    this.busy=true;if(this.live)this.live.button.disabled=true;
    try{await this.load(this.session.id);}finally{this.busy=false;if(this.live)this.live.button.disabled=false;}
  }
  field(form,key,label,value,multiline=true) {
    const row=el('div','expansion-field'),id='expansion-edit-'+key,l=el('label','',label), input=el(multiline?'textarea':'input');
    l.htmlFor=id;input.id=id;input.name=key;
    if(multiline) input.rows=Array.isArray(value)?Math.min(5,Math.max(2,value.length)):2;
    input.value=Array.isArray(value)?value.join('\n'):(value??'');
    if(['year_from','year_to','target_count'].includes(key)){input.type='number';input.step='1';input.min=key==='target_count'?'1':'1000';if(key!=='target_count')input.max='9999';}
    row.append(l,input);form.append(row);return input;
  }
  renderStrategy(force=false) {
    const s=this.session,root=$('expansion-strategy');
    if(!s){root.textContent='在左侧描述你的需求。';return;}
    if(!s.strategy){root.textContent=s.error||'正在生成可编辑的检索策略…';return;}
    const editable=(s.phase==='strategy_review'&&!s.confirmed_revision)||s.phase==='round_strategy_review';
    const key=s.id+':'+s.revision+':'+editable;
    if(!force&&this.strategyKey===key)return;
    this.strategyKey=key;this.dirty=false;root.replaceChildren();
    const form=el('form','expansion-strategy-form'),fieldset=el('fieldset');fieldset.disabled=!editable;
    const plan=s.phase==='round_strategy_review'?s.round_proposal:s.strategy;
    this.field(fieldset,'research_object','研究对象',plan.research_object);
    const labels={questions:'关注问题',required_conditions:'必须满足的条件',optional_directions:'可选探索方向',keywords_zh:'中文关键词',keywords_en:'英文关键词',synonyms:'同义词 / 术语变体',scope_in:'纳入范围',scope_out:'排除范围',exclude_terms:'精确排除词（逐行）',inferred_assumptions:'待你核对的范围推断'};
    for(const [key,label] of Object.entries(labels))this.field(fieldset,key,label+'（每行一项）',plan[key]);
    const years=el('div','two-columns');this.field(years,'year_from','起始年份（留空不限）',plan.year_from,false);this.field(years,'year_to','结束年份（留空不限）',plan.year_to,false);fieldset.append(years);
    this.field(fieldset,'target_count','新增下载篇数',s.target_count,false);
    const checkLabel=el('label','checkbox-label'),check=el('input');check.type='checkbox';check.name='include_background';check.id='expansion-background';check.checked=plan.include_background;
    checkLabel.append(check,document.createTextNode('允许背景和方法类文献占下载名额'));fieldset.append(checkLabel);
    const queries=el('div');queries.id='expansion-query-editor';
    plan.queries.forEach(q=>this.queryRow(queries,q));fieldset.append(el('h3','','检索分支'),queries);
    const add=el('button','text-button','增加检索分支');add.type='button';add.onclick=()=>{if(queries.children.length>=16){notice('最多16组检索分支',true);return;}this.queryRow(queries,{id:'q-'+crypto.randomUUID(),purpose:'',query_zh:'',query_en:''});this.dirty=true;};fieldset.append(add);
    form.append(fieldset);
    if(editable){
      const buttons=el('div','inline-actions'),save=el('button','button secondary','保存策略'),confirm=el('button','button primary',s.access_policy?'确认策略并开始检索':'确认策略并开始下载');
      save.type=confirm.type='button';save.id='expansion-save';confirm.id='expansion-confirm';
      save.onclick=()=>action(save,()=>this.saveStrategy(false));confirm.onclick=()=>action(confirm,()=>this.saveStrategy(true));
      buttons.append(save,confirm);form.append(buttons);
      form.oninput=()=>{this.dirty=true;};form.onsubmit=e=>e.preventDefault();
    }else{
      const reuse=el('button','button secondary','沿用策略创建新任务');reuse.type='button';
      reuse.onclick=()=>action(reuse,async()=>{$('expansion-prompt').value=s.prompt;$('expansion-count').value=s.target_count;await this.create(plan);});form.append(reuse);
    }
    root.append(form);
  }
  queryRow(root,q) {
    const row=el('div','expansion-query');row.dataset.queryId=q.id;
    for(const [key,label] of [['purpose','检索目的'],['query_zh','中文检索表达'],['query_en','英文检索表达（实际查询）']]) {
      const l=el('label','',label),input=el('textarea');input.rows=2;input.name=key;input.value=q[key];input.required=key!=='query_zh';input.setAttribute('aria-label',label+' '+q.id);l.append(input);row.append(l);
    }
    const remove=el('button','text-button','删除这组');remove.type='button';remove.onclick=()=>{row.remove();this.dirty=true;};row.append(remove);root.append(row);
  }
  async saveStrategy(confirm) {
    if(this.saving||this.selecting)return;this.saving=true;
    const epoch=this.loadEpoch=(this.loadEpoch||0)+1;
    const session=this.session;
    try{
      const plan=structuredClone(this.session.phase==='round_strategy_review'?this.session.round_proposal:this.session.strategy),form=$('expansion-strategy').querySelector('form');
      for(const key of Object.keys(plan)){
        if(key==='queries'||key==='include_background')continue;
        const input=form.elements.namedItem(key);if(!input)continue;
        plan[key]=Array.isArray(plan[key])?lines(input.value):key.startsWith('year_')?(input.value?Number(input.value):null):input.value.trim();
      }
      plan.include_background=form.elements.namedItem('include_background').checked;
      plan.queries=[...$('expansion-query-editor').children].map(row=>({id:row.dataset.queryId,...Object.fromEntries([...row.querySelectorAll('textarea')].map(i=>[i.name,i.value.trim()]))}));
      const target_count=Number(form.elements.namedItem('target_count').value);
      if(!plan.queries.length||plan.queries.some(q=>!q.purpose||!q.query_en)||!Number.isSafeInteger(target_count)||target_count<1)throw Error('至少保留一组完整检索分支，并填写正整数篇数。');
      if(confirm){
        const id=this.session.id,revision=this.session.revision;
        this.resumeAfterConnection=null;
        if(!await this.startPrompt.ask())return;
        if(epoch!==this.loadEpoch||this.session?.id!==id||this.session.revision!==revision)throw Error('任务已更新，请重新核对检索策略。');
      }
      const saved=await readerAPI(`/expansions/${session.id}/strategy`,{method:'PUT',body:{expected_revision:session.revision,strategy:plan,target_count}});
      if(epoch!==this.loadEpoch||this.session?.id!==session.id)return;
      this.session=saved;
      this.dirty=false;
      if(confirm){
        const result=await readerAPI(`/expansions/${saved.id}/confirm`,{method:'POST',body:{expected_revision:saved.revision}});
        if(epoch!==this.loadEpoch||this.session?.id!==session.id)return;
        this.session=result;
      }
      this.render(true);await this.history();notice(confirm?(this.session.access_policy?'策略已确认，先收集候选；平台选择后再筛选下载。':'策略已确认，开始自动检索与下载。'):'策略已保存，尚未开始检索。');
    }finally{this.saving=false;}
  }
  render(force=false) {
    const s=this.session,progress=$('expansion-progress'),actions=$('expansion-actions');actions.replaceChildren();
    this.updateSections(s);
    this.accessPanel?.render(s);
    this.live?.render(s);
    if(!s){progress.textContent='生成并确认策略后开始。';this.strategyKey=null;this.candidateKey=null;this.renderStrategy(true);this.renderConnection();$('expansion-results').replaceChildren();$('expansion-candidates').replaceChildren();return;}
    progress.replaceChildren(el('strong','',phases[s.phase]||s.phase));
    if(s.phase==='cancelled'){
      progress.append(el('p','help','当前查看的是已取消的历史任务，已保存结果仍保留。右上角可切换到正在进行的新任务。'));
      const newer=this.knownSessions?.find(x=>x.id!==s.id&&!['cancelled','completed'].includes(x.phase)&&x.prompt?.trim()===s.prompt?.trim()&&(x.updated_at||'')>(s.updated_at||''));
      if(newer){const button=el('button','button primary','查看最新同主题任务');button.onclick=()=>action(button,()=>this.load(newer.id,true));progress.append(button);}
    }
    const historyOption=[...$('expansion-history').options].find(o=>o.value===s.id);
    if(historyOption)historyOption.textContent=`${phases[s.phase]||s.phase} · ${s.counts.success}/${s.target_count} · ${s.prompt.slice(0,38)}`;
    progress.append(el('p','',`新增成功 ${s.counts.success} / ${s.target_count} 篇 · 还差 ${s.remaining} 篇`),
      el('p','help',`已有正文 ${s.counts.existing} · 失败 ${s.counts.failed} · 待下载 ${s.counts.reserved}`),
      el('p','help',`第 ${s.round||1} 轮 · 筛选 ${s.limits.candidates==null?`${s.used.candidates} 篇（不设上限）`:`${s.used.candidates}/${s.limits.candidates}`} · 下载尝试 ${s.used.attempts}/${s.limits.attempts} · 元数据请求 ${s.limits.requests==null?`${s.used.requests} 次（不设上限）`:`${s.used.requests}/${s.limits.requests}`}`));
    const discovery=s.discovery_progress;
    if(discovery&&s.phase==='discovering'){
      const initial=discovery.initial_done<discovery.initial_total;
      progress.append(el('p','help',initial?`首轮检索 ${discovery.initial_done}/${discovery.initial_total} 路，已找到 ${discovery.found} 篇候选。完成首轮后筛选相关性，通过后自动下载。`:`已找到 ${discovery.found} 篇候选，已筛选 ${discovery.screened} 篇；正在安排下一批筛选或下载。`));
    }
    if(s.phase==='screening')progress.append(el('p','help','正在核对候选的标题、摘要和已确认条件；通过相关性筛选后自动下载。'));
    if(s.stop_reason)progress.append(el('p','help',reasons[s.stop_reason]||s.stop_reason));
    const legacySourceWait=(s.results||[]).some(r=>r.status==='waiting_user'&&r.error==='publisher_or_campus_access_required');
    const activeWait=(s.results||[]).find(r=>r.status==='waiting_user'&&browserWaits[r.error]);
    if(s.error){const error=legacySourceWait?'下载来源暂不可用。继续原任务后会重试；仍无法取得正文时会处理其他候选。':activeWait?waitInfo(activeWait)[1]:String(s.error).startsWith('METADATA_QUOTE_MISMATCH')?'候选筛选的引文未能对应原始标题或摘要，已有进度已保留。可点击“继续原任务”重试。':s.error;progress.append(el('p','expansion-error',this.connectionNeeded()?'校园浏览器连接尚未建立；尚未打开登录页面。':error));}
    if(s.retry_at)progress.append(el('p','help','下次来源重试：'+new Date(s.retry_at*1000).toLocaleString()));
    const allowed=['planning','discovering','screening','downloading','waiting_sources','opening_platforms','round_planning'].includes(s.phase)?[['pause','暂停'],['cancel','取消']]:
      ['paused','waiting_user','failed'].includes(s.phase)?[['resume','继续原任务'],['cancel','取消']]:s.phase==='partial'?[['continue','继续补检一轮'],['cancel','取消']]:[];
    for(const [cmd,label] of allowed){if(cmd==='continue'&&s.access_policy)continue;const button=el('button','button secondary',label);button.onclick=()=>action(button,()=>this.control(cmd,s));actions.append(button);}
    if(s.phase==='waiting_user'&&!legacySourceWait){
      const modelIssue=String(s.error||'').includes('CODEX'),help=el('button','text-button',modelIssue?'模型登录与设置 ↗':'校园浏览器设置 ↗');
      help.onclick=()=>modelIssue?this.onSettings?.():this.onBrowser?.();actions.append(help);
    }
    this.renderStrategy(force);
    this.renderConnection();
    this.renderResults(s);
    $('expansion-candidate-count').textContent=s.candidate_total?`${this.offset+1}–${this.offset+s.candidates.length} / ${s.candidate_total} 篇`:'0 篇';
    this.renderCandidates(s);
    $('expansion-prev').disabled=this.offset===0;$('expansion-next').disabled=this.offset+s.candidates.length>=s.candidate_total;
    const log=$('expansion-log');log.replaceChildren();
    for(const row of [...s.source_log].reverse()){
      const cause=String(row.error||'').split(': ').pop();
      const info={rate_limited:'来源暂时限流',throttled:'来源请求间隔限制',network_error:'网络请求失败',
        invalid_payload:'来源返回的数据格式异常',invalid_json:'来源未返回可读取的数据',
        http_401:'来源需要有效的接口授权',http_403:'来源拒绝此次查询'}[cause];
      const detail=row.status==='ok'?`返回 ${row.count} 篇`+(row.invalid_count?`，跳过 ${row.invalid_count} 条无效题录`:''):
        (info||row.error||row.status)+(row.retry_at?`，可重试时间 ${new Date(row.retry_at*1000).toLocaleString()}`:'');
      log.append(el('p','help',`${row.provider} · ${row.query} · ${detail}`));
    }
  }
  renderResults(s,force=false){
    const key=JSON.stringify([s.id,s.phase,s.results]);
    if(!force&&this.resultKey===key)return;
    this.resultKey=key;
    const results=$('expansion-results');results.replaceChildren();
    const filter=this.resultFilter.value;
    const rows=s.results.filter(row=>filter==='all'||filter===row.status);
    if(!rows.length)results.append(el('p','muted','当前筛选没有结果。'));
    for(const row of rows){
      const item=el('article','expansion-paper');
      const wait=row.status==='waiting_user'?waitInfo(row):null;
      const connectionLost=connectionErrors.has(row.error);
      const label=row.error==='publisher_or_campus_access_required'?'来源暂不可用':row.status==='waiting_user'&&connectionLost?'等待浏览器连接':wait?wait[0]:outcomes[row.status]||row.status;
      item.append(el('strong','',row.title),el('span','tag '+row.status,label));
      if(row.error)item.append(el('p','help',connectionLost?'浏览器尚未连接；这不是机构登录提示。':wait?wait[1]:downloadErrors[row.error]||row.error));
      if(row.next_action?.message&&!connectionLost&&row.error!=='publisher_or_campus_access_required'&&!wait)item.append(el('p','help',row.next_action.message));
      const retries=row.diagnostics?.automatic_retry;if(retries)item.append(el('p','help',`本篇自动尝试 ${retries.attempts} 次（最多 ${retries.max_attempts} 次，受本篇时间预算限制）${retries.exhausted?'；未取得有效 PDF，不计入新增成功。':'。'}`));
      const url=row.pdf_url||(row.status==='waiting_user'&&row.next_action?.url)||(row.status==='failed'&&row.doi&&'https://doi.org/'+row.doi);
      if(url&&safeURL(url)){
        const a=el('a','text-button',row.pdf_url?'打开 PDF ↗':'打开出版商页面 ↗');a.href=safeURL(url);a.target='_blank';a.rel='noopener';item.append(a);
      }
      if(row.retryable_in_session){
        const retry=el('button','text-button','重试下载');retry.type='button';
        retry.onclick=()=>action(retry,async()=>{
          if(!await this.startPrompt.ask('已检查，重试下载'))return;
          if(this.session?.id!==s.id||this.session.revision!==s.revision)throw Error('任务已切换，请重新核对候选。');
          const key=JSON.stringify(['retry',s.id,s.revision,row.paper_id,row.job_id]);
          await this.accessPanel.apply('retry-downloads',{expected_revision:s.revision,paper_ids:[row.paper_id],request_id:this.accessPanel.requestID(key)},s.id);
        });item.append(retry);
      }
      results.append(item);
    }
  }
  renderCandidates(s){
    const key=JSON.stringify([s.id,s.phase,s.offset,s.candidates]);
    if(this.candidateKey===key&&this.checksForPage===this.accessPanel?.paperChecks)return;
    this.candidateKey=key;this.checksForPage=this.accessPanel?.paperChecks;
    const candidates=$('expansion-candidates');candidates.replaceChildren();
    this.candidateSection.querySelector('.expansion-page-choices')?.remove();
    candidates.scrollTop=0;
    this.accessPanel?.paperChecks?.clear();
    for(const p of s.candidates){const item=el('article','expansion-paper');item.append(el('strong','',p.title),el('span','tag',categories[p.classification]||'等待筛选'),el('p','help',[p.year,p.doi].filter(Boolean).join(' · ')),el('p','',p.reason||'等待按已确认策略判断。'));
      if(s.phase==='access_review'){const choice=this.accessPanel?.paperChoice(p);if(choice)item.append(choice);}
      if(p.matched_conditions?.length)item.append(el('p','help','匹配条件：'+p.matched_conditions.join('；')));
      const detail=el('details'),summary=el('summary','','摘要与检索来源');detail.append(summary,el('p','',p.abstract||'暂无摘要'),el('p','help',(p.sources||[]).map(x=>x.provider+' / '+x.query_id).join('；')));item.append(detail);candidates.append(item);}
    if(s.phase==='access_review'&&this.accessPanel?.platformFor)candidates.before(this.accessPanel.pageControls());
  }
  async control(cmd,session){
    if(this.controlling||this.selecting)return;this.controlling=true;
    const epoch=this.loadEpoch=(this.loadEpoch||0)+1;
    try{
      if(['resume','continue'].includes(cmd)&&session.confirmed_revision){
        this.resumeAfterConnection=null;
        if(!await this.startPrompt.ask('已检查，继续检索'))return;
      }
      if(epoch!==this.loadEpoch||this.session?.id!==session.id||this.session.revision!==session.revision)throw Error('任务已更新，请检查当前进度后再继续。');
      const updated=await readerAPI(`/expansions/${session.id}/control/${cmd}`,{method:'POST',body:{expected_revision:session.revision}});
      if(epoch!==this.loadEpoch||this.session?.id!==session.id)return;
      this.session=updated;
      this.render();await this.history();
    }finally{this.controlling=false;}
  }
}
