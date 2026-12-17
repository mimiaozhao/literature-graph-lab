import {ResearchPanel} from './research.js?v=20261123-evidence';
import {api, readerAPI} from './api.js';
import {$, el, empty, loading, list, enc, notice, action, title, paperMeta, snippet, statusTag, statusText, id, richContent, evidenceButton, link, remember, recalled} from './ui.js';
import {progressFor, elapsedText, errorSummary} from './review-progress.js?v=20261025-task-state';
import {renderOutline, outlineEditor, outlineNodes, numbered} from './outline.js';
import {relevanceNote, relevanceLabels} from './relevance.js';
import {qualityPanel,qualitySummary,displayReviewArtifacts,citationLabels} from './review_quality.js';

const lines = text => text.split('\n').map(value => value.trim()).filter(Boolean);
const functions = {frame:'界定问题',report:'报告证据',explain:'解释机制',compare:'比较',synthesize:'综合',qualify:'限定范围',transition:'衔接'};
export class ReviewWorkspace {
  constructor({reading, onBatch, onSession}) {
    this.reading = reading; this.onBatch = onBatch; this.onSession = onSession; this.session = null; this.corpusSelection = new Set(); this.candidateSelection = new Set(); this.corpus = []; this.token = 0;
    this.flowStep = 1; this.researchPanel=new ResearchPanel(this);
    document.querySelectorAll('[data-review-step]').forEach(button => button.onclick = () => { this.flowStep = Number(button.dataset.reviewStep); this.renderFlow(); });
    $('review-form').onsubmit = event => { event.preventDefault(); action($('review-prepare'), () => this.prepare()); };
    $('review-form').addEventListener('input', () => { if (this.session) { this.parametersDirty = true; $('review-start').disabled = true; $('review-prepare').textContent = '按新范围重新准备材料 ↗'; } });
    $('review-history').onchange = () => action(null, () => $('review-history').value ? this.load($('review-history').value) : this.newSession());
    $('review-start').onclick = () => action($('review-start'), () => this.start());
    $('review-replenish').onclick = () => action($('review-replenish'), () => this.replenish());
    $('candidate-download').onclick = async () => { await action($('candidate-download'), () => this.download(false)); this.updateCandidateControls(); };
    $('candidate-process').onclick = async () => { await action($('candidate-process'), () => this.download(true)); this.updateCandidateControls(); };
    $('review-include').onclick = () => action($('review-include'), () => this.include());
    $('review-export').onclick = () => action($('review-export'), () => this.export());
    const refresh = el('button', 'text-button', '刷新已完成材料'); refresh.id = 'review-refresh-corpus'; refresh.disabled = true;
    refresh.onclick = () => action(refresh, () => this.refreshCorpus()); $('review-replenish').before(refresh);
  }
  async init() {
    if(this.initializing)return this.initializing;
    const saved=new URLSearchParams(location.search).get('review')||recalled('review-session');
    // A slow history list must not block the explicitly requested task.
    this.initializing=Promise.allSettled([this.history(),...(saved?[this.load(saved)]:[])]);
    try{await this.initializing;}finally{this.initializing=null;}
  }
  async history() {
    try{
      const result=await readerAPI('/reviews'),select=$('review-history');
      const selected=this.requestedSessionID??this.session?.id??select.value;
      select.replaceChildren(el('option','','新建综述'));select.firstChild.value='';
      list(result.sessions).reverse().forEach(session=>{const option=el('option','',session.topic||session.id);option.value=session.id;select.append(option);});
      if(selected&&![...select.options].some(o=>o.value===selected)){const option=el('option','',this.session?.topic||'正在读取所选任务…');option.value=selected;select.append(option);}
      select.value=selected||'';this.historyError=null;
    }catch(error){this.historyError='历史任务列表未能加载：'+error.message;}
    this.renderProgress();
  }
  setDefaults(defaults) {
    this.defaults = defaults;
    if (this.session) return;
    $('review-target').value = defaults.target_papers ?? 10; $('review-language').value = defaults.language || 'zh';
    $('review-min').value = defaults.min_chars ?? 1500; $('review-max').value = defaults.max_chars ?? 2000; $('review-auto').checked = true;
  }
  newSession() {
    this.loadAbort?.abort();this.loadingSessionID=null;this.requestedSessionID=null;this.loadError=null;this.pollError=null;
    this.pendingOperation=null;$('notice').hidden=true;
    this.token++; this.session = null; this.flowStep = 1; this.operationError = null; this.parametersDirty = false; this.corpus = []; this.corpusSelection.clear(); this.candidateSelection.clear();
    remember('review-session', null); $('review-topic').value = ''; $('review-scope-in').value = ''; $('review-scope-out').value = '';
    $('review-history').value='';
    const route=new URL(location.href);route.searchParams.delete('review');history.replaceState(null,'',route);
    $('review-prepare').textContent = '检索并准备材料 ↗'; if (this.defaults) this.setDefaults(this.defaults);
    this.render(); this.onSession?.(null);
  }
  async prepare() {
    this.flowStep = 2; this.pendingOperation = '正在创建目录规划任务…'; this.operationError = null; this.renderFlow(); this.renderProgress();
    try {
    const min = Number($('review-min').value), max = Number($('review-max').value); if (min > max) throw new Error('最少字数不能大于最多字数。');
    const token = ++this.token; $('review-corpus').replaceChildren(loading('从已完成文献中寻找材料…'));
    $('review-candidates').replaceChildren(loading('材料不足时将联网检索并翻译候选，可能需要稍等…'));
    const session = await readerAPI('/reviews/outline-prepare', {method: 'POST', body: {topic: $('review-topic').value.trim(), target_papers: Number($('review-target').value), evidence_trace_id: $('review-trace')?.value||null,
      scope_in: lines($('review-scope-in').value), scope_out: lines($('review-scope-out').value), language: $('review-language').value,
      min_chars: min, max_chars: max, auto_download: $('review-auto').checked}});
    if (token !== this.token) return;
    this.parametersDirty = false; this.setSession(session, true); await this.hydrateCorpus(); this.render(); await this.history();
    notice('目录规划已提交。确认目录后才会开始章节检索。'); this.onBatch?.();
    } catch (error) { this.operationError = error.message; throw error; }
    finally { this.pendingOperation = null; this.renderProgress(); }
  }
  async load(sessionID) {
    const token=++this.token,changed=this.session?.id!==sessionID;
    this.loadAbort?.abort();const controller=this.loadAbort=new AbortController();
    this.loadingSessionID=sessionID;this.requestedSessionID=sessionID;this.loadError=null;this.operationError=null;this.pollError=null;
    this.pendingOperation=null;$('notice').hidden=true;
    remember('review-session',sessionID);
    const route=new URL(location.href);if(route.searchParams.get('view')==='review'){route.searchParams.set('review',sessionID);history.replaceState(null,'',route);}
    if(changed){this.session=null;this.corpus=[];this.corpusSelection.clear();this.flowStep=1;}
    this.render();
    const timer=setTimeout(()=>controller.abort(),30000);
    try{
      const session=await readerAPI('/reviews/'+enc(sessionID),{signal:controller.signal});
      if(token!==this.token)return;
      this.loadingSessionID=null;this.parametersDirty=false;this.setSession(session,changed);this.fillParameters();this.render();
      // Render the saved task first. Bibliographic labels are not a prerequisite
      // for displaying its state, and research views already have frozen metadata.
      this.hydrateCorpus().then(()=>{if(token===this.token&&!this.session?.research)this.renderCorpus();}).catch(()=>{});
    }catch(error){
      if(token!==this.token)return;
      this.loadingSessionID=null;this.loadError=error.name==='AbortError'?'读取所选任务超时；已有任务和进度未改变。':error.message;
      this.renderProgress();throw error;
    }finally{clearTimeout(timer);if(token===this.token)this.loadAbort=null;}
  }
  setSession(session, selectAll = false) {
    if(this.session?.id!==session.id){this.operationError=null;this.pollError=null;}
    if(session.research){if(this.session?.research?.phase!==session.research.phase||this.session?.id!==session.id)this.flowStep=progressFor(session).step;}else if (this.session?.id !== session.id || this.session?.project?.status !== session.project?.status) this.flowStep = session.project ? progressFor(session).step : 2;
    this.session = session;this.requestedSessionID=session.id;remember('review-session', session.id);
    const select=$('review-history');let option=[...select.options].find(o=>o.value===session.id);
    if(!option){option=el('option','',session.topic||session.id);option.value=session.id;select.append(option);}else option.textContent=session.topic||session.id;
    select.value=session.id;
    this.corpus = list(session.results);
    if (selectAll) { this.selectionDirty=false; this.corpusSelection = new Set(session.reading_ids || this.corpus.map(row => row.reading_id)); this.candidateSelection.clear(); }
    list(session.reading_ids).forEach(rid => { if (!this.corpus.some(row => row.reading_id === rid)) this.corpus.push({reading_id: rid, paper: {title: rid}}); });
    const snapshots=new Map(list(session.artifacts?.artifacts?.corpus?.readings).map(r=>[r.reading_id,r]));
    for(const row of this.corpus){const snapshot=snapshots.get(row.reading_id);if(snapshot&&(!row.paper||title(row.paper)===row.reading_id)){
      const paper={...(snapshot.metadata||{})};for(const key of ['title','authors','year','doi','paper_id'])if(snapshot[key]!=null&&snapshot[key]!==''&&(!Array.isArray(snapshot[key])||snapshot[key].length))paper[key]=snapshot[key];row.paper=paper;
    }}
    const audit = new Map(list(session.relevance_audit?.papers).map(row=>[row.reading_id,row.relevance]));
    this.corpus.forEach(row=>{if(audit.has(row.reading_id))row.relevance=audit.get(row.reading_id);});
    this.onSession?.(session);
  }
  async hydrateCorpus() {
    if(!this.session||this.session.research)return;const token=this.token;
    const pending=this.corpus.filter(row=>title(row.paper)===row.reading_id);
    await Promise.allSettled(Array.from({length:Math.min(4,pending.length)},async()=>{
      while(pending.length&&token===this.token){const row=pending.shift(),controller=new AbortController(),timer=setTimeout(()=>controller.abort(),15000);
        try{const reading=await api('/readings/'+enc(row.reading_id),{signal:controller.signal});
          const paper=reading.metadata||reading.paper||(reading.paper_id?await api('/library/paper?paper_id='+enc(reading.paper_id),{signal:controller.signal}):null);
          if(token===this.token&&paper)row.paper=paper;
        }catch{}finally{clearTimeout(timer);}
      }
    }));
  }
  fillParameters() {
    const session = this.session, contract = session.contract || session.artifacts?.artifacts?.contract || {};
    $('review-topic').value = session.topic || contract.question || ''; $('review-scope-in').value = list(contract.scope_in).join('\n');
    $('review-scope-out').value = list(contract.scope_out).join('\n'); $('review-target').value = session.target_papers || 10;
    $('review-language').value = contract.language || 'zh'; $('review-min').value = contract.target_min_chars || 1500; $('review-max').value = contract.target_max_chars || 2000;
    $('review-auto').checked = session.auto_download || false; $('review-prepare').textContent = session.research ? '按主题生成新目录 ↗' : '检索并准备新综述 ↗';
  }
  render() {
    this.renderFlow();
    const session = this.session;
    $('review-start').disabled = !session || !this.corpusSelection.size || this.parametersDirty || !!session.project_id;
    $('review-start').hidden = !!session?.project_id; $('review-include').hidden = !session?.project_id; $('review-include').disabled = !this.corpusSelection.size;
    $('review-replenish').disabled = !session||session.source_policy==='local_only'; $('review-refresh-corpus').disabled = !session||session.source_policy==='local_only';
    $('review-export').disabled = !session?.artifacts?.artifacts?.draft;
    if (!session) {
      $('review-corpus-count').textContent = '尚未检索'; $('review-warnings').textContent = '';
      $('review-corpus').replaceChildren(empty('给定主题后，先从已完成的文献中寻找材料。'));
      $('review-candidates').replaceChildren(empty('材料不足或出现证据缺口时，会自动检索补充候选。'));
      $('review-artifacts').replaceChildren(empty('研究范围与提纲将在这里呈现，确认后生成正文。'));
      $('review-stage').textContent = '等待材料'; $('review-outline').replaceChildren(empty('选择文献后生成大纲。')); this.renderProgress(); this.updateCandidateControls(); return;
    }
    if(session.research){this.researchPanel.render();return;}
    $('review-replenish').hidden=false;$('review-refresh-corpus').hidden=false;this.renderCorpus(); this.renderCandidates(); this.renderArtifacts(); this.renderProgress();
    $('review-warnings').replaceChildren();
    list(session.warnings).forEach(text => $('review-warnings').append(el('p', 'warning-box', text)));
  }
  renderCorpus() {
    const root = $('review-corpus'); root.replaceChildren(); $('review-corpus-count').textContent = this.corpusSelection.size + ' / ' + this.corpus.length + ' 篇已选';
    const contract = this.session.contract || this.session.artifacts?.artifacts?.contract;
    if (!this.session.project_id && contract) {
      const preview = el('div', 'review-plan'); preview.append(el('h3', '', '待确认的研究范围'),
        el('p', 'help', contract.question), el('p', 'help', '纳入：' + list(contract.scope_in).join('；')),
        el('p', 'help', '排除：' + (list(contract.scope_out).join('；') || '无')),
        el('p', 'help', (contract.language === 'en' ? '英文' : '中文') + ' · ' + contract.target_min_chars + '–' + contract.target_max_chars + ' 字'));
      root.append(preview);
    }
    if(this.session.relevance_audit){const audit=this.session.relevance_audit;root.append(el('p','help',audit.method));const counts=el('p','warning-box',Object.entries(audit.counts).filter(([,n])=>n).map(([key,n])=>(relevanceLabels[key]||key)+' '+n+' 篇').join(' · '));root.append(counts);const suggested=el('button','button secondary','只勾选直接相关文献');suggested.type='button';suggested.onclick=()=>{this.selectionDirty=true;this.corpusSelection=new Set(this.corpus.filter(r=>r.relevance?.recommended).map(r=>r.reading_id));this.render();};root.append(suggested);}
    if (!this.corpus.length) root.append(empty('当前没有相关的已完成文献。可先下载并处理补充候选。'));
    this.corpus.forEach(row => {
      const label = el('label', 'corpus-option'), check = el('input'); check.type = 'checkbox'; check.checked = this.corpusSelection.has(row.reading_id);
      check.onchange = () => { this.selectionDirty=true; check.checked ? this.corpusSelection.add(row.reading_id) : this.corpusSelection.delete(row.reading_id); this.renderCorpus();
        $('review-start').disabled = !this.corpusSelection.size || this.parametersDirty; $('review-include').disabled = !this.corpusSelection.size; };
      const body = el('div'); body.append(el('h3', '', title(row.paper || row)), el('p', '', paperMeta(row.paper || row)));
      const relevance=relevanceNote(row);if(relevance)body.append(relevance);
      if (row.matches?.[0]?.text) body.append(el('p', '', snippet(row.matches[0].text)));
      const read = el('button', 'text-button', '阅读原文 ↗'); read.type = 'button'; read.onclick = event => { event.preventDefault(); action(read, () => this.reading.openID(row.reading_id)); }; body.append(read);
      label.append(check, body); root.append(label);
    });
  }
  renderCandidates() {
    const root = $('review-candidates'); root.replaceChildren(); const candidates = list(this.session?.candidates), available = new Set(candidates.map(row => row.paper_id));
    this.candidateSelection.forEach(pid => { if (!available.has(pid)) this.candidateSelection.delete(pid); });
    if (!candidates.length) root.append(empty('暂无联网候选。材料充足时可直接开始，也可点击补充检索。'));
    candidates.forEach(row => {
      const paper = row.paper || row, node = el('article', 'candidate-option'), label = el('label', 'candidate-title'), check = el('input');
      check.type = 'checkbox'; check.checked = this.candidateSelection.has(row.paper_id); check.onchange = () => { check.checked ? this.candidateSelection.add(row.paper_id) : this.candidateSelection.delete(row.paper_id); this.updateCandidateControls(); };
      const header = el('div'); header.append(el('h3', '', row.translated_title || title(paper)), el('p', 'candidate-original', paperMeta(paper)));
      if (row.translated_title) header.append(el('p', 'candidate-original', title(paper))); label.append(check, header); node.append(label);
      const relevance=relevanceNote(row);if(relevance)node.append(relevance);
      if (row.translated_abstract) node.append(el('p', 'candidate-abstract', row.translated_abstract));
      else node.append(el('p', 'help', paper.abstract ? '中文摘要暂不可用。展开下方查看原文摘要。' : '当前数据源未提供摘要。'));
      if (row.translation_error) node.append(el('p', 'help', '离线翻译：' + row.translation_error));
      if (paper.abstract) { const details = el('details'); details.append(el('summary', '', '原文摘要对照'), el('p', 'candidate-original', paper.abstract)); node.append(details); }
      if (paper.doi) node.append(link('DOI · ' + paper.doi + ' ↗', 'https://doi.org/' + paper.doi)); root.append(node);
    }); this.updateCandidateControls();
  }
  updateCandidateControls() { const local=this.session?.source_policy==='local_only'||this.session?.auto_download===false;$('candidate-download').disabled = local||!this.candidateSelection.size; $('candidate-process').disabled = local||!this.candidateSelection.size; $('candidate-selection-count').textContent = '已选 ' + this.candidateSelection.size + ' 篇'; }
  async start() {
    this.flowStep = 3; this.pendingOperation = '正在确认主题与文献，检查阅读版本…'; this.operationError = null; this.renderFlow(); this.renderProgress();
    try {
    const session = await readerAPI('/reviews/' + enc(this.session.id) + '/start', {method: 'POST', body: {reading_ids: [...this.corpusSelection]}});
    this.setSession(session); this.render(); notice('研究范围已确认，开始生成综述提纲。');
    } catch (error) { this.operationError = error.message; throw error; }
    finally { this.pendingOperation = null; this.renderProgress(); }
  }
  async replenish() {
    const token = this.token; $('review-candidates').replaceChildren(loading('联网检索并翻译候选，可能需要稍等…'));
    await readerAPI('/reviews/' + enc(this.session.id) + '/replenish', {method: 'POST'});
    if (token === this.token) await this.load(this.session.id); this.onBatch?.();
  }
  async refreshCorpus() {
    const sid = this.session?.id; if (!sid) return; const token = this.token;
    const result = await readerAPI('/search', {method: 'POST', body: {query: this.session.topic, offset: 0, limit: 200}});
    if (token !== this.token || this.session?.id !== sid) return;
    const existing = new Map(this.corpus.map(row => [row.reading_id, row])); list(result.results).forEach(row => existing.set(row.reading_id, row)); this.corpus = [...existing.values()];
    this.renderCorpus(); notice('已刷新相关的完成文献。勾选新材料后可纳入综述。');
  }
  async download(process) {
    await readerAPI('/download', {method: 'POST', body: {paper_ids: [...this.candidateSelection], process, session_id: this.session.id}});
    this.candidateSelection.clear(); this.renderCandidates(); await this.onBatch?.(); notice(process ? '已提交下载与处理，完成后可纳入综述。' : '已提交正文下载，进度可在文献处理页查看。');
  }
  async include() {
    const session = await readerAPI('/reviews/' + enc(this.session.id) + '/materials', {method: 'PUT', body: {reading_ids: [...this.corpusSelection],version:this.session.project.version,revision_id:id('materials')}});
    this.setSession(session); await this.hydrateCorpus(); this.render(); notice('选文已更新，保留文献的证据与旧版本继续保存。');
  }
  async poll() {
    if(!this.session?.id||this.loadingSessionID||this.polling)return;
    this.polling=true;try{await this.pollOnce();}finally{this.polling=false;}
  }
  async pollOnce() {
    const token = this.token;
    let update;
    const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),20000);
    try { update = await readerAPI('/reviews/' + enc(this.session.id) + '/progress',{signal:controller.signal}); }
    catch (error) { if(token!==this.token)return;this.pollError = '进度暂未同步：' + (error.name==='AbortError'?'读取超时':error.message) + '。保留上次结果并自动重试。'; this.renderProgress(); throw error; }
    finally{clearTimeout(timer);}
    if (token !== this.token) return;
    this.pollError=null;
    if(update.updated_at&&this.session.research?.updated_at&&update.updated_at<this.session.research.updated_at)return;
    if (update.progress) this.session.progress = update.progress;
    if(update.quality_progress)this.session.quality_progress=update.quality_progress;
    if(update.progress&&Object.hasOwn(update.progress,'error'))this.session.error=update.progress.error;
    if (update.execution_status) this.session.execution_status = update.execution_status;
    this.renderProgress();
    if (this.parametersDirty) return;
    if(this.session.research&&this.session.research.phase!=='writing'){
      if(update.updated_at===this.session.research.updated_at&&update.status===this.session.research.phase)return;
      if(update.research_state&&update.version===this.session.research.revision&&update.status===this.session.research.phase){Object.assign(this.session.research,update.research_state);this.researchPanel.render();return;}
      await this.load(this.session.id);return;
    }
    const materialCounts = ['candidates','batches','reading_ids'].map(key=>list(this.session[key]).length);
    if (update.updated_at === (this.session.project?.updated_at || this.session.updated_at) && update.status === this.session.project?.status && update.version === this.session.project?.version && (!update.material_counts || JSON.stringify(update.material_counts) === JSON.stringify(materialCounts))) return;
    const session = await readerAPI('/reviews/' + enc(this.session.id)); if (token !== this.token) return;
    const before = JSON.stringify([this.session.project, this.session.artifacts, this.session.reading_ids, this.session.execution_status, this.session.error]);
    const after = JSON.stringify([session.project, session.artifacts, session.reading_ids, session.execution_status, session.error]);
    if (before === after) { this.session.updated_at = session.updated_at; return; }
    const extra = this.corpus.filter(row => !list(this.session.results).some(result => result.reading_id === row.reading_id));
    this.setSession(session); extra.forEach(row => { if (!this.corpus.some(item => item.reading_id === row.reading_id)) this.corpus.push(row); });
    if(!this.selectionDirty)list(session.reading_ids).forEach(rid => this.corpusSelection.add(rid));this.render();
    this.hydrateCorpus().then(()=>{if(token===this.token)this.renderCorpus();}).catch(()=>{});
  }
  renderProgress() {
    const session = this.session, root = $('review-progress');
    const openErrors=new Set([...root.querySelectorAll('details[data-review-error][open]')].map(n=>n.dataset.reviewError));
    root.replaceChildren();
    if (!session && !this.pendingOperation && !this.operationError&&!this.loadingSessionID&&!this.loadError&&!this.historyError) return;
    const loadRetry=()=>{const retry=el('button','button secondary','重试加载所选任务');retry.onclick=()=>action(retry,()=>this.load(this.requestedSessionID));root.append(retry);};
    if(!session&&(this.loadingSessionID||this.loadError)){
      root.append(el('strong','review-progress-heading',this.loadingSessionID?'正在读取所选综述…':'所选综述未能加载'));
      root.append(el('p',this.loadError?'warning-box':'help',this.loadError||'正在读取已保存的任务和进度；不会重新创建或启动任务。'));
      if(this.loadError&&this.requestedSessionID)loadRetry();return;
    }
    const progress = this.pendingOperation ? {percent: 0, active: true, message: this.pendingOperation} : session ? progressFor(session) : {percent:0,message:'准备未完成。'};
    const batch=progress.partition,percent=batch?Math.floor(100*batch.completed/batch.total):progress.percent;
    root.append(el('strong', 'review-progress-heading', progress.message));
    if(this.session?.quality_progress?.source_policy)root.append(el('p','help',qualitySummary(this.session.quality_progress)));
    const track = el('div', 'review-progress-track' + (progress.active ? ' active' : '')); track.id = 'review-progress-bar'; track.setAttribute('role', 'progressbar');
    track.setAttribute('aria-label', '综述阶段进度'); track.setAttribute('aria-valuemin','0'); track.setAttribute('aria-valuemax','100'); track.setAttribute('aria-valuenow',String(percent));
    track.setAttribute('aria-valuetext', progress.message); const fill = el('div', 'review-progress-fill'); fill.style.width = Math.max(progress.active ? 3 : 0, percent) + '%'; track.append(fill); root.append(track);
    root.append(el('p', 'help',batch?`论证计划批次进度 ${batch.completed}/${batch.total} · ${percent}% 已校验保存`:'阶段进度 '+percent+'%'+(progress.active?' · 已耗时 '+elapsedText(progress.elapsed_seconds):'')));
    if(batch)root.append(el('p','help','这里表示论证计划批次完成比例；正文尚须在计划确认后生成。修订不会清空已通过的批次。'));
    if(batch?.subparts_total)root.append(el('p','help',`当前批次的小组修订：${batch.subparts_completed}/${batch.subparts_total} 组已通过；全部合并校验通过后才计为一个完成批次。`));
    else if(progress.active)root.append(el('p','help','百分比按已完成阶段和段落计算；模型生成期间会持续显示活动状态。'));
    const errors=[['task',progress.error],['operation',this.operationError],['sync',this.pollError],['load',this.loadError],['history',this.historyError]].filter(([,e])=>e);
    for(const [kind,error] of errors){root.append(el('p','warning-box',kind==='task'?errorSummary(error):error));
      if(kind==='task'){const detail=el('details','help');detail.dataset.reviewError=String(error);detail.open=openErrors.has(String(error));detail.append(el('summary','','查看本次校验详情'),el('p','prose-block',typeof error==='string'?error:error.message||JSON.stringify(error)));root.append(detail);}
    }
    if(this.loadError&&this.requestedSessionID)loadRetry();
    if(this.historyError){const retry=el('button','text-button','重试读取历史列表');retry.onclick=()=>action(retry,()=>this.history());root.append(retry);}
    if (session?.project && ['paused','waiting_user','failed','cancelled'].includes(session.execution_status)) {
      const resume = el('button', 'button secondary full', '继续生成'); resume.onclick = () => action(resume, async () => { this.operationError = null; await readerAPI('/reviews/' + enc(session.id) + '/resume', {method: 'POST'}); await this.load(session.id); notice('综述任务已恢复。'); }); root.append(resume);
    }
  }
  renderFlow() {
    const outlineFirst=!this.session||!!this.session.research;
    const texts=outlineFirst?['确定主题','生成 / 确认目录','章节检索 / 核对证据','生成综述']:['确定主题','搜寻 / 补充文献','生成 / 修改大纲','生成综述'];
    document.querySelectorAll('[data-review-step]').forEach((b,i)=>b.textContent=(i+1)+' · '+texts[i]);
    $('review-outline').closest('[data-review-panel]').dataset.reviewPanel=outlineFirst?'2':'3';
    $('review-corpus').closest('[data-review-panel]').dataset.reviewPanel=outlineFirst?'3':'2';
    $('review-candidates').closest('[data-review-panel]').dataset.reviewPanel=outlineFirst?'3':'2';

    const session = this.session, step = this.flowStep || 1, ready = !!session?.artifacts?.artifacts?.draft || ['awaiting_draft','awaiting_audit','awaiting_repair','awaiting_judgment_approval','completed'].includes(session?.project?.status);
    document.querySelectorAll('[data-review-step]').forEach(button => { const number = Number(button.dataset.reviewStep); button.classList.toggle('active', number === step); button.setAttribute('aria-current',number === step ? 'step' : 'false'); button.disabled = number > 1 && !session || number === 3 && (session?.research ? !session.research.confirmed_hash : !session?.project_id) || number === 4 && !ready; });
    document.querySelectorAll('[data-review-panel]').forEach(node => { node.hidden = Number(node.dataset.reviewPanel) !== step; });
    $('review-form').hidden = step !== 1; const summary = $('review-topic-summary'); summary.hidden = step === 1; summary.replaceChildren();
    if (session) { summary.append(el('strong','',session.topic),el('p','help',session.contract?.target_min_chars + '–' + session.contract?.target_max_chars + ' 字 · ' + (session.research ? (session.research.selected_reading_count||0)+' 篇已选 · '+(session.research.priority_reading_count||0)+' 篇可复用' : list(session.reading_ids).length + ' 篇文献'))); const edit=el('button','text-button','修改主题 / 范围'); edit.onclick=()=>{ this.flowStep=1; this.renderFlow(); }; summary.append(edit); }
  }
  renderArtifacts() {
    const session = this.session, project = session.project, envelope = session.artifacts || {}, artifacts = envelope.artifacts || {}, root = $('review-artifacts');
    const outlineRoot = $('review-outline'); root.replaceChildren(); outlineRoot.replaceChildren(); $('review-stage').textContent = project?.status === 'awaiting_plan' ? (progressFor(session).phase === 'evidence' ? '准备原文证据' : '正在生成大纲') : project ? statusText(project.status) : '待确认范围';
    if (!project) { outlineRoot.append(empty('正在检查所选文献，随后整理原文证据并生成大纲。')); root.append(empty('确认大纲后生成综述。')); return; }
    root.append(qualityPanel(session,button=>action(button,async()=>{
      const next=await readerAPI('/reviews/'+enc(session.id)+'/repair-proposal',{method:'POST',body:{request_id:id('local-repair'),
        base_version:project.version,plan_hash:envelope.hashes.plan,draft_hash:envelope.hashes.draft,source_policy:'local_only'}});
      this.setSession(next);this.render();
    })));
    if (artifacts.contract) { const details = el('details'); details.append(el('summary', 'help', '本版本研究范围 · 配置 v' + (project.profile_revision || '?')), richContent(artifacts.contract)); outlineRoot.append(details); }
    if (project.status === 'awaiting_contract_approval') outlineRoot.append(this.decisionButton('contract', '确认本版本主题与文献并生成大纲'));
    const audit=session.relevance_audit, held=(audit?.counts?.needs_review||0)+(audit?.counts?.out_of_scope||0);
    if(held){const warning=el('div','warning-box');warning.append(el('p','',`当前选文中有 ${held} 篇待核查或范围不符。目录保留既有证据，请先核对这些文献的研究对象与用途。`));const review=el('button','text-button','返回选文核对相关性');review.onclick=()=>{this.flowStep=2;this.renderFlow();};warning.append(review);outlineRoot.append(warning);}
    const plan = artifacts.plan;
    if (plan) {
      if(!session.research&&project.status==='awaiting_plan_approval'){const adopt=el('button','button secondary','改为先确认目录、再按章节检索');adopt.onclick=()=>action(adopt,async()=>{const result=await readerAPI('/reviews/'+enc(session.id)+'/adopt-outline',{method:'POST'});this.setSession(result);this.render();});outlineRoot.append(adopt);}
      const details = el('details'); details.open = true; details.append(el('summary','layer-title','综述目录 · 最多四级标题'));
      renderOutline(details,plan,ids=>this.showPlanEvidence(ids));outlineRoot.append(details);
      if (project.status === 'awaiting_plan_approval') { this.renderOutlineEditor(outlineRoot, plan); outlineRoot.append(this.decisionButton('plan', '确认大纲并生成综述')); }
    } else outlineRoot.append(loading('正在整理证据或生成大纲，请查看左侧实时进度。'));
    const display=displayReviewArtifacts(artifacts,project),draft=display.draft,bodyPlan=display.plan;
    if (draft?.sentences?.length) {
      root.append(el('h3', 'layer-title', display.historical?'修复前正文 · 历史快照':artifacts.draft?'综述正文':'正文生成中'));
      const labels=citationLabels(draft.sentences,artifacts.evidence?.records,envelope.identity_map);
      const byID = new Map(draft.sentences.map(sentence => [sentence.id, sentence])), grouped = new Set();
      const paragraphNodes = list(bodyPlan?.paragraphs).map(paragraph => ({...paragraph, sentences: list(paragraph.sentences).map(sentence => byID.get(sentence.id)).filter(Boolean)}));
      if (!paragraphNodes.length) paragraphNodes.push({sentences: draft.sentences});
      let headingIndex=0; const headings=numbered(outlineNodes(bodyPlan||{paragraphs:[]}));
      paragraphNodes.forEach(paragraph => {
        if(bodyPlan?.outline?.length){while(headingIndex<headings.length){const h=headings[headingIndex];if(h.paragraph_ids.length&&!h.paragraph_ids.includes(paragraph.id))break;root.append(el('h'+Math.min(6,h.level+2),'draft-heading',h.label+'　'+h.title));headingIndex++;if(h.paragraph_ids.includes(paragraph.id))break;}}
        const node = el('p', 'review-paragraph'); list(paragraph.sentences).forEach(sentence => {
          grouped.add(sentence.id); const button = el('span', 'review-sentence', sentence.text); button.tabIndex = 0; button.setAttribute('role', 'button'); button.setAttribute('aria-label', '查看句子证据：' + sentence.text);
          button.onclick = () => action(null, () => this.traceSentence(sentence.id,display.historical?display.version:null)); button.onkeydown = event => { if (['Enter',' '].includes(event.key)) { event.preventDefault(); button.click(); } }; node.append(button);
          if (sentence.evidence_ids?.length) node.append(evidenceButton(sentence.id, () => action(null, () => this.traceSentence(sentence.id,display.historical?display.version:null)),labels.get(sentence.id)));
        }); if (node.childNodes.length) root.append(node);
      });
    } else root.append(empty('正在准备生成任务。完成阶段会逐步显示在这里。'));
    if (artifacts.evidence?.gaps?.length) { const gaps = el('details'); gaps.append(el('summary', 'help', '保留的证据缺口 · ' + artifacts.evidence.gaps.length), richContent(artifacts.evidence.gaps)); root.append(gaps); }
    if (artifacts.audit?.sentences?.length) {
      const audit = el('details'); audit.append(el('summary', 'help', '逐句审核结果'));
      artifacts.audit.sentences.forEach(item => { const row = el('div', 'evidence-entry'); row.append(el('strong', '', item.sentence_id + ' · ' + ({supported:'有证据支持',unsupported:'支持不足',needs_review:'需核读'}[item.verdict] || item.verdict)), el('p', 'help', item.reason));
        row.append(evidenceButton(item.sentence_id, () => action(null, () => this.traceSentence(item.sentence_id)), '查看句子与证据')); audit.append(row); }); root.append(audit);
    }
    if (project.required_judgments?.length && artifacts.draft) this.renderJudgments(root, project.required_judgments, artifacts.draft);
    if (project.blocking_findings?.length) { const box = el('div', 'warning-box'); box.append(el('strong', '', '尚需处理的审核问题'), richContent(project.blocking_findings)); root.append(box); }
  }
  renderOutlineEditor(root, plan) {
    const editor=outlineEditor(plan,(outline,button)=>action(button,async()=>{
      const session=await readerAPI('/reviews/'+enc(this.session.id)+'/outline',{method:'POST',body:{outline,plan_hash:this.session.artifacts.hashes.plan,revision_id:id('outline')}});
      this.setSession(session);this.render();notice('目录已保存为新版本。确认后生成综述。');
    }));
    const feedback = el('textarea'); feedback.rows=3; feedback.id='outline-feedback'; feedback.placeholder='例如：增加设计机制比较章节，减少逐篇罗列，单列刚度与吸能权衡。'; feedback.setAttribute('aria-label','大纲修改意见');
    const regenerate = el('button','button secondary full','按修改意见重新生成大纲'); regenerate.type='button'; regenerate.onclick=()=>action(regenerate,async()=>{
      if(!feedback.value.trim()) throw new Error('请先填写大纲修改意见。');
      this.pendingOperation='正在提交大纲修改意见…'; this.operationError=null; this.renderProgress();
      try { const session=await readerAPI('/reviews/'+enc(this.session.id)+'/outline/regenerate',{method:'POST',body:{instructions:feedback.value.trim(),plan_hash:this.session.artifacts.hashes.plan,revision_id:id('outline-regenerate')}}); this.setSession(session); this.render(); }
      catch(error){this.operationError=error.message;throw error;} finally{this.pendingOperation=null;this.renderProgress();}
    }); editor.append(el('label','','修改意见（沿用当前主题与文献）'),feedback,regenerate); root.append(editor);
  }
  decisionButton(kind, text) {
    const button = el('button', 'button primary', text); button.type = 'button'; button.onclick = () => action(button, () => this.decide(kind)); return button;
  }
  async decide(kind, itemIDs = []) {
    this.flowStep = kind === 'plan' ? 4 : kind === 'contract' ? 3 : 4;
    this.pendingOperation = kind === 'plan' ? '已确认大纲，正在提交综述生成任务…' : '正在保存确认并继续…'; this.operationError=null; this.renderFlow(); this.renderProgress();
    try {
    const sessionID = this.session.id, projectID = this.session.project_id, hash = this.session.artifacts.hashes[kind === 'judgment' ? 'draft' : kind];
    await api('/review-projects/' + enc(projectID) + '/decisions', {method: 'POST', body: {kind, artifact_hash: hash, verdict: 'confirmed',
      decision_id: id('reader-' + kind), confirmed_by: 'user', item_ids: itemIDs, collect_evidence:false, notes: kind === 'judgment' ? '在阅读器中逐句核读后确认所选判断' : '在阅读器中确认本版本' + (kind === 'plan' ? '提纲' : '研究范围')}});
    await this.load(sessionID); notice(kind === 'judgment' ? '所选判断已记录。' : '已确认，继续下一阶段。');
    } catch(error) { this.operationError=error.message; throw error; }
    finally { this.pendingOperation=null; this.renderProgress(); }
  }
  renderJudgments(root, judgments, draft) {
    const box = el('section', 'review-plan'); box.append(el('h3', '', '需要核读的判断'), el('p', 'help', '查看对应句子的证据，勾选已核读的判断，再记录确认。'));
    const selected = new Set(), sentences = new Map(draft.sentences.map(sentence => [sentence.id, sentence])), confirm = el('button', 'button primary', '确认所选判断'); confirm.disabled = true;
    judgments.forEach(judgment => { const label = el('label', 'corpus-option'), check = el('input'); check.type = 'checkbox';
      check.onchange = () => { check.checked ? selected.add(judgment.sentence_id) : selected.delete(judgment.sentence_id); confirm.disabled = !selected.size; };
      const content = el('div'); content.append(el('p', '', sentences.get(judgment.sentence_id)?.text || judgment.sentence_id), el('p', 'help', list(judgment.risk_flags).join(' · ')));
      const trace = el('button', 'text-button', '核读原文证据 ↗'); trace.type = 'button'; trace.onclick = event => { event.preventDefault(); action(trace, () => this.traceSentence(judgment.sentence_id)); }; content.append(trace); label.append(check, content); box.append(label); });
    confirm.onclick = () => action(confirm, () => this.decide('judgment', [...selected])); box.append(confirm); root.append(box);
  }
  showPlanEvidence(evidenceIDs) {
    const records = this.session?.artifacts?.artifacts?.evidence?.records || [], chosen = records.filter(record => list(evidenceIDs).includes(record.id));
    this.reading.evidenceDialog(chosen, '提纲原文证据');
  }
  async traceSentence(sentenceID,version=null) {
    const session = this.session;
    const draft = session.artifacts?.artifacts?.draft;
    if (version===null&&!draft?.sentences?.some(sentence => sentence.id === sentenceID)) {
      const sentence = session.artifacts?.artifacts?.draft_progress?.sentences?.find(sentence => sentence.id === sentenceID);
      this.showPlanEvidence(sentence?.evidence_ids || []); return;
    }
    const result = await api('/review-projects/' + enc(session.project_id) + '/trace', {method: 'POST', body: {sentence_id: sentenceID, version: version??session.project.version}});
    this.reading.evidenceDialog(list(result.evidence), '逐句溯源 · ' + sentenceID);
  }
  async applyProfile() {
    if (!this.session?.project_id) throw new Error('请先选择一个已开始的综述项目。');
    const result = await readerAPI('/reviews/' + enc(this.session.id) + '/apply-profile', {method: 'POST', body: {revision_id: id('reader-profile'), reason: '在阅读器设置中应用新的写作要求'}});
    this.setSession(result); this.render(); notice('配置已应用到综述的新版本，需要确认本版本范围与提纲。');
  }
  async export() {
    const result = await readerAPI('/reviews/' + enc(this.session.id) + '/export', {method: 'POST'}); $('review-export-files').replaceChildren();
    list(result.files).forEach(file => { const node = link(file.name + ' ↗', file.url, 'button secondary'); node.removeAttribute('target'); node.download = file.name; $('review-export-files').append(node); });
    notice('已导出版本 ' + (result.version || this.session.project?.version || '') + '，点击文件保存。');
  }
}
