import {api, readerAPI} from './api.js';
import {$, el, empty, list, enc, notice, action, title, paperMeta, statusTag, remember, recalled, safeURL} from './ui.js';
import {ProcessingMonitor,processingIssue} from './processing_monitor.js?v=0.6.0';
import {bulkSelection,previewPapers,retryOwners,groups} from './processing_selection.js?v=0.6.0';
import {ProcessingZotero} from './processing_zotero.js';

export class ProcessingWorkspace {
  constructor({openReading, openGraph, onReady, onZotero, onImported}) {
    this.openReading = openReading; this.openGraph = openGraph; this.onReady = onReady;
    this.selected = new Set(); this.papers = []; this.knownPapers=new Map(); this.batches = []; this.token = 0;
    this.pendingImports = list(recalled('pending-imports', []));
    this.selectionInfo='';this.selecting=false;this.submitting=false;this.batchVersion=0;
    let timer;
    $('library-query').oninput = () => { clearTimeout(timer); timer = setTimeout(() => action(null, () => this.load()), 350); };
    $('library-status').onchange = () => action(null, () => this.load());$('library-fulltext').onchange=()=>action(null,()=>this.load()); $('refresh-library').onclick = () => action($('refresh-library'), () => this.load());
    $('library-more').onclick = () => action($('library-more'), () => this.load(true));
    $('select-all-papers').onchange = event => { this.selectionInfo='已选清单包含其他页的选择';this.visiblePapers().filter(p=>this.canProcess(p)).forEach(paper => event.target.checked ? this.selected.add(paper.id || paper.paper_id) : this.selected.delete(paper.id || paper.paper_id)); this.render(); };
    $('library-clear').onclick = () => { this.selected.clear();this.selectionInfo=''; this.render(); };
    $('select-all-needed').onclick=()=>action(null,()=>this.selectBulk('all'));
    $('select-latest-added').onclick=()=>action(null,()=>this.selectBulk('latest'));
    $('reprocess').onchange=()=>{this.pruneSelection();this.render();};
    $('process-selected').onclick = async () => { await action($('process-selected'), () => this.process([...this.selected], $('reprocess').checked)); this.selectionControls(); };
    $('import-pdf').onchange = () => action(null, () => this.importFiles(list(Array.from($('import-pdf').files || []))));
    const libraryCard=$('library-papers').closest('.page-card');
    this.showSelected=el('button','text-button','查看已选');this.showSelected.type='button';
    this.showSelected.id='show-selected-papers';
    this.showSelected.onclick=()=>{this.onlySelected=!this.onlySelected;this.render();};
    $('library-selection-count').after(this.showSelected);
    this.monitor=new ProcessingMonitor({root:$('view-processing'),listRoot:$('batch-list'),openReading:this.openReading,
      refresh:()=>this.poll().catch(()=>{}),control:async(id,operation)=>{
        const updated=await readerAPI('/batches/'+enc(id)+'/'+operation,{method:'POST'});
        this.batchVersion++;this.batches=this.batches.map(b=>b.id===id?updated:b);this.monitor.receive(this.batches);return updated;
      }});
    this.zotero = new ProcessingZotero({
      onSearch: onZotero,
      onSelect: sourceID => this.selectBulk('zotero', {sourceID}),
      onImport: () => { onImported?.(); return this.load(); },
    });
    $('processing-monitor').before(this.zotero.root);
    const resolutions = el('section','page-card'); resolutions.id = 'import-resolutions'; libraryCard.after(resolutions); this.renderImports();
  }
  checkZotero() { return this.zotero.check(); }
  showZotero() { this.zotero.root.scrollIntoView({block:'start'}); }
  async load(more = false) {
    const token = ++this.token;
    this.loadController?.abort();this.loadController=new AbortController();
    if (!more) {
      this.onlySelected=false;this.total=null;this.papers=[];this.loadError=null;this.countPending=false;
      $('library-count').textContent='正在读取…';$('library-papers').replaceChildren(this.placeholder('正在读取文献库…'));
      $('library-more').hidden=true;this.selectionControls();
    }
    const query = new URLSearchParams({q: $('library-query').value.trim(), status: $('library-status').value, fulltext:$('library-fulltext').value, offset: String(more ? this.papers.length : 0), limit: '100'});
    try {
      query.set('compact','true');
      if(!more&&query.get('fulltext')==='available')query.set('first_page','true');
      const result = await readerAPI('/papers?' + query,{signal:this.loadController.signal}); if (token !== this.token) return;
      this.papers = more ? this.papers.concat(list(result.papers)) : list(result.papers); this.total = result.total ?? this.papers.length;
      this.countPending=result.total===null&&query.has('first_page');
      for(const p of this.papers)this.knownPapers.set(p.id||p.paper_id,p);
      this.pruneSelection();
      this.monitor.rememberPapers(this.papers);
      this.render();
      if(this.countPending){
        query.delete('first_page');
        this.finishCount(query,token);
      }
    } catch (error) {
      if(token!==this.token)return;
      if(!more)this.loadError=error.message;
      if(!more&&!this.onlySelected){$('library-papers').replaceChildren(this.placeholder(error.message));$('library-count').textContent='读取失败';}
      throw error;
    }
  }
  async finishCount(query,token){
    try{
      const complete=await readerAPI('/papers?'+query,{signal:this.loadController.signal});
      if(token!==this.token)return;
      this.countPending=false;this.total=complete.total;
      if(!this.onlySelected){
        $('library-count').textContent=`${this.total} 篇 · 有可用 PDF`;
        $('library-more').hidden=this.total<=this.papers.length;
      }
    }catch{
      if(token!==this.token)return;
      this.countPending=false;this.total=null;
      $('library-more').hidden=false;
      if(!this.onlySelected)$('library-count').textContent=`已显示 ${this.papers.length} 篇，总数暂不可用`;
    }
  }
  visiblePapers(){
    if(!this.onlySelected)return this.papers;
    return [...this.selected].map(id=>this.knownPapers.get(id)||{id,processable:true});
  }
  hasPDF(paper){return paper.processable===true||(paper.processable==null&&paper.download?.status==='downloaded'&&!!safeURL(paper.download.pdf_url));}
  selectionReason(paper){
    if(!this.hasPDF(paper))return '没有已核验的可用 PDF，不能提交处理';
    const id=paper.id||paper.paper_id;
    const occupied=this.batches.some(b=>(b.kind==='process'||b.process)&&['queued','running','waiting_user','paused'].includes(b.status)&&list(b.paper_ids).includes(id)&&!list(b.items).some(i=>i.paper_id===id&&['completed','failed','skipped'].includes(i.status)));
    if(occupied||paper.processing_active||paper.reading_status==='processing')return '已有未结束的处理任务，请查看或继续原任务';
    if(paper.reading_status==='ready'&&!$('reprocess').checked)return '已完成，默认跳过；确需重新生成时开启“重新生成已完成文献”';
    return '';
  }
  canProcess(paper){return !this.selectionReason(paper);}
  async selectBulk(mode,current=null){
    if(this.selecting||this.submitting)return;
    this.selecting=mode;const previousInfo=this.selectionInfo;
    const library=$('library-papers').closest('details');
    if(library)library.open=true;
    const progress = {
      graph:'正在核对图谱文献…', latest:'正在读取最新扩充的新增成功清单…',
      zotero:'正在核对已关联的 Zotero 文献…', all:'正在跨页读取全库待处理文献…',
    };
    this.selectionInfo=progress[mode];this.render();
    try{
      const {source,papers}=await bulkSelection(readerAPI,mode,current,message=>{this.selectionInfo=message;this.selectionControls();});
      const ids=papers.map(p=>p.id||p.paper_id);
      for(const p of papers)this.knownPapers.set(p.id||p.paper_id,{...this.knownPapers.get(p.id||p.paper_id),...p});
      this.monitor.rememberPapers(papers);
      $('reprocess').checked=false;this.selected=new Set(ids);this.pruneSelection();
      this.onlySelected=this.selected.size>0;
      const scope=mode==='zotero'?'当前 Zotero 库':mode==='graph'?'当前图谱':current?'本次扩充新增':'最新扩充新增';
      this.selectionInfo=source?`${scope} ${source.ids.length} 篇 · ${source.title.slice(0,55)}。已跳过已完成、处理中及无有效 PDF 的论文。`:'已选全库有 PDF 的待处理及需重试论文，包含其他页。';
      notice(`已跨页选中 ${this.selected.size} 篇${this.selected.size?'，点击“处理所选”开始。':'，当前范围没有可提交的文献。'}`);
    }catch(error){this.selectionInfo=previousInfo;throw error;}
    finally{this.selecting=false;this.render();if(current)library?.scrollIntoView({block:'start'});}
  }
  pruneSelection(){for(const id of this.selected){const p=this.knownPapers.get(id);if(p&&!this.canProcess(p))this.selected.delete(id);}}
  placeholder(text) { const row = el('tr'), cell = el('td'); cell.colSpan = 6; cell.append(empty(text)); row.append(cell); return row; }
  selectionControls() {
    const busy=!!this.selecting||this.submitting;
    this.zotero.setSelectionBusy(busy);
    if(!this.selected.size)this.onlySelected=false;
    this.showSelected.disabled=busy||!this.selected.size;
    this.showSelected.setAttribute('aria-pressed',String(!!this.onlySelected));
    this.showSelected.textContent=this.onlySelected?'返回全部':'查看已选';
    $('library-selection-count').textContent = '已选 ' + this.selected.size + ' 篇';$('library-selection-count').title='包括当前页和其他页的已选论文'; $('process-selected').disabled = busy||!this.selected.size; $('library-clear').disabled = busy||!this.selected.size;
    $('process-selected').textContent=this.submitting?'正在提交…':$('reprocess').checked?'重新生成所选':'处理所选';
    $('select-all-needed').disabled=busy;$('select-latest-added').disabled=busy;$('reprocess').disabled=busy;
    $('select-all-needed').textContent=this.selecting==='all'?'正在跨页选取…':'全选有 PDF 待处理';
    $('select-latest-added').textContent=this.selecting==='latest'?'正在读取入库清单…':'选取最新扩充入库';
    $('library-selection-scope').textContent=this.selectionInfo;
    const eligible=this.visiblePapers().filter(p=>this.canProcess(p)),selectedOnPage = eligible.filter(paper => this.selected.has(paper.id || paper.paper_id)).length;
    $('select-all-papers').disabled=busy||!eligible.length;$('select-all-papers').checked = !!eligible.length && selectedOnPage === eligible.length; $('select-all-papers').indeterminate = selectedOnPage > 0 && selectedOnPage < eligible.length;
    remember('paper-selection', [...this.selected]);
  }
  render() {
    this.selectionControls();
    if(this.total==null&&!this.papers.length&&!this.onlySelected){
      if(this.loadController&&!this.loadController.signal.aborted){
        $('library-papers').replaceChildren(this.placeholder(this.loadError||'正在读取文献库…'));
      }
      return;
    }
    const rows=this.visiblePapers();
    $('library-count').textContent = this.onlySelected?'已选清单 · '+rows.length+' 篇':this.total + ' 篇'+($('library-fulltext').value==='available'?' · 有可用 PDF':'');
    if(!this.onlySelected&&(this.countPending||this.total==null))$('library-count').textContent=`已显示 ${rows.length} 篇，${this.countPending?'正在统计…':'总数暂不可用'}`;
    $('library-more').hidden = this.onlySelected||(!this.countPending&&this.total!=null&&this.papers.length>=this.total);
    const root = $('library-papers'); root.replaceChildren();
    if (!rows.length) root.append(this.placeholder('当前筛选没有文献。可调整 PDF 和处理状态筛选，或从上方导入 Zotero 文献、本地 PDF。'));
    rows.forEach(paper => {
      const paperID = paper.id || paper.paper_id, row = el('tr'), checkCell = el('td'), check = el('input'); check.type = 'checkbox';check.disabled=!!this.selecting||this.submitting||!this.canProcess(paper); check.checked = this.canProcess(paper)&&this.selected.has(paperID); check.setAttribute('aria-label', '选择 ' + title(paper));if(check.disabled)check.title=this.selectionReason(paper);
      check.onchange = () => {
        this.selectionInfo='已选清单包含其他页的选择';
        if(check.checked)this.selected.add(paperID);else this.selected.delete(paperID);
        if(this.onlySelected)this.render();else this.selectionControls();
      }; checkCell.append(check);
      const titleCell = el('td'); titleCell.append(el('h3', '', title(paper)), el('p', '', paperMeta(paper) || paper.doi || paperID));
      const stateCell = el('td'); stateCell.append(statusTag(paper.reading_status || 'unprocessed'));
      if(this.hasPDF(paper)&&this.selectionReason(paper))stateCell.title=this.selectionReason(paper);
      if (paper.processing_error || paper.reading_error || paper.error) stateCell.append(el('p', 'help', processingIssue(paper.processing_error || paper.reading_error || paper.error)));
      const actions = el('td');
      const pdfCell=el('td'),pdfState=paper.pdf_status||(this.hasPDF(paper)?'available':paper.download?.status==='unverified'?'unverified':'missing');
      pdfCell.append(el('span','tag '+(pdfState==='available'?'ready':'attention'),{available:'PDF 可用',unverified:'待核验 / 选主文',missing:'无可用 PDF'}[pdfState]||'无可用 PDF'));
      if(this.hasPDF(paper)&&paper.download?.pdf_url&&safeURL(paper.download.pdf_url)){const pdf=el('a','text-button','打开 PDF ↗');pdf.href=safeURL(paper.download.pdf_url);pdf.target='_blank';pdf.rel='noopener';actions.append(pdf);}
      else if(!this.hasPDF(paper)){
        pdfCell.append(el('p','help',pdfState==='unverified'?'核验并选定主文后才能处理':'只有文献信息，尚无可处理正文'));
        const manage=el('a','text-button','管理正文 ↗');
        manage.href='/library?paper_id='+enc(paperID);manage.target='_blank';manage.rel='noopener';actions.append(manage);
      }
      if (paper.latest_reading_id) { const read = el('button', 'text-button', '阅读 ↗'); read.onclick = () => action(read, () => this.openReading(paper.latest_reading_id)); actions.append(read); }
      const graph = el('button', 'text-button', '文献图'); graph.onclick = () => action(graph, () => this.openGraph(paperID)); actions.append(graph);
      row.append(checkCell, titleCell, el('td', 'muted', paper.year || '—'),pdfCell, stateCell, actions); root.append(row);
    });
  }
  async process(paperIDs, reprocess = false) {
    if (!paperIDs.length||this.submitting||this.selecting) return;
    this.submitting=true;this.render();let submitted=0,lastBatch=null;
    try{
      const preview=await previewPapers(readerAPI,paperIDs,reprocess);
      const eligible=preview.filter(p=>p.state==='eligible').map(p=>p.paper_id);
      const skipped=preview.length-eligible.length;this.selected=new Set(eligible);
      if(!eligible.length){this.selectionInfo='当前所选论文已完成、正在处理或没有有效 PDF，没有提交新任务。';notice(this.selectionInfo);return;}
      const failed=preview.filter(row=>row.state==='eligible'&&[undefined,'attention'].includes(row.reading_status??this.knownPapers.get(row.paper_id)?.reading_status)).map(row=>row.paper_id);
      const owners=reprocess?new Map():await retryOwners(readerAPI,failed);
      const retries=new Map();for(const [id,bid]of owners){if(!retries.has(bid))retries.set(bid,[]);retries.get(bid).push(id);}
      const ordinary=eligible.filter(id=>!owners.has(id));
      const models=this.models?.read();
      const key=JSON.stringify([ordinary,reprocess,models]);
      if(this.requestKey!==key){this.requestKey=key;this.submitID=crypto.randomUUID();}
      const work=[...(ordinary.length?[{ids:ordinary,path:'/process',body:{paper_ids:ordinary,reprocess,models,request_id:this.submitID}}]:[]),
        ...[...retries].flatMap(([bid,ids])=>groups(ids,100).map(chunk=>({ids:chunk,path:'/batches/'+enc(bid)+'/items/retry',body:{paper_ids:chunk}})))];
      for(const [index,item]of work.entries()){
        this.selectionInfo=`正在提交第 ${index+1} / ${work.length} 组，已提交 ${submitted} / ${eligible.length} 篇…`;this.selectionControls();
        const batch=await readerAPI(item.path,{method:'POST',body:item.body});lastBatch=batch;
        this.batchVersion++;this.batches=[batch,...this.batches.filter(b=>b.id!==batch.id)];
        for(const id of item.ids){this.selected.delete(id);const p=this.knownPapers.get(id);if(p)p.processing_active=true;}
        submitted+=item.ids.length;this.monitor.receive(this.batches);this.monitor.choose(batch);this.render();
      }
      this.requestKey=null;this.models?.reset();
      $('reprocess').checked=false;this.selectionInfo='';
      notice(`已提交 ${submitted} 篇${work.length>1?'，分为 '+work.length+' 组':''}，已加入并行解读队列。${skipped?'另有 '+skipped+' 篇状态已变化，已跳过。':''}`);
      return lastBatch;
    }catch(error){this.selectionInfo=`已提交 ${submitted} 篇；剩余 ${this.selected.size} 篇尚未确认提交，选择已保留。`;throw Error(this.selectionInfo+' '+error.message);}
    finally{
      this.submitting=false;this.render();
      this.poll().catch(()=>{});
      if(submitted&&!this.selected.size)this.onlySelected=false;
    }
  }
  async importFiles(files) {
    if (!files.length) return;
    let count = 0; const errors = [],importedIDs=[];
    for (const file of files) {
      const body = new FormData(); body.append('file', file);
      try {
        const result = await api('/papers/upload', {method: 'POST', body});
        const paperID = result.paper?.id || result.paper_id || result.paper?.paper_id;
        if (paperID && result.status !== 'ambiguous') {
          if(result.import_result?.identity_status==='verified'&&['success','imported','cached'].includes(result.import_result.status)){this.selected.add(paperID);importedIDs.push(paperID);count++;}
          else errors.push(file.name+'：PDF 尚未通过核验，未加入处理选择。');
        }
        else if (result.upload_path) this.pendingImports.push({filename:file.name,path:result.upload_path,candidates:list(result.candidates),status:result.status});
        else errors.push(file.name + '：暂时无法识别文献身份。');
      } catch (error) { errors.push(file.name + '：' + error.message); }
    }
    $('import-pdf').value = ''; this.renderImports(); await this.load();
    const added=importedIDs.filter(id=>this.selected.has(id)).length;
    notice('已导入 ' + count + ' 篇 PDF；'+added+' 篇加入处理选择。'+(count>added?'已完成或已有任务的文献已跳过。':'') + (this.pendingImports.length ? '另有 ' + this.pendingImports.length + ' 篇需要确认文献身份。' : '') + (errors.length ? '\n' + errors.join('\n') : ''), !!errors.length);
  }
  renderImports() {
    const root = $('import-resolutions'); if (!root) return; root.hidden = !this.pendingImports.length; root.replaceChildren();
    remember('pending-imports',this.pendingImports); if (!this.pendingImports.length) return;
    root.append(el('h2','','确认导入文献身份'),el('p','help','选择与原文一致的文献记录。识别不明确时，可输入 DOI 或完整标题重新查找。'));
    this.pendingImports.forEach(item => {
      const section = el('article','candidate-option'); section.append(el('h3','',item.filename));
      list(item.candidates).forEach(paper => {
        const option = el('button','button secondary full',title(paper)); option.title = paperMeta(paper);
        option.onclick = () => action(option,() => this.completeImport(item,paper.id || paper.paper_id)); section.append(option);
      });
      const form = el('form','list-toolbar'), input = el('input'); input.type = 'text'; input.required = true; input.maxLength = 4000; input.placeholder = 'DOI 或完整论文标题'; input.setAttribute('aria-label','识别 ' + item.filename);
      const resolve = el('button','button secondary','查找文献'); resolve.type = 'submit';
      form.onsubmit = event => { event.preventDefault(); action(resolve,async () => {
        const result = await api('/papers/resolve',{method:'POST',body:{identifier:input.value.trim()}});
        if (result.status === 'resolved' && result.paper?.id) await this.completeImport(item,result.paper.id);
        else { item.candidates = list(result.candidates); this.renderImports(); if (!item.candidates.length) notice('暂未识别到匹配记录，请检查 DOI 或标题。',true); }
      }); };
      const dismiss = el('button','text-button','移出待确认列表'); dismiss.type = 'button'; dismiss.onclick = () => { this.pendingImports = this.pendingImports.filter(value=>value!==item); this.renderImports(); };
      form.append(input,resolve); section.append(form,dismiss); root.append(section);
    });
  }
  async completeImport(item,paperID) {
    const imported=await api('/imports/pdf',{method:'POST',body:{path:item.path,paper_id:paperID}});
    if(imported.identity_status!=='verified'||!['success','imported','cached'].includes(imported.status))throw Error('PDF 未通过论文身份与完整性核验，未加入处理选择。');
    this.selected.add(paperID); this.pendingImports = this.pendingImports.filter(value=>value!==item); this.renderImports(); await this.load(); notice(item.filename + (this.selected.has(paperID)?' 已导入并加入处理选择。':' 已导入；已有处理结果或任务，已跳过选择。'));
  }
  async inspectBatch(id) {
    const batch=await readerAPI('/batches/'+enc(id));
    if($('view-processing').hidden||batch.id!==id)return;
    this.batchVersion++;
    this.batches=[batch,...this.batches.filter(x=>x.id!==id)];
    this.monitor.expanded.add(id);this.renderBatches();this.monitor.choose(batch);
    $('batch-list').scrollIntoView({block:'start'});
  }
  async poll() {
    this.zotero.poll();
    if(this.pollBusy)return;this.pollBusy=true;
    const version=this.batchVersion;
    try{
      const [data,queue] = await Promise.all([this.monitor.read('/batches?summary=true',true),this.monitor.read('/queue',true).catch(()=>null)]);
      if(version!==this.batchVersion)return;
      if(queue)this.monitor.queue=queue;
      const previous=this.batches;
      const incoming=list(data.batches),ids=new Set(incoming.map(b=>b.id));
      const older=data.next_offset==null?[]:previous.filter(b=>!ids.has(b.id));
      this.batches=[...incoming,...older];
      this.nextBatchOffset=older.length?this.nextBatchOffset:data.next_offset;
      this.monitor.remoteMore=this.nextBatchOffset!=null;
      this.monitor.loadMore=()=>this.loadOlder();
      this.renderBatches();
      let changed=false;
      const settled=new Set();
      for(const b of this.batches)for(const i of list(b.items)){
        if(settled.has(i.paper_id)||!(b.kind==='process'||b.process))continue;
        settled.add(i.paper_id);
        const p=this.knownPapers.get(i.paper_id);
        if(!p)continue;
        if(i.status==='completed'&&p.reading_status!=='ready'){
          Object.assign(p,{reading_status:'ready',processing_active:false,latest_reading_id:i.reading_id||p.latest_reading_id,processing_error:null});changed=true;
        }
        if(i.status==='failed'&&p.processing_active){
          Object.assign(p,{reading_status:p.latest_reading_id?'ready':'attention',processing_active:false,processing_error:i.error});changed=true;
        }
      }
      const before=this.selected.size;this.pruneSelection();
      if(changed||before!==this.selected.size||JSON.stringify(previous.map(b=>[b.id,b.status,b.items?.length]))!==JSON.stringify(this.batches.map(b=>[b.id,b.status,b.items?.length])))this.render();
      if(!$('view-processing').hidden){await this.monitor.enrich(this.batches);this.monitor.render();}
      if (this.batches.some(batch => ['completed','partial','cancelled','failed'].includes(batch.status) && previous.some(old => old.id === batch.id && old.status !== batch.status))) {
        this.onReady?.();
      }
    }catch(error){this.monitor.failed(error);throw error;}finally{this.pollBusy=false;}
  }
  async loadOlder(){
    const offset=this.nextBatchOffset;
    if(offset==null)return;
    const result=await readerAPI('/batches?summary=true&offset='+offset);
    if(!Array.isArray(result.batches)||result.next_offset!=null&&result.next_offset<=offset)throw Error('未能读取更多任务，请重试。');
    const seen=new Set(this.batches.map(b=>b.id));
    this.batches.push(...result.batches.filter(b=>!seen.has(b.id)));
    this.nextBatchOffset=result.next_offset;this.monitor.remoteMore=result.next_offset!=null;
    this.renderBatches();
  }
  renderBatches() { this.monitor.receive(this.batches); }
}
