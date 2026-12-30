(() => {
'use strict';
const $ = id => document.getElementById(id);
document.body.classList.toggle('embedded-atlas',window.parent!==window);
function jumpToPanel(selector){
 const nav=document.querySelector('.atlas-jump'),panel=document.querySelector(selector);
 if(!nav?.offsetHeight||!panel)return;
 panel.tabIndex=-1;
 panel.focus({preventScroll:true});
 window.scrollBy(0,panel.getBoundingClientRect().top-nav.offsetHeight);
}
for(const button of document.querySelectorAll('.atlas-jump button')){
 button.addEventListener('click',()=>jumpToPanel(button.dataset.panel));
}
const state = {
 graph:null, graphs:[], paperIndex:new Map(), selected:null, cy:null, jobs:[],
 graphToken:0, graphListToken:0, pendingGraph:null, selectionToken:0,
 pollTimer:null, pollBusy:false, jobsSignature:null, lastRefresh:0, jobLimit:12,
 trace:null, downloadSelection:new Set()
};
const browserState={status:'disconnected',timer:null,pollUntil:0,busy:false,requestToken:0,error:''};
const browserLabels={disabled:'未启用',disconnected:'未连接',connecting:'连接中',connected:'已连接',unavailable:'暂不可用',configuration_required:'需检查配置'};
const elapsedLabel=value=>value!=null&&Number.isFinite(Number(value))&&Number(value)>=0?'耗时 '+formatNumber(Number(value)/1000)+' 秒':'';
const browserChoice=$('browser-choice');
function setBrowserOptions(options) {
 const choices=options.browsers.filter(browser=>browser.available);
 const previous=browserChoice.value;
 browserChoice.replaceChildren();
 for(const {id,label} of choices){
  const option=el('option','',label);
  option.value=id;
  browserChoice.append(option);
 }
 browserChoice.hidden=!choices.length;
 browserChoice.value=choices.some(b=>b.id===previous)?previous:options.selected||choices[0]?.id||'';
 browserState.setupIssue=!options.node_available?'连接校园浏览器需要安装 Node.js，安装后重启文献库。':
  !choices.length?'未发现可连接的浏览器，请安装 Edge、Chrome 或其他支持的 Chromium 浏览器。':'';
}
function renderBrowserStatus(){
 if(browserState.status==='regular'){
  $('browser-status').textContent='日常浏览器';
  $('browser-message').textContent='按顺序打开原文并自动匹配下载目录中的 PDF。需要验证时请在浏览器完成。';
  browserChoice.hidden=true;
  $('browser-connect').hidden=true;
  $('browser-disconnect').hidden=true;
  return;
 }
 const status=browserState.status==='disabled'&&browserChoice.value?'disconnected':browserState.status;
 const active=['connecting','connected'].includes(status);
 $('browser-status').textContent=browserLabels[status]||'状态未知';
 const name=browserChoice.selectedOptions[0]?.textContent||'浏览器';
 const messages={
  disabled:'校园浏览器通道尚未启用。',
  disconnected:browserChoice.value&&browserChoice.value!=='configured'?'连接将打开专用窗口，请在该窗口登录学校或出版平台。':'点击连接，复用已配置的校园访问会话。',
  connecting:'正在连接 '+name+'。如出现授权提示，请确认是否允许连接。',
  connected:'已连接 '+name+'，可使用该窗口的登录状态下载论文。',
  unavailable:'暂时无法连接浏览器，可刷新状态或重新连接。'
 };
 const errors={
  browser_connection_timeout:'连接超时，请重新连接。',
  browser_connection_failed:'浏览器连接失败，请检查浏览器后重新连接。',
  browser_disconnected:'浏览器已断开，请重新连接。',
  browser_endpoint_file_unavailable:'无法读取当前连接地址，请打开已配置的浏览器或选择专用窗口。',
  browser_endpoint_file_invalid:'连接地址与配置不匹配，请检查校园浏览器配置。',
  browser_busy:'另一个连接正在使用，请稍后刷新。',
  browser_launch_failed:'无法启动所选浏览器，请检查安装或换一个浏览器。',
  browser_launch_timeout:'浏览器启动超时，请重试或换一个浏览器。',
  browser_not_installed:'所选浏览器已不可用，请刷新状态。',
  node_runtime_not_found:'请安装 Node.js 并重启文献库。'
 };
 $('browser-message').textContent=browserState.setupIssue||errors[browserState.error]||browserState.error||messages[status]||'请刷新连接状态。';
 browserChoice.disabled=browserState.busy||active;
 $('browser-connect').disabled=browserState.busy||active||status==='disabled'||!!browserState.setupIssue;
 $('browser-disconnect').disabled=browserState.busy||!['connecting','connected'].includes(browserState.status);
 $('browser-refresh').disabled=browserState.busy;
}
function scheduleBrowserPoll(){
 clearTimeout(browserState.timer);
 if(browserState.status!=='connecting'){browserState.pollUntil=0;return;}
 if(!browserState.pollUntil)browserState.pollUntil=Date.now()+180000;
 if(Date.now()>=browserState.pollUntil){$('browser-message').textContent='已等待 180 秒。请在浏览器确认连接后点击“刷新状态”。';return;}
 browserState.timer=setTimeout(()=>loadBrowserStatus(),Math.min(2000,browserState.pollUntil-Date.now()));
}
async function loadBrowserStatus(restart=false){
 if(restart)browserState.pollUntil=0;
 const token=++browserState.requestToken;
 try{
  const [result,options]=await Promise.all([
   api('/browser/status',{timeout:15000}),
   restart?api('/browser/options',{timeout:10000}).catch(()=>null):null
  ]);
  if(token!==browserState.requestToken)return;
  if(Array.isArray(options?.browsers))setBrowserOptions(options);
  if(result.browser&&['connecting','connected'].includes(result.status))browserChoice.value=result.browser;
  Object.assign(browserState,{status:result.status,error:result.error||''});
  renderBrowserStatus();
  scheduleBrowserPoll();
 }
 catch(error){if(token!==browserState.requestToken)return;clearTimeout(browserState.timer);Object.assign(browserState,{status:'unavailable',error:'连接状态读取失败：'+error.message});renderBrowserStatus();}
}
async function browserAction(action){
 if(browserState.busy)return;
 ++browserState.requestToken;clearTimeout(browserState.timer);browserState.busy=true;browserState.error='';browserState.pollUntil=0;
 if(action==='connect')browserState.status='connecting';renderBrowserStatus();
 try{
  const body=action==='connect'&&browserChoice.value?{browser:browserChoice.value}:undefined;
  const result=await api('/browser/'+action,{method:'POST',body,timeout:25000});
  Object.assign(browserState,{status:result.status,error:result.error||''});
 }
 catch(error){Object.assign(browserState,{status:'unavailable',error:error.message});}
 finally{browserState.busy=false;renderBrowserStatus();scheduleBrowserPoll();}
}
const activeStatuses = new Set(['queued','pending','running','pausing','resuming']);
const statusNames = {queued:'排队中',pending:'等待中',running:'进行中',pausing:'正在暂停',paused:'已暂停',resuming:'正在恢复',completed:'已完成',complete:'已完成',succeeded:'已完成',failed:'失败',error:'失败',blocked:'需要处理',waiting:'等待处理',waiting_user:'需要校园访问处理',cached:'已缓存',downloaded:'已下载',auth_required:'需要登录',not_found:'未找到PDF',unavailable:'暂未取得PDF',failed:'失败',manual_required:'需手动获取',cancelled:'已取消',canceled:'已取消',partial:'部分完成'};
const formatNumber = value => value == null || !Number.isFinite(Number(value)) ? '—' : new Intl.NumberFormat('zh-CN',{maximumFractionDigits:2}).format(Number(value));
const text = value => value == null ? '' : typeof value === 'string' ? value : typeof value === 'object' ? JSON.stringify(value) : String(value);
const enc = value => encodeURIComponent(String(value));
const list = value => Array.isArray(value) ? value : value ? [value] : [];
function el(tag,className,value) {const node=document.createElement(tag);if(className)node.className=className;if(value!==undefined)node.textContent=text(value);return node;}
function safeURL(value) {try{const url=new URL(String(value),window.location.origin);return ['http:','https:'].includes(url.protocol)?url.href:null;}catch{return null;}}
function link(label,href,className='external-link') {const safe=safeURL(href);if(!safe)return el('span',className,label);const a=el('a',className,label);a.href=safe;a.target='_blank';a.rel='noopener noreferrer';return a;}
function dateLabel(value) {if(!value)return '';const date=new Date(value);return Number.isNaN(date.getTime())?text(value):date.toLocaleDateString('zh-CN');}
function notice(message,error=false) {$('notice').textContent=text(message);$('notice').className='notice'+(error?' error':'');$('notice').hidden=!message;}
async function api(path,options={}) {
 const controller=new AbortController();const timeout=setTimeout(()=>controller.abort(),options.timeout||120000);
 try {const init={...options,signal:controller.signal,headers:{...(options.headers||{})}};delete init.timeout;
 if(options.body!==undefined&&!(options.body instanceof FormData)){init.body=JSON.stringify(options.body);init.headers['Content-Type']='application/json';}
 const response=await fetch('/api/v1'+path,init);const contentType=response.headers.get('content-type')||'';
 const data=contentType.includes('json')?await response.json():{message:await response.text()};
 if(!response.ok){const message=data.detail||data.error||data.message||('请求失败 ('+response.status+')');throw new Error(typeof message==='object'?JSON.stringify(message):String(message));}return data;
 }catch(error){if(error.name==='AbortError')throw new Error('请求等待超时，请稍后重试。后台任务可在任务列表继续查看。');throw error;}finally{clearTimeout(timeout);}
}
async function withButton(button,busyText,work) {if(!button||button.dataset.busy==='true')return;const previousText=button.textContent,previousDisabled=button.disabled;button.dataset.busy='true';button.disabled=true;button.textContent=busyText;try{await work();}catch(error){notice(error.message||String(error),true);}finally{button.dataset.busy='false';button.disabled=previousDisabled;button.textContent=previousText;updateControls();}}
function updateControls(){for(const id of ['expand-button','save-settings','trace-button','export-button'])if($(id).dataset.busy!=='true')$(id).disabled=!state.graph;updateDownloadControls();}
function graphID(graph=state.graph){return graph&&(graph.id||graph.graph_id);}
function normalGraph(data){const graph=data.graph||data;graph.nodes=list(graph.nodes).map(node=>node.data&&!node.title?node.data:node);graph.edges=list(graph.edges).map(edge=>edge.data&&!edge.source?edge.data:edge);return graph;}

const pdfLabels={downloaded:'已下载',not_downloaded:'未下载',queued:'排队中',downloading:'下载中',waiting_user:'待登录 / 验证',paused:'已暂停',failed:'下载失败',unverified:'待核验',missing:'文件失效'};
const downloadErrors={library_no_permission:'学校未购买 / 无全文权限，已跳过',source_access_blocked:'下载来源暂不可用，未取得可核验正文',no_verified_pdf_available:'未取得可核验的 PDF',non_public_destination:'网络地址检查未通过',timeout:'请求超时'};
Object.assign(downloadErrors,{no_verified_pdf_after_fallback:'文献无效（仅本轮），两条路径均未取得可核验的正文，已跳过',not_found:'未找到全文',tls_error:'来源证书校验失败',network_error:'网络请求失败',captcha:'来源需要人工验证',title_not_unique:'题名无法唯一对应 DOI'});
Object.assign(downloadErrors,{
  doi_required_for_verified_download:'缺少 DOI，若有机构库来源可重试下载',
  repository_record_mismatch:'机构库记录与目标文献不一致',
  repository_metadata_incomplete:'机构库缺少核验所需的题录信息',
  repository_author_mismatch:'未核实第一作者',
  repository_year_mismatch:'未核实论文年份',
  repository_thesis_unverified:'未核实学位论文声明',
  repository_doi_conflict:'题录与来源的 DOI 信息冲突',
  repository_http_error:'机构库未返回正文，请稍后重试',
  repository_pdf_not_listed:'此页未列出可识别的 PDF',
  repository_multiple_files:'来源列出多份 PDF，请核对正文版本',
  repository_page_too_large:'来源页面超出读取限制',
  partial_download:'文件未接收完整，请重试',
  suspicious_pdf:'疑似预览或补充材料',
  title_mismatch:'论文题名未通过核验'
});
const downloadErrorLabel=value=>downloadErrors[value]||text(value);
function pdfLabel(download){return download.error==='library_no_permission'?downloadErrorLabel(download.error):(pdfLabels[download.status]||download.status||'未下载');}
function canResumeDownload(download){return download.error!=='library_no_permission'&&download.job_id&&(download.resume_allowed??['waiting_user','paused'].includes(download.status));}
const pdfColors={downloaded:'#27805a',not_downloaded:'#cbd7d1',queued:'#4c91bd',downloading:'#4c91bd',waiting_user:'#c98c31',paused:'#c98c31',failed:'#b86864',unverified:'#b86864',missing:'#b86864'};
function pdfState(paper){return paper?.download||{status:'not_downloaded'};}
function pdfStyle(paper){const status=pdfState(paper).status;return {pdfColor:pdfColors[status]||pdfColors.not_downloaded,pdfStyle:['queued','downloading'].includes(status)?'dashed':'solid',pdfStatus:status};}
function canQueue(paper){const d=pdfState(paper);return !['downloaded','queued','downloading'].includes(d.status)&&!(['waiting_user','paused'].includes(d.status)&&d.job_id);}
function updateDownloadControls(){
 const count=state.downloadSelection.size, busy=$('download-selected').dataset.busy==='true';
 $('download-selection-count').textContent='已选 '+count+' 篇';
 $('download-selected').disabled=busy||!state.graph||!count;
 $('clear-download-selection').disabled=busy||!count;
 const visible=filteredDownloadPapers();
 $('select-visible-downloads').disabled=busy||!visible.some(p=>canQueue(p)&&!state.downloadSelection.has(p.id));
 $('deselect-visible-downloads').disabled=busy||!visible.some(p=>state.downloadSelection.has(p.id));
}
function toggleDownloadSelection(id,checked,fromRow=false){
 const paper=paperByID(id);if(!paper||$('download-selected').dataset.busy==='true')return;
 if(checked&&canQueue(paper))state.downloadSelection.add(id);else state.downloadSelection.delete(id);
 if(fromRow&&$('download-filter').value!=='selected')updateDownloadControls();
 else renderDownloadList();
 if(state.selected===id)renderPaper(paper);
}
function renderDownloadSummary(){if(!state.graph)return;const counts=state.graph.download_summary||state.graph.nodes.reduce((a,p)=>{const k=pdfState(p).status;a[k]=(a[k]||0)+1;return a;},{}),pending=(counts.queued||0)+(counts.downloading||0),attention=(counts.waiting_user||0)+(counts.paused||0)+(counts.failed||0)+(counts.unverified||0)+(counts.missing||0);$('download-summary').textContent='正文 PDF：已下载 '+(counts.downloaded||0)+' / '+state.graph.nodes.length+' · 处理中 '+pending+' · 需处理 '+attention;}
function filteredDownloadPapers(){
 if(!state.graph)return [];
 const query=$('download-search').value.trim().toLowerCase(),filter=$('download-filter').value;return state.graph.nodes.filter(p=>{const status=pdfState(p).status;return (!query||[p.title,p.doi,p.year].join(' ').toLowerCase().includes(query))&&(filter==='all'||(filter==='selected'?state.downloadSelection.has(p.id):filter==='attention'?['waiting_user','paused','failed','unverified','missing'].includes(status):filter==='pending'?['queued','downloading'].includes(status):filter===status));});
}
function renderDownloadList(){
 const container=$('download-paper-list'),top=container.scrollTop;
 const focused=container.contains(document.activeElement)?document.activeElement.closest('.download-paper-row')?.dataset.paperId:null;
 const wasCheck=document.activeElement?.type==='checkbox';
 updateDownloadControls();
 if(!state.graph){container.replaceChildren(el('p','help','建立文献图后，可从这里选择正文 PDF。'));return;}
 const papers=filteredDownloadPapers(),fragment=document.createDocumentFragment();
 $('download-list-count').textContent=papers.length+' 篇';
 if(!papers.length)fragment.append(el('p','help','没有符合筛选条件的文献。'));
 let nextFocus;
 for(const paper of papers){
  const row=el('div','download-paper-row'),check=el('input');
  row.dataset.paperId=paper.id;
  check.type='checkbox';check.checked=state.downloadSelection.has(paper.id);
  check.disabled=!canQueue(paper)||$('download-selected').dataset.busy==='true';
  check.setAttribute('aria-label','选择下载：'+paper.title);
  check.addEventListener('change',()=>toggleDownloadSelection(paper.id,check.checked,true));
  const title=el('button','download-paper-title',paper.title||paper.id);
  title.addEventListener('click',()=>selectPaper(paper.id));
  const d=pdfState(paper),meta=el('span','pdf-state '+d.status,(paper.year?paper.year+' · ':'')+pdfLabel(d));
  const info=el('div','download-paper-info');info.append(title,meta);row.append(check,info);
  if(d.pdf_url)row.append(link('PDF ↗',d.pdf_url,'pdf-open'));
  if(focused===String(paper.id))nextFocus=wasCheck?check:title;
  fragment.append(row);
 }
 container.replaceChildren(fragment);container.scrollTop=top;
 nextFocus?.focus({preventScroll:true});
}
async function resumeDownload(jobID){await api('/jobs/'+enc(jobID)+'/resume',{method:'POST'});notice('已从原下载任务继续。');startPolling();await pollJobs();}

function paperByID(id){return state.paperIndex.get(String(id));}
function metric(paper,name){const gm=paper.graph_metrics||{};if(name==='pagerank')return gm.pagerank??paper.pagerank??null;if(name==='local_citations')return gm.local_citations??null;if(name==='fwci'&&gm.fwci!=null)return gm.fwci;if(name==='citations'&&gm.total_citations!=null)return gm.total_citations;const values=Object.values(paper.metrics||{}).filter(value=>value&&typeof value==='object').map(value=>name==='fwci'?value.fwci:(value.citation_count??value.cited_by_count)).filter(value=>value!=null&&Number.isFinite(Number(value)));return values.length?Math.max(...values.map(Number)):null;}
function authors(paper){return list(paper.authors).map(author=>typeof author==='object'?(author.name||author.display_name||''):author).filter(Boolean).join(', ');}
function briefPaper(paper){return [paper.year||'年份未知',authors(paper)].filter(Boolean).join(' · ');}
async function loadHealth(){try{const health=await api('/health',{timeout:20000});$('health-badge').replaceChildren(el('i'),document.createTextNode('本地服务已连接'));$('health-badge').className='status-pill ready';const providers=health.providers||{};const names=Array.isArray(providers)?providers.map(p=>typeof p==='string'?p:(p.name||p.id)).filter(Boolean):Object.keys(providers);$('provider-summary').textContent=names.length?'数据源 / '+names.join(' · '):('本地服务 '+(health.version||''));$('health-badge').title=health.version?'服务版本 '+health.version:'本地服务在线；各数据源可用性以检索结果为准';}catch(error){$('health-badge').replaceChildren(el('i'),document.createTextNode('服务未连接'));$('health-badge').className='status-pill error';$('provider-summary').textContent='请启动本地服务后刷新页面';notice('暂时无法连接文献图谱服务：'+error.message,true);}}
function graphName(graph){
 const name=graph.title||graph.metadata?.title||'';
 if(name&&!/^reader-(?:section|survey|review):[\da-f]{20,}$/i.test(name))return name;
 const seed=graphID(graph)===graphID()?paperByID(graph.seed_id):null;
 return seed?.title||graph.seed_title||graph.topic||graph.metadata?.topic||graph.seed_id||'未命名文献图';
}
function renderGraphList(){
 const container=$('graph-list'),query=$('graph-search').value.trim().toLowerCase();
 const filtered=state.graphs.filter(g=>[graphName(g),g.topic,g.seed_id].join(' ').toLowerCase().includes(query));
 container.replaceChildren();
 if(!filtered.length)container.append(el('p','help',query?'没有匹配的文献图。':'还没有文献图。添加第一篇种子文献后，会保存在这里。'));
 for(const graph of filtered){
  const isCurrent=String(graphID(graph))===String(graphID());
  const button=el('button','graph-card'+(isCurrent?' active':''));
  button.type='button';button.setAttribute('aria-current',String(isCurrent));
  button.append(el('strong','',graphName(graph)),
    el('small','',[graph.node_count!=null?graph.node_count+' 篇文献':null,dateLabel(graph.updated_at)].filter(Boolean).join(' · ')));
  button.title=graphName(graph);
  button.addEventListener('click',()=>loadGraph(graphID(graph)).catch(error=>notice(error.message,true)));
  container.append(button);
 }
}
async function loadGraphs(){
 const ticket=++state.graphListToken;
 const data=await api('/graphs');
 if(ticket!==state.graphListToken)return;
 state.graphs=list(data.graphs||data);renderGraphList();
}
function isCitation(edge){return !edge.kind||edge.kind==='citation';}
function citationPairs(edges){const seen=new Set();return edges.filter(edge=>{if(!isCitation(edge))return false;const key=JSON.stringify([String(edge.source),String(edge.target)]);if(seen.has(key))return false;seen.add(key);return true;});}
function displayEdges(edges){return [...citationPairs(edges),...edges.filter(edge=>!isCitation(edge))];}
function graphTopology(graph){
 return JSON.stringify([graph.nodes.map(p=>[String(p.id),p.year]).sort(),
  displayEdges(graph.edges).map(e=>JSON.stringify([String(e.source),String(e.target),e.kind||'citation'])).sort()]);
}
function updateNodeMetrics(){if(!state.cy||!state.graph)return;const visible=state.cy.nodes(),name=$('size-metric').value,values=visible.map(node=>Math.log1p(Math.max(0,Number(metric(paperByID(node.id())||{},name))||0))),top=Math.max(...values,.0001);visible.forEach((node,index)=>{const paper=paperByID(node.id());if(!paper)return;node.data({size:18+values[index]/top*29,label:(paper.year?paper.year+' · ':'')+(paper.title||'未命名文献').slice(0,40)+((paper.title||'').length>40?'…':''),title:paper.title,year:paper.year||0,...pdfStyle(paper)});});}
function renderGraphSummary(){
 const graph=state.graph,citations=citationPairs(graph.edges),assertions=graph.edges.filter(isCitation);
 $('graph-title').textContent=graphName(graph);$('graph-title').title=$('graph-title').textContent;
 $('graph-subtitle').textContent='以真实引用为主线，逐步回溯源头与后续研究。';$('stat-nodes').textContent=formatNumber(graph.nodes.length);$('stat-edges').textContent=formatNumber(citations.length);
 const years=graph.nodes.map(p=>Number(p.year)).filter(y=>Number.isFinite(y)&&y>0);$('stat-years').textContent=years.length?Math.min(...years)+'–'+Math.max(...years):'—';$('stat-frontier').textContent=formatNumber(graph.frontier_count??graph.metadata?.frontier_count??null);
 const coverage=graph.coverage||graph.metadata?.coverage,parts=['已收录 '+graph.nodes.length+' 篇文献，'+citations.length+' 条独立引用关系（'+assertions.length+' 条来源证据）。'];
 if(Array.isArray(coverage)&&coverage.length){
  const paginated=coverage.filter(row=>(row.pagination_complete??row.complete)===true),gaps=coverage.filter(row=>row.bibliographic_complete===false||Number(row.unlinked_records)>0),unknown=coverage.filter(row=>row.bibliographic_complete==null),unlinked=coverage.reduce((total,row)=>total+(Number(row.unlinked_records)||0),0);
  parts.push('来源分页：'+paginated.length+'/'+coverage.length+' 条检索记录已读完。');
  if(gaps.length)parts.push(gaps.length+' 条记录存在已知书目缺口。');
  if(unknown.length)parts.push(unknown.length+' 条记录的参考文献覆盖尚未确认。');
  if(unlinked)parts.push('各来源合计 '+unlinked+' 个未关联条目（可能重叠）。');
  parts.push('读完来源分页不代表覆盖全部参考文献。');
 }else if(typeof coverage==='string')parts.push(coverage);
 else if(coverage){if(coverage.warnings)parts.push(list(coverage.warnings).map(text).join('；'));parts.push('参考文献覆盖需另行核对；来源分页完成不代表书目完整。');}
 parts.push('引用量按数据源标注；未检索到不等于不存在。');
 const container=$('coverage-note');container.replaceChildren(el('span','',parts.join(' ')));
 if(Array.isArray(coverage)&&coverage.length){const details=el('details','coverage-details');details.append(el('summary','','查看来源分页与书目缺口'));for(const row of coverage){const pageState=(row.pagination_complete??row.complete)===true?'分页已读完':'分页未完成',bibliography=row.bibliographic_complete===true?'书目覆盖已确认':row.bibliographic_complete===false?'书目存在缺口':'书目覆盖未确认';details.append(el('p','',[row.provider||'未知来源',row.direction||'',pageState,bibliography,Number(row.unlinked_records)>0?'未关联 '+row.unlinked_records+' 条':null].filter(Boolean).join(' · ')));if(row.warnings?.length)details.append(el('p','',row.warnings.map(text).join('；')));}container.append(details);}
}
async function loadGraph(id,{quiet=false,skipPoll=false}={}){
 if(!id||quiet&&(state.pendingGraph||id!==graphID()))return;
 const token=++state.graphToken;
 if(!quiet){
  state.pendingGraph=id;
  $('canvas-loading').hidden=false;
  clearTimeout(state.pollTimer);
 }
 try{
  const graph=normalGraph(await api('/graphs/'+enc(id)));
  if(token!==state.graphToken)return;
  if(String(graphID(graph))!==String(id))throw Error('文献图版本不匹配，请重新选择。');
  const switched=graphID()!==graphID(graph);
  const changed=switched||graphTopology(state.graph)!==graphTopology(graph);
  const oldSelection=paperByID(state.selected);
  const oldSummary=state.graph&&JSON.stringify([state.graph.coverage,state.graph.title,state.graph.frontier_count]);
  state.graph=graph;
  document.body.classList.add('atlas-loaded');
  state.paperIndex=new Map(graph.nodes.map(p=>[String(p.id),p]));
  if(switched){
   state.selected=null;state.trace=null;state.downloadSelection.clear();
   state.jobs=[];state.jobsSignature=null;state.jobLimit=12;renderJobs();
   $('poll-state').textContent='正在读取任务…';$('poll-state').title='';
   $('download-search').value='';$('download-filter').value='all';
   $('year-min').value='';$('year-max').value='';
   $('download-paper-list').scrollTop=0;
   $('trace-results').replaceChildren(el('p','help','分析将基于当前图谱；继续扩展可补充证据。'));
   $('topic').value=graph.topic||graph.metadata?.topic||'';
   $('exclude').value=graph.exclude||graph.metadata?.exclude||'';
   try{localStorage.setItem('literature-atlas-graph',String(graphID()));}catch{}
   const route=new URL(location.href);route.searchParams.set('graph',graphID());
   history.replaceState(history.state,'',route);
   if(window.parent!==window)window.parent.postMessage({type:'literature-graph-selected',id:graphID(),title:graphName(graph)},location.origin);
  }
  for(const pid of state.downloadSelection){
   const paper=paperByID(pid);
   if(!paper||!canQueue(paper))state.downloadSelection.delete(pid);
  }
  if(changed||oldSummary!==JSON.stringify([graph.coverage,graph.title,graph.frontier_count]))renderGraphSummary();
  if(!quiet)renderGraphList();
  renderDownloadSummary();renderDownloadList();
  if(changed)renderGraph({preserveView:!switched});
  else updateNodeMetrics();
  updateControls();
  const selection=paperByID(state.selected)||paperByID(graph.seed_id)||graph.nodes[0];
  if(!selection){
   state.selected=null;$('detail-type').textContent='未选择';
   $('paper-details').replaceChildren(el('p','help','当前图没有可展示的文献。'));
  }else if(switched||!oldSelection||oldSelection.id!==selection.id)selectPaper(selection.id,false,false);
  else if(changed||JSON.stringify(oldSelection)!==JSON.stringify(selection))renderPaper(selection);
  if(!quiet){
   if($('notice').dataset.missingGraph){
    delete $('notice').dataset.missingGraph;
    notice('');
   }
   if(oldSelection||window.scrollY>0)jumpToPanel('.center-panel');
  }
  state.lastRefresh=Date.now();
 }catch(error){
  if(token===state.graphToken)throw error;
 }finally{
  if(token===state.graphToken){
   if(!quiet){state.pendingGraph=null;$('canvas-loading').hidden=true;}
   if(!skipPoll&&state.graph)startPolling();
  }
 }
}
function renderGraph(options={}){
 const snapshot=options.preserveView&&state.cy?{zoom:state.cy.zoom(),pan:state.cy.pan(),positions:new Map(state.cy.nodes().map(n=>[n.id(),{...n.position()}]))}:null;
 if(!state.graph)return;const graph=state.graph;const min=$('year-min').value?Number($('year-min').value):-Infinity,max=$('year-max').value?Number($('year-max').value):Infinity;const hasYearFilter=min!==-Infinity||max!==Infinity;const nodes=graph.nodes.filter(p=>!hasYearFilter||(p.year!=null&&Number(p.year)>=min&&Number(p.year)<=max));const ids=new Set(nodes.map(p=>String(p.id)));const edges=displayEdges(graph.edges).filter(e=>ids.has(String(e.source))&&ids.has(String(e.target))&&($('show-similarity').checked||e.kind!=='similarity'));$('graph-empty').hidden=true;$('graph-fallback').hidden=true;$('similarity-legend').hidden=!$('show-similarity').checked;
 if(!nodes.length){$('timeline-labels').hidden=true;if(state.cy){state.cy.destroy();state.cy=null;}const fallback=$('graph-fallback');fallback.replaceChildren(el('p','empty-filter',graph.nodes.length?'当前年份范围内没有文献。调整筛选条件即可恢复图谱。':'此图尚无可展示文献。请重新识别种子文献。'));fallback.hidden=false;return;}
 if(typeof window.cytoscape!=='function'){const fallback=$('graph-fallback');fallback.replaceChildren(el('p','help','图形组件未加载，以下为可交互文献列表。请检查本地 vendor 资源。'));for(const paper of nodes){const button=el('button','',(paper.year||'—')+' · '+paper.title);button.addEventListener('click',()=>selectPaper(paper.id));fallback.append(button);}fallback.hidden=false;return;}
 const name=$('size-metric').value,values=nodes.map(p=>Math.log1p(Math.max(0,Number(metric(p,name))||0))),top=Math.max(...values,.0001);
 const elements=nodes.map((paper,index)=>({data:{id:String(paper.id),title:paper.title||'未命名文献',label:(paper.year?paper.year+' · ':'')+(paper.title||'未命名文献').slice(0,40)+((paper.title||'').length>40?'…':''),size:18+values[index]/top*29,color:paper.id===graph.seed_id?'#236859':(paper.year&&paper.year<2000?'#b8a177':'#8eb1bb'),year:paper.year||0,...pdfStyle(paper)},classes:paper.id===graph.seed_id?'seed':''}));
 edges.forEach((edge,index)=>elements.push({data:{id:'edge-'+index,source:String(edge.source),target:String(edge.target),kind:edge.kind||'citation'},classes:edge.kind==='similarity'?'similarity':''}));if(state.cy)state.cy.destroy();
 state.cy=window.cytoscape({container:$('cy'),elements,minZoom:.08,maxZoom:5,wheelSensitivity:.22,boxSelectionEnabled:false,style:[
 {selector:'node',style:{'background-color':'data(color)',width:'data(size)',height:'data(size)',label:'data(label)','font-family':'Segoe UI, Microsoft YaHei, sans-serif','font-size':8,color:'#647e77','text-valign':'bottom','text-margin-y':6,'text-wrap':'wrap','text-max-width':130,'text-background-color':'#fcfdfc','text-background-opacity':.8,'text-background-padding':2,'border-width':4,'border-color':'data(pdfColor)','border-style':'data(pdfStyle)'}},
 {selector:'node.seed',style:{'border-width':5,'font-weight':'bold',color:'#365f51','font-size':9}},
 {selector:'edge',style:{width:1,'line-color':'#bed0c8','target-arrow-color':'#9eb9ad','target-arrow-shape':'triangle','arrow-scale':.7,'curve-style':'bezier',opacity:.66}},
 {selector:'edge.similarity',style:{'line-style':'dashed','line-color':'#b3acc5','target-arrow-shape':'none',opacity:.45}},
 {selector:'node:selected',style:{'overlay-color':'#c9a16c','overlay-opacity':.18,'overlay-padding':7,color:'#274a3a','font-weight':'bold'}},
 {selector:'.dimmed',style:{opacity:.2}},{selector:'.highlighted',style:{opacity:1,'line-color':'#659a86','target-arrow-color':'#659a86',width:1.7}}
 ],layout:{name:'preset'}});
 state.cy.on('tap','node',event=>selectPaper(event.target.id(),false));state.cy.on('tap',event=>{if(event.target===state.cy)state.cy.elements().removeClass('dimmed highlighted');});if(snapshot){let offset=0;state.cy.nodes().forEach(n=>{const old=snapshot.positions.get(n.id());if(old)n.position(old);else{const neighbor=n.neighborhood('node').toArray().map(a=>snapshot.positions.get(a.id())).find(Boolean)||{x:0,y:0};const angle=offset++*2.4;n.position({x:neighbor.x+70*Math.cos(angle),y:neighbor.y+70*Math.sin(angle)});}});state.cy.zoom(snapshot.zoom);state.cy.pan(snapshot.pan);}else runLayout();if(state.selected&&state.cy.getElementById(String(state.selected)).length)state.cy.getElementById(String(state.selected)).select();
}
function runLayout(){if(!state.cy)return;const timeline=$('layout-select').value==='timeline';$('timeline-labels').hidden=!timeline;if(timeline){const years=state.cy.nodes().map(n=>n.data('year')).filter(y=>y>0).sort((a,b)=>a-b),minYear=years[0]||0,maxYear=years[years.length-1]||minYear,rows=new Map();state.cy.nodes().forEach(node=>{const year=node.data('year')||minYear-3,row=rows.get(year)||0;rows.set(year,row+1);node.position({x:(year-minYear)*55,y:(row-Math.floor(row/2))*(row%2?-110:110)});});state.cy.layout({name:'preset',fit:true,padding:65,animate:false}).run();$('timeline-labels').textContent=minYear?minYear+'  →  '+maxYear+' · 左早右晚，未标年文献置于左侧':'暂缺年份数据';}else state.cy.layout({name:'cose',animate:false,fit:true,padding:65,randomize:true,nodeRepulsion:12000,idealEdgeLength:100,edgeElasticity:90,gravity:.18,numIter:550,componentSpacing:110}).run();}
function selectPaper(id,focus=true,highlight=true){const paper=paperByID(id);if(!paper)return;state.selected=paper.id;if(state.cy){const node=state.cy.getElementById(String(id));state.cy.nodes().unselect();state.cy.elements().removeClass('dimmed highlighted');if(node.length){node.select();if(highlight&&state.cy.nodes().length>1){state.cy.elements().addClass('dimmed');node.closedNeighborhood().removeClass('dimmed');node.connectedEdges().addClass('highlighted');}if(focus)state.cy.animate({center:{eles:node}},{duration:220});}}renderPaper(paper);}
function addMetric(container,label,value,precision){const card=el('div','metric-card');card.append(el('strong','',precision&&value!=null?Number(value).toPrecision(3):formatNumber(value)),el('span','',label));container.append(card);}
function renderPaper(paper){
 const token=++state.selectionToken,container=$('paper-details');container.replaceChildren();$('detail-type').textContent=paper.id===state.graph.seed_id?'种子文献':(paper.type||'关联文献');container.append(el('h3','paper-title',paper.title||'未命名文献'),el('p','paper-authors',briefPaper(paper)));
 const urls=paper.urls||{},idLine=el('div','paper-id');if(paper.doi)idLine.append(link('DOI: '+paper.doi,'https://doi.org/'+paper.doi));else idLine.append(el('span','','记录 ID: '+paper.id));if(urls.landing)idLine.append(document.createElement('br'),link('出版商 / 数据源页面 ↗',urls.landing));container.append(idLine);
 const metrics=el('div','paper-metrics');addMetric(metrics,'总引用量（来源首选值）',metric(paper,'citations'));addMetric(metrics,'图内被引量',metric(paper,'local_citations'));addMetric(metrics,'图内 PageRank',metric(paper,'pagerank'),true);addMetric(metrics,'FWCI',metric(paper,'fwci'));container.append(metrics);
 const sources=el('div','metric-source');sources.append(el('p','','来源数值分别保留，不将不同数据库的引用量相加。'));for(const [name,record]of Object.entries(paper.metrics||{})){if(!record||typeof record!=='object')continue;const row=el('div','source-record');row.append(el('b','',name+' · '),document.createTextNode('被引 '+formatNumber(record.citation_count??record.cited_by_count)+(record.fwci!=null?' · FWCI '+formatNumber(record.fwci):'')+(record.fetched_at?' · '+dateLabel(record.fetched_at):'')));sources.append(row);}container.append(sources);
 if(paper.abstract){const abstract=el('details','paper-abstract');abstract.append(el('summary','','摘要'),el('p','',paper.abstract));container.append(abstract);}
 const d=pdfState(paper),downloadStatus=el('p','paper-download-state pdf-state '+d.status,'正文 PDF · '+pdfLabel(d));if(d.error&&d.error!=='library_no_permission')downloadStatus.append(el('span','download-error',' · '+downloadErrorLabel(d.error)));container.append(downloadStatus);
 const actions=el('div','paper-actions');if(d.pdf_url){actions.append(link('打开 PDF ↗',d.pdf_url,'button primary'));}else if(canResumeDownload(d)){const resume=el('button','button primary','继续原下载');resume.addEventListener('click',()=>withButton(resume,'继续中…',()=>resumeDownload(d.job_id)));actions.append(resume);}else{const download=el('button','button primary',['queued','downloading'].includes(d.status)?pdfLabels[d.status]:'下载 PDF');download.disabled=['queued','downloading'].includes(d.status);download.addEventListener('click',()=>withButton(download,'提交中…',()=>downloadPapers([paper.id])));actions.append(download);}const expand=el('button','button secondary','从此篇扩展');expand.addEventListener('click',()=>withButton(expand,'提交中…',()=>expandGraph(paper.id)));actions.append(expand);container.append(actions);
 if(canQueue(paper)){const add=el('button','text-button add-download-selection',state.downloadSelection.has(paper.id)?'从下载清单移除':'加入下载清单');add.addEventListener('click',()=>toggleDownloadSelection(paper.id,!state.downloadSelection.has(paper.id)));container.append(add);}
 if(canResumeDownload(d))container.append(el('p','help','在已连接的浏览器完成登录或页面验证后，点击“继续原下载”。'));
 if(d.pdf_url)container.append(el('p','files-list',[d.provider==='repository'?'机构库公开全文':d.provider,d.pages?d.pages+' 页':null,elapsedLabel(d.elapsed_ms)].filter(Boolean).join(' · ')));
 const relations=state.graph.edges.filter(edge=>edge.source===paper.id||edge.target===paper.id);if(relations.length){const details=el('details','edge-records');details.append(el('summary','','关系证据 · '+relations.length+' 条'));for(const edge of relations.slice(0,30)){const source=paperByID(edge.source),target=paperByID(edge.target),row=el('div','edge-record');row.append(el('p','',(source?.title||edge.source)+(edge.kind==='similarity'?' ↔ ':' → ')+(target?.title||edge.target)),el('p','','来源：'+text(edge.provider||'未标注')+' · '+text(edge.method||edge.kind||'citation')));if(edge.evidence)row.append(el('p','','证据：'+text(edge.evidence)));details.append(row);}if(relations.length>30)details.append(el('p','','此处显示前 30 条，其余关系可在导出文件中查看。'));container.append(details);}
}
async function createFromPaper(paper){if(!paper?.id)throw new Error('返回的文献尚无可用 ID，请选择已识别的候选记录。');const data=await api('/graphs',{method:'POST',body:{paper_id:paper.id,topic:$('topic').value.trim()}}),graph=data.graph||data;await loadGraphs();await loadGraph(graph.id||graph.graph_id);$('resolve-status').textContent='已保存种子文献。点击“扩展 / 继续检索”构建双向引用网络。';$('resolve-candidates').replaceChildren();$('resolve-candidates').hidden=true;notice('文献图已建立。可以调整探索层数与预算，然后开始扩展。');}
async function handleResolve(result){const candidates=list(result.candidates),ambiguous=['ambiguous','needs_selection','multiple','candidates'].includes(result.status),warnings=list(result.warnings).map(downloadErrorLabel).join('；');if(result.paper?.id&&!ambiguous){await createFromPaper(result.paper);if(warnings)notice(warnings);return;}if(candidates.length){$('resolve-status').textContent='找到多个候选，请核对标题与作者后选择。'+(warnings?' '+warnings:'');const container=$('resolve-candidates');container.replaceChildren();container.hidden=false;for(const candidate of candidates){const paper=candidate.paper||candidate,button=el('button','candidate-option');button.type='button';button.append(el('strong','',paper.title||paper.doi||'候选文献'),el('small','',briefPaper(paper)));button.addEventListener('click',()=>withButton(button,'正在建立文献图…',()=>createFromPaper(paper)));container.append(button);}return;}throw new Error(warnings||result.message||'未能识别文献。请尝试 DOI、完整标题或包含 DOI 的 PDF。');}
function numericInput(id){const input=$(id);if(!input.value||!input.checkValidity()){input.reportValidity();throw new Error('请检查检索预算与深度设置。');}const value=Number(input.value);if(!Number.isFinite(value))throw new Error('检索参数必须为数字。');return value;}
function currentSettings(){return {topic:$('topic').value.trim(),exclude:$('exclude').value.trim()};}
function expansionBudget(){return {...currentSettings(),backward_depth:numericInput('backward-depth'),forward_depth:numericInput('forward-depth'),max_nodes:numericInput('max-nodes'),max_requests:numericInput('max-requests'),max_seconds:numericInput('max-seconds'),download_limit:numericInput('download-limit')};}
async function expandGraph(paperID){if(!state.graph)return;const body=expansionBudget();if(paperID)body.paper_id=paperID;const job=await api('/graphs/'+enc(graphID())+'/expand',{method:'POST',body});notice('扩展任务已提交。本轮新增文献会按主题相关性自动创建独立下载任务，上限 '+body.download_limit+' 篇；两类进度均在当前图谱下显示。');startPolling();await pollJobs();return job;}
async function downloadPapers(ids){const job=await api('/downloads',{method:'POST',body:{paper_ids:ids,graph_id:graphID()}});notice('下载任务已提交，将在任务区显示文件与访问状态。');startPolling();await pollJobs();return job;}
function jobProgress(job){const p=job.progress;if(typeof p==='number')return p>0&&p<1?p*100:p;if(p&&typeof p==='object'){if(p.percent!=null)return Number(p.percent);if(p.total)return Number(p.completed??p.current??p.done??0)/Number(p.total)*100;}return ['completed','complete','succeeded'].includes(job.status)?100:0;}
function renderJobs(){
 $('job-count').textContent=state.jobs.length;const container=$('jobs-list');container.replaceChildren();if(!state.jobs.length){container.append(el('div','jobs-empty','还没有任务。可从种子文献或选中节点开始扩展。'));return;}
 for(const job of state.jobs.slice(0,state.jobLimit)){
 const card=el('div','job'),top=el('div','job-topline'),kind=/download/i.test(job.kind||job.type||'')?'PDF 下载':'文献扩展';top.append(el('div','job-title',job.title||kind+' · '+String(job.id).slice(0,10)),el('span','job-status '+job.status,statusNames[job.status]||job.status));card.append(top);if(job.message||job.error)card.append(el('div','job-message',text(job.error||job.message)));if(job.result?.download_job_id)card.append(el('div','job-message','本轮自动下载已安排：'+job.result.download_job_id));
 const results=list(job.state?.results||job.result?.downloads||job.result?.results||job.result?.files),blocked=results.filter(r=>r.error!=='library_no_permission'&&['blocked','needs_login','needs_browser','needs_user_action','access_denied','auth_required','waiting_user','carsi_waiting_user','publisher_verification_waiting_user','authentication_required','publisher_blocked_waiting_user','sciencedirect_robot_check'].includes(r.status));if(['blocked','waiting_user'].includes(job.status)||blocked.length)card.append(el('div','job-message','请在已连接的浏览器完成机构登录或页面验证后，点击本任务“继续”。'));
 for(const result of results.slice(0,10)){const line=el('div','job-message'),label=result.title||result.filename||paperByID(result.paper_id)?.title||result.paper_id||'';line.append(document.createTextNode(label+' · '+(statusNames[result.status]||result.status||'已处理')));if(elapsedLabel(result.elapsed_ms))line.append(document.createTextNode(' · '+elapsedLabel(result.elapsed_ms)));if(result.message||result.reason||result.error){const reason=result.error==='library_no_permission'?result.error:(result.message||result.reason||result.error);line.append(document.createTextNode(' · '+downloadErrorLabel(reason)));}if(result.attempts?.length){const details=el('details','download-attempts');details.append(el('summary','','查看 '+result.attempts.length+' 次来源尝试'));for(const attempt of result.attempts)details.append(el('p','',text(attempt.provider)+' · '+(statusNames[attempt.status]||attempt.status||'')+(attempt.error?' · '+downloadErrorLabel(attempt.error):'')+(elapsedLabel(attempt.elapsed_ms)?' · '+elapsedLabel(attempt.elapsed_ms):'')));line.append(details);}const pdfURL=result.pdf_url||(paperByID(result.paper_id)?.download?.file_id===result.file_id?paperByID(result.paper_id)?.download?.pdf_url:null);if(pdfURL)line.append(document.createTextNode(' '),link('打开 PDF ↗',pdfURL));if(result.error!=='library_no_permission'&&result.next_action?.message)line.append(el('p','download-next-action',result.next_action.message));const url=result.next_action?.url||result.url||result.landing_url||result.source_url;if(url)line.append(document.createTextNode(' '),link('打开来源 ↗',url));card.append(line);}
 const progress=el('div','job-progress'),bar=el('span');bar.style.width=Math.max(0,Math.min(100,jobProgress(job)))+'%';progress.append(bar);card.append(progress);const controls=el('div','job-controls');
 function addControl(action,label){const button=el('button','text-button',label);button.addEventListener('click',()=>withButton(button,'处理中…',async()=>{await api('/jobs/'+enc(job.id)+'/'+action,{method:'POST'});await pollJobs();}));controls.append(button);}
 if(activeStatuses.has(job.status))addControl('pause','暂停');if(['paused','blocked','waiting_user','partial'].includes(job.status))addControl('resume','继续');if(activeStatuses.has(job.status)||['paused','blocked','waiting_user','partial'].includes(job.status))addControl('cancel','取消');const evidenceButton=el('button','text-button','保存任务记录');evidenceButton.addEventListener('click',()=>saveJSON(job,'任务记录-'+job.id+'.json'));controls.append(evidenceButton);card.append(controls);container.append(card);
 }
 if(state.jobLimit<state.jobs.length){
  const more=el('button','button secondary','查看更多任务（还有 '+(state.jobs.length-state.jobLimit)+' 项）');
  more.type='button';more.onclick=()=>{state.jobLimit+=12;renderJobs();};container.append(more);
 }
}
function graphVisible(){
 return !document.hidden&&!window.frameElement?.closest('[hidden]');
}
function startPolling(){
 clearTimeout(state.pollTimer);
 if(state.graph&&graphVisible()&&!state.pollBusy&&!state.pendingGraph)state.pollTimer=setTimeout(pollJobs,100);
}
async function pollJobs(){
 if(state.pollBusy||!state.graph||state.pendingGraph||!graphVisible())return;
 state.pollBusy=true;clearTimeout(state.pollTimer);
 const id=graphID(),token=state.graphToken;
 try{
  const data=await api('/jobs?graph_id='+enc(id),{timeout:20000});
  if(token!==state.graphToken||id!==graphID()||!graphVisible())return;
  const jobs=list(data.jobs||data);
  const signature=JSON.stringify(jobs);
  const changed=signature!==state.jobsSignature;
  if(changed){state.jobs=jobs;state.jobsSignature=signature;renderJobs();}
  const active=jobs.some(job=>activeStatuses.has(job.status));
  $('poll-state').title='';
  $('poll-state').textContent=active?'正在同步任务进度':'进度已同步 · '+new Date().toLocaleTimeString('zh-CN',{hour:'2-digit',minute:'2-digit'});
  if(changed||Date.now()-state.lastRefresh>15000)await loadGraph(id,{quiet:true,skipPoll:true});
 }catch(error){
  if(id===graphID()&&!state.pendingGraph){
   $('poll-state').textContent='同步暂时中断，将自动重试';$('poll-state').title=error.message;
   state.lastRefresh=0;
  }
 }finally{
  state.pollBusy=false;
  if(graphVisible()&&state.graph&&!state.pendingGraph){
   const delay=id!==graphID()?100:state.jobs.some(job=>activeStatuses.has(job.status))?2000:6000;
   state.pollTimer=setTimeout(pollJobs,delay);
  }
 }
}
function saveJSON(data,filename){const blob=new Blob([JSON.stringify(data,null,2)],{type:'application/json;charset=utf-8'}),url=URL.createObjectURL(blob),a=document.createElement('a');a.href=url;a.download=filename.replace(/[<>:"/\\|?*]/g,'_');document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),1000);}
function pathText(path){const steps=Array.isArray(path)?path:(path.nodes||path.paper_ids||path.path||[]);if(!Array.isArray(steps))return text(path);return steps.map(step=>typeof step==='object'?(step.title||paperByID(step.id)?.title||step.id||text(step)):(paperByID(step)?.title||step)).join(' → ');}
function renderTrace(result) {
 state.trace=result;const container=$('trace-results');container.replaceChildren();
 if(result.summary)container.append(el('div','trace-summary',result.summary));
 const candidates=list(result.candidates);
 if(!candidates.length)container.append(el('p','help','当前图谱还不足以形成候选。可增加向前溯源层数，再继续扩展。'));
 candidates.forEach((candidate,index)=>{
  const paper=candidate.paper||paperByID(candidate.paper_id||candidate.id)||candidate;
  const card=el('div','trace-candidate'),heading=el('div','trace-candidate-heading');
  const title=el('button','trace-title',paper.title||candidate.title||'候选文献');
  title.addEventListener('click',()=>selectPaper(paper.id||candidate.paper_id));
  heading.append(el('span','rank-number',String(index+1).padStart(2,'0')),title);card.append(heading);
  const reviewStatus=candidate.review_status||candidate.evidence_status||candidate.status;
  const reviewLabels={pending_review:'待原文核读',confirmed:'已核验',rejected:'已排除'};
  card.append(el('div','trace-meta',[paper.year,candidate.score!=null?'候选分 '+formatNumber(candidate.score):null,reviewLabels[reviewStatus]||reviewStatus||'待核读'].filter(Boolean).join(' · ')));
  const reasons=candidate.reasons||candidate.reason||candidate.explanation||candidate.review_notes;
  if(reasons)card.append(el('p','trace-reason',list(reasons).map(text).join('；')));
  const signals=candidate.ranking_signals;
  if(signals)card.append(el('p','trace-reason','参考分支支持 '+formatNumber(signals.branch_support)+' / '+formatNumber(signals.seed_reference_branches)+' · 主题相关度 '+formatNumber(signals.relevance)));
  const paths=candidate.paths||candidate.evidence_paths||(candidate.path?[candidate.path]:[]);
  if(paths.length){const details=el('details','trace-path');details.append(el('summary','','查看引用路径与证据'));for(const path of paths.slice(0,5)){details.append(el('p','',pathText(path)));if(path.evidence)details.append(el('p','','证据：'+text(path.evidence)));}card.append(details);}
  const evidence=candidate.source_evidence||candidate.evidence||candidate.review;
  if(evidence){const details=el('details','trace-path');details.append(el('summary','','来源与核验记录'),el('p','',text(evidence)));if(candidate.reference_coverage)details.append(el('p','','参考文献覆盖：'+text(candidate.reference_coverage)));card.append(details);}
  container.append(card);
 });
 if(result.limitations)container.append(el('p','trace-limitations',list(result.limitations).map(text).join('；')));
 if(candidates.length){const button=el('button','text-button full','导出候选与证据，交给本对话核读');button.addEventListener('click',()=>saveJSON({graph_id:graphID(),...result},'母文献候选证据-'+graphID()+'.json'));container.append(button);}
}
$('seed-form').addEventListener('submit',event=>{event.preventDefault();const identifier=$('identifier').value.trim();if(!identifier)return;withButton($('resolve-button'),'正在识别文献…',async()=>{notice('');$('resolve-status').textContent='正在查询文献元数据…';$('resolve-candidates').hidden=true;try{await handleResolve(await api('/papers/resolve',{method:'POST',body:{identifier}}));}catch(error){$('resolve-status').textContent='识别未完成，可修改输入后重试。';throw error;}});});
$('pdf-input').addEventListener('change',async event=>{const file=event.target.files[0];if(!file)return;if(!file.name.toLowerCase().endsWith('.pdf')){notice('请选择 PDF 文件。',true);event.target.value='';return;}await withButton($('resolve-button'),'正在解析 PDF…',async()=>{const form=new FormData();form.append('file',file);$('resolve-status').textContent='正在识别 '+file.name;await handleResolve(await api('/papers/upload',{method:'POST',body:form}));});event.target.value='';});
$('refresh-graphs').addEventListener('click',()=>withButton($('refresh-graphs'),'读取中…',loadGraphs));
$('expand-button').addEventListener('click',()=>withButton($('expand-button'),'正在提交…',()=>expandGraph()));
$('save-settings').addEventListener('click',()=>withButton($('save-settings'),'正在保存…',async()=>{if(!state.graph)return;await api('/graphs/'+enc(graphID()),{method:'PATCH',body:currentSettings()});notice('研究主题与排除词已保存。');}));
$('trace-button').addEventListener('click',()=>withButton($('trace-button'),'正在分析引用路径…',async()=>{
 if(!state.graph)return;
 const gid=graphID(),metricName=$('size-metric').value;
 const body={...currentSettings(),mode:$('trace-mode').value,metric:metricName==='local_citations'?'citations':metricName,limit:20};
 const result=await api('/graphs/'+enc(gid)+'/trace',{method:'POST',body});
 if(gid===graphID()&&!state.pendingGraph)renderTrace(result);
}));
$('export-button').addEventListener('click',()=>{if(!state.graph)return;const a=document.createElement('a');a.href='/api/v1/graphs/'+enc(graphID())+'/export?format='+enc($('export-format').value);a.download='';document.body.append(a);a.click();a.remove();});
$('graph-search').addEventListener('input',renderGraphList);
$('size-metric').addEventListener('change',updateNodeMetrics);
$('show-similarity').addEventListener('change',()=>renderGraph({preserveView:true}));
for(const id of ['year-min','year-max'])$(id).addEventListener('change',()=>renderGraph());
$('clear-years').onclick=()=>{$('year-min').value='';$('year-max').value='';renderGraph();};
$('layout-select').addEventListener('change',runLayout);$('fit-button').addEventListener('click',()=>state.cy?.fit(undefined,55));
$('download-search').addEventListener('input',renderDownloadList);
$('download-filter').addEventListener('change',renderDownloadList);
function changeVisibleDownloads(selected){
 for(const paper of filteredDownloadPapers()){
   if(selected&&canQueue(paper))state.downloadSelection.add(paper.id);
   if(!selected)state.downloadSelection.delete(paper.id);
 }
 renderDownloadList();if(state.selected)renderPaper(paperByID(state.selected));
}
$('select-visible-downloads').addEventListener('click',()=>changeVisibleDownloads(true));
$('deselect-visible-downloads').addEventListener('click',()=>changeVisibleDownloads(false));
$('clear-download-selection').addEventListener('click',()=>{state.downloadSelection.clear();renderDownloadList();if(state.selected)renderPaper(paperByID(state.selected));});
const downloadRequests=new Map();
$('download-selected').addEventListener('click',()=>withButton($('download-selected'),'提交中…',async()=>{
 const ids=[...state.downloadSelection],gid=graphID();let submitted=0;
 updateDownloadControls();
 try{
   for(let i=0;i<ids.length&&graphID()===gid;i+=10){
     const group=ids.slice(i,i+10),key=JSON.stringify([gid,group]);
     if(!downloadRequests.has(key))downloadRequests.set(key,crypto.randomUUID());
     await api('/downloads',{method:'POST',body:{graph_id:gid,paper_ids:group,request_id:downloadRequests.get(key)}});
     downloadRequests.delete(key);submitted+=group.length;
     if(graphID()===gid)for(const id of group)state.downloadSelection.delete(id);
   }
   notice('已提交 '+submitted+' 篇文献的下载任务。');
 }catch(error){throw Error('已确认提交 '+submitted+' 篇。其余选择已保留。'+error.message);}
 finally{startPolling();}
}).finally(()=>{renderDownloadList();if(state.selected)renderPaper(paperByID(state.selected));}));
$('browser-connect').addEventListener('click',()=>browserAction('connect'));
$('browser-disconnect').addEventListener('click',()=>browserAction('disconnect'));
$('browser-refresh').addEventListener('click',()=>loadBrowserStatus(true));
window.addEventListener('pagehide',()=>clearTimeout(browserState.timer));
browserChoice.onchange=()=>{browserState.error='';renderBrowserStatus();};
loadBrowserStatus(true);
const graphResize=()=>{
 if(!graphVisible())return;
 state.cy?.resize();
 if(!state.pollTimer)startPolling();
};
new ResizeObserver(graphResize).observe($('cy'));
document.addEventListener('visibilitychange',()=>{
 if(graphVisible()){graphResize();startPolling();}
 else clearTimeout(state.pollTimer);
});
const parentPane=window.frameElement?.closest('.view');
if(parentPane)new MutationObserver(()=>{
 if(graphVisible()){requestAnimationFrame(graphResize);startPolling();}
 else clearTimeout(state.pollTimer);
}).observe(parentPane,{attributeFilter:['hidden']});
loadHealth();
loadGraphs().then(async()=>{
 if(state.pendingGraph||state.graph)return;
 const requested=new URLSearchParams(location.search).get('graph');
 if(requested){
  if(!state.graphs.some(g=>String(graphID(g))===requested)){
   $('graph-title').textContent='找不到指定的文献图';
   $('graph-subtitle').textContent='请在“我的文献图”里重新选择。';
   $('notice').dataset.missingGraph='true';
   notice('指定的文献图不在当前列表中，请刷新列表或重新选择。',true);
   return;
  }
  return loadGraph(requested);
 }
 let saved;
 try{saved=localStorage.getItem('literature-atlas-graph');}catch{}
 const graph=state.graphs.find(g=>String(graphID(g))===saved)||state.graphs[0];
 if(graph)await loadGraph(graphID(graph));
}).catch(error=>{
 if(!state.graphs.length)$('graph-list').replaceChildren(el('p','help','文献图列表读取失败，请点击刷新。'));
 notice('文献图载入失败：'+error.message,true);
});
})();



