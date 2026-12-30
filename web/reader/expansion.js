import {api, readerAPI} from './api.js';
import {ScienceDirectHandoff, isScienceDirectGate} from './sciencedirect_handoff.js?v=0.5.3';
import {recoveryButton} from './local_recovery.js?v=0.5.0';
import {$, el, action, notice, safeURL, recalled, remember} from './ui.js';
import {ExpansionProgress} from './expansion_progress.js?v=0.5.4';
import {BrowserStartPrompt} from './browser_start_prompt.js?v=0.5.1';
import {browserControls, browserPicker, browserSelection} from './expansion_browser.js';
import {ExpansionGuide} from './expansion_guide.js?v=0.5.1';
import {typeMenu, filterCounts, publicationLine, publicationErrors, proofSummary, lookupHint, candidateAssessment} from './expansion_materials.js?v=0.5.4';
import {ExpansionAccessPanel} from './expansion_access.js?v=0.5.3';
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
const waitInfo=row=>isScienceDirectGate(row)
  ?['等待网站验证','已停止自动重试。若验证反复出现，请关闭验证页，改用日常浏览器。']
  :row.error==='institution_login_required'&&!row.diagnostics?.access_checks?.some(c=>c.outcome==='login'&&c.evidence?.confirmed)
  ?['登录状态未核实','这条历史暂停记录未保存明确的登录证据；任务恢复时会自动复核当前页面。']
  :browserWaits[row.error];
const transientBrowserErrors=['download_timeout','browser_command_timeout','browser_evaluation_failed','browser_download_failed','article_pdf_link_not_ready','pdf_navigation_timeout','pdf_document_not_ready','pdf_document_changed','pdf_fetch_timeout','pdf_fetch_failed','pdf_chunk_incomplete','unconfirmed_login_gate','login_prompt_cleared'];
const downloadErrors={expected_doi_required_for_automatic_verification:'PDF 身份待核实，不计入新增。',doi_not_found_in_front_matter:'已取得 PDF，但首页未找到匹配的 DOI，身份仍待核验，不计入新增。',doi_mismatch:'PDF 的 DOI 与目标论文不一致，不计入新增。',...Object.fromEntries(transientBrowserErrors.map(code=>[code,'浏览器页面或传输暂未就绪，未取得有效正文；不能据此判断需要登录。'])),source_access_blocked:'部分来源拒绝访问，暂未取得可核验正文；此项不计入成功篇数。',no_verified_pdf_available:'暂未取得可核验正文。',rate_limited:'下载来源限流，当前尝试未取得正文。',timeout:'下载来源请求超时。',publisher_or_campus_access_required:'下载来源访问失败，尚未确认存在登录要求。'};
Object.assign(downloadErrors,{
  ...publicationErrors,
  publisher_pdf_link_absent:'已确认论文页面，未找到可用的 PDF 入口。',
  publisher_link_changed:'出版商页面或文件链接已变化。',
  publisher_pdf_not_returned:'出版商未返回 PDF，请核对访问权限。',
  publisher_access_required:'请确认已登录，并有权访问这篇论文。',
  publisher_redirect_requires_user:'出版商页面发生跳转，请核对登录状态。',
  publisher_transfer_failed:'出版商文件传输未完成。',
  publisher_transfer_timeout:'出版商文件传输超时。',
  publisher_http_error:'出版商暂时无法提供文件。',
  prior_source_blocked:'此前来源拒绝当前请求，本次已跳过。',
  arxiv_edition_not_found:'较新版本已更改题名，未找到与原题录匹配的历史版。',
  https_public_url_required:'原链接未使用 HTTPS，尚未取得可安全核验的公开版。',
  source_temporarily_unavailable:'来源服务器暂不可用，请稍后复查。',
  index_unavailable:'索引暂时无法连接，未能核对其他公开版本。',
  doi_required_for_verified_download:'缺少 DOI，旧记录未核验正文。若有机构库链接，可重试下载。',
  repository_pdf_not_listed:'页面未列出可识别的正文 PDF，请打开来源页核对。',
  repository_multiple_files:'机构库列出多份 PDF，请在来源页确认正文版本。',
  abstract_collection:'来源返回整本摘要集，未取得所选论文的完整正文。',
  report_cover_unreadable:'技术报告封面没有可供核验的文本。请核对文件是否缺页、损坏或属于扫描版。',
  repository_record_mismatch:'机构库的记录编号或题名与题录不符。',
  repository_author_mismatch:'作者与题录不符或无法从封面确认。',
  repository_year_mismatch:'未能核实题录年份，请核对来源页与封面。',
  repository_thesis_unverified:'未能从封面确认这是学位论文。',
  repository_doi_conflict:'来源含有 DOI，请核对目标文献的标识。',
  repository_metadata_incomplete:'机构库页面缺少可用于核验的题录信息。',
  repository_http_error:'机构库未返回正文，请查看来源页或稍后重试。',
  repository_page_too_large:'来源页面超出读取限制。',
  partial_download:'PDF 传输不完整，请重试。',not_a_pdf:'下载内容不是 PDF。',
  suspicious_pdf:'疑似预览或附件，尚未确认正文。',title_mismatch:'封面题名与题录不符。'
});
const reasons = {already_in_library:'指定文献已有核验通过的正文',target_reached:'已达到目标篇数',download_budget:'本轮下载尝试额度已用完',candidate_budget:'本轮候选筛选额度已用完',
  request_budget:'本轮元数据请求额度已用完',sources_unavailable:'剩余数据源暂不可用',candidates_exhausted:'已确认策略下的候选已检索完'};
const lines = value => value.split('\n').map(x=>x.trim()).filter(Boolean);
const connectionErrors=new Set(['browser_connection_required','browser_disconnected','browser_connection_failed','browser_connection_timeout','browser_worker_unavailable','browser_operation_timeout']);

export class ExpansionWorkspace {
  constructor({onProcess,onSettings}) {
    this.onProcess=onProcess;
    this.onSettings=onSettings;
    this.session=null;
    this.initialized=false;
    this.dirty=false;
    this.offset=0;
    this.busy=false;
    this.browserRequest=0;
  }
  async init() {
    if (this.initialized) return;
    this.initialized=true;
    const root=$('view-expansion');
    root.innerHTML=`<div class="page-heading"><div><span class="eyebrow">从模糊想法到可读原文</span><h1>文献扩充</h1><p class="muted">描述需求 → 核对策略 → 自动检索、筛选与下载</p></div><select id="expansion-history" aria-label="扩充任务历史"><option value="">新建扩充任务</option></select></div>
      <div class="expansion-grid"><aside><form id="expansion-form" class="page-card"><h2>想找哪些文献？</h2><label for="expansion-prompt">研究需求</label><textarea id="expansion-prompt" rows="6" maxlength="20000" required placeholder="例如：想找能反复使用、压缩后恢复形状的蜂窝超材料，重点看吸能和结构设计。"></textarea><label for="expansion-count">新增下载篇数</label><input id="expansion-count" type="number" min="1" step="1" value="10" required><p class="help">已有正文不占名额；失败自动替补。下载后仅入库，解读由你另行选择。</p><button id="expansion-create" class="button primary full">生成检索策略</button></form>
      <section class="page-card expansion-controls"><h2>任务进度</h2><div id="expansion-progress" aria-live="polite">生成并确认策略后开始。</div><div id="expansion-actions" class="inline-actions"></div><button id="expansion-process" class="button secondary full">前往文献处理 ↗</button></section></aside>
      <div class="expansion-main"><section class="page-card"><h2>检索策略</h2><p class="help">确认前只规划策略，不检索或下载。可编辑范围与各组查询。</p><div id="expansion-strategy">在左侧描述你的需求。</div></section><section class="page-card"><h2>下载结果</h2><div id="expansion-results" aria-live="polite"></div></section><section class="page-card"><div class="section-heading"><h2>候选与筛选理由</h2><span id="expansion-candidate-count" class="tag"></span></div><p class="help">相关性来自标题和摘要筛选，不代表已完成全文核读。</p><div id="expansion-candidates"></div><div class="inline-actions"><button id="expansion-prev" class="button secondary">上一页</button><button id="expansion-next" class="button secondary">下一页</button></div></section><details class="page-card"><summary>检索记录与来源状态</summary><div id="expansion-log"></div></details></div></div>`;
    const liveRoot=el('section');liveRoot.id='expansion-live';root.querySelector('.page-heading').after(liveRoot);
    this.scope=typeMenu('检索资料类型');
    this.scope.id='expansion-scope';
    const scopeLabel=el('label','','检索资料类型');
    scopeLabel.htmlFor=this.scope.id;
    this.scopeHelp=el('p','help');
    const count=$('expansion-count'),hint=count.nextElementSibling;
    const defaultHint=hint.textContent;
    this.updateLookup=()=>{
      const kind=lookupHint($('expansion-prompt').value);
      const chapters=kind==='ISBN'&&this.scope.value==='chapter';
      const single=!!kind&&!chapters;
      if(single!==count.readOnly){
        if(single)this.topicCount=count.value;
        count.readOnly=single;
        count.value=single?'1':this.topicCount||'10';
      }
      count.labels[0].textContent=single?'指定资料数量':chapters?'最多下载章节数':'新增下载篇数';
      hint.textContent=single?'仅查找指定的 1 条记录，已有正文会直接复用。':
        chapters?'只查找这个 ISBN 所属的章节。可在候选列表中逐章勾选。':defaultHint;
      $('expansion-create').textContent=kind?'核对指定文献':'生成检索策略';
    };
    $('expansion-prompt').addEventListener('input',this.updateLookup);
    this.scope.onchange=()=>{
      this.scopeHelp.textContent=({
        book:'可输入书名、专业主题或单个 ISBN。整书以版本为单位，目录与样章不计入下载。',
        chapter:'可输入章节主题或所属图书的 ISBN。优先从本机同版整书定位，按章核验题名、DOI 和页码。',
        thesis:'检索学位论文。无 DOI 的公开学位论文可按机构库和封面核验。',
        article:'只检索期刊及会议论文，包括综述。'
      })[this.scope.value]||'可直接输入一个 ISBN、DOI 或 EPrints 机构库链接，核对后再下载。';
      this.updateLookup();
    };
    this.scope.onchange();
    $('expansion-form').querySelector('h2').after(scopeLabel,this.scope,this.scopeHelp);
    const accessRoot=el('section','page-card expansion-access');accessRoot.id='expansion-access';accessRoot.hidden=true;root.querySelector('.expansion-main').prepend(accessRoot);
    this.accessPanel=new ExpansionAccessPanel(accessRoot,this);
    const main=root.querySelector('.expansion-main');
    this.recent=el('section','page-card expansion-recent');
    this.recent.append(el('h2','','最近的扩充任务'),el('p','help','正在读取任务记录…'));main.prepend(this.recent);
    this.resultSection=$('expansion-results').closest('section');
    this.candidateSection=$('expansion-candidates').closest('section');
    this.kindFilter=typeMenu('筛选候选资料类型','all',true);
    this.kindFilter.id='expansion-kind-filter';
    this.kindFilter.onchange=()=>action(this.kindFilter,async()=>{
      if(!this.session)return;
      try{await this.load(this.session.id,false,0,this.kindFilter.value);}
      finally{this.kindFilter.value=this.session?.kind||'all';}
    });
    this.candidateSection.querySelector('.section-heading').after(this.kindFilter);
    this.candidateSection.querySelector('.help').textContent='按资料类型查看全部分页。题录初筛只用于选择下载，引用时请核对全文。';
    this.strategySection=$('expansion-strategy').closest('section');
    this.strategySection.classList.add('expansion-strategy');
    this.strategyToggle=el('button','text-button','展开策略');this.strategyToggle.type='button';
    this.strategyToggle.onclick=()=>this.showStrategy($('expansion-strategy').hidden);
    this.strategySection.querySelector('h2').append(this.strategyToggle);
    this.resultFilter=el('select');this.resultFilter.setAttribute('aria-label','筛选下载结果');
    for(const [value,label] of [['all','全部结果'],['success','新增成功'],['manual','待手动获取'],['failed','未取得正文'],['waiting_user','等待处理'],['existing','已有正文'],['reserved','等待下载']]){
      this.resultFilter.append(new Option(label,value));
    }
    this.resultFilter.onchange=()=>this.renderResults(this.session,true);
    this.resultSection.querySelector('h2').append(this.resultFilter);
    this.header=root.querySelector('.page-heading .muted');this.updateSections(null);
    this.guide=new ExpansionGuide(this);
    main.prepend(this.guide.root);
    $('expansion-history').before(this.guide.toggle,recoveryButton());
    this.live=new ExpansionProgress(liveRoot,()=>this.poll().catch(()=>{}));
    $('expansion-form').onsubmit=event=>{event.preventDefault(); action($('expansion-create'),()=>this.create());};
    $('expansion-process').onclick=()=>action(null,()=>this.onProcess(this.session));
    const connection=el('section','page-card expansion-browser');connection.id='expansion-browser';
    this.preferredBrowser=recalled('expansion-browser',null);
    const choose=id=>this.chooseBrowser(id);
    this.picker=browserPicker(choose);
    connection.append(el('h2','','浏览器连接'),this.picker.label);
    const message=el('p','help');message.id='expansion-browser-message';message.setAttribute('role','status');connection.append(message);
    const buttons=el('div','inline-actions');
    for(const [id,label,callback] of [
      ['expansion-browser-connect','连接浏览器',()=>this.connectBrowser(false)],
      ['expansion-browser-reconnect','重新连接',()=>this.connectBrowser(true)],
      ['expansion-browser-disconnect','断开连接',()=>this.disconnectBrowser()],
      ['expansion-browser-refresh','刷新连接状态',()=>this.refreshBrowser(true)]
    ]){const button=el('button','button secondary',label);button.id=id;button.type='button';button.onclick=()=>action(null,callback);buttons.append(button);}
    this.accessHint=el('p','help');
    connection.append(this.accessHint);
    connection.append(buttons);$('expansion-form').after(connection);
    this.scienceDirect=new ScienceDirectHandoff(this,connection,liveRoot);
    this.startPrompt=new BrowserStartPrompt({refresh:()=>this.refreshBrowser(true),connect:()=>this.connectBrowser(false),
      disconnect:()=>this.disconnectBrowser(),choose});
    this.renderConnection();this.refreshBrowser(true).catch(()=>notice('浏览器状态暂时无法读取，可手动刷新；仍可先编辑检索策略。',true));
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
    this.recent.hidden=!!s||!!(this.guide&&!this.guide.root.hidden&&!this.knownSessions?.length);
    this.strategySection.hidden=!s;
    this.resultSection.hidden=!s?.results?.length;
    this.candidateSection.hidden=!s?.candidate_total;
    $('expansion-log').closest('details').hidden=!s?.source_log?.length;
    const awaiting=s?.phase==='strategy_review';
    $('expansion-progress').closest('section').hidden=!s||awaiting;
    this.strategySection.querySelector('.help').hidden=!editable||!!s?.lookup;
    this.strategySection.querySelector('h2').firstChild.textContent=s?.lookup&&awaiting?'核对指定文献':'检索策略';
    this.strategySection.classList.toggle('confirming',awaiting);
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
    this.guide.firstVisit(!!this.knownSessions.length||!!new URLSearchParams(location.search).get('expansion'));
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
    const document_scope=strategy ? strategy.document_scope||'all' : this.scope?.value||'all';
    const body={prompt,target_count,strategy,document_scope};
    const key=JSON.stringify(body);
    if(this.createKey!==key) {this.createKey=key;this.requestID=crypto.randomUUID();}
    this.creating=true;const epoch=this.loadEpoch=(this.loadEpoch||0)+1;
    try{
      const session=await readerAPI('/expansions',{method:'POST',body:{...body,request_id:this.requestID}});
      if(epoch!==this.loadEpoch)return;
      this.session=session;syncExpansionRoute(session.id);
      this.guide?.show(false);
    }finally{this.creating=false;}
    this.requestID=null;this.createKey=null;this.dirty=false;this.offset=0;
    this.render(true);await this.history();
  }
  async load(id,force=false,offset=force?0:this.offset,kind=force?'all':this.session?.kind||'all') {
    const epoch=this.loadEpoch=(this.loadEpoch||0)+1;
    if(force||offset!==this.offset||kind!==this.session?.kind)this.selecting=true;
    const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),20000);
    try{
      const params=new URLSearchParams({offset,kind});
      const session=await readerAPI('/expansions/'+encodeURIComponent(id)+'?'+params,{signal:controller.signal});
      if(epoch!==this.loadEpoch)return;
      this.offset=session.offset??offset;this.session=session;syncExpansionRoute(session.id);this.live?.received();
      if(force){
        this.recent?.replaceChildren();
        if(this.guide&&!this.guide.root.hidden)this.guide.show(false);
        if(session.lookup&&!$('expansion-prompt').value.trim())this.fillLookup(session);
      }
      $('expansion-history').value=id;this.render(force);
      if(this.connectionNeeded())await this.refreshBrowser();
    }catch(error){
      if(epoch!==this.loadEpoch)return;
      $('expansion-history').value=this.session?.id||'';this.live?.failed(error);throw error;
    }
    finally{clearTimeout(timer);if(epoch===this.loadEpoch)this.selecting=false;}
  }
  connectionNeeded() { return this.session?.phase==='waiting_user'&&(this.session.results||[]).some(r=>r.status==='waiting_user'&&connectionErrors.has(r.error)&&!(r.regular_url&&this.session.sciencedirect_manual)); }
  focusBrowser() {
    $('expansion-browser').scrollIntoView({block:'center'});
    const picker = this.picker;
    const focus = !picker.label.hidden && !picker.select.disabled ? picker.select : $('expansion-browser-refresh');
    focus.focus({preventScroll:true});
  }
  chooseBrowser(id) {
    if (this.browserBusy || browserControls(this.browserState).active) return;
    const options = this.browserState?.options;
    if (!options?.browsers.some(choice=>choice.id===id && choice.available)) return;
    this.preferredBrowser = id;
    remember('expansion-browser',id);
    this.setBrowser({...this.browserState,error:null}, options);
  }
  setBrowser(state, options = this.browserState?.options) {
    this.browserState=browserSelection(state,options,this.preferredBrowser);
    this.renderConnection();
    this.startPrompt?.update(this.browserState);
  }
  renderConnection() {
    this.scienceDirect?.updateSettings();
    const panel=$('expansion-browser');if(!panel)return;
    panel.hidden=false;
    const state=this.browserState||{status:'disconnected'},status=state.status;
    const {message,name,active,unavailable}=browserControls(state);
    this.picker?.render(state,!!this.browserBusy);
    $('expansion-browser-message').textContent=this.browserBusy?'正在更新连接…':this.browserState?message:'正在检查本机浏览器…';
    if (this.accessHint) {
      this.accessHint.textContent = state.scihub_fallback ? '学校通道未取得有效 PDF 时自动尝试 Sci-Hub。' :
        state.can_search_without_browser && !active ? '可以暂不连接，先检索并尝试获取公开全文。' :
        active ? '如需切换浏览器，请先断开连接。' : '';
      this.accessHint.hidden=!this.accessHint.textContent;
    }
    const connect=$('expansion-browser-connect');
    connect.textContent=this.connectionNeeded()?'连接并继续原任务':'手动连接 '+name;
    connect.hidden=active&&!(status==='connected'&&this.connectionNeeded());
    connect.disabled=!!this.browserBusy||!this.browserState||unavailable||status==='unknown'||!!state.busy;
    const disconnect=$('expansion-browser-disconnect');
    disconnect.hidden=!active;
    disconnect.disabled=!!this.browserBusy||!!state.busy;
    $('expansion-browser-reconnect').disabled=!!this.browserBusy||!!state.busy||unavailable;
    $('expansion-browser-reconnect').hidden=(!state.error&&status!=='connecting')||status==='unknown'||unavailable;
    $('expansion-browser-refresh').disabled=!!this.browserBusy||!!this.scanningBrowsers;
  }
  async refreshBrowser(scan=false) {
    if(this.browserBusy)return this.browserState;
    if(!scan&&this.scanningBrowsers)return this.browserState;
    const request=++this.browserRequest;
    this.scanningBrowsers=scan;
    this.renderConnection();
    try{
      const [state,options]=await Promise.all([
        api('/browser/status'),
        scan?api('/browser/options').catch(error=>{
          if(error.status===404)return null;
          throw error;
        }):this.browserState?.options
      ]);
      if(request!==this.browserRequest)return this.browserState;
      this.setBrowser(state,options);
    }catch(error){
      if(request!==this.browserRequest)return this.browserState;
      this.setBrowser({status:'unknown',error:'browser_status_unavailable'});
      throw error;
    }finally{
      if(request===this.browserRequest){this.scanningBrowsers=false;this.renderConnection();}
    }
    await this.resumeConnected();
    return this.browserState;
  }
  async disconnectBrowser() {
    if(this.browserBusy)return this.browserState;
    this.resumeAfterConnection=null;
    this.browserRequest++;
    this.browserBusy=true;this.scanningBrowsers=false;this.renderConnection();
    try{
      const current=await api('/browser/status');
      if(current.busy)throw Error('浏览器正在执行任务，请等待当前操作完成后再断开。');
      const state=await api('/browser/disconnect',{method:'POST'});
      this.setBrowser({...state,scihub_fallback:current.scihub_fallback});
      return this.browserState;
    }finally{this.browserBusy=false;this.renderConnection();}
  }
  async connectBrowser(reconnect) {
    if(this.browserBusy)return this.browserState;
    this.browserRequest++;
    this.scanningBrowsers=false;
    this.browserBusy=true;this.resumeAfterConnection=this.connectionNeeded()&&!this.startPrompt?.open?this.session.id:null;this.renderConnection();
    try{
      let state=await api('/browser/status');
      const browser=this.browserState?.selected?.id;
      const fallback=state.scihub_fallback;
      if(reconnect&&state.busy)throw Error('浏览器正在执行任务，请等待当前操作完成后再重新连接。');
      if(browser&&state.browser&&state.browser!==browser&&browserControls(state).active){
        this.setBrowser(state);
        throw Error('当前连接已变化，请确认浏览器或断开后重新选择。');
      }
      if(reconnect&&state.status!=='disabled')state=await api('/browser/disconnect',{method:'POST'});
      if(!browserControls(state).active&&(browser||state.status!=='disabled')){
        state=await api('/browser/connect',{method:'POST',body:browser?{browser}:undefined});
      }
      this.setBrowser({...state,scihub_fallback:fallback});
      if(!browserControls(state).active)this.resumeAfterConnection=null;
    }catch(error){
      this.resumeAfterConnection=null;
      throw error;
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
  fillLookup(s) {
    this.scope.value=s.strategy.document_scope||'all';
    $('expansion-prompt').value=s.prompt;
    this.scope.onchange();
    $('expansion-count').value=s.target_count;
  }
  renderIdentifier(root,s,editable) {
    const type={isbn:'ISBN',doi:'DOI',eprints:'机构库记录'}[s.lookup.kind];
    const material=typeMenu('资料范围',s.strategy.document_scope||'all');
    root.append(el('strong','',type+' · '+s.lookup.value),
      el('p','help',material.selectedOptions[0].textContent+' · 目标 '+s.target_count+' 条。按指定标识查找，核验全文后才计入新增。'));
    if(!editable)return;
    const confirm=el('button','button primary','确认并获取题录');
    confirm.type='button';confirm.id='expansion-confirm';
    confirm.onclick=()=>action(confirm,async()=>{
      if(this.selecting||this.saving)return;
      this.saving=true;
      const epoch=this.loadEpoch=(this.loadEpoch||0)+1;
      try{
        const publicLookup=s.access_policy&&(s.lookup.kind==='eprints'||s.strategy.document_scope==='book'
          ||s.sciencedirect_manual&&s.lookup.kind==='doi'&&s.lookup.value.startsWith('10.1016/'));
        if(!publicLookup&&!await this.startPrompt.ask('确认并获取题录'))return;
        if(this.loadEpoch!==epoch)return;
        const result=await readerAPI('/expansions/'+encodeURIComponent(s.id)+'/confirm',{
          method:'POST',body:{expected_revision:s.revision}
        });
        if(epoch!==this.loadEpoch)return;
        this.session=result;this.render(true);await this.history();
      }finally{this.saving=false;}
    });
    const edit=el('button','text-button','修改检索内容');
    edit.type='button';
    edit.onclick=()=>{
      this.fillLookup(s);
      this.clear();$('expansion-prompt').focus();
    };
    const controls=el('div','inline-actions');controls.append(confirm,edit);root.append(controls);
  }
  renderStrategy(force=false) {
    const s=this.session,root=$('expansion-strategy');
    if(!s){root.textContent='在左侧描述你的需求。';return;}
    if(!s.strategy){root.textContent=s.error||'正在生成可编辑的检索策略…';return;}
    const editable=(s.phase==='strategy_review'&&!s.confirmed_revision)||s.phase==='round_strategy_review';
    const key=s.id+':'+s.revision+':'+editable;
    if(!force&&this.strategyKey===key)return;
    this.strategyKey=key;this.dirty=false;root.replaceChildren();
    if(s.lookup&&s.phase!=='round_strategy_review')return this.renderIdentifier(root,s,editable);
    const form=el('form','expansion-strategy-form'),fieldset=el('fieldset');fieldset.disabled=!editable;
    const plan=s.phase==='round_strategy_review'?s.round_proposal:s.strategy;
    const material=el('div','expansion-field');
    const scope=typeMenu('策略资料类型',plan.document_scope||'all');
    scope.id='expansion-strategy-scope';scope.name='document_scope';
    const scopeLabel=el('label','','策略资料类型');scopeLabel.htmlFor=scope.id;
    material.append(scopeLabel,scope,el('p','help','单独检索整书、章节或学位论文时，缺摘要的记录可按完整题名和题录初筛。全部类型模式下可在筛选后手动选取。'));
    fieldset.append(material);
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
      reuse.onclick=()=>action(reuse,async()=>{this.fillLookup({...s,strategy:plan});await this.create(plan);});form.append(reuse);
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
      plan.document_scope=form.elements.namedItem('document_scope').value;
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
    this.scienceDirect?.render(s);
    this.live?.render(s?.phase==='strategy_review'?null:s);
    if(!s){progress.textContent='生成并确认策略后开始。';this.strategyKey=null;this.candidateKey=null;this.renderStrategy(true);this.renderConnection();$('expansion-results').replaceChildren();$('expansion-candidates').replaceChildren();return;}
    progress.replaceChildren(el('strong','',phases[s.phase]||s.phase));
    if(s.phase==='cancelled'){
      progress.append(el('p','help','当前查看的是已取消的历史任务，已保存结果仍保留。右上角可切换到正在进行的新任务。'));
      const newer=this.knownSessions?.find(x=>x.id!==s.id&&!['cancelled','completed'].includes(x.phase)&&x.prompt?.trim()===s.prompt?.trim()&&(x.updated_at||'')>(s.updated_at||''));
      if(newer){const button=el('button','button primary','查看最新同主题任务');button.onclick=()=>action(button,()=>this.load(newer.id,true));progress.append(button);}
    }
    const historyOption=[...$('expansion-history').options].find(o=>o.value===s.id);
    if(historyOption)historyOption.textContent=`${phases[s.phase]||s.phase} · ${s.counts.success}/${s.target_count} · ${s.prompt.slice(0,38)}`;
    if(s.history_recheck){
      const checked=s.counts.success+s.counts.existing+s.counts.failed;
      const shared=s.history_recheck.shared_files||0;
      progress.append(el('p','',`历史全文复查 · 已检查 ${checked} / ${s.target_count} 篇`),
        el('p','help',`新增 ${s.counts.success} · 本机已有 ${s.counts.existing-shared} · 共用正文 ${shared} · 未取得有效正文 ${s.counts.failed} · 待检查 ${Math.max(0,s.target_count-checked)}`),
        el('p','help','仅复查原任务已尝试的论文。原任务和下一轮确认保持不变，复查后不自动解读。'));
    }else progress.append(el('p','',`新增成功 ${s.counts.success} / ${s.target_count} 篇 · 还差 ${s.remaining} 篇`),
      el('p','help',`已有正文 ${s.counts.existing} · 失败 ${s.counts.failed} · 待下载 ${s.counts.reserved}`),
      el('p','help',`第 ${s.round||1} 轮 · 筛选 ${s.limits.candidates==null?`${s.used.candidates} 篇（不设上限）`:`${s.used.candidates}/${s.limits.candidates}`} · 下载尝试 ${s.used.attempts}/${s.limits.attempts} · 元数据请求 ${s.limits.requests==null?`${s.used.requests} 次（不设上限）`:`${s.used.requests}/${s.limits.requests}`}`));
    const discovery=s.discovery_progress;
    for(const t of (s.active_transfers?.length?s.active_transfers:(s.active_transfer?[s.active_transfer]:[]))){
      const paper=s.results?.find(r=>r.paper_id===t.paper_id);
      progress.append(el('p','transfer-now','正在接收正文　'+(t.received_bytes/1048576).toFixed(2)+' MB　'+(paper?.title||t.paper_id)));
    }
    if(s.related){
      progress.append(el('p','help','范围已锁定为引文追溯所选论文。已有正文会跳过，失败不补入未选论文，也不会启动解读。'));
      actions.append(el('button','text-button','回到引文追溯'));
      actions.lastElementChild.onclick=()=>document.dispatchEvent(new CustomEvent('citation-open',{detail:{id:s.related.seed}}));
    }
    if(discovery&&!s.related&&s.phase==='discovering'){
      const initial=discovery.initial_done<discovery.initial_total;
      progress.append(el('p','help',initial?`首轮检索 ${discovery.initial_done}/${discovery.initial_total} 路，已找到 ${discovery.found} 篇候选。完成首轮后筛选相关性，通过后自动下载。`:`已找到 ${discovery.found} 篇候选，已筛选 ${discovery.screened} 篇；正在安排下一批筛选或下载。`));
    }
    if(s.phase==='screening')progress.append(el('p','help','正在核对候选的标题、摘要和已确认条件；通过相关性筛选后自动下载。'));
    if(s.stop_reason)progress.append(el('p','help',reasons[s.stop_reason]||s.stop_reason));
    const legacySourceWait=(s.results||[]).some(r=>r.status==='waiting_user'&&r.error==='publisher_or_campus_access_required');
    const activeWait=(s.results||[]).find(r=>r.status==='waiting_user'&&(browserWaits[r.error]||isScienceDirectGate(r)));
    if(s.error){const error=legacySourceWait?'下载来源暂不可用。继续原任务后会重试；仍无法取得正文时会处理其他候选。':activeWait?waitInfo(activeWait)[1]:String(s.error).startsWith('METADATA_QUOTE_MISMATCH')?'候选筛选的引文未能对应原始标题或摘要，已有进度已保留。可点击“继续原任务”重试。':s.error;progress.append(el('p','expansion-error',this.connectionNeeded()?'校园浏览器连接尚未建立；尚未打开登录页面。':error));}
    if(s.retry_at)progress.append(el('p','help','下次来源重试：'+new Date(s.retry_at*1000).toLocaleString()));
    const allowed=['planning','discovering','screening','downloading','waiting_sources','opening_platforms','round_planning'].includes(s.phase)?[['pause','暂停'],['cancel','取消']]:
      ['paused','waiting_user','failed'].includes(s.phase)?[['resume','继续原任务'],['cancel','取消']]:s.phase==='partial'?[['continue','继续补检一轮'],['cancel','取消']]:[];
    for(const [cmd,label] of allowed){if(cmd==='continue'&&(s.access_policy||s.related||s.history_recheck))continue;const button=el('button','button secondary',label);button.onclick=()=>action(button,()=>this.control(cmd,s));actions.append(button);}
    if(s.phase==='waiting_user'&&!legacySourceWait&&!isScienceDirectGate(activeWait)&&!s.results?.some(r=>r.manual_imported)){
      const modelIssue=String(s.error||'').includes('CODEX'),help=el('button','text-button',modelIssue?'模型登录与设置 ↗':'校园浏览器设置 ↗');
      help.onclick=()=>modelIssue?this.onSettings?.():this.focusBrowser();actions.append(help);
    }
    this.renderStrategy(force);
    this.renderConnection();
    this.renderResults(s);
    const filtered=s.filtered_total??s.candidate_total;
    filterCounts(this.kindFilter,s);
    $('expansion-candidate-count').textContent=filtered?`${this.offset+1}–${this.offset+s.candidates.length} / ${filtered} 条`:'0 条';
    this.renderCandidates(s);
    $('expansion-prev').disabled=this.offset===0;$('expansion-next').disabled=this.offset+s.candidates.length>=filtered;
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
  retryRows(s,rows,button){
    return action(button,async()=>{
      if(!rows.length)return;
      const review=(s.phase==='round_review'&&s.execution_status==='waiting_user')||Boolean(s.history_recheck&&s.phase==='partial');
      if(!review&&!(s.sciencedirect_manual&&rows.every(r=>r.regular_url))&&!await this.startPrompt.ask('已检查，重试下载'))return;
      if(this.session?.id!==s.id||this.session.revision!==s.revision)throw Error('任务已切换，请重新核对候选。');
      const key=JSON.stringify(['retry',s.id,s.revision,s.round,rows.map(r=>[r.paper_id,r.job_id])]);
      await this.accessPanel.apply(review?'recheck-failed':'retry-downloads',{expected_revision:s.revision,
        ...(review?{expected_round:s.round}:{}),paper_ids:rows.map(r=>r.paper_id),request_id:this.accessPanel.requestID(key)},s.id);
    });
  }
  relatedBookLookup(item,row){
    if(!['book','chapter'].includes(row.work_kind)||!Array.isArray(row.isbns)||!row.isbns.length)return;
    const numbers=row.isbns.filter(code=>/^97[89]\d{10}$/.test(code));
    if(!numbers.length)return;
    const next=row.work_kind==='chapter'?'book':'chapter';
    const label=next==='book'?'查找所属整书':'查找本书章节';
    const find=el('button','text-button',label);
    find.type='button';
    let choice;
    if(numbers.length>1){
      choice=el('select');
      choice.setAttribute('aria-label',label+'使用的 ISBN');
      for(const isbn of numbers)choice.append(new Option('ISBN '+isbn,isbn));
      item.append(choice);
    }else find.title='ISBN '+numbers[0];
    find.onclick=()=>{
      const isbn=choice?.value||numbers[0];
      const draft=$('expansion-prompt').value.trim();
      if(draft&&draft!==this.session?.prompt&&lookupHint(draft)!=='ISBN'&&
         !window.confirm('替换新检索框中尚未提交的文字？'))return;
      this.fillLookup({prompt:'ISBN '+isbn,target_count:next==='book'?1:10,strategy:{document_scope:next}});
      $('expansion-prompt').focus();
      $('expansion-form').scrollIntoView({block:'start'});
      notice('已填入 ISBN。核对后可新建检索，当前任务会保留在历史记录中。');
    };
    item.append(find);
  }
  renderResults(s,force=false){
    const key=JSON.stringify([s.id,s.phase,s.sciencedirect_manual,s.results,this.browserState?.options?.selected]);
    if(!force&&this.resultKey===key)return;
    this.resultKey=key;
    const results=$('expansion-results');results.replaceChildren();
    const filter=this.resultFilter.value;
    let rows=s.results.filter(row=>filter==='all'||filter===row.status||
      (filter==='manual'&&(row.regular_url||row.can_attach_pdf)&&['failed','waiting_user'].includes(row.status)));
    if(s.history_recheck){
      const group=s.id+'|'+filter;
      if(this.resultGroup!==group){this.resultGroup=group;this.resultsOffset=0;}
      if(rows.length>50){
        const n=rows.length,start=Math.min(this.resultsOffset,Math.floor((n-1)/50)*50);
        const bar=el('div','inline-actions');
        const previous=el('button','text-button','前 50 条'),next=el('button','text-button','后 50 条');
        previous.type=next.type='button';previous.disabled=start===0;next.disabled=start+50>=n;
        previous.onclick=()=>{this.resultsOffset=start-50;this.renderResults(this.session,true);};
        next.onclick=()=>{this.resultsOffset=start+50;this.renderResults(this.session,true);};
        bar.append(previous,el('span','help',`${start+1}–${Math.min(start+50,n)} / ${n}`),next);results.append(bar);
        rows=rows.slice(start,start+50);
      }
    }
    if(!rows.length)results.append(el('p','muted','当前筛选没有结果。'));
    const eligible=rows.filter(row=>row.retryable_in_session);
    const capacity=Math.min(10,eligible.length,s.remaining||0);
    const checks=new Map(), chosen=new Set();
    const retrySelected=el('button','primary','重试所选');
    function sync(){
      for(const [id,check] of checks){
        check.checked=chosen.has(id);check.disabled=!check.checked&&chosen.size>=capacity;
      }
      retrySelected.disabled=!chosen.size;retrySelected.textContent='重试所选（'+chosen.size+'）';
    }
    if(eligible.length>1&&capacity){
      const bar=el('div','expansion-retry-bar');
      const all=el('button','text-button',eligible.length===capacity?'全选失败项':'选前 '+capacity+' 篇');
      const none=el('button','text-button','清空选择');
      for(const b of [all,none,retrySelected])b.type='button';
      all.onclick=()=>{chosen.clear();eligible.slice(0,capacity).forEach(r=>chosen.add(r.paper_id));sync();};
      none.onclick=()=>{chosen.clear();sync();};
      retrySelected.onclick=()=>this.retryRows(s,eligible.filter(r=>chosen.has(r.paper_id)),retrySelected);
      bar.append(el('span','help','先复核本机文件，再尝试下载。每批最多 '+capacity+' 篇。'),all,none,retrySelected);
      results.append(bar);
    }
    for(const row of rows){
      const item=el('article','expansion-paper');
      if(eligible.length>1&&capacity&&row.retryable_in_session){
        const label=el('label','expansion-retry-check'),check=el('input');check.type='checkbox';
        check.setAttribute('aria-label','重试 '+row.title);
        check.onchange=()=>{if(check.checked)chosen.add(row.paper_id);else chosen.delete(row.paper_id);sync();};
        checks.set(row.paper_id,check);label.append(check,'选择重试');item.append(label);
      }
      const wait=row.status==='waiting_user'?waitInfo(row):null;
      const connectionLost=connectionErrors.has(row.error);
      const label=row.error==='publisher_or_campus_access_required'?'来源暂不可用':row.status==='waiting_user'&&connectionLost?'等待浏览器连接':wait?wait[0]:outcomes[row.status]||row.status;
      const regular=row.regular_url&&['failed','waiting_user'].includes(row.status);
      const handoff=regular&&(row.manual_pdf||s.sciencedirect_manual||isScienceDirectGate(row));
      const failureLabel=row.related_version?'另有可读版本':row.source_issue?.code==='browser_connection_required'?'校园浏览器未连接':
        row.source_issue?.code==='publisher_verification_required'?'需要本人验证':
        row.source_issue?.kind==='no_open_copy'?'未取得公开全文':row.source_issue?'来源暂不可用':
        handoff&&!wait?'待手动获取':row.round_invalid?'本轮未取得正文':label;
      item.append(el('strong','',row.title),el('span','tag '+row.status,failureLabel));
      if(row.manual_imported)item.append(el('p','help','已核验手动导入的 PDF 与所选题录一致。'));
      if(row.shared_pdf_with)item.append(el('p','help','与另一条题录的 PDF 完全相同，保留本条的版本证据，新增仅计一次。'));
      else if(row.verified_recheck)item.append(el('p','help',row.status==='success'?'复查已取得并核验正文。':'已复查所选论文。'));
      if(row.prior_source_issue?.message&&row.prior_source_issue.message!==row.source_issue?.message)
        item.append(el('p','help','上次尝试中，'+row.prior_source_issue.message+'。'));
      if(row.public_retry)item.append(el('p','help',row.status==='reserved'?'程序正在复核公开版本。':
        row.status==='success'?'程序已自动补取并核验公开版本。':'已完成一次公开来源重试。'));
      const challenge=row.attempts?.find(a=>a.provider==='sci-hub-search-skill'&&a.error==='captcha');
      if(row.related_version){
        const peer=row.related_version;
        const kind=peer.kind==='preprint'?'预印本':'出版题录对应的版本';
        item.append(el('p','help','当前 DOI 未取得正文。题名、作者和摘要相符的'+kind+'已入库，不重复计数。'));
        if(peer.pdf_url&&safeURL(peer.pdf_url)){
          const a=el('a','text-button','打开'+kind+' ↗');a.href=safeURL(peer.pdf_url);a.target='_blank';a.rel='noopener noreferrer';item.append(a);
        }
      }
      if(row.source_issue)item.append(el('p','help',row.source_issue.message+'。已保留题录。'));
      else if(!row.related_version&&handoff&&!wait)item.append(el('p','help','可在日常浏览器下载有权使用的全文，再导入本篇。'));
      else if(!row.related_version&&row.round_invalid)item.append(el('p','help',challenge?
        'Sci-Hub 要求人工验证，无法核验全文。本轮已跳过并保留题录。':
        '暂未取得核验通过的正文，已跳过并保留题录。'));
      else if(!row.related_version&&row.error)item.append(el('p','help',connectionLost?'浏览器尚未连接。这不是机构登录提示。':wait?wait[1]:downloadErrors[row.error]||row.error));
      if(row.provider==='local_recheck'&&row.status==='success')item.append(el('p','help','本机 PDF 已复核并入库。'));
      if(row.oa_recovered&&row.status==='success')item.append(el('p','help','已从开放来源补齐并核验正文。'));
      if(['book','chapter','thesis'].includes(row.work_kind))item.append(el('p','help',publicationLine(row)));
      const proof=proofSummary(row);
      if(proof)item.append(el('p','help',proof));
      if(row.attempts?.length&&(row.status==='failed'||row.attempts.some(a=>a.provider==='sci-hub-search-skill'))){
        const until=Math.max(0,...row.attempts.flatMap(a=>(a.events||[]).map(e=>Number(e.blocked_until)||0)));
        if(until*1000>Date.now()&&row.status==='failed')item.append(el('p','help','部分来源正在限流，建议 '+new Date(until*1000).toLocaleString()+' 后重试。'));
        const details=el('details'),ok=row.provider==='sci-hub-search-skill'&&row.status==='success';
        details.append(el('summary','',ok?'Sci-Hub 已取得并核验正文':'查看各下载来源的结果'));
        const reasons={library_no_permission:'学校无全文权限',browser_connection_required:'校园浏览器未连接',
          browser_disconnected:'校园浏览器连接中断',browser_operation_timeout:'校园浏览器响应超时',
          captcha:'需要人工验证',access_required:'来源要求验证',not_found:'未找到全文',not_pdf:'返回内容不是 PDF',
          title_not_unique:'题名无法唯一对应 DOI',title_mismatch:'题名不符',tls_error:'证书校验未通过',
          network_error:'网络请求失败',dns_unavailable:'无法解析来源地址',destination_rejected:'跳转地址未获准',
          file_too_large:'文件超出限制',local_write_failed:'本机保存失败',empty_file:'未返回 PDF',
          conflicting_publication_doi:'出版信息与正文 DOI 冲突',unreadable_pdf:'文件损坏或已加密',
          repository_checksum_mismatch:'公开仓储校验未通过，已弃用此文件',
          suspicious_pdf:'疑似预览页，未作为全文收录',browser_action_required:'返回网页，尚未取得 PDF',
          worker_unavailable:'下载组件未就绪',worker_failed:'下载组件中断',non_public_destination:'来源地址不适用公开下载'};
        for(const a of row.attempts){
          const names={repository:'出版商或机构库',openaire:'OpenAIRE 公开版本',openalex_oa:'OpenAlex 开放全文',semantic_scholar:'Semantic Scholar',europepmc:'Europe PMC',pmc:'PubMed Central',direct_url:'题录中的全文链接',local_recheck:'本机复核',unpaywall:'Unpaywall',elsevier_api:'Elsevier'};
          names.arxiv_editions='arXiv 历史版本';
          const key=a.provider?.replace('scansci-pdf:','');
          const source=a.provider==='sci-hub-search-skill'?'Sci-Hub':a.provider?.startsWith('authorized_browser:')?'学校浏览器':key==='indexed_open_copy'?'已关联的公开版本':names[key]||key||'原有来源';
          const reason=a.status==='success'?'核验通过':reasons[a.error]||downloadErrors[a.error]||(a.status==='waiting_user'?'需要登录或验证':a.error||'未能取得正文');
          const via=a.events?.find(e=>e.repository==='pmc_open_data');
          const issue=a.events?.find(e=>e.status_code>=400);
          details.append(el('p','help',source+(via?' → PMC 开放数据 · '+via.pmcid:'')+' · '+reason+(issue?'（HTTP '+issue.status_code+'）':'')));
        }
        item.append(details);
        if(challenge?.source_url&&safeURL(challenge.source_url)){
          const manual=el('a','text-button','手动查看 Sci-Hub ↗');
          manual.href=safeURL(challenge.source_url);manual.target='_blank';manual.rel='noopener noreferrer';item.append(manual);
        }
      }
      if(row.next_action?.message&&!connectionLost&&!handoff&&!row.source_issue&&!row.related_version&&row.error!=='publisher_or_campus_access_required'&&!wait)item.append(el('p','help',row.next_action.message));
      const retries=row.diagnostics?.automatic_retry;if(retries)item.append(el('p','help',`本篇自动尝试 ${retries.attempts} 次（最多 ${retries.max_attempts} 次，受本篇时间预算限制）${retries.exhausted?'；未取得有效 PDF，不计入新增成功。':'。'}`));
      const url=row.pdf_url||(row.status==='waiting_user'&&row.next_action?.url)||(row.status==='failed'&&row.doi&&'https://doi.org/'+row.doi);
      if(regular&&!(isScienceDirectGate(row)&&s.phase==='waiting_user')){
        this.scienceDirect?.actions(item,s,row);
      }
      if(!regular&&row.can_attach_pdf)this.scienceDirect?.actions(item,s,row);
      if(row.status==='failed'&&row.online_reader&&safeURL(row.online_reader)){
        const online=el('a','text-button','在线阅读出版商版本 ↗');
        online.href=safeURL(row.online_reader);online.target='_blank';online.rel='noopener noreferrer';
        item.append(online,el('p','help','出版商提供网页阅读入口。尚未取得核验通过的 PDF，不计入新增。'));
      }
      if(url&&!regular&&!row.can_attach_pdf&&safeURL(url)){
        const a=el('a','text-button',row.pdf_url?'打开 PDF ↗':'打开出版商页面 ↗');a.href=safeURL(url);a.target='_blank';a.rel='noopener';item.append(a);
      }
      if(row.record_url&&safeURL(row.record_url)&&row.record_url!==url){
        const record=el('a','text-button','打开来源页 ↗');
        record.href=safeURL(row.record_url);record.target='_blank';record.rel='noopener noreferrer';item.append(record);
      }
      if(row.parent_pdf_url&&safeURL(row.parent_pdf_url)){
        const original=el('a','text-button','打开整书原页 ↗');
        original.href=safeURL(row.parent_pdf_url);original.target='_blank';original.rel='noopener';item.append(original);
      }
      if(row.status==='failed'&&row.work_kind==='chapter'&&row.isbns?.length){
        item.append(el('p','help','可先查找同一版整书。整书入库后，回到本任务重试即可核对章节页码。'));
      }
      if(!row.parent_pdf_url)this.relatedBookLookup(item,row);
      if(row.retryable_in_session){
        const retry=el('button','text-button','重试下载');retry.type='button';
        retry.onclick=()=>this.retryRows(s,[row],retry);item.append(retry);
      }
      results.append(item);
    }
    sync();
  }
  async downloadCatalog(s,paper) {
    if(!await this.startPrompt.ask('按此题录尝试下载'))return;
    if(this.session?.id!==s.id||this.session.revision!==s.revision)throw Error('任务已变化，请重新核对。');
    const key=JSON.stringify(['catalog',s.id,s.revision,paper.paper_id]);
    const result=await this.accessPanel.apply('catalog-downloads',{
      expected_revision:s.revision,paper_ids:[paper.paper_id],request_id:this.accessPanel.requestID(key)
    },s.id);
    if(result)notice('已按题录提交，请在下载结果中核对正文。');
  }
  renderCandidates(s){
    const key=JSON.stringify([s.id,s.phase,s.kind,s.offset,s.access_selection?.request_id,s.candidates]);
    if(this.candidateKey===key&&this.checksForPage===this.accessPanel?.paperChecks)return;
    this.candidateKey=key;this.checksForPage=this.accessPanel?.paperChecks;
    const candidates=$('expansion-candidates');candidates.replaceChildren();
    this.candidateSection.querySelector('.expansion-page-choices')?.remove();
    candidates.scrollTop=0;
    this.accessPanel?.paperChecks?.clear();
    for(const p of s.candidates){const item=el('article','expansion-paper');
      const assessment=candidateAssessment(s,p);
      item.append(el('strong','',p.title),el('span','tag',assessment?.[0]||categories[p.classification]||'等待筛选'),
        el('p','help',publicationLine(p)),el('p','',assessment?.[1]||p.reason||'等待按已确认策略判断。'));
      if(p.screening_basis==='catalog')item.append(el('p','help','仅据题录初筛，尚未核对原文。'));
      if(p.doi&&['book','chapter','thesis'].includes(p.work_kind)){
        const source=el('a','text-button','核对出版信息 ↗');
        source.href='https://doi.org/'+encodeURI(p.doi);source.target='_blank';source.rel='noopener noreferrer';
        item.append(source);
      }
      this.relatedBookLookup(item,p);
      if(p.catalog_download_available){
        const request=el('button','button secondary','按题录尝试下载');
        request.type='button';
        request.onclick=()=>action(request,()=>this.downloadCatalog(s,p));
        item.append(request);
      }
      if(s.phase==='access_review'){const choice=this.accessPanel?.paperChoice(p);if(choice)item.append(choice);}
      if(p.matched_conditions?.length)item.append(el('p','help','匹配条件：'+p.matched_conditions.join('；')));
      const detail=el('details'),summary=el('summary','','摘要与检索来源');detail.append(summary,el('p','',p.abstract||'暂无摘要'),el('p','help',(p.sources||[]).map(x=>x.provider+' / '+x.query_id).join('；')));item.append(detail);candidates.append(item);}
    if(s.phase==='access_review'&&this.accessPanel?.platformFor)candidates.before(this.accessPanel.pageControls(s.filtered_ids));
  }
  async control(cmd,session,publicOnly=false){
    if(this.controlling||this.selecting)return;this.controlling=true;
    const epoch=this.loadEpoch=(this.loadEpoch||0)+1;
    try{
      const sdGate=session.results?.find(isScienceDirectGate);
      const manualResume=session.sciencedirect_manual&&(sdGate||session.manual_resume_pending||
        session.results?.some(r=>r.status==='waiting_user'&&r.regular_url));
      if(['resume','continue'].includes(cmd)&&session.confirmed_revision&&!publicOnly&&!manualResume){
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
