import {api,readerAPI} from './api.js';
import {el,list,enc,statusTag,action} from './ui.js';

const active=new Set(['running','queued','pausing']);
const attention=new Set(['paused','failed','partial','waiting_user','waiting_login','needs_attention','attention']);
const finished=new Set(['completed','ready','skipped']);
const downloadSuccess=new Set(['success','cached','downloaded','open_access_downloaded','already_downloaded','imported']);
const generation=new Set(['cards','layers']);
const runtimeStates=new Set(['leased','preparing','indexing']);
const stageNames={queued:'等待执行',pending:'等待执行',initializing:'准备本批文献',preparing:'解析 PDF',parse:'解析 PDF',verify_pdf:'正文核验未通过',cards:'生成知识卡',layers:'生成分层解读',index:'校验并建立检索索引',indexing:'校验并建立检索索引',done:'处理完成',download:'下载正文'};
const kindName=b=>b.kind==='install_translation'?'离线翻译模型安装':b.kind==='download'?(b.process?'下载并处理':'正文下载'):'文献处理';
export const groupFor=b=>active.has(b.status)?'active':attention.has(b.status)?'attention':'history';
const textError=value=>typeof value==='string'?value:value?.message||value?.code||'';
const elapsed=ms=>{const s=Math.max(0,Math.floor(ms/1000));return s<60?`${s} 秒`:`${Math.floor(s/60)} 分 ${s%60} 秒`;};
const time=value=>{const d=new Date(value);return Number.isFinite(+d)?d.toLocaleString('zh-CN',{hour12:false}):'暂无记录';};
const processingTag=state=>{const tag=statusTag(state),label={partial:'部分完成',pending:'等待执行',checking:'读取状态',awaiting_generation:'等待模型',preparing:'解析中',indexing:'建库中',leased:'生成中',pausing:'正在暂停'}[state];if(label)tag.textContent=label;return tag;};
const validLease=t=>t?.status==='leased'&&Number.isFinite(t.lease?.expires_at)&&t.lease.expires_at*1000>Date.now();

export function processingIssue(value){
  const error=textError(value);
  if(error.includes('no_verified_pdf_after_fallback'))return '文献无效（仅本轮）。常规下载和 Sci-Hub 都没有取得核验通过的 PDF，已跳过本篇。';
  if(error.startsWith('CODEX_EXEC_FAILED:')&&/invalid_json_schema|Invalid schema|Invalid JSON schema/.test(error))return '模型请求格式不兼容，本次复核尚未执行；原任务进度已保留，需要更新后台格式后重试。';
  if(error.startsWith('VISUAL_REVIEW_INCOMPLETE:'))return '原文视觉复核尚未完成：'+error.slice('VISUAL_REVIEW_INCOMPLETE:'.length).trim();
  if(error.includes('仍有未检查页面或未解决的图表、公式、解析问题'))return '这是旧版页面复核提示，没有列出具体问题。重试本篇会逐项复核并记录具体页码；已完成的其他论文不会重做。';
  if(error.startsWith('SOURCE_REPAIR_REQUIRED:'))return '原文解析需要修复：'+error.slice('SOURCE_REPAIR_REQUIRED:'.length).trim();
  if(error.includes('未可靠提取文字的页面'))return '原 PDF 有页面缺少可提取文字。重试本篇会核对空白页；仍有内容无法解析时会列出页码。';
  if(error.startsWith('SOURCE_BBOX_INVALID:')){
    const page=error.match(/:P(\d+)-B/);
    return (page?'第 '+Number(page[1])+' 页':'原文')+'的文字定位框无效。重试本篇会从原 PDF 核对字符坐标，无法恢复时需更换可定位的正文。';
  }
  if(error.startsWith('CODEX_INPUT_TOO_LARGE:'))return error.includes('本篇共')?error.slice(error.indexOf(':')+1).trim():'本篇完整输入超过单次处理上限。重试本篇会压缩重复的定位信息，并保留全部原文和页图。';
  if(error.includes('没有已核验的可用 PDF'))return '缺少已核验的正文，请先补充或核验 PDF。';
  if(/^(?:CODEX_)?(?:LOGIN_REQUIRED|NOT_LOGGED_IN|LOGIN|AUTH_REQUIRED)\b/i.test(error))return '模型执行器需要登录，进度已保存。';
  if(/^(?:CODEX_)?(?:USAGE_LIMIT|RATE_LIMIT|LIMIT|QUOTA)\b/i.test(error))return '服务额度或频率受限，进度已保存。';
  if(/^(?:[A-Z_]*(?:QUOTE|ANCHOR|VALIDATION|INVALID_RESULT)[A-Z_]*):/.test(error))return '生成结果未通过校验：'+error;
  return error.length>320?error.slice(0,320)+'…（展开逐篇错误查看完整原因）':error;
}

export function processingItemView(batch,item,task){
  let state=item.status||'queued',stage=task?.stage||item.stage||'pending';
  const settled=finished.has(state)||state==='failed';
  if(!settled&&active.has(batch.status)){
    if(validLease(task))state='leased';
    else if(['preparing','indexing'].includes(task?.status))state=task.status;
    else if(task?.status==='awaiting_generation')state='awaiting_generation';
    else if(['failed','needs_attention','cancelled','sync_failed'].includes(task?.status))state=task.status;
  }else if(!settled)state=batch.status;
  if(state==='preparing')stage='preparing';
  if(state==='indexing')stage='index';
  if(finished.has(state))stage='done';
  return {state,stage,currentConfirmed:active.has(batch.status)&&['leased','preparing','indexing'].includes(state)};
}

export function processingView(batch,{tasks=new Map(),jobs=new Map(),papers=new Map(),executor={},paperID=null}={}){
  const items=list(batch.items||batch.results),ids=list(batch.paper_ids).length?batch.paper_ids:items.map(i=>i.paper_id);
  const total=batch.total??ids.length;const skipped=items.filter(i=>i.status==='skipped').length;let done=items.filter(i=>finished.has(i.status)&&i.status!=='skipped').length,failed=items.filter(i=>i.status==='failed').length;
  const childJobs=list(batch.jobs).map(id=>jobs.get(id)).filter(Boolean);
  const job=childJobs.find(j=>j.status==='running')||childJobs.find(j=>['waiting_user','queued','paused','pausing'].includes(j.status));
  const pending=i=>!finished.has(i.status)&&i.status!=='failed'&&(!paperID||i.paper_id===paperID);
  const leased=items.find(i=>pending(i)&&validLease(tasks.get(i.task_id)));
  const preparing=items.find(i=>pending(i)&&['preparing','indexing'].includes(tasks.get(i.task_id)?.status));
  const item=leased||preparing||items.find(i=>paperID&&i.paper_id===paperID)||items.find(pending)||items.find(i=>i.status==='failed');
  const task=item?tasks.get(item.task_id):null;
  let pid=item?.paper_id||ids[0],stage=task?.stage||item?.stage||'pending',state=batch.status,updated=task?.updated_at||batch.updated_at;
  let currentConfirmed=!!leased||!!preparing,download=null;
  if(childJobs.length){
    const rows=childJobs.flatMap(j=>list(j.state?.results||j.result?.results));
    download={done:childJobs.reduce((n,j)=>n+Math.min(j.state?.index??0,list(j.params?.paper_ids).length),0),
      success:rows.filter(r=>downloadSuccess.has(r.status)).length,failed:rows.filter(r=>!downloadSuccess.has(r.status)&&r.status!=='waiting_user').length};
  }
  if(job){
    const jobIds=list(job.params?.paper_ids),index=job.state?.index??0;
    pid=jobIds[index]||pid;stage='download';state=job.status;updated=job.updated_at;currentConfirmed=job.status==='running';
  }else if(batch.kind==='download'&&!items.length){stage='download';}
  if(!job&&preparing&&task?.status==='preparing')stage='preparing';
  if(!job&&preparing&&task?.status==='indexing')stage='index';
  if(!job&&task&&!leased&&!preparing)state=['awaiting_generation','leased'].includes(task.status)?'queued':task.status||state;
  if(!job&&!task&&active.has(batch.status))state=batch.status==='queued'?'queued':'checking';
  if(!job&&!task&&textError(item?.error).includes('没有已核验的可用 PDF'))stage='verify_pdf';
  if(!active.has(batch.status)){state=batch.status;currentConfirmed=false;}
  const initializing=batch.kind==='process'&&active.has(batch.status)&&items.length<total;
  if(initializing&&!currentConfirmed){stage='initializing';state=batch.status;}
  const paper=papers.get(pid),name=paper?.title||item?.title||item?.paper?.title||pid||kindName(batch);
  const defaults=task?.profile_snapshot?.profile?.defaults||batch.profile_snapshot?.profile?.defaults||{};
  let model='当前阶段不调用生成模型',modelLabel='当前模型',effort=null;
  if(generation.has(stage)){
    if(leased&&task?.lease?.owner==='litreader'&&active.has(batch.status)){
      model=item?.generation?.model||executor.model||'执行器未报告模型';modelLabel='正在使用';effort=item?.generation?.reasoning_effort||defaults.reasoning_effort||executor.reasoning_effort;
    }else if(leased&&active.has(batch.status)){
      model='外部执行器未报告模型';modelLabel='正在使用';
    }else{model=defaults.model||'任务未记录模型';modelLabel='任务配置';effort=defaults.reasoning_effort;}
  }
  if(!active.has(batch.status)&&batch.status==='completed'){model=defaults.model||'历史任务未记录模型';modelLabel='任务配置（快照）';stage='done';}
  if(batch.kind==='download'&&!batch.process){
    const retained=batch.download_pending?Math.max(0,total-batch.download_pending.length):0;
    done=batch.download_counts?.success??(batch.status==='completed'?total:retained+(download?.success??0));
    failed=batch.download_counts?.failed??download?.failed??0;
  }
  const settled=done+failed+skipped;
  const gen=item?.generation||batch.generation;
  const attempt=gen?.task_id===item?.task_id&&gen?.stage===stage&&gen?.status==='running'?gen.attempt:1;
  const repairError=currentConfirmed&&attempt>1?textError(gen?.validation_error):'';
  let activity='';
  if(currentConfirmed)activity=leased?(attempt>1?'模型正在根据校验反馈修正结果，无需手动确认。':'模型正在生成结果，无需手动确认。'):stage==='download'?'正在获取正文。':'后台正在处理此篇，无需手动确认。';
  else if(attention.has(state))activity='当前没有运行，此项等待处理';
  else if(initializing)activity=`正在准备处理记录：已登记 ${items.length} / ${total} 篇；准备完成后自动开始生成。`;
  else if(task?.status==='awaiting_generation')activity='正在排队等待模型执行，轮到本篇会自动开始，无需确认。';
  else if(task?.status==='leased')activity='上次执行凭据已失效，正在等待后台重新调度。';
  else activity='正在读取本篇的执行状态；暂未确认是否开始，无需点击确认。';
  return {batch,items,ids,total,done,failed,skipped,settled,pid,name,paper,stage,stageLabel:(stageNames[stage]||stage)+(attempt>1?` · 校验修正第 ${attempt-1} 次`:''),state,task,job,
    currentConfirmed,initializing,activity,repairError,position:Math.max(1,ids.indexOf(pid)+1),model,modelLabel,effort,configuredModel:defaults.model,
    updated,download,progressKnown:!!items.length||!!download||!!batch.download_counts||batch.status==='completed',error:currentConfirmed?'':textError(job?.error||item?.error||task?.error||batch.error),
    percent:total?Math.min(100,done/total*100):0};
}

export class ProcessingMonitor{
  constructor({root,listRoot,openReading,control,refresh}){
    this.openErrors=new Set();
    this.pendingControls=new Set();
    Object.assign(this,{root,listRoot,openReading,control,refresh});this.tasks=new Map();this.jobs=new Map();this.papers=new Map();this.paperRetry=new Map();this.executor={};this.expanded=new Set();this.itemLimits=new Map();this.filter='active';this.visibleLimit=8;this.batches=[];this.lastRead=0;
    const panel=el('section','processing-monitor page-card');panel.id='processing-monitor';
    const head=el('div','processing-monitor-head');this.heading=el('h2','','当前处理');head.append(this.heading);
    this.sync=el('span','tag');this.sync.id='processing-sync';head.append(this.sync);
    const update=el('button','button secondary','刷新进度');update.onclick=()=>refresh();head.append(update);panel.append(head);
    this.focus=el('div');this.focus.id='processing-current';this.freshness=el('p','help');this.freshness.id='processing-freshness';panel.append(this.focus,this.freshness);
    root.querySelector('.page-heading').after(panel);
    const queue=el('section','processing-queue page-card');queue.id='processing-queue';
    const queueHead=el('div','processing-monitor-head');queueHead.append(el('h2','','处理任务'));
    this.tabs=el('div','processing-tabs');this.tabs.setAttribute('aria-label','任务分类');queueHead.append(this.tabs);queue.append(queueHead);
    const oldHeading=listRoot.previousElementSibling;if(oldHeading?.classList.contains('section-heading'))oldHeading.hidden=true;
    panel.after(queue);queue.append(listRoot);this.more=el('button','button secondary','显示更多任务');
    this.more.onclick=()=>action(this.more,async()=>{
      this.visibleLimit+=8;
      if(this.remoteMore&&this.batches.filter(b=>groupFor(b)===this.filter).length<this.visibleLimit)await this.loadMore?.();
      this.renderList();
    });queue.append(this.more);
    const library=root.querySelector('#library-papers').closest('.page-card'),libraryWrap=el('details','processing-library');libraryWrap.open=true;
    const summary=el('summary','','选择文献');library.before(libraryWrap);libraryWrap.append(summary,library);
    this.library=libraryWrap;
    panel.after(libraryWrap);libraryWrap.after(queue);
    const jump=el('button','text-button','查看任务 ↓');jump.type='button';
    jump.onclick=()=>queue.scrollIntoView({block:'start'});head.append(jump);
    const back=el('button','text-button','选择文献 ↑');back.type='button';
    back.onclick=()=>{libraryWrap.open=true;libraryWrap.scrollIntoView({block:'start'});};queueHead.append(back);
    this.timer=setInterval(()=>{if(!document.hidden&&!root.hidden)this.tick();},1000);
  }
  setExecutor(value){this.executor=value||{};this.renderFocus();}
  setQueue(value){this.queue=value||{};this.renderFocus();}
  choose(batch){this.filter=groupFor(batch);this.focusID=batch.id;this.render();}
  view(batch,paperID=null){return processingView(batch,{...this,paperID});}
  rememberPapers(rows){for(const p of rows||[])if(p.id||p.paper_id)this.papers.set(p.id||p.paper_id,p);}
  async read(path,reader=false){const c=new AbortController(),timer=setTimeout(()=>c.abort(),15000);try{return await (reader?readerAPI:api)(path,{signal:c.signal});}finally{clearTimeout(timer);}}
  async enrich(batches){
    const live=batches.filter(b=>active.has(b.status));
    const requested=live.length?live:[batches.find(b=>b.id===this.focusID)||[...batches].filter(b=>attention.has(b.status)).sort((a,b)=>(b.updated_at||'').localeCompare(a.updated_at||''))[0]].filter(Boolean);
    this.detailsError='';
    const jobIDs=[...new Set(requested.flatMap(b=>list(b.jobs)))];
    await Promise.all(jobIDs.map(async id=>{try{this.jobs.set(id,await this.read('/jobs/'+enc(id)));}catch{this.jobs.delete(id);this.detailsError='部分下载详情暂未更新';}}));
    const taskIDs=new Set(requested.flatMap(b=>list(b.items).map(i=>i.task_id).filter(Boolean)));
    // Fetch live task states, including parsers that may be ahead of the first
    // pending item. Batch pending means unfinished, not necessarily queued.
    if(live.some(b=>list(b.items).some(i=>i.task_id&&!finished.has(i.status)&&i.status!=='failed'))){
      let leased=[];
      try{leased=list((await this.read('/reading-tasks?status=leased')).tasks);}
      catch{this.detailsError='执行状态暂未更新，保留已读取的批次进度';}
      for(const [id,t]of this.tasks)if(runtimeStates.has(t.status))this.tasks.delete(id);
      for(const t of leased)if(taskIDs.has(t.id))this.tasks.set(t.id,t);
    }
    // Read exact task IDs, not separate scans of the full task history for
    // every runtime status. The last registered item can still be parsing.
    const front=[...new Map(requested.flatMap(b=>{
      const pending=list(b.items).filter(i=>i.task_id&&!finished.has(i.status)&&i.status!=='failed');
      const running=pending.find(i=>validLease(this.tasks.get(i.task_id)));
      const workers=list(this.queue?.processing?.workers).filter(w=>w.batch_id===b.id).map(w=>pending.find(i=>i.task_id===w.task_id)).filter(Boolean);
      return workers.length?workers:running?[running]:[pending[0],pending.at(-1)];
    }).filter(Boolean).map(i=>[i.task_id,i])).values()];
    await Promise.all(front.filter(i=>!this.tasks.has(i.task_id)||this.tasks.get(i.task_id).status!=='leased').map(async i=>{
      try{this.tasks.set(i.task_id,await this.read('/reading-tasks/'+enc(i.task_id)));}catch{this.tasks.delete(i.task_id);this.detailsError='部分处理详情暂未更新';}
    }));
    this.render(); // Do not hold execution status behind slower title lookups.
    const pids=[...new Set([...list(this.queue?.processing?.workers).map(w=>w.paper_id),...requested.flatMap(b=>{const v=this.view(b);return [v.pid,...v.ids.slice(v.position,v.position+2)];})].filter(Boolean))];
    await this.fetchTitles(pids);
  }
  async fetchTitles(ids){
    const pending=[...new Set(ids)].filter(id=>id&&!this.papers.has(id)&&(this.paperRetry.get(id)||0)<Date.now());
    for(let i=0;i<pending.length;i+=4)await Promise.all(pending.slice(i,i+4).map(async id=>{try{const p=await this.read('/library/paper?paper_id='+enc(id));if(p.title)this.papers.set(id,p);else this.paperRetry.set(id,Date.now()+60000);}catch{this.paperRetry.set(id,Date.now()+60000);}}));
  }
  receive(batches){this.batches=[...batches].sort((a,b)=>(b.updated_at||b.created_at||'').localeCompare(a.updated_at||a.created_at||''));this.lastRead=Date.now();this.error='';this.render();}
  failed(error){this.error=error?.name==='AbortError'?'读取进度超时':error?.message||'读取失败';this.tick();}
  render(){this.renderFocus();this.renderList();}
  focusBatch(){return this.batches.find(b=>active.has(b.status)&&this.view(b).currentConfirmed)||this.batches.find(b=>active.has(b.status))||this.batches.find(b=>b.id===this.focusID&&attention.has(b.status))||this.batches.find(b=>attention.has(b.status))||null;}
  renderFocus(){
    if(this.queue?.processing?.capacity>1||this.queue?.processing?.cooldown){this.renderWorkers();return;}
    this.focus.replaceChildren();const batch=this.focusBatch();this.heading.textContent=batch&&!active.has(batch.status)?'当前没有运行 · 最近需处理':'当前处理';
    if(!batch){this.focus.append(el('h3','processing-paper-title','当前没有正在处理的论文'),el('p','help',this.batches.some(b=>attention.has(b.status))?'有暂停或需处理的问题，请切换到“需处理”查看。':'可在下方文献库选择论文并提交处理。'));this.current=null;this.tick();return;}
    const v=this.view(batch);this.current=v;const signature=JSON.stringify([batch.id,v.pid,v.stage,v.state]);if(signature!==this.signature){this.signature=signature;this.observedAt=Date.now();}
    const eyebrow=el('div','processing-current-meta');eyebrow.append(el('span','',`${kindName(batch)} · 第 ${v.position} / ${v.total||'—'} 篇`),processingTag(v.state));this.focus.append(eyebrow);
    this.focus.append(el('h3','processing-paper-title',v.name),el('p','help',v.paper?.doi||v.pid||''));
    const stage=el('div','processing-current-stage');stage.append(el('strong','',v.stageLabel));
    stage.append(el('span','help',v.activity));this.focus.append(stage);
    const model=el('div','processing-model');model.id='processing-model';model.append(el('span','help',v.modelLabel),el('strong','',v.model));if(v.effort)model.append(el('span','help','推理强度：'+v.effort));
    if(!generation.has(v.stage)&&v.configuredModel)model.append(el('span','help','本任务生成配置：'+v.configuredModel));this.focus.append(model);
    const steps=el('ol','processing-steps'),codes=v.batch.kind==='download'?['download','preparing','cards','layers','index']:['preparing','cards','layers','index'];
    for(const code of codes){const n=el('li',code===v.stage||(code==='preparing'&&v.stage==='parse')?'current':'',stageNames[code]);if(n.className)n.setAttribute('aria-current','step');steps.append(n);}this.focus.append(steps);
    const progress=el('progress','processing-progress');progress.max=Math.max(1,v.total);progress.value=v.done;progress.setAttribute('aria-label','本批成功处理进度');this.focus.append(progress);
    this.focus.append(el('p','processing-counts',`${batch.kind==='download'&&!batch.process?'正文可用':'成功处理'} ${v.done} / ${v.total} 篇 · 失败 ${v.failed} 篇${v.skipped?' · 附属材料 '+v.skipped+' 项':''} · 待完成 ${Math.max(0,v.total-v.settled)} 篇`));
    if(v.download)this.focus.append(el('p','help',`正文下载已返回 ${v.download.done} / ${v.total} 篇 · 可用 ${v.download.success} 篇 · 失败或待核验 ${v.download.failed} 篇`));
    if(v.error)this.focus.append(el('p','processing-issue',this.issue(v.error)));
    if(v.repairError)this.focus.append(el('p','processing-issue','正在自动修正：'+this.issue(v.repairError)));
    this.elapsedNode=el('p','help');this.elapsedNode.id='processing-elapsed';this.focus.append(this.elapsedNode);
    const inspect=el('button','text-button','查看这项任务');inspect.onclick=()=>{this.filter=groupFor(batch);this.focusID=batch.id;this.expanded.add(batch.id);this.renderList();};this.focus.append(inspect);this.tick();
  }
  renderWorkers(){
    const pool=this.queue.processing;
    const running=list(pool.workers).filter(w=>w.task_id).length;
    this.heading.textContent=running?`正在处理 ${running} 篇 · 最多 ${pool.capacity} 篇并行`:'当前处理';
    this.focus.replaceChildren();this.current=null;this.elapsedNode=null;
    if(pool.cooldown>0)this.focus.append(el('p','help','账号限流，约 '+pool.cooldown+' 秒后继续 · 当前 '+pool.capacity+' / 设置上限 '+pool.limit));
    if(!running&&!this.batches.some(b=>active.has(b.status))){
      this.focus.append(el('p','help','当前没有正在处理的论文。'));
      this.tick();return;
    }
    const grid=el('div','processing-workers');
    for(const worker of list(pool.workers)){
      const card=el('article','processing-worker');card.dataset.slot=worker.slot;
      const head=el('div','processing-monitor-head');head.append(el('strong','',`子代理 ${worker.slot}`));card.append(head);
      const batch=this.batches.find(b=>b.id===worker.batch_id);
      if(!worker.task_id){head.append(el('span','status-tag','空闲'));card.append(el('h3','','等待下一篇文献'),el('p','help',pool.model));}
      else if(!batch){head.append(el('span','status-tag','同步中'));card.append(el('h3','',this.papers.get(worker.paper_id)?.title||worker.paper_id),el('p','help','正在读取所属批次的进度'));}
      else{
        const v=this.view(batch,worker.paper_id);head.append(processingTag(v.task?.status==='leased'&&v.currentConfirmed?'leased':v.state));
        card.append(el('h3','',v.name),el('p','help',v.paper?.doi||v.pid),el('strong','processing-worker-stage',v.stageLabel));
        card.append(el('p','help',v.activity),el('p','processing-worker-model',`${v.modelLabel}：${v.model}${v.effort?' · '+v.effort:''}`));
        const steps=el('progress');steps.max=4;steps.value=v.stage==='done'?4:{preparing:0,cards:1,layers:2,index:3}[v.stage]||0;steps.setAttribute('aria-label',`子代理 ${worker.slot} 处理阶段`);card.append(steps);
        card.append(el('p','help',`本批第 ${v.position} / ${v.total} 篇 · 更新于 ${time(v.updated)}`));
        if(v.repairError||v.error)card.append(el('p','processing-issue',this.issue(v.repairError||v.error)));
        const details=el('button','text-button','查看所属任务');details.onclick=()=>{this.filter=groupFor(batch);this.expanded.add(batch.id);this.focusID=batch.id;this.renderList();this.listRoot.scrollIntoView({block:'start'});};card.append(details);
      }
      grid.append(card);
    }
    this.focus.append(grid);
    for(const batch of this.batches.filter(b=>active.has(b.status)&&(b.kind==='process'||b.process))){const v=this.view(batch);this.focus.append(el('p','processing-counts',`本批 ${v.total} 篇：成功 ${v.done} · 失败 ${v.failed} · 待完成 ${Math.max(0,v.total-v.settled)}`));if(v.initializing)this.focus.append(el('p','help',`正在准备处理记录：已登记 ${v.items.length} / ${v.total} 篇，完成后自动分配给空闲子代理。`));}
    this.tick();
  }
  issue(error){return processingIssue(error);}
  renderList(){
    this.tabs.replaceChildren();for(const [key,label]of [['active','进行中'],['attention','需处理'],['history','历史记录']]){const b=el('button','processing-tab',`${label} ${this.batches.filter(b=>groupFor(b)===key).length}`);b.setAttribute('aria-pressed',String(this.filter===key));b.onclick=()=>{this.filter=key;this.visibleLimit=8;this.renderList();};this.tabs.append(b);}
    const rows=this.batches.filter(b=>groupFor(b)===this.filter);this.listRoot.replaceChildren();this.more.hidden=rows.length<=this.visibleLimit&&!this.remoteMore;
    const focused=rows.findIndex(b=>b.id===this.focusID);
    if(focused>=this.visibleLimit)rows.unshift(...rows.splice(focused,1));
    if(!rows.length)this.listRoot.append(el('p','help',this.filter==='active'?'没有运行或排队的任务。':this.filter==='attention'?'没有需要处理的任务。':'暂无历史记录。'));
    for(const batch of rows.slice(0,this.visibleLimit)){
      const v=this.view(batch),node=el('article','batch-card processing-batch'),head=el('div','processing-monitor-head');head.append(el('h3','',`${kindName(batch)} · ${v.total} 篇`),processingTag(batch.status));node.append(head);
      node.append(el('p','processing-batch-summary',v.progressKnown?`完成 ${v.done} · 失败 ${v.failed}${v.skipped?' · 附属材料 '+v.skipped+' 项':''} · 待结束 ${Math.max(0,v.total-v.settled)}`:'逐篇结果尚未读取，可展开查看'),el('p','help',`更新于 ${time(batch.updated_at||batch.created_at)}`));
      const configured=batch.profile_snapshot?.profile?.defaults?.model;if(configured)node.append(el('p','help','生成模型配置：'+configured));
      if(active.has(batch.status)&&v.pid)node.append(el('p','',`${v.currentConfirmed?'当前':'待执行'}：${v.name} · ${v.stageLabel}`));
      if(v.error)node.append(el('p','processing-issue',this.issue(v.error)));
      const details=el('details');details.open=this.expanded.has(batch.id);details.append(el('summary','',`逐篇进度 · ${v.total}`));
      details.ontoggle=()=>{if(details.open){this.expanded.add(batch.id);this.focusID=batch.id;Promise.all([this.fetchTitles(v.ids.slice(0,this.itemLimits.get(batch.id)||100)),...list(batch.jobs).filter(id=>!this.jobs.has(id)).map(async id=>{try{this.jobs.set(id,await this.read('/jobs/'+enc(id)));}catch{}})]).then(()=>this.renderDetails(details,batch));}else this.expanded.delete(batch.id);};
      this.renderDetails(details,batch);node.append(details);
      const controls=el('div','inline-actions'),ops=active.has(batch.status)?[['pause','暂停'],['cancel','取消']]:attention.has(batch.status)?[['resume','重试失败并继续'],['resume_pending','继续其余文献'],['cancel','取消']]:[];
      for(const [operation,label]of ops){
        const btn=el('button','text-button',label);
        btn.disabled=this.pendingControls.has(batch.id);
        btn.onclick=()=>action(btn,()=>this.runControl(batch.id,async()=>{
          const updated=await this.control(batch.id,operation);this.filter=groupFor(updated);this.focusID=batch.id;await this.refresh();
        }));
        controls.append(btn);
      }
      node.append(controls);this.listRoot.append(node);
    }
  }
  async runControl(id,work){
    if(this.pendingControls.has(id))return;
    this.pendingControls.add(id);
    try{await work();}
    finally{this.pendingControls.delete(id);this.renderList();}
  }
  renderDetails(details,batch){
    const old=details.querySelector('.processing-items');old?.remove();const body=el('div','processing-items');if(!details.open)return;
    const v=this.view(batch),limit=this.itemLimits.get(batch.id)||100,items=new Map(v.items.map(i=>[i.paper_id,i]));
    for(const [index,pid]of v.ids.slice(0,limit).entries()){
      const item=items.get(pid)||{},p=this.papers.get(pid),t=this.tasks.get(item.task_id);const row=el('div','processing-item');row.dataset.paperId=pid;row.append(el('span','processing-item-number',index+1),el('strong','',p?.title||item.title||pid));
      const download=list(batch.jobs).flatMap(id=>list(this.jobs.get(id)?.state?.results||this.jobs.get(id)?.result?.results)).find(r=>r.paper_id===pid);
      const runtime=processingItemView(batch,item,t);
      const failure=list(batch.errors).find(row=>row.paper_id===pid);
      let state=item.status?runtime.state:(download?(downloadSuccess.has(download.status)?'completed':download.status==='waiting_user'?'waiting_user':'failed'):runtime.state);
      if(batch.kind==='download'&&!batch.process&&!item.status){
        if(batch.download_counts)state=failure?'failed':'completed';
        else if(batch.download_pending&&!batch.download_pending.includes(pid))state='completed';
        if(state==='failed'&&failure)item.error=failure.error;
      }
      const stageLabel=runtime.currentConfirmed?this.view(batch,pid).stageLabel:stageNames[runtime.stage]||(batch.kind==='download'?'正文下载':'');
      row.append(processingTag(state),el('span','help',state==='skipped'?(item.skip_reason||'已跳过'):item.reused?'复用已有结果，未调用模型':finished.has(state)?'处理完成':['pending','queued','awaiting_generation'].includes(state)?'排队中 · 轮到本篇自动开始':stageLabel));
      if(item.error){
        row.append(el('p','processing-issue',processingIssue(item.error)));
        const key=JSON.stringify([batch.id,pid,textError(item.error)]),issue=el('details','processing-error-details');
        issue.open=this.openErrors.has(key);
        issue.ontoggle=()=>{if(!issue.isConnected)return;if(issue.open)this.openErrors.add(key);else this.openErrors.delete(key);};
        issue.append(el('summary','','查看原始错误'),el('p','help',textError(item.error)));row.append(issue);
      }
      if(state==='skipped'&&item.source_component?.parent_doi){
        const parent=el('a','text-button','查看所属论文');parent.href='https://doi.org/'+item.source_component.parent_doi;parent.target='_blank';parent.rel='noopener';row.append(parent);
      }
      if(item.task_id&&/未可靠提取文字|SOURCE_REPAIR_REQUIRED/.test(textError(item.error))){
        const show=el('button','text-button','查看原文页码'),key=item.task_id;
        this.sourceDiagnostics??=new Map();
        const diagnostic=this.sourceDiagnostics.get(key);
        if(diagnostic){
          const message=el('p','help',diagnostic.message);row.append(message);
          for(const page of diagnostic.pages){
            if(diagnostic.pdf_url?.startsWith('/api/v1/files/')){
              const link=el('a','text-button','第 '+page+' 页');link.href=diagnostic.pdf_url+'#page='+page;link.target='_blank';link.rel='noopener';row.append(link);
            }else row.append(el('span','help','第 '+page+' 页'));
          }
        }else{
          show.onclick=()=>action(show,async()=>{this.sourceDiagnostics.set(key,await readerAPI('/processing/diagnostics/'+enc(key)));this.renderList();});row.append(show);
        }
      }
      if(state==='failed'&&item.status==='failed'&&batch.status!=='cancelled'){
        const retry=el('button','text-button','重试本篇');retry.disabled=this.pendingControls.has(batch.id);
        retry.onclick=()=>action(retry,()=>this.runControl(batch.id,async()=>{
          const updated=await readerAPI('/batches/'+enc(batch.id)+'/items/retry',{method:'POST',body:{paper_ids:[pid]}});
          const result=list(updated.items).find(i=>i.paper_id===pid);
          if(!result||result.status==='failed')throw Error(processingIssue(result?.error)||'该篇暂时无法重试，请先核验正文。');
          this.filter=groupFor(updated);this.focusID=batch.id;await this.refresh();
        }));row.append(retry);
      }else if(download?.error&&!item.error){
        row.append(el('p','processing-issue',processingIssue(download.error)));
      }
      if(item.reading_id&&finished.has(state)){const read=el('button','text-button','阅读 ↗');read.onclick=()=>this.openReading(item.reading_id);row.append(read);}body.append(row);
    }
    if(v.ids.length>limit){const more=el('button','text-button',`再显示 ${Math.min(100,v.ids.length-limit)} 篇`);more.onclick=async()=>{this.itemLimits.set(batch.id,limit+100);await this.fetchTitles(v.ids.slice(limit,limit+100));this.renderDetails(details,batch);};body.append(more);}details.append(body);
  }
  tick(){
    const age=this.lastRead?Date.now()-this.lastRead:Infinity,stale=age>10000;
    this.sync.textContent=this.error?'读取失败':this.detailsError?'部分详情待更新':!this.lastRead?'正在读取':stale?'等待最新状态':'实时同步';this.sync.classList.toggle('stale',!!this.error||!!this.detailsError||stale);
    this.freshness.textContent=`页面读取：${this.lastRead?time(this.lastRead):'尚未完成'}。${this.error?this.error+'；保留上次结果，自动重试。':this.detailsError||'约每 2.5 秒刷新，历史记录默认收起。'}`;
    if(this.current&&this.elapsedNode){const v=this.current,timestamp=Date.parse(v.updated);const valid=Number.isFinite(timestamp);this.elapsedNode.textContent=`后台最近更新：${time(v.updated)}${valid?'（'+elapsed(Date.now()-timestamp)+'前）':''} · 本步骤已观察 ${elapsed(Date.now()-this.observedAt)}。计时从本页观察到该步骤起算。`;}
  }
}
