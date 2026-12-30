import {el} from './ui.js';

const running=new Set(['planning','discovering','screening','downloading','waiting_sources','opening_platforms','round_planning']);
const stages={planning:'正在生成策略',strategy_review:'等待确认策略',needs_input:'等待补充研究主题',
  opening_platforms:'按2秒间隔在后台准备机构登录页',access_review:'等待机构登录与平台选择',round_review:'等待下一轮检索要求',round_planning:'正在评估下一轮策略',round_strategy_review:'等待确认下一轮策略',
  discovering:'正在检索并安排候选',screening:'正在判断下一批候选的相关性',downloading:'正在下载并核验本批文献',
  waiting_sources:'等待数据源冷却',waiting_user:'任务等待处理',paused:'任务已暂停',cancelled:'任务已取消',
  completed:'已完成目标',partial:'本轮结束，尚未达到目标'};
const labels={success:'新增成功',existing:'已有正文',failed:'未取得有效正文',reserved:'等待结果',waiting_user:'等待处理',cancelled:'已取消'};
const duration=ms=>{const seconds=Math.max(0,Math.floor(ms/1000));return seconds<60?`${seconds} 秒`:`${Math.floor(seconds/60)} 分 ${seconds%60} 秒`;};
const clock=value=>{const d=new Date(value);return Number.isFinite(d.getTime())?d.toLocaleTimeString('zh-CN',{hour12:false}):'暂无记录';};

export class ExpansionProgress {
  constructor(root,refresh){
    this.root=root;this.refresh=refresh;this.fetchedAt=0;this.error='';
    root.className='page-card expansion-live';root.hidden=true;
    const head=el('div','expansion-live-head');head.append(el('h2','','实时进度'));
    this.sync=el('span','tag');this.sync.id='expansion-live-sync';head.append(this.sync);
    this.button=el('button','button secondary','立即刷新');this.button.onclick=()=>refresh();head.append(this.button);
    this.summary=el('p','expansion-live-summary');this.summary.id='expansion-live-summary';
    this.bar=el('progress','expansion-live-bar');this.bar.setAttribute('aria-label','新增核验完成进度');
    this.stats=el('div','expansion-live-stats');
    this.stage=el('p','expansion-live-stage');this.stage.id='expansion-live-stage';this.stage.setAttribute('role','status');
    this.detail=el('p','help');this.detail.id='expansion-live-detail';
    this.papers=el('ul','expansion-live-papers');this.papers.setAttribute('aria-label','本批待返回结果的文献');
    this.elapsed=el('p','help');this.elapsed.id='expansion-live-elapsed';
    this.freshness=el('p','help');this.freshness.id='expansion-live-freshness';
    this.recent=el('div','expansion-live-recent');
    root.append(head,this.summary,this.bar,this.stats,this.stage,this.detail,this.papers,this.elapsed,this.freshness,this.recent);
    this.timer=setInterval(()=>{if(!document.hidden&&!root.closest('[hidden]'))this.tick();},1000);
  }
  received(){this.fetchedAt=Date.now();this.error='';}
  failed(error){this.error=error?.name==='AbortError'?'读取进度超时':error?.message||'读取进度失败';this.tick();}
  render(s){
    this.root.hidden=!s;if(!s){this.session=null;return;}
    if(this.session?.id!==s.id){this.signature=null;this.error='';}
    this.session=s;
    const c=s.counts,rows=s.results||[],pending=rows.filter(r=>['reserved','waiting_user'].includes(r.status));
    const signature=JSON.stringify([s.id,s.phase,s.used,c,pending.map(r=>[r.paper_id,r.status])]);
    if(signature!==this.signature){this.signature=signature;this.observedAt=Date.now();}
    const existing=s.lookup||s.related?c.existing:0;
    this.summary.textContent=existing?`已找到 ${c.success+existing} / ${s.target_count} 条 · 新增 ${c.success} · 已有正文 ${existing}`
      :`已新增并核验 ${c.success} / ${s.target_count} 篇 · 剩余 ${Math.max(0,s.target_count-c.success)} 篇`;
    this.bar.max=s.target_count;this.bar.value=c.success+existing;
    const reviewed=c.success+c.existing+c.failed;
    if(s.history_recheck){
      const shared=s.history_recheck.shared_files||0;
      this.summary.textContent=`已复查 ${reviewed} / ${s.target_count} 篇 · 新增 ${c.success} · 本机已有 ${c.existing-shared}`+(shared?' · 共用正文 '+shared:'');
      this.bar.value=reviewed;
    }
    this.stats.replaceChildren();
    const retrying=s.phase==='downloading'?c.waiting_user:0;
    for(const [name,value] of [[s.history_recheck?'原始范围':'已找到候选',s.candidate_total||0],[s.history_recheck?'待复查':'已筛选',s.history_recheck?Math.max(0,s.target_count-reviewed):s.used.candidates],['已有正文',c.existing],['失败 / 待核验',c.failed],['本批待返回',c.reserved+retrying],['等待处理',c.waiting_user-retrying]]){
      const box=el('div');box.append(el('strong','',value),el('span','',name));this.stats.append(box);
    }
    const waiting=s.execution_detail?.waiting_for;
    const waitingName={review:'综述',expansion:'另一项文献扩充',novelty:'查新',corpus_tree:'全库归纳',batch:'文献处理'}[waiting]||'另一任务';
    this.stage.textContent=waiting?`排队等待：${waitingName}正在执行当前步骤`:(stages[s.phase]||s.phase);
    const notes={planning:'正在拆分检索需求；策略确认前不会检索或下载。',screening:`已筛选 ${s.used.candidates} / ${s.candidate_total||0} 篇候选。正在检查标题、摘要与确认条件，通过后派发下载。`,
      discovering:s.limits.requests==null?`已使用 ${s.used.requests} 次元数据请求，不设次数上限。`:`本轮已使用 ${s.used.requests} / ${s.limits.requests} 次元数据请求。`,
      downloading:'本批正在等待下载结果，包含来源尝试和 PDF 核验；单篇完成后显示实际结果与耗时。',
      waiting_sources:s.retry_at?`来源限流，预计 ${clock(s.retry_at*1000)} 后重试。`:'来源暂不可用，等待恢复后继续。',
      waiting_user:'已有成果和断点已保存。具体需要处理的原因见下方任务进度和逐篇结果。',
      paused:'暂停期间不会主动派发新文献，已有下载结果保留。',cancelled:'已停止派发，已下载的文献保留。',
      partial:'保留本轮成果与剩余候选，可在已确认范围内继续补检。',completed:'目标已达到。成功文献仅入库，可按需前往文献处理。'};
    notes.access_review='请选择可访问的平台和候选文献。确认后，将对所选范围做相关性筛选并下载通过的文献。';
    if(s.history_recheck){
      notes.downloading='正在逐篇复查原任务的失败记录。已有可核验文件会直接复用。';
      notes.partial='已完成历史复查。可在下载结果中筛选未取得有效正文的论文，查看来源和原因。';
      if(['partial','completed'].includes(s.phase))this.stage.textContent='历史复查已结束';
    }
    this.detail.textContent=notes[s.phase]||'请完成策略确认后开始。';
    if(waiting)this.detail.textContent=`当前步骤完成后会轮转到本任务，任务未停止。${this.detail.textContent}`;
    if(s.limits.candidates==null&&['screening','discovering'].includes(s.phase))this.detail.textContent+=' 筛选篇数不设上限。';
    if(s.limits.requests!=null&&s.used.requests>=s.limits.requests&&s.phase==='screening')this.detail.textContent+=' 本轮元数据额度已用完，仍在处理已有候选。';
    this.papers.replaceChildren();
    for(const r of pending.slice(0,5))this.papers.append(el('li','',`${r.status==='waiting_user'?(retrying?'重试中':'待处理'):'本批待返回'} · ${r.title||r.doi||r.paper_id}`));
    if(pending.length>5)this.papers.append(el('li','help',`另有 ${pending.length-5} 篇，详见下载结果。`));
    this.papers.hidden=!pending.length;
    this.recent.replaceChildren(el('h3','','最近文献结果（按派发顺序）'));
    const settled=rows.filter(r=>!['reserved','waiting_user'].includes(r.status)).slice(-4).reverse();
    if(!settled.length)this.recent.append(el('p','help','暂无已返回的文献结果。'));
    for(const r of settled){
      const item=el('div','expansion-live-result');item.append(el('span','',r.title||r.doi||r.paper_id));
      item.append(el('small',r.status==='success'?'success':'',`${labels[r.status]||r.status}${Number.isFinite(r.elapsed_ms)?' · 本篇尝试耗时 '+duration(r.elapsed_ms):''}`));this.recent.append(item);
    }
    this.tick();
  }
  tick(){
    const s=this.session;if(!s)return;
    const age=this.fetchedAt?Date.now()-this.fetchedAt:Infinity,stale=age>10000;
    this.sync.textContent=this.error?'进度读取重试中':!this.fetchedAt?'等待读取':stale?'等待最新数据':'数据已同步';
    this.sync.classList.toggle('stale',!!this.error||stale);
    this.root.classList.toggle('is-running',running.has(s.phase)&&!this.error&&!stale);
    this.elapsed.textContent=running.has(s.phase)?`此步骤已观察 ${duration(Date.now()-this.observedAt)}（从本页收到该步骤起计时）`:'当前未派发新步骤。';
    this.freshness.textContent=`页面读取：${this.fetchedAt?clock(this.fetchedAt):'尚未读取'} · 后台记录：${clock(s.updated_at)}。${this.error?this.error+'，保留上次结果；自动重试。':stale?'尚未收到新数据，不能据此判断任务停止。':'约每 2.5 秒读取一次；耗时显示每秒更新。'}`;
  }
}
