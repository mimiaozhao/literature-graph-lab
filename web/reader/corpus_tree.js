import {readerAPI} from './api.js';
import {el} from './ui.js';
import {LibraryTree,treePath,wrapTreeLabel} from './library_tree.js?v=20261212-map';
import {DirectionViews} from './corpus_tree_views.js?v=20261215-search';
import {DirectionFilters,mapQuery,authorText} from './corpus_facets.js?v=20261215-search';

const array=value=>Array.isArray(value)?value:[];
const unique=values=>[...new Set(values.map(String))];
const activeStatuses=new Set(['queued','pending','running','processing','awaiting_model','repairing']);
const terminalStatuses=new Set(['completed','complete','ready','failed','cancelled','canceled']);
const stageNames={collecting:'读取已完成文献的知识卡与逻辑树',outline:'归纳研究方向',outline_review:'复核研究方向与层级',assign:'逐篇核对方向归属',assigning:'逐篇核对方向归属',finalizing:'汇总逻辑树与数量',publishing:'校验并发布研究方向总览',completed:'归纳完成',ready:'归纳完成',paused:'已暂停',failed:'归纳未完成',cancelled:'已取消'};
const densityNames={dense:'本库较多',middle:'本库适中',sparse:'本库较少'};
const densityColors={dense:'#477c69',middle:'#c9dfd3',sparse:'#eef4eb',status:'#f3ead7'};
const fmt=value=>Number(value||0).toLocaleString('zh-CN');
const percent=value=>(100*value).toFixed(value&&value<.01?2:1)+'%';
const modelName=value=>typeof value==='string'?value:value?.model||value?.model_name||value?.name||'未记录';
const quoteDetails=reference=>{const quote=reference.quote||reference.source_exact_span;if(!quote)return null;const details=el('details','corpus-source-quote'),label=['原文引文',reference.card_id?'知识卡 '+reference.card_id:'',reference.page?'第 '+reference.page+' 页':''].filter(Boolean).join(' · ');details.append(el('summary','',label),el('blockquote','',quote));return details;};

/** Assemble only published model directions, never a keyword alias taxonomy. */
export function corpusTreeData(snapshot={}){
 const papers=new Map(),directions=new Map();
 for(const paper of array(snapshot.papers))if(paper?.id!=null&&!papers.has(String(paper.id)))papers.set(String(paper.id),{...paper,id:String(paper.id)});
 for(const direction of array(snapshot.directions))if(direction?.id!=null&&!directions.has(String(direction.id)))directions.set(String(direction.id),{...direction,id:String(direction.id),parent_id:direction.parent_id==null?null:String(direction.parent_id)});
 const descendants=new Map([...directions.keys()].map(id=>[id,new Set()]));let classified=0,uncertain=0,unclassified=0;
 for(const paper of papers.values()){
  paper.direction_ids=unique(array(paper.direction_ids)).filter(id=>directions.has(id));
  paper.field_ids=[...paper.direction_ids];paper.tags=[];
  if(paper.direction_ids.length)classified++;
  else if(paper.uncertain_reason){uncertain++;paper.field_ids=['corpus:uncertain'];}
  else unclassified++;
  for(const id of paper.direction_ids){let cursor=id;const seen=new Set();while(cursor&&directions.has(cursor)&&!seen.has(cursor)){seen.add(cursor);descendants.get(cursor).add(paper.id);cursor=directions.get(cursor).parent_id;}}
 }
 const levels=new Map();
 for(const direction of directions.values()){
  direction.count=descendants.get(direction.id).size;direction.share=papers.size?direction.count/papers.size:0;
  let cursor=direction.parent_id,level=1;const seen=new Set([direction.id]);while(cursor&&directions.has(cursor)&&!seen.has(cursor)){seen.add(cursor);level++;cursor=directions.get(cursor).parent_id;}direction.level=level;
  if(!levels.has(level))levels.set(level,[]);levels.get(level).push(direction.count);
 }
 for(const direction of directions.values()){
  const counts=levels.get(direction.level).slice().sort((a,b)=>a-b),low=counts[Math.floor((counts.length-1)/3)],high=counts[Math.ceil(2*(counts.length-1)/3)];
  direction.density=counts[0]===counts.at(-1)?'middle':direction.count>=high&&direction.count>low?'dense':direction.count<=low?'sparse':'middle';
 }
 const fields=[...directions.values()];if(uncertain)fields.push({id:'corpus:uncertain',title:'归属待核定',level:1,description:'已有归纳结果但证据不足或方向边界不明确；不会强行计入某个研究方向。',count:uncertain,share:papers.size?uncertain/papers.size:0,density:'status',is_status:true});
 return {papers:[...papers.values()],fields,directions:[...directions.values()],counts:{total:papers.size,classified,uncertain,unclassified},descendants,snapshot};
}

export class DirectionTree extends LibraryTree{
 constructor(options={}){super(options);this.mode='fields';this.evidenceCache=new Map();this.evidenceRequests=new Map();this.inspectionVersion=0;this.evidenceEpoch=0;}
 mount(container,data){super.mount(container,data);this.root.classList.add('corpus-direction-tree');this.root.setAttribute('aria-label','全库研究方向与文献视图');this.root.querySelector('.library-tree-heading h2').textContent='研究方向与文献';this.root.querySelector('.eyebrow').textContent='RESEARCH DIRECTIONS';this.modes.hidden=true;this.searchInput.placeholder='定位方向、题名、作者或 DOI';
  this.searchInput.form.querySelector('button').textContent='定位';
  this.searchInput.oninput=event=>{
   clearTimeout(this.searchTimer);
   this.results.hidden=true;
   if(!event.isComposing)this.searchTimer=setTimeout(()=>this.search(),160);
  };
  this.searchInput.onfocus=()=>{if(this.results.hidden&&this.searchInput.value.trim())this.search();};
  this.views=new DirectionViews(this);this.filters=new DirectionFilters(this);return this;}
 search(){
  clearTimeout(this.searchTimer);
  const filters=this.filters,query=this.searchInput.value.trim();
  if(!filters)return;
  if(filters.query.value.trim()!==filters.values.query){filters.apply();return;}
  const {index,values,scopeId}=filters;
  this.searchInput.placeholder=filters.active?'在筛选结果中定位文献':'定位方向、题名、作者或 DOI';
  this.results.replaceChildren();this.results.hidden=!query&&!values.query;
  filters.clearButton.disabled=!filters.active&&!query;
  if(this.results.hidden)return;
  const quick=mapQuery(query),filter=mapQuery(values.query);
  const exact=[],matches=[];
  for(const p of this.model.papers.values()){
   const record=index.get(p.id);
   if(!quick.matches(record))continue;
   const term=query?quick:filter;
   (term.exact(record)?exact:matches).push(p);
  }
  const papers=exact.concat(matches);
  const header=el('div','library-tree-search-heading');
  header.append(el('strong','',`${query?'找到':'筛选命中'} ${papers.length} 篇文献`));
  if(query)header.append(this.button('清除定位',()=>{this.searchInput.value='';this.search();this.searchInput.focus();},'text-button'));
  this.results.append(header);
  if(!papers.length){
   const message=filters.active?'当前筛选范围没有匹配项，可调整条件或清除筛选。':'没有找到匹配的题名、研究方向、作者、年份或 DOI。';
   this.results.append(el('p','library-tree-tip',message));return;
  }
  const list=el('div','library-tree-search-list');this.results.append(list);
  const terms=[...quick.terms,...filter.terms];
  const score=path=>Number(path.ancestors.includes(scopeId))*1000+
    terms.filter(t=>path.text.includes(t)).length*10+
    Number(path.fields.includes(values.question))*3+
    Number(path.fields.includes(values.object))*3+
    Number(path.ancestors.includes(this.views.branch));
  let shown=0;
  const more=this.button('',()=>show(30),'button secondary');
  const show=limit=>{
   for(const p of papers.slice(shown,shown+limit)){
    const paths=index.get(p.id).paths;
    const path=paths.reduce((best,item)=>score(item)>score(best)?item:best);
    const b=this.button('',()=>{
     this.results.hidden=true;
     this.reveal(path.nodeId);
     this.side.scrollTop=0;
     this.side.scrollIntoView({block:'nearest',inline:'nearest'});
    },'library-tree-search-hit');
    const authors=authorText(p);
    b.append(el('span','',p.title||p.id),el('small','',[p.year,authors,p.doi].filter(Boolean).join(' · ')),
      el('small','corpus-hit-path',path.title+(paths.length>1?'　另有 '+(paths.length-1)+' 个方向':'')));
    list.append(b);shown++;
   }
   more.hidden=shown>=papers.length;
   more.textContent='再显示 '+Math.min(30,papers.length-shown)+' 篇';
  };
  this.results.append(more);show(30);
 }
 presentation(node,expanded){const paper=node.kind==='paper',root=node.kind==='root',fontSize=root?18:15,width=paper?370:root?188:246;const title=wrapTreeLabel(node.title,paper?22:root?9:14,paper?4:3),label=paper?title:`${node.children.length?(expanded?'− ':'+ '):''}${title}\n${node.count} 篇`;return {label,width,fontSize,height:Math.max(root?76:64,label.split('\n').length*fontSize*1.3+24)};}
 describe(){this.description.textContent='从全部已完成文献的知识卡和逻辑树归纳研究方向；同一文献可以支持多个方向。节点颜色、篇数和占比表示当前文献库的相对分布。';}
 render(initial=false,anchorId=null){
  if(this.model){this.model.nodes.get(this.model.root).title='已完成文献';for(const node of this.model.nodes.values())if(node.kind==='unclassified')node.title='待归纳';}
  super.render(initial,anchorId);
  if(this.cy){this.cy.batch(()=>{for(const node of this.visible.nodes){if(node.kind!=='field')continue;const direction=this.data.fields.find(d=>String(d.id)===node.field_id);if(!direction)continue;const cyNode=this.cy.getElementById(node.id),share=this.model.total?node.count/this.model.total:0;cyNode.data('label',node.label.replace(/\n\d+ 篇$/,`\n${node.count} 篇 · ${percent(share)}`));const density=this.filters?.active?'middle':direction.density;cyNode.style({'background-color':densityColors[density]||densityColors.middle,color:density==='dense'?'#fff':'#294a37','border-color':density==='dense'?'#346653':'#bad1bf'});}});}
  this.footer.textContent=`本次逻辑树包含 ${fmt(this.model.total)} 篇不同的已完成文献 · 当前展开 ${this.visible.nodes.length} 个节点。跨方向文献不重复计入总数；各方向占比不可直接相加。`;
  if(this.filters?.active)this.footer.textContent=`当前筛选 ${fmt(this.model.total)} / ${fmt(this.filters.fullModel.total)} 篇不同文献；筛选不会改写原有归属，清除筛选可恢复全库。`;
  this.views?.render();
 }
 inspect(id){
  if(!this.model.nodes.has(id))return;this.selected=id;
  this.inspectionVersion++;
  super.inspect(id);const node=this.model.nodes.get(id);if(!node)return;
  if(node.kind==='field'){
   const direction=this.data.fields.find(d=>String(d.id)===node.field_id),meta=this.side.querySelector('.library-tree-meta');
   if(meta)meta.textContent=`${direction?.is_status?'归属状态':['','一级方向','二级方向','三级方向'][node.level]||'研究方向'} · ${fmt(node.count)} 篇 · 占本次文献 ${percent(this.model.total?node.count/this.model.total:0)}`;
   if(direction&&!direction.is_status){const density=el('p','corpus-branch-density',this.filters?.active?'当前筛选结果中的归属数量':`${densityNames[direction.density]} · 与同级研究方向比较`);this.side.querySelector('h3').after(density);this.directionBasis(direction);}
  }else if(node.kind==='root'){
   const tip=this.side.querySelector('.library-tree-tip');if(tip)tip.textContent='点击方向逐层展开，查看支持这一方向的文献。三种布局共用同一分类、选中节点与原文依据；搜索可定位全部文献。';
  }else if(node.kind==='paper')for(const heading of this.side.querySelectorAll('h4'))if(heading.textContent==='所属领域')heading.textContent='所属研究方向';
  if(node.kind==='paper'){
    const chain=this.button('以此篇追溯引文',()=>document.dispatchEvent(new CustomEvent('citation-open',{detail:{id:node.paper_id}})),'button primary');
    (this.side.querySelector('.library-tree-paper-actions')||this.side).append(chain);
  }
  this.views?.select(id);
  this.filters?.updateSelection();
 }
 highlight(id){super.highlight(id);this.views?.select(id);}
 focusNode(id){if(this.views&&this.views.mode!=='logic'){this.views.focus(id);return;}super.focusNode(id);}
 resize(){if(this.views&&this.views.mode!=='logic')return;if(!this.canvas?.clientWidth||!this.canvas?.clientHeight)return;super.resize();}
 directionBasis(direction){
  const actions=el('div','ux-toolbar');
  for(const [where,label] of [['review','按此方向写综述'],['trace','深度追查'],['proposals','用于申报书']]){
   actions.append(this.button(label,()=>document.dispatchEvent(new CustomEvent('research-open',
     {detail:{where,directions:[direction.id],question:direction.title}})),'text-button'));
  }
  this.side.append(actions);
  if(this.data.snapshot?.lazy_evidence){this.lazyEvidence('direction',direction.id,(value,target)=>this.renderDirectionBasis(value,target));return;}
  this.renderDirectionBasis(direction,this.side);
 }
 renderDirectionBasis(direction,target){
  const basis=array(direction.basis);if(!basis.length)return;const details=el('details','corpus-direction-basis');details.append(el('summary','',`方向形成依据 · ${fmt(new Set(basis.map(b=>b.paper_id)).size)} 篇文献`));
  for(const source of basis){const part=el('section','corpus-membership-reason');part.append(el('strong','',source.title||source.paper_id||'来源文献'));const paper=this.button('查看这篇文献',()=>this.invoke(this.onPaper,source.paper_id),'text-button');paper.disabled=!source.paper_id;part.append(paper);
   for(const reference of array(source.card_refs)){if(reference.quote)part.append(el('blockquote','',reference.quote));const open=this.button('核对方向依据 · '+(reference.card_id||'知识卡'),()=>this.invoke(this.onEvidence,{...reference,reading_id:reference.reading_id||source.reading_id,paper_id:source.paper_id}),'text-button');open.disabled=!(reference.reading_id||source.reading_id)||typeof this.onEvidence!=='function';part.append(open);}
   for(const reference of array(source.logic_refs)){part.append(el('p','',[reference.path,reference.title,reference.text||reference.summary||reference.overview].filter(Boolean).join(' · ')));const open=this.button('核对方向逻辑依据',()=>this.invoke(this.onEvidence,{reading_id:source.reading_id,card_id:array(reference.card_ids)[0],node_id:array(reference.node_ids)[0],paper_id:source.paper_id}),'text-button');open.disabled=!source.reading_id||typeof this.onEvidence!=='function';part.append(open);}details.append(part);
  }
  const children=target.querySelector('.library-tree-children');if(children)children.before(details);else target.append(details);
 }
 evidence(paper){
  if(this.data.snapshot?.lazy_evidence){this.lazyEvidence('paper',paper.id,(value,target)=>this.renderPaperEvidence(value,target));return;}
  this.renderPaperEvidence(paper,this.side);
 }
 renderPaperEvidence(paper,target){
  if(paper.uncertain_reason)target.append(el('p','corpus-uncertain-reason','归属待核定：'+paper.uncertain_reason));
  const evidence=array(paper.direction_evidence);
  if(!evidence.length){target.append(el('p','library-tree-tip',paper.uncertain_reason?'当前归属待核定，可查阅下面的知识卡依据。':'尚无已发布的方向归属依据；保留为待归纳文献。'));for(const reference of array(paper.uncertain_evidence)){const quote=quoteDetails(reference);if(quote)target.append(quote);const open=this.button('核对待定依据 · '+(reference.card_id||'阅读内容'),()=>this.invoke(this.onEvidence,{...reference,paper_id:paper.id}),'text-button');open.disabled=!reference.reading_id||typeof this.onEvidence!=='function';target.append(open);}return;}
  target.append(el('h4','','方向归属与依据'));const list=el('div','corpus-membership-reasons');
  for(const entry of evidence){const direction=this.data.fields.find(d=>String(d.id)===String(entry.direction_id)),box=el('section','corpus-membership-reason');box.append(el('strong','',direction?.title||'待核定方向'),el('p','',entry.reason||'待补充归属理由'));
   for(const reference of array(entry.card_refs)){const quote=quoteDetails(reference);if(quote)box.append(quote);const label=[reference.card_id?'知识卡 '+reference.card_id:'阅读依据',reference.page?'第 '+reference.page+' 页':''].filter(Boolean).join(' · ');const button=this.button('查看依据 · '+label,()=>this.invoke(this.onEvidence,{...reference,paper_id:paper.id}),'text-button');button.disabled=!reference.reading_id||typeof this.onEvidence!=='function';box.append(button);}
   if(array(entry.logic_refs).length){const logic=el('details','corpus-logic-evidence');logic.append(el('summary','','逻辑树依据'));for(const reference of entry.logic_refs){const part=el('section');part.append(el('strong','',[reference.path,reference.title].filter(Boolean).join(' · ')),el('p','',reference.text||reference.summary||reference.description||reference.overview||''));const open=this.button('打开对应解读',()=>this.invoke(this.onEvidence,{reading_id:paper.reading_id,card_id:array(reference.card_ids)[0],node_id:array(reference.node_ids)[0],paper_id:paper.id}),'text-button');open.disabled=!paper.reading_id||typeof this.onEvidence!=='function';part.append(open);logic.append(part);}box.append(logic);}
   list.append(box);
  }
  target.append(list,el('p','library-tree-tip','研究方向由模型综合归纳，归属理由可追溯到保存的阅读版本；可通过原文进一步核对。'));
 }
 requestEvidence(kind,id,snapshotID){
  const key=JSON.stringify([snapshotID,kind,String(id)]),cached=this.evidenceCache.get(key);if(cached){this.evidenceCache.delete(key);this.evidenceCache.set(key,cached);return Promise.resolve(cached);}
  const pending=this.evidenceRequests.get(key);if(pending)return pending.promise;
  const controller=new AbortController(),epoch=this.evidenceEpoch;
  const timeout=setTimeout(()=>controller.abort(),25000);
  const promise=readerAPI('/knowledge/corpus-tree/evidence?'+new URLSearchParams({snapshot_id:snapshotID,[kind+'_id']:id}),{signal:controller.signal}).then(result=>{
   const value=result?.[kind];if(result?.snapshot_id!==snapshotID||String(value?.id)!==String(id))throw Error('返回依据的版本或对象不匹配，请重试。');
   const expected=kind==='paper'?this.model.papers.get(String(id)):null;
   if(kind==='paper'&&(!Array.isArray(value.direction_evidence)||(expected&&value.reading_id!==expected.reading_id)))throw Error('返回依据与保存的阅读版本不匹配，请重试。');
   if(kind==='direction'&&!Array.isArray(value.basis))throw Error('返回方向依据不完整，请重试。');
   if(epoch===this.evidenceEpoch&&this.data.snapshot?.id===snapshotID){this.evidenceCache.set(key,value);while(this.evidenceCache.size>80)this.evidenceCache.delete(this.evidenceCache.keys().next().value);}
   return value;
  }).finally(()=>{clearTimeout(timeout);if(this.evidenceRequests.get(key)?.promise===promise)this.evidenceRequests.delete(key);});
  this.evidenceRequests.set(key,{promise,controller});return promise;
 }
 lazyEvidence(kind,id,render){
  const snapshotID=this.data.snapshot?.id,inspection=this.inspectionVersion,epoch=this.evidenceEpoch,slot=el('div','corpus-lazy-evidence');slot.setAttribute('aria-live','polite');
  const children=this.side.querySelector('.library-tree-children');if(children)children.before(slot);else this.side.append(slot);
  const current=()=>this.root&&slot.isConnected&&this.side.contains(slot)&&this.inspectionVersion===inspection&&this.evidenceEpoch===epoch&&this.data.snapshot?.id===snapshotID;
  const load=async()=>{if(!current())return;slot.dataset.state='loading';slot.replaceChildren(el('p','library-tree-tip',kind==='paper'?'正在读取这篇文献的完整归属与原文依据…':'正在读取这一研究方向的完整形成依据…'));
   try{const value=await this.requestEvidence(kind,id,snapshotID);if(!current())return;slot.replaceChildren();render(value,slot);slot.dataset.state='ready';}
   catch(error){if(!current())return;slot.dataset.state='error';const retry=this.button('重试读取依据',()=>load(),'text-button');slot.replaceChildren(el('p','corpus-error','依据读取失败：'+(error.message||String(error))),retry);}
  };load();
 }
 focusDirection(directionId){let node=[...this.model.nodes.values()].find(n=>n.field_id===String(directionId));if(!node&&this.filters){this.filters.clear();node=[...this.model.nodes.values()].find(n=>n.field_id===String(directionId));}if(!node)return;const path=treePath(this.model,node.id);for(const id of path.slice(0,-1))this.expanded.add(id);this.selected=node.id;this.render(false);this.inspect(node.id);this.focusNode(node.id);}
 destroy(){this.filters?.destroy();this.filters=null;this.views?.destroy();this.views=null;this.inspectionVersion=(this.inspectionVersion||0)+1;this.evidenceEpoch=(this.evidenceEpoch||0)+1;for(const request of this.evidenceRequests?.values()||[])request.controller.abort();this.evidenceRequests?.clear();this.evidenceCache?.clear();super.destroy();}
}

export class CorpusTree{
 constructor({onPaper=()=>{},onRead=()=>{},onEvidence=null}={}){
  this.tree=new DirectionTree({onPaper,onRead,onEvidence});this.sequence=0;this.snapshotID=null;this.level=1;this.order='desc';
  this.root=el('section','corpus-overview');this.root.setAttribute('aria-label','研究方向总览');
  const header=el('div','corpus-overview-heading'),intro=el('div');intro.append(el('h2','','研究方向总览'));
  const actions=el('div','inline-actions');this.refresh=el('button','button secondary','刷新状态');this.refresh.onclick=()=>this.load();this.build=el('button','button primary','生成研究方向总览');this.build.disabled=true;this.build.onclick=()=>this.start();actions.append(this.refresh,this.build);header.append(intro,actions);
  this.status=el('p','corpus-status');this.status.setAttribute('role','status');this.status.setAttribute('aria-live','polite');this.progress=el('div','corpus-job-progress');this.progress.hidden=true;
  this.meta=el('p','corpus-meta');this.exclusions=el('details','corpus-exclusions');this.exclusions.hidden=true;this.coverage=el('div','corpus-coverage');this.ranking=el('section','corpus-ranking');this.graph=el('section','corpus-graph');this.empty=el('div','corpus-empty');
  this.root.append(header,this.status,this.progress,this.meta,this.exclusions,this.coverage,this.graph,this.ranking,this.empty);
  this.visibilityChanged=()=>{
   if(!this.visible()){
    clearTimeout(this.pollTimer);
    this.readController?.abort();
   }else{
    if(this.pendingRender){this.pendingRender=false;this.render();}
    requestAnimationFrame(()=>this.tree.resize());
    this.schedule();
   }
  };
  document.addEventListener('visibilitychange',this.visibilityChanged);
 }
 visible(){return !document.hidden&&!this.root.closest('[hidden]')&&this.root.isConnected;}
 watchPane(){
  const pane=this.root.closest('.view');
  if(!pane||this.visibilityObserver)return;
  this.visibilityObserver=new MutationObserver(this.visibilityChanged);
  this.visibilityObserver.observe(pane,{attributeFilter:['hidden']});
 }
 async load(){
  this.watchPane();
  if(this.busy||this.destroyed)return;
  clearTimeout(this.pollTimer);
  this.readController?.abort();
  const controller=this.readController=new AbortController();
  const sequence=++this.sequence,timeout=setTimeout(()=>controller.abort(),30000);
  this.refresh.disabled=true;
  if(!this.data)this.status.textContent='正在读取已完成文献的研究方向…';
  try{
   const data=await readerAPI('/knowledge/corpus-tree?summary=true',{signal:controller.signal});
   if(sequence!==this.sequence)return;
   if(this.pendingBuildRequest&&data.job&&data.revision>this.pendingBuildRevision)this.pendingBuildRequest=null;
   this.data=data;
   if(this.visible())this.render();else this.pendingRender=true;
  }catch(error){
   if(sequence!==this.sequence)return;
   if(!this.visible()){this.retryVisible=true;return;}
   const reason=error.name==='AbortError'?'请求超时，请点击刷新状态。':error.message||String(error);
   this.status.textContent='研究方向暂未能读取：'+reason;
   this.status.classList.add('is-error');
  }finally{
   clearTimeout(timeout);
   if(sequence===this.sequence){this.readController=null;this.refresh.disabled=false;this.schedule();}
  }
 }
 schedule(){
  clearTimeout(this.pollTimer);
  if(!this.visible()||this.busy||this.readController)return;
  if(this.retryVisible||activeStatuses.has(this.data?.job?.status)){
   this.pollTimer=setTimeout(()=>{this.retryVisible=false;this.load();},this.retryVisible?100:2500);
  }
 }
 async start(){
  if(this.busy||this.build.disabled)return;
  const request_id=this.pendingBuildRequest||globalThis.crypto?.randomUUID?.()||'corpus-'+Date.now()+'-'+Math.random().toString(36).slice(2);
  this.pendingBuildRequest=request_id;
  this.pendingBuildRevision=this.data?.revision??0;
  this.status.textContent='正在创建研究方向归纳任务…';
  await this.updateJob('build',{request_id,expected_revision:this.pendingBuildRevision});
 }
 isActive(){return !!this.data?.job&&!terminalStatuses.has(this.data.job.status);}
 async control(action){
  const job=this.data?.job;
  if(!job||this.busy)return;
  await this.updateJob(encodeURIComponent(job.id)+'/control',{action,expected_revision:job.revision});
 }
 async updateJob(path,body){
  const sequence=++this.sequence;
  this.busy=true;this.refresh.disabled=true;this.build.disabled=true;
  this.readController?.abort();this.readController=null;clearTimeout(this.pollTimer);
  const buttons=[...this.progress.querySelectorAll('button')];
  buttons.forEach(b=>b.disabled=true);
  const controller=new AbortController(),timeout=setTimeout(()=>controller.abort(),45000);
  let reload=false;
  try{
   const data=await readerAPI('/knowledge/corpus-tree/'+path+'?summary=true',{method:'POST',body,signal:controller.signal});
   if(sequence!==this.sequence)return;
   this.data=data;this.pendingBuildRequest=null;
   if(this.visible())this.render();else this.pendingRender=true;
  }catch(error){
   if(sequence!==this.sequence)return;
   const message=error.message||String(error);
   reload=error.name==='AbortError'||/STALE_CORPUS|CORPUS_TREE_BUILD_ACTIVE|CORPUS_TREE_NOT_CURRENT/.test(message);
   this.status.textContent=reload?'正在重新核对最新任务状态…':(path==='build'?'归纳任务未能启动：':'任务状态未能更新：')+message;
   this.status.classList.add('is-error');
  }finally{
   clearTimeout(timeout);
   if(sequence===this.sequence){
    this.busy=false;this.refresh.disabled=false;this.build.disabled=this.isActive()||this.data?.coverage?.eligible===0;
    buttons.forEach(b=>b.disabled=false);
    if(reload)await this.load();else this.schedule();
   }
  }
 }
 render(){
  const {snapshot,job}=this.data;this.status.classList.remove('is-error');this.build.textContent=snapshot?'更新研究方向总览':'生成研究方向总览';this.build.disabled=this.isActive()||this.data.coverage?.eligible===0;
  const current=Number(this.data.coverage?.eligible??snapshot?.coverage?.eligible??0),active=this.isActive();this.progress.replaceChildren();this.progress.hidden=!job||job.status==='completed';
  if(job){
   const label=stageNames[job.status]||stageNames[job.stage]||'正在归纳',completed=Number(job.outline_cursor||job.completed||0),total=Number(job.total||current);this.progress.append(el('strong','',`${label} · ${fmt(completed)} / ${fmt(total)} 篇`));
   const bar=el('progress');bar.max=Math.max(total,1);bar.value=Math.min(completed,total);bar.setAttribute('aria-label','研究方向归纳进度');this.progress.append(bar,el('span','corpus-job-model','模型：'+modelName(job.model)));
   if(active||job.status==='failed'){const controls=el('div','inline-actions');const resume=['paused','failed'].includes(job.status),pause=el('button','text-button',job.status==='failed'?'重试本次归纳':resume?'继续归纳':'暂停归纳');pause.onclick=()=>this.control(resume?'resume':'pause');const cancel=el('button','text-button','取消本次归纳');cancel.onclick=()=>this.control('cancel');controls.append(pause,cancel);this.progress.append(controls);}
   if(job.error)this.progress.append(el('p','corpus-error',typeof job.error==='string'?job.error:job.error.message||job.error.code||'归纳任务发生错误'));
  }
  if(!snapshot){if(this.snapshotID){this.tree.destroy();this.snapshotID=null;this.normalized=null;}this.status.textContent=active?'归纳任务正在推进；完成后显示经过逐篇核对的研究方向逻辑树。':'尚未生成研究方向总览。点击生成后，模型会综合全部已完成文献的知识卡和逻辑树。';this.meta.textContent=`当前可归纳 ${fmt(current)} 篇已完成文献。按当前已完成的阅读版本统计。`;this.coverage.replaceChildren();this.ranking.replaceChildren();this.graph.hidden=true;this.exclusions.hidden=true;this.empty.hidden=false;this.empty.textContent='打开页面只读取状态。生成或更新需要点击上方按钮，已有的文献处理结果不会被改写。';return;}
  const identity=snapshot.id||snapshot.corpus_hash||snapshot.created_at;
  const data=identity&&identity===this.snapshotID?this.normalized:corpusTreeData(snapshot);
  const snapshotTotal=Number(snapshot.coverage?.eligible??data.papers.length),classified=data.counts.classified;
  this.status.textContent=active?'更新期间显示上一次完成的地图。':`本次地图覆盖 ${fmt(data.papers.length)} / ${fmt(snapshotTotal)} 篇，当前文献库可归纳 ${fmt(current)} 篇。`;
  const date=new Date(snapshot.created_at),time=Number.isNaN(+date)?'未记录':date.toLocaleString('zh-CN'),changed=snapshot.stale?` 检测到文献或阅读版本变化（新增/更新 ${fmt(snapshot.new_or_changed_papers)}，移除/失效 ${fmt(snapshot.removed_or_changed_papers)}），请点击更新以重新核对。`:current!==snapshotTotal?` 当前已有 ${fmt(current)} 篇可归纳文献，请更新以核对最新范围。`:'';this.meta.textContent=`生成于 ${time} · 模型：${modelName(snapshot.model)} · 范围：全部已完成文献，与 PDF 或整理标签筛选无关。${changed}`;
  const excluded=array(snapshot.excluded);this.exclusions.hidden=!excluded.length;this.exclusions.replaceChildren();if(excluded.length){this.exclusions.append(el('summary','',`另有 ${fmt(excluded.length)} 条已完成记录未通过本次语料核验，未计入树图`));const list=el('ul');for(const record of excluded)list.append(el('li','',[record.title||record.paper_id||record.reading_id,record.reason||'需要核对阅读版本'].filter(Boolean).join(' · ')));this.exclusions.append(list);}
  this.coverage.replaceChildren();for(const [label,value,note]of [['本次文献',data.papers.length,`冻结范围 ${fmt(snapshotTotal)} 篇`],['已归入方向',classified,'按论文身份去重'],['归属待核定',data.counts.uncertain,'证据或方向边界待核对'],['待归纳',data.counts.unclassified,'保留文献，不强行归类']]){const box=el('div','corpus-metric');box.append(el('span','',label),el('strong','',fmt(value)),el('small','',note));this.coverage.append(box);}
  this.normalized=data;this.empty.hidden=true;this.graph.hidden=false;
  if(!this.tree.root||identity!==this.snapshotID){
   this.tree.mount(this.graph,data);this.snapshotID=identity;this.renderRanking();
  }else this.tree.resize();
 }
 renderRanking(){
  if(!this.normalized)return;const focusedLabel=document.activeElement?.closest?.('.corpus-ranking')?document.activeElement.getAttribute('aria-label'):null;this.ranking.replaceChildren();const heading=el('div','corpus-ranking-heading');heading.append(el('h3','','本库研究方向分布'));const controls=el('div','corpus-ranking-controls');
  const select=el('select');select.setAttribute('aria-label','比较研究方向层级');for(const [level,label]of Array.from({length:Math.max(3,...this.normalized.directions.map(d=>d.level))},(_,i)=>[i+1,['一级方向','二级方向','三级方向','四级方向','五级方向','六级方向'][i]||`第 ${i+1} 级方向`])){const option=el('option','',label);option.value=level;select.append(option);}select.value=this.level;select.onchange=()=>{this.level=Number(select.value);this.renderRanking();};const order=el('select');order.setAttribute('aria-label','方向数量排序');for(const [value,label]of [['desc','数量：多 → 少'],['asc','数量：少 → 多']]){const option=el('option','',label);option.value=value;order.append(option);}order.value=this.order;order.onchange=()=>{this.order=order.value;this.renderRanking();};controls.append(select,order);heading.append(controls);this.ranking.append(heading,el('p','help','“较多 / 较少”仅比较当前文献库同一级方向的文献数量，不表示整个研究领域的热度或空白。同一篇文献可属于多个方向。'));
  const directions=this.normalized.directions.filter(d=>d.level===this.level).sort((a,b)=>(this.order==='asc'?a.count-b.count:b.count-a.count)||a.title.localeCompare(b.title,'zh-CN')),max=Math.max(1,...directions.map(d=>d.count)),list=el('div','corpus-ranking-list');
  for(const direction of directions){const row=el('button','corpus-rank-row');row.type='button';row.dataset.density=direction.density;const heading=el('span','corpus-rank-title',direction.title),measure=el('span','corpus-rank-measure',`${fmt(direction.count)} 篇 · ${percent(direction.share)}`),track=el('span','corpus-rank-track'),bar=el('span');bar.style.width=(100*direction.count/max)+'%';track.append(bar);row.append(heading,el('span','corpus-rank-density',densityNames[direction.density]),track,measure);row.onclick=()=>{this.tree.focusDirection(direction.id);this.graph.scrollIntoView({behavior:'smooth',block:'start'});};list.append(row);}
  if(!directions.length)list.append(el('p','help','本次归纳尚未形成这一层级的研究方向。'));this.ranking.append(list);if(focusedLabel==='比较研究方向层级')select.focus();else if(focusedLabel==='方向数量排序')order.focus();
 }
 destroy(){
  ++this.sequence;this.destroyed=true;clearTimeout(this.pollTimer);this.readController?.abort();
  document.removeEventListener('visibilitychange',this.visibilityChanged);this.visibilityObserver?.disconnect();
  this.tree.destroy();this.snapshotID=null;
 }
}
