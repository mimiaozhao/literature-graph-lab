import {batchControls,promptRecovery} from './batch_controls.js';
import {EvidenceWorkspace} from './evidence_workspace.js?v=20261218';
import {contextDialog,taskDialog,languageSettings} from './workbench.js?v=20261218.2';
import {button} from './research_tools.js?v=20261218';
import {api, readerAPI} from './api.js';
import {queueSummary} from './workflow_queue.js?v=20261212-audit';
import {$, el, empty, list, enc, notice, action, title, remember, recalled} from './ui.js';
import {ReadingWorkspace} from './reading.js?v=1227';
import {ProcessingWorkspace} from './processing.js?v=0.6.0';
import {DualReviewWorkspace} from './dual_reviews.js?v=1227';
import {SettingsWorkspace} from './settings.js?v=0.6.0';
import {NoveltyWorkspace} from './novelty.js?v=20261218';
import {ExpansionWorkspace} from './expansion.js?v=0.6.0';
import {LibraryWorkspace} from './library_workspace.js?v=0.4.0';
import {citationDialog} from './citation_map.js?v=1227';

let currentView = null, graphID = null, graphRequest=0, polling = false, queuePolling = false, readingInitialized = false;
const navMore=document.querySelector('.nav-more');
function expandNavigation(open){
  navMore.setAttribute('aria-expanded',String(open));
  navMore.textContent=open?'收起 ⌃':'全部功能 ⌄';
  $('main-nav').classList.toggle('expanded',open);
  if(!open)centerNavigation();
}
function centerNavigation(){
  const nav=$('main-nav'),current=nav.querySelector('.active');
  if(current&&nav.scrollWidth>nav.clientWidth)nav.scrollLeft+=current.getBoundingClientRect().left-nav.getBoundingClientRect().left-(nav.clientWidth-current.offsetWidth)/2;
}
navMore.onclick=()=>expandNavigation(navMore.getAttribute('aria-expanded')!=='true');
document.addEventListener('click',e=>{if(!e.target.closest('.nav-more,#main-nav')&&$('main-nav').classList.contains('expanded'))expandNavigation(false);});
window.addEventListener('resize',()=>expandNavigation(false));
const navigate = (view, {push=false,syncSession=true,reviewSelection,reviewTrace,taskID,catalogQuery}={}) => {
  if (!['reading','library','research-map','processing','graph','review','trace','proposals','novelty','expansion','settings'].includes(view)) return;
  const switching=currentView!==view;
  if(switching&&currentView==='reading')reading.leave();
  if(switching&&currentView==='novelty')novelty.leave();
  if(switching)graphRequest++;
  if(switching&&currentView==='review')reviews.leave();
  if(switching&&writingViews[currentView])writingViews[currentView].leave();
  if(switching&&syncSession){window.scrollTo(0,0);$('notice').hidden=true;}
  closeQueue();
  currentView = view; document.querySelectorAll('main>.view').forEach(node => { node.hidden = node.id !== 'view-' + view; });
  document.querySelectorAll('[data-view]').forEach(button => { button.classList.toggle('active', button.dataset.view === view); button.setAttribute('aria-current', button.dataset.view === view ? 'page' : 'false'); });
  if(!reading.embedded)remember('view', view);
  expandNavigation(false);
  const route=new URL(location.href);route.searchParams.set('view',view);
  if(!['trace','proposals'].includes(view)||view!==new URL(location.href).searchParams.get('view'))route.searchParams.delete('task');
  if(view!=='proposals'||taskID)route.searchParams.delete('proposal_version');
  if(view!=='graph')route.searchParams.delete('graph');
  else if(taskID)route.searchParams.set('graph',taskID);
  for(const key of ['reading','review','novelty','expansion'])if(key!==view)route.searchParams.delete(key);
  if(view==='expansion'&&syncSession&&expansion.session?.id)route.searchParams.set('expansion',expansion.session.id);
  if(view==='novelty'&&syncSession&&novelty.session?.id)route.searchParams.set('novelty',novelty.session.id);
  if(view==='review'&&syncSession){
    const id=reviewSelection||reviewTrace?'new':taskID||reviews.selectedId;
    if(id)route.searchParams.set('review',id);
  }
  if(writingViews[view]&&syncSession&&(taskID||writingViews[view].current?.id))route.searchParams.set('task',taskID||writingViews[view].current.id);
  if(taskID&&['expansion','novelty'].includes(view))route.searchParams.set(view,taskID);
  if(view!=='reading'){route.searchParams.delete('paper');route.searchParams.delete('pdf_page');}
  if(push&&route.href!==location.href)history.pushState(null,'',route);else history.replaceState(null,'',route);
  if(view==='trace'||view==='proposals')action(null,()=>writingViews[view].init());
  if(view==='library'){
    if(taskID==='zotero')library.showZotero();
    action(null,()=>catalogQuery?library.catalog.preset({q:catalogQuery}):library.init());
  }
  if(view==='research-map')action(null,()=>library.initMap());
  if (view === 'processing') action(null,async()=>{
    processing.checkZotero();
    if(taskID==='zotero-import')processing.showZotero();
    await Promise.all([processing.load(),processing.poll()]);
    if(taskID&&currentView==='processing'&&taskID.startsWith('readerbatch_'))await processing.inspectBatch(taskID);
  });
  if (view === 'expansion') action(null, async() => {
    const initialized=expansion.initialized;
    await expansion.init();
    if(initialized&&currentView==='expansion'&&(taskID||!syncSession)){
      const id=route.searchParams.get('expansion');
      if(id)await expansion.load(id,true);else expansion.clear();
    }
  });
  if(view==='review')action(null,()=>reviews.init({selection:reviewSelection,trace:reviewTrace,restore:!syncSession}));
  if(view==='settings'&&!settings.profile)action(null,async()=>{
    await reviews.profileReady;
    if(!settings.profile)await settings.load();
  });
  if (view === 'novelty') {
    if(switching||!syncSession||taskID){
      action(null,async()=>{if(!syncSession&&!route.searchParams.has('novelty'))novelty.newSession();await novelty.init();});
    }
    requestAnimationFrame(()=>novelty.graph.cy?.resize());
  }
  if (view === 'reading') {
    requestAnimationFrame(() => reading.pdf.refresh());
    if (!readingInitialized) { readingInitialized = true; action(null, () => reading.search($('topic-query').value)); }
  }
  if(view==='graph'){
    const id=route.searchParams.get('graph');
    if(id&&id!==graphID){
      graphID=null;
      $('graph-process').disabled=$('graph-reading').disabled=true;
      $('graph-frame').src='/?graph='+enc(id);
    }else if($('graph-frame').getAttribute('src')==='about:blank')$('graph-frame').src='/';
    else if(graphID)setGraph(graphID,$('graph-context').textContent);
  }
};
function setGraph(id,title){
  graphID=id;
  $('graph-standalone').href='/?graph='+enc(id);
  $('graph-context').textContent=title||'文献关系、扩展与下载';
  $('graph-process').disabled=$('graph-reading').disabled=false;
  if(currentView==='graph'){
    const url=new URL(location.href);url.searchParams.set('graph',id);
    history.replaceState(history.state,'',url);
  }
}
const openGraph = async paperID => {
  const request=++graphRequest;
  const graph = await readerAPI('/graph', {method:'POST',body:{paper_id:paperID}});
  if(request!==graphRequest)return;
  const id=graph.id||graph.graph_id;
  if(!id)throw Error('图谱未返回有效标识。');
  $('graph-frame').src='/?graph='+enc(id);
  setGraph(id,graph.title||graph.topic);
  navigate('graph',{push:true});
};
const reading = new ReadingWorkspace({navigate,openGraph});
const openCitations=seed=>citationDialog(seed,reading,navigate);
const chain=button('引文追溯',()=>{if(!reading.current?.paper_id)throw Error('请先打开一篇文献。');openCitations(reading.current.paper_id);});
chain.id='paper-lineage';chain.hidden=true;
$('paper-graph').before(chain);
$('graph-back').before(button('引文追溯',async()=>{
  const v=graphID?await api('/graphs/'+enc(graphID)):null;
  openCitations(v?.seed_id);
}));
document.addEventListener('citation-open',e=>openCitations(e.detail?.id));
const writingViews={trace:new EvidenceWorkspace(false,reading,reviewTrace=>navigate('review',{push:true,reviewTrace})),proposals:new EvidenceWorkspace(true,reading)};
$('open-trace').onclick=()=>action(null,async()=>{navigate('trace',{push:true});writingViews.trace.prefill($('topic-query').value);});
const library=new LibraryWorkspace({reading,navigate});
const processing = new ProcessingWorkspace({openReading:rid => reading.openID(rid),openGraph,
  onZotero:()=>navigate('library',{push:true,taskID:'zotero'}),
  onImported:()=>{library.catalog.loadedAt=0; if(currentView==='library')action(null,()=>library.catalog.load(false,true));},
  onReady:() => { reading.search(reading.query || '').catch(error => notice(error.message,true)); reviews.poll().catch(error => notice(error.message,true)); settings.refreshStatus().catch(() => {}); }});
const reviews=new DualReviewWorkspace(()=>navigate('library',{push:true}));
$('config-apply-review').hidden=true;
const novelty = new NoveltyWorkspace({reading,openGraph});
const expansion = new ExpansionWorkspace({onProcess:async session=>{
  navigate('processing',{push:true});
  if(session?.reading_batch_id){
    await processing.poll();const batch=await readerAPI('/batches/'+enc(session.reading_batch_id));
    processing.monitor.choose(batch);return;
  }
  if(session)await processing.selectBulk('latest',{id:session.id,title:session.prompt,
    ids:[...new Set(session.results.filter(row=>row.status==='success').map(row=>row.paper_id))]});
},onSettings:section=>{
  navigate('settings',{push:true});
  if(section==='institution')settings.showInstitution();
}});
processing.models=batchControls($('process-selected').closest('.batch-toolbar'),{});
expansion.makeModels=()=>batchControls($('expansion-create'),reviews.defaults,true);
const settings = new SettingsWorkspace({onDefaults:defaults=>{
  reviews.defaults={...defaults};processing.models.fill(defaults);expansion.models?.fill(defaults);
},onStatus:renderStatus,
  onBatch:() => processing.poll(),applyReview:async()=>{}});

function renderStatus(status) {
  processing.monitor.setExecutor(status.codex);
  const codex = status.codex || {}, translation = status.translation || {}, badge = $('service-status');
  badge.classList.toggle('ready', !!codex.ready); badge.classList.toggle('attention', !codex.ready);
  badge.querySelector('span').textContent = codex.ready ? '本地服务已连接' : 'Codex 待配置';
  badge.title = [codex.ready ? 'Codex 已登录' : '点击设置 Codex 解读', translation.ready ? '离线翻译已就绪' : '可在设置中选装离线翻译'].join('\n');
}
document.querySelectorAll('[data-view]').forEach(button => button.onclick = () => {
  expandNavigation(false);
  if(button.dataset.view===currentView){window.scrollTo(0,0);return;}
  navigate(button.dataset.view,{push:true});
});
$('service-status').onclick = () => { navigate('settings',{push:true}); action(null, () => settings.refreshStatus()); };
const languagePane=languageSettings();
document.querySelector('.settings-nav')?.after(languagePane);
document.addEventListener('research-open',e=>action(null,async()=>{
  const p=e.detail;
  if(p.where==='citations')return openCitations(p.id);
  if(p.where==='contexts')return contextDialog(p.id);
  if(p.where==='reading'&&p.entry){
    if(reading.embedded){window.open('/reader/?view=reading&reading='+enc(p.entry.reading_id),'_blank','noopener');return;}
    return reading.openID(p.entry.reading_id,p.entry);
  }
  if(p.taskID)return navigate(p.where,{push:true,taskID:p.taskID});
  if(p.where==='review'){
    const key='review:new',prior=recalled(key,{})||{};
    if(prior.question&&p.question&&prior.question!==p.question&&!confirm('使用这次的研究问题替换未提交的综述主题？'))return;
    remember(key,{...prior,source:'',selected:[],reading_ids:null,evidence_trace_id:null,question:p.question||prior.question||'',
      options:{...prior.options,context_id:p.context_id||null,set_id:p.set_id||null,directions:p.directions||[]}});
    navigate('review',{push:true,taskID:'new'});return;
  }
  if(writingViews[p.where]){
    const w=writingViews[p.where];
    if(!w.ready)w.setup();
    if(p.question&&w.question.value&&w.question.value!==p.question&&!confirm('使用当前问题替换已暂存的题目？其他材料将保留。'))return;
    navigate(p.where,{push:true,taskID:'new'});w.useContext(p);
  }
}));
$('graph-back').onclick = () => navigate('reading',{push:true});
window.addEventListener('message',event=>{
  if(event.origin!==location.origin||event.source!==$('graph-frame').contentWindow)return;
  const data=event.data;
  if(data?.type!=='literature-graph-selected'||typeof data.id!=='string'||!data.id)return;
  setGraph(data.id,data.title);
});
$('graph-process').onclick = () => action($('graph-process'), async () => {
  const gid = graphID; if (!gid) throw new Error('请先在图谱工作区选择或建立文献图。');
  const graph = await api('/graphs/' + enc(gid)), paperIDs = list(graph.nodes).map(node => node.id || node.paper_id || node.data?.id).filter(Boolean);
  if(gid!==graphID||currentView!=='graph')return;
  if (!paperIDs.length) throw new Error('当前文献图没有文献。');
  navigate('processing',{push:true});
  await processing.selectBulk('graph',{id:gid,title:$('graph-context').textContent||graph.topic||'当前图谱',ids:[...new Set(paperIDs)]});
});
$('graph-reading').onclick = () => action($('graph-reading'), async () => {
  const gid = graphID; if (!gid) throw new Error('请先选择文献图。');
  const [data, graph] = await Promise.all([api('/graphs/' + enc(gid) + '/readings'),api('/graphs/' + enc(gid))]);
  if(gid!==graphID||currentView!=='graph')return;
  const latest = new Map(), papers = new Map(list(graph.nodes).map(paper => [paper.id,paper]));
  list(data.readings).filter(record => record.status === 'ready').sort((a,b) => (Date.parse(b.created_at)||0)-(Date.parse(a.created_at)||0)||(Date.parse(b.updated_at)||0)-(Date.parse(a.updated_at)||0)).forEach(record => { if (!latest.has(record.paper_id)) latest.set(record.paper_id,record); });
  $('evidence-dialog').querySelector('h2').textContent = '阅读图中文献'; const root = $('evidence-dialog-content'); root.replaceChildren();
  if (!latest.size) root.append(empty('当前图谱还没有已完成的阅读包。点击“选择图中文献”核对清单后可提交处理。'));
  [...latest.values()].forEach(record => { const node = el('article','evidence-entry'); node.append(el('h3','',title(papers.get(record.paper_id) || {title:record.paper_id})));
    const button = el('button','button secondary','阅读 ↗'); button.onclick = () => action(button, async () => { await reading.openID(record.id); $('evidence-dialog').close(); }); node.append(button); root.append(node); });
  $('evidence-dialog').showModal();
});

async function poll() {
  if (polling || document.hidden) return; polling = true;
  try { const results = await Promise.allSettled([currentView==='review'?reviews.poll():Promise.resolve(),currentView==='novelty'?novelty.poll():Promise.resolve()]); results.forEach((result,index) => { if (result.status === 'rejected' && index===1&&currentView==='novelty') notice('进度读取失败：' + result.reason.message,true); }); }
  finally { polling = false; }
}
function pollExpansion(){if(!document.hidden)expansion.poll().catch(()=>{});}
function pollProcessing(){if(!document.hidden&&currentView==='processing')processing.poll().catch(()=>{});}
let lastQueue;
function closeQueue(){$('queue-menu').hidden=true;$('global-queue').setAttribute('aria-expanded','false');}
function showQueue(){
  const menu=$('queue-menu'),q=lastQueue;
  menu.replaceChildren(el('h2','','后台任务'));
  const jump=(name,view,taskID)=>{
    const button=el('button','text-button',name+' ↗');
    button.type='button';button.onclick=()=>navigate(view,{push:true,taskID});menu.append(button);
  };
  if(q){
    const actions={dual_review:'review',review:'review',expansion:'expansion',novelty:'novelty',evidence_trace:'trace',proposals:'proposals',corpus_tree:'research-map',batch:'processing'};
    const tasks=list(q.active_tasks).concat(list(q.waiting));
    menu.append(el('p','',queueSummary(q)));
    for(const row of tasks)if(actions[row.kind]&&row.kind!=='batch')jump(row.label,actions[row.kind],row.id);
    if(list(q.jobs).some(j=>j.kind==='zotero_read'))jump('查看 Zotero 选文','library','zotero');
    if(list(q.jobs).some(j=>j.kind==='zotero_import'))jump('查看 Zotero 导入','processing','zotero-import');
    const graphs=new Set(list(q.jobs).filter(j=>j.graph_id).map(j=>j.graph_id));
    for(const id of graphs)jump('查看图谱任务','graph',id);
  }else menu.append(el('p','muted','暂时无法获取队列，正在重试。'));
  menu.append(button('全部任务与失败处理',()=>{closeQueue();taskDialog(navigate);},'button primary'));
  menu.append(button('研究记录与证据集合',()=>{closeQueue();return contextDialog();},'text-button'));
  jump('查看文献处理进度','processing');
  menu.hidden=false;$('global-queue').setAttribute('aria-expanded','true');
}
$('global-queue').onclick=()=>$('queue-menu').hidden?showQueue():closeQueue();
document.addEventListener('click',e=>{if(!e.target.closest('#queue-menu,#global-queue'))closeQueue();});
document.addEventListener('keydown',e=>{
  if(e.key!=='Escape')return;
  if(!$('queue-menu').hidden){closeQueue();$('global-queue').focus();}
  if($('main-nav').classList.contains('expanded')){expandNavigation(false);navMore.focus();}
});
async function pollQueue(){
  if(document.hidden||queuePolling)return;queuePolling=true;
  const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),20000);
  try{
    const q=await readerAPI('/queue',{signal:controller.signal});processing.monitor.setQueue(q);lastQueue=q;
    $('global-queue').textContent=queueSummary(q);$('global-queue').title=queueSummary(q);
  }catch{lastQueue=null;$('global-queue').textContent='队列离线';$('global-queue').title='暂时无法读取队列';}
  finally{
    clearTimeout(timer);queuePolling=false;
    const menu=$('queue-menu');
    if(!menu.hidden&&!menu.contains(document.activeElement))showQueue();
  }
}
async function start() {
  const params = new URLSearchParams(location.search), requested=params.get('view'),view = params.get('expansion') || requested==='expansion' ? 'expansion' : (params.get('reading')||params.get('paper')) ? 'reading' : (params.get('novelty') || requested==='novelty') ? 'novelty' : params.get('review') ? 'review' : ['reading','library','research-map','processing','graph','review','trace','proposals','settings'].includes(requested)?requested:recalled('view','reading');
  reviews.profileReady=settings.load().catch(e=>notice('设置读取失败，已使用默认参数。'+e.message,true));
  readingInitialized = view === 'reading'; navigate(view);
  setInterval(()=>{if(!document.hidden&&writingViews[currentView])action(null,()=>writingViews[currentView].poll());},2500);
  promptRecovery().catch(e=>notice('恢复检查未完成，历史任务仍保留。'+e.message,true));
  setInterval(poll,2500);setInterval(pollExpansion,2500);setInterval(pollProcessing,2500); setInterval(() => { if (!document.hidden) settings.refreshStatus().catch(() => {}); },60000);
  setInterval(pollQueue,5000);pollQueue();
  const initial = await Promise.allSettled([...(readingInitialized ? [reading.init()] : []),reviews.profileReady,settings.refreshStatus()]);
  initial.forEach(result => { if (result.status === 'rejected') notice('初始化：' + result.reason.message,true); });
}
document.addEventListener('visibilitychange',() => { if (!document.hidden) {poll();pollExpansion();pollProcessing();} });
window.addEventListener('popstate',()=>{
  const p=new URLSearchParams(location.search);
  const view=p.get('view')||(p.has('review')?'review':'reading');
  navigate(view,{syncSession:false});
  if(view==='reading')action(null,()=>reading.restoreRoute(p));
});
start();
