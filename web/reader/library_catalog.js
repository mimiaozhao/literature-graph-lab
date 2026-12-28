import {readerAPI} from './api.js';
import {collect,compare as comparePDFs,basket} from './reading_tools.js?v=20261218';
import {go} from './research_tools.js?v=20261218';
import {el,action,notice,remember,recalled} from './ui.js';
import {batchDisplayName} from './library_labels.js?v=20261024-batch-labels';
import {ClassificationEditor,TagManager} from './library_tag_editor.js?v=20261028-organize4';

const baseFilters=()=>({q:'',topic:'',tag:'',state:'',fulltext:'all',processed:'',starred:false,recent_days:null,facets:{},label_status:'all',batch:'',year_from:null,year_to:null,sort:'recent'});
const sourceNames={user:'我的项目',zotero:'Zotero 目录',review:'综述选文',novelty:'查新材料'};
const stateNames={unread:'未读',reading:'在读',read:'已读'};
const select=(label,options)=>{const node=el('select');node.setAttribute('aria-label',label);for(const [value,title] of options){const opt=el('option','',title);opt.value=value;node.append(opt);}return node;};
const field=(label,type='text')=>{const node=el('input');node.type=type;node.setAttribute('aria-label',label);node.placeholder=label;return node;};
const button=(label,fn,style='button secondary')=>{const node=el('button',style,label);node.type='button';node.onclick=()=>action(node,fn);return node;};

export class LibraryCatalog{
 constructor({root,selected,onOpen,onRead,onCompare,onNetwork,onNewTopic,onData,onMap,onEvidence,onReview}){
  Object.assign(this,{root,selected,onOpen,onRead,onCompare,onNetwork,onNewTopic,onData,onMap,onEvidence,onReview});
  this.selectionRows=new Map();
  this.filters={...baseFilters(),fulltext:'available',...recalled('library-filters-v2',{})};this.rows=[];this.token=0;this.directoryOpen=new Map();this.activeView=recalled('library-active-view-v2',null);this.viewDirty=recalled('library-view-dirty-v2',false);
  const heading=el('div','page-heading');const text=el('div');text.append(el('h1','','文献库'));
  this.actions=el('div','catalogue-actions');
  this.actions.append(button('研究地图 ↗',onMap));
  this.actions.append(button('研究记录',()=>go('contexts')),button('证据清单',basket));
  heading.append(text,this.actions);root.append(heading);
  this.toolbar=el('section','page-card catalogue-toolbar');this.q=field('检索标题、作者、DOI、标签或笔记','search');this.q.value=this.filters.q;
  this.pdf=select('正文范围',[['all','全部记录'],['available','有可用 PDF'],['missing','无可用 PDF']]);
  this.state=select('阅读状态',[['','全部阅读状态'],['unread','未读'],['reading','在读'],['read','已读']]);
  this.processed=select('解读状态',[['','全部解读状态'],['ready','已有解读'],['missing','尚无解读']]);
  this.sort=select('排列顺序',[['recent','最近入库 / 下载'],['year_desc','发表年份：新 → 旧'],['title','标题排序']]);
  this.q.title='可直接粘贴 DOI 链接。空格分隔的词需全部匹配，用双引号查找连续短语。';
  const controls=el('div','catalogue-search');controls.append(this.q,button('查找',()=>this.change({q:this.q.value}),'button primary'),this.pdf,this.state,this.processed,this.sort,button('刷新',()=>this.change({q:this.q.value},true)));
  this.q.onkeydown=e=>{if(e.key==='Enter'&&!e.isComposing&&e.keyCode!==229){e.preventDefault();action(null,()=>this.change({q:this.q.value}));}};
  const clearSearch=e=>{if(!e.isComposing&&!this.q.value&&this.filters.q)action(null,()=>this.change({q:''}));};
  this.q.addEventListener('input',clearSearch);this.q.addEventListener('search',clearSearch);
  for(const [node,key] of [[this.pdf,'fulltext'],[this.state,'state'],[this.processed,'processed'],[this.sort,'sort']])node.onchange=()=>action(node,()=>this.change({[key]:node.value}));
  this.facets=el('div','catalogue-facets');this.extra=el('details','catalogue-extra');this.extra.append(el('summary','','更多筛选：材料、载荷、来源与年份'));this.extraFields=el('div','catalogue-extra-fields');this.extra.append(this.extraFields);
  this.chips=el('div','catalogue-active-filters');this.chips.setAttribute('aria-label','当前筛选条件');this.summary=el('p','help');this.summary.setAttribute('aria-live','polite');
  this.advanced=el('details','catalogue-advanced');
  this.advanced.open=window.innerWidth>650;
  window.matchMedia('(max-width:650px)').addEventListener('change',e=>{this.advanced.open=!e.matches;});
  this.advanced.append(el('summary','','分类与更多筛选'),this.facets,this.extra);
  this.toolbar.append(controls,this.advanced,this.chips,this.summary);root.append(this.toolbar);
  this.saveBox=el('div','catalogue-save-view');this.viewName=field('筛选视图名称');this.saveBox.append(this.viewName,button('保存为新视图',()=>this.saveView()),this.updateView=button('更新当前视图',()=>this.saveView(this.activeView)));this.updateView.hidden=true;root.append(this.saveBox);
  const layout=this.layout=el('div','library-layout library-workbench');this.sidebar=el('aside','catalogue-sidebar');this.sidebar.setAttribute('aria-label','项目目录与保存筛选');this.main=el('section','page-card catalogue-main');this.detail=el('aside','page-card library-detail catalogue-detail');this.detail.append(el('p','help','选择论文，查看分类依据、阅读状态和笔记。'));
  this.bulk=el('div','catalogue-bulk');this.list=el('div','catalogue-results');this.list.setAttribute('aria-label','当前筛选文献');this.more=button('加载更多文献',()=>this.load(true));this.more.hidden=true;this.main.append(this.bulk,this.list,this.more);layout.append(this.sidebar,this.main,this.detail);root.append(layout);
  this.detail.hidden=true;
  this.mobileDirectory=button('目录与保存的筛选',()=>{
   const active=this.layout.classList.toggle('show-directories');
   this.mobileDirectory.setAttribute('aria-expanded',String(active));
  },'button secondary catalogue-mobile-directory');
  this.mobileDirectory.setAttribute('aria-expanded','false');
  this.layout.prepend(this.mobileDirectory);
  this.actions.prepend(button('保存筛选',()=>{
   this.saveBox.hidden=!this.saveBox.hidden;
   if(!this.saveBox.hidden)this.viewName.focus();
  },'text-button'));
  this.saveBox.hidden=true;
  this.topicForm=el('section','page-card');this.topicForm.hidden=true;root.append(this.topicForm);this.panel=el('section','page-card library-analysis');this.panel.hidden=true;root.append(this.panel);
  this.manager=new TagManager(root,()=>this.data,()=>this.refreshAfterEdit());this.renderBulk();
 }
 async init(){
  if(this.data && Date.now()-this.loadedAt<15000)return;
  await this.load();
 }
 async change(patch,refresh=false){
  const next={...this.filters,q:this.q.value,...patch};
  if(!refresh||next.q!==this.filters.q)this.viewDirty=!!this.activeView;
  this.filters=next;
  if(Object.hasOwn(patch,'topic'))this.closeDirectory();
  if(Object.hasOwn(patch,'q'))this.q.value=patch.q;
  return this.load(false,refresh);
 }
 async preset(filters,id=null){
  this.closeDirectory();
  this.filters={...baseFilters(),...structuredClone(filters)};this.activeView=id;this.viewDirty=false;
  this.q.value=this.filters.q;
  return this.load();
 }
 closeDirectory(){
  this.layout.classList.remove('show-directories');
  this.mobileDirectory.setAttribute('aria-expanded','false');
 }
 async load(more=false,refresh=false){
  if(more&&this.q.value!==this.filters.q)return this.change({q:this.q.value});
  const token=++this.token, draft=this.q.value;
  this.controller?.abort(); this.controller=new AbortController();
  this.summary.textContent=more?'正在加载下一页…':'正在读取文献与分类…';
  this.root.setAttribute('aria-busy','true');this.more.hidden=true;
  const preview=setTimeout(async()=>{
   const f=this.filters;
   if(this.data||more||token!==this.token||f.topic||f.batch||f.state||f.starred||f.tag||f.year_from||f.year_to||
      f.processed||f.recent_days||f.label_status!=='all'||f.sort!=='recent'||Object.values(f.facets).some(a=>a.length))return;
   try{
    const params=new URLSearchParams({q:f.q,fulltext:f.fulltext,limit:16,compact:true,first_page:true});
    const result=await readerAPI('/papers?'+params,{signal:this.controller.signal});
    if(this.data||token!==this.token||!this.root.hasAttribute('aria-busy')||!result.papers?.length)return;
    const first=el('div','ux-preview');
    first.append(el('p','ux-muted','首批题录已就绪，可直接打开。完整筛选与分类核对后自动更新。'));
    for(const row of result.papers){
     const entry=el('article','ux-item');
     const read=()=>row.latest_reading_id||row.processable?this.onRead({...row,reading_id:row.latest_reading_id}):this.onOpen(row.id);
     entry.append(button(row.title||row.id,read,'library-title'),el('small','ux-muted',[row.year,row.doi].filter(Boolean).join(' · ')));
     first.append(entry);
    }
    this.list.replaceChildren(first);
   }catch{/* The primary catalogue request supplies actionable errors and remains authoritative. */}
  },180);
  if(!this.data)this.list.replaceChildren();
  const waiting=setTimeout(()=>{
   if(token===this.token&&!more)this.summary.textContent='正在核对本地 PDF 与已有解读标签，首次加载需要一些时间。';
  },2500);
  try{
   const data=await readerAPI('/library/catalog/query',{method:'POST',signal:this.controller.signal,
    body:{filters:this.filters,offset:more?this.data.next_offset:0,limit:30,refresh}});
   if(token!==this.token)return;
   this.data=data;this.filters=data.filters;this.loadedAt=Date.now();
   this.rows=more?[...new Map([...this.rows,...data.papers].map(p=>[p.id,p])).values()]:data.papers;
   for(const paper of data.papers)if(this.selected.has(paper.id))this.selectionRows.set(paper.id,paper);
   if(this.activeView&&!data.views.some(v=>v.id===this.activeView))this.activeView=null;
   remember('library-filters-v2',this.filters);remember('library-active-view-v2',this.activeView);
   remember('library-view-dirty-v2',this.viewDirty);this.onData(data);
   if(more){this.renderBulk();this.renderList();this.renderSummary();}
   else this.render(this.q.value!==draft || draft!==this.filters.q);
  }catch(error){
   if(token!==this.token)return;
   if(this.data){
    this.filters=this.data.filters;this.activeView=recalled('library-active-view-v2',null);
    this.viewDirty=recalled('library-view-dirty-v2',false);this.render(true);
   }
   this.summary.replaceChildren(el('span','',more?'下一页读取失败，已保留列表。':'筛选未成功，'+error.message),
     button('清空条件',()=>this.preset({}),'text-button'));
   if(!this.data)this.summary.append(button('重试',()=>this.load(),'text-button'));
   throw error;
  }finally{clearTimeout(waiting);clearTimeout(preview);if(token===this.token)this.root.removeAttribute('aria-busy');}
 }
 async refreshAfterEdit(){await this.load();if(this.currentPaper&&!this.detail.hidden)await this.onOpen(this.currentPaper);}
 async saveView(id=null){if(!this.data)throw Error('文献列表正在加载，请稍后保存。');const proposed=this.viewName.value.trim();if(this.data.views.some(v=>v.id!==id&&v.title.trim().toLocaleLowerCase()===proposed.toLocaleLowerCase()))throw Error('已有同名视图，请更新当前视图或使用新名称。');if(!this.viewName.value.trim())throw Error('请填写筛选视图名称。');const r=await readerAPI('/library/catalog/views',{method:'POST',body:{title:this.viewName.value.trim(),filters:this.filters,view_id:id||null,expected_revision:this.data.revision}});this.activeView=r.view_id;this.viewDirty=false;await this.load();notice('筛选规则已保存；新加入的匹配文献会自动进入此视图。');}
 async batch(actionName,options={}){if(!this.selected.size||this.selected.size>100)throw Error('请选取 1–100 篇文献。');await readerAPI('/library/catalog/batch',{method:'POST',body:{paper_ids:[...this.selected],action:actionName,expected_revision:this.data.revision,...options}});await this.refreshAfterEdit();notice('已更新所选文献的个人整理。');}
 render(keepDraft=false){if(!keepDraft)this.q.value=this.filters.q;for(const [node,key] of [[this.pdf,'fulltext'],[this.state,'state'],[this.processed,'processed'],[this.sort,'sort']])node.value=this.filters[key];
  this.renderFacets();this.renderSidebar();this.renderChips();this.renderBulk();this.renderList();this.updateView.hidden=!this.activeView;
  const view=this.data.views.find(v=>v.id===this.activeView);
  if(view&&this.lastView!==view.id)this.viewName.value=view.title;
  if(!view&&this.lastView)this.viewName.value='';
  this.lastView=view?.id;
  if(this.viewDirty)this.saveBox.hidden=false;
  this.renderSummary();
 }
 renderSummary(){
  this.summary.textContent=`匹配 ${this.data.total} 篇 · 已有解读 ${this.data.counts.reading_ready||0} 篇 · 全库 ${this.data.overall_counts.total} 篇`+(this.activeView&&this.viewDirty?' · 视图有未保存的修改':'');
  this.summary.title=this.data.scope_note||'';
 }
 renderFacets(){this.facets.replaceChildren();this.extraFields.replaceChildren();
  for(const facet of this.data.facets){const chosen=this.filters.facets[facet.id]||[],box=el('details','catalogue-facet');box.open=chosen.length>0;
   box.append(el('summary','',facet.label+(chosen.length?' · 已选 '+chosen.length:'')));const options=el('div','catalogue-facet-options');
   const terms=this.data.terms.filter(t=>t.facet===facet.id).sort((a,b)=>Number(chosen.includes(b.id))-Number(chosen.includes(a.id))||b.count-a.count||a.label.localeCompare(b.label,'zh-CN'));
   for(const term of terms){const label=el('label'),check=field(facet.label+'：'+term.label,'checkbox');check.checked=chosen.includes(term.id);check.onchange=()=>action(check,()=>{const current=this.filters.facets[facet.id]||[],values=check.checked?[...current,term.id]:current.filter(k=>k!==term.id);return this.change({facets:{...this.filters.facets,[facet.id]:values}});});label.append(check,el('span','',term.label),el('small','',String(term.count)));options.append(label);}box.append(options);(['material','loading'].includes(facet.id)?this.extraFields:this.facets).append(box);
  }
  const status=select('分类来源',[['all','全部分类来源'],['confirmed','人工确认 / 人工标签'],['imported','导入标签'],['suggested','解读建议待确认']]);status.value=this.filters.label_status;status.onchange=()=>action(status,()=>this.change({label_status:status.value}));
  const batch=select('入库批次',[['','全部入库批次'],...this.data.batches.map(b=>[b.id,batchDisplayName(b)])]);batch.value=this.filters.batch;batch.onchange=()=>action(batch,()=>this.change({batch:batch.value}));
  const tag=field('原始或个人标签（精确）');tag.value=this.filters.tag;const from=field('起始年份','number'),to=field('结束年份','number');from.value=this.filters.year_from||'';to.value=this.filters.year_to||'';
  this.extraFields.append(status,batch,tag,from,to,button('应用更多筛选',()=>this.change({tag:tag.value,year_from:from.value?Number(from.value):null,year_to:to.value?Number(to.value):null})));
 }
 renderSidebar(){const root=this.sidebar;root.replaceChildren(el('h2','','我的文献'));
  for(const [label,filters] of [['全部文献',{}],['有可用 PDF',{fulltext:'available'}],['未读',{state:'unread'}],['收藏',{starred:true}],['待确认分类',{label_status:'suggested'}],['尚未归档',{topic:'unfiled'}],['近 30 天入库 / 下载',{recent_days:30}]]){const nav=button(label,()=>this.preset(filters),'catalogue-nav-item');const desired={...baseFilters(),...filters};nav.classList.toggle('active',!this.activeView&&Object.entries(desired).every(([key,v])=>key==='facets'?Object.values(this.filters.facets).every(ids=>!ids.length):this.filters[key]===v));root.append(nav);}
  root.append(el('h3','','保存的筛选'));if(!this.data.views.length)root.append(el('p','help','把常用组合保存为视图。'));
  for(const view of this.data.views){const row=el('div','catalogue-saved-view');const open=button(view.title,()=>this.preset(view.filters,view.id),'catalogue-nav-item');open.classList.toggle('active',this.activeView===view.id);const del=button('×',async()=>{if(!window.confirm('删除这个筛选视图？文献和分类不会被删除。'))return;await readerAPI('/library/catalog/views/'+encodeURIComponent(view.id)+'?expected_revision='+this.data.revision,{method:'DELETE'});if(this.activeView===view.id)this.activeView=null;await this.load();},'text-button');del.setAttribute('aria-label','删除视图 '+view.title);row.append(open,del);root.append(row);}
  root.append(el('h3','','项目目录'),el('p','help','数字为当前筛选下的去重篇数。'),button('新建项目目录',()=>this.onNewTopic(null),'text-button'));
  const chosenTopic=this.data.topics.find(t=>t.id===this.filters.topic&&t.origin==='user');if(chosenTopic)root.append(button('编辑当前项目目录',()=>this.onNewTopic(chosenTopic),'text-button'));
  const topics=this.data.topics;
  const renderNode=(topic,seen=new Set(),allowed=null)=>{const node=el('div','catalogue-directory');if(seen.has(topic.id))return node;const children=topics.filter(t=>t.parent_id===topic.id&&t.origin===topic.origin&&(!allowed||allowed.has(t.id)));const open=button(topic.title+'  '+topic.count,()=>this.change({topic:topic.id}),'catalogue-nav-item');open.title=topic.title;open.classList.toggle('active',this.filters.topic===topic.id);
   open.replaceChildren(el('span','catalogue-directory-name',topic.title),el('small','',String(topic.count)));const line=el('div','catalogue-directory-line');if(children.length){const childrenBox=el('div','catalogue-directory-children');let cursor=topics.find(t=>t.id===this.filters.topic),selectedPath=false;const pathSeen=new Set();while(cursor&&!pathSeen.has(cursor.id)){if(cursor.id===topic.id)selectedPath=true;pathSeen.add(cursor.id);cursor=topics.find(t=>t.id===cursor.parent_id);}childrenBox.hidden=!(this.directoryQuery||this.directoryOpen.get(topic.id)||selectedPath);const toggle=button(childrenBox.hidden?'▸':'▾',async()=>{childrenBox.hidden=!childrenBox.hidden;this.directoryOpen.set(topic.id,!childrenBox.hidden);toggle.textContent=childrenBox.hidden?'▸':'▾';},'catalogue-tree-toggle');toggle.setAttribute('aria-label','展开或收起 '+topic.title);line.append(toggle,open);children.forEach(t=>childrenBox.append(renderNode(t,new Set([...seen,topic.id]),allowed)));node.append(line,childrenBox);}else{line.append(el('span','catalogue-tree-spacer'),open);node.append(line);}return node;};
  const directoryQuery=field('查找项目目录','search');directoryQuery.value=this.directoryQuery||'';const directoryList=el('div');root.append(directoryQuery,directoryList);
  const drawDirectories=()=>{directoryList.replaceChildren();const q=directoryQuery.value.trim().toLocaleLowerCase(),included=new Set();
   for(const t of topics)if(!q||t.title.toLocaleLowerCase().includes(q)){let current=t;while(current&&!included.has(current.id)){included.add(current.id);current=topics.find(parent=>parent.id===current.parent_id);}}
   for(const [origin,label] of Object.entries(sourceNames)){const group=topics.filter(t=>t.origin===origin&&included.has(t.id));if(!group.length)continue;const ids=new Set(group.map(t=>t.id)),section=el('details','catalogue-directory-group');section.open=!!q||origin==='user'||origin==='zotero'||group.some(t=>t.id===this.filters.topic);section.append(el('summary','',label+' · '+group.length));group.filter(t=>!t.parent_id||!ids.has(t.parent_id)).forEach(t=>section.append(renderNode(t,new Set(),included)));directoryList.append(section);}
   if(!directoryList.childNodes.length)directoryList.append(el('p','help','没有匹配的目录。'));
  };directoryQuery.oninput=()=>{this.directoryQuery=directoryQuery.value;drawDirectories();};drawDirectories();
  root.append(button('管理标签与同义词',()=>this.manager.open(),'text-button'));
 }
 renderChips(){this.chips.replaceChildren();const chip=(text,patch)=>this.chips.append(button(text+' ×',()=>this.change(patch),'catalogue-chip'));
  for(const [facet,ids] of Object.entries(this.filters.facets))for(const key of ids){const term=this.data.terms.find(t=>t.id===key);chip((this.data.facets.find(f=>f.id===facet)?.label||facet)+'：'+(term?.label||key),{facets:{...this.filters.facets,[facet]:ids.filter(i=>i!==key)}});}
  const names={q:'检索',topic:'目录',tag:'标签',state:'阅读',fulltext:'正文',processed:'解读',label_status:'分类来源',batch:'批次',recent_days:'近几天入库',year_from:'起始年',year_to:'结束年'};
  const values={state:stateNames,fulltext:{available:'有可用 PDF',missing:'无可用 PDF'},processed:{ready:'已有解读',missing:'尚无解读'},label_status:{confirmed:'人工确认',imported:'导入标签',suggested:'待确认建议'}};
  for(const key of Object.keys(names)){const value=this.filters[key];if(!value||((key==='fulltext'||key==='label_status')&&value==='all'))continue;const display=key==='topic'?(this.data.topics.find(t=>t.id===value)?.title||'尚未归档'):key==='batch'?(this.data.batches.find(b=>b.id===value)?.title||value):values[key]?.[value]||value;chip(names[key]+'：'+display,{[key]:baseFilters()[key]});}
  if(this.filters.starred)chip('仅看收藏',{starred:false});if(this.chips.childNodes.length)this.chips.append(button('清空筛选',()=>this.preset({}),'text-button'));
 }
 selectPaper(paper,checked){
  if(checked){this.selected.add(paper.id);this.selectionRows.set(paper.id,paper);}
  else{this.selected.delete(paper.id);this.selectionRows.delete(paper.id);}
 }
 syncSelection(){
  for (const row of this.list.querySelectorAll('.catalogue-row')){
   row.querySelector('input').checked=this.selected.has(row.dataset.paperId);
  }
  this.renderBulk();
 }
 startReview(){
  const chosen=[...this.selectionRows.values()],missing=chosen.filter(p=>!p.reading_id);
  if(missing.length){
   this.selectionDetails.open=true;
   throw Error(`有 ${missing.length} 篇尚无解读，请先处理或移除。`+missing.slice(0,3).map(p=>p.title).join('、'));
  }
  const readings=[...new Map(chosen.map(({reading_id,title})=>[reading_id,{reading_id,title}])).values()];
  if(!readings.length||readings.length>5000)throw Error('综述需要 1–5000 篇已完成解读的文献。');
  return this.onReview(readings);
 }
 renderBulk(){
  const wasOpen=this.selectionDetails?.open;
  const oldAction=this.bulk.querySelector('[aria-label="批量整理操作"]')?.value;
  const oldProject=this.bulk.querySelector('[aria-label="批量归档目录"]')?.value;
  this.bulk.replaceChildren();
  const all=field('选择已加载的全部文献','checkbox'),visible=this.rows.filter(p=>this.selected.has(p.id)).length;
  all.checked=!!this.rows.length&&visible===this.rows.length;all.disabled=!this.rows.length;
  all.indeterminate=visible>0&&!all.checked;
  all.onchange=()=>{this.rows.forEach(p=>this.selectPaper(p,all.checked));this.syncSelection();};
  const label=el('label','catalogue-all','全选已加载');label.prepend(all);
  const network=button('证据网络',this.onNetwork,'text-button');
  const review=button('用所选写综述',()=>this.startReview(),'button primary catalogue-review');
  review.disabled=!this.selected.size;
  this.bulk.append(label);
  if(!this.selected.size){
   this.bulk.append(el('span','help','已选 0 篇'),network,review);
   return;
  }
  const clear=button('清空',async()=>{this.selected.clear();this.selectionRows.clear();this.syncSelection();},'text-button');
  const count=el('span','','已选 '+this.selected.size+' 篇'+(this.selected.size>visible?' · 含其他页 '+(this.selected.size-visible)+' 篇':''));
  this.bulk.append(count,clear,network,review);
  const chosen=[...this.selectionRows.values()];
  if(chosen.length===2&&chosen.every(p=>p.reading_id))this.bulk.append(button('双篇对照',()=>comparePDFs(chosen)));
  this.bulk.append(button('加入证据清单',()=>{
    if(chosen.some(p=>!p.reading_id))throw Error('请先移除尚无可用解读的条目。');
    collect(chosen.map(({reading_id,title})=>({reading_id,title})));
  }));
  const selected=el('details','catalogue-selected');
  this.selectionDetails=selected;selected.open=!!wasOpen;
  const missing=[...this.selectionRows.values()].filter(p=>!p.reading_id);
  const summary=el('summary','',missing.length?`查看清单 · ${missing.length} 篇尚无解读`:'查看已选清单');
  if(missing.length)summary.className='needs-reading';
  selected.append(summary);
  const draw=()=>{
   if(!selected.open||selected.children.length>1)return;
   const list=el('div','catalogue-selection-list');
   if(missing.length)list.append(button('移除尚无解读的 '+missing.length+' 篇',()=>{
    missing.forEach(p=>this.selectPaper(p,false));this.syncSelection();
   },'text-button'));
   for(const p of this.selectionRows.values()){
    const row=el('div','catalogue-selected-row');
    const remove=button('移除',()=>{this.selectPaper(p,false);this.syncSelection();},'text-button');
    remove.setAttribute('aria-label','移除 '+p.title);
    row.append(el('span','',p.title),el('small','',p.reading_id?'已解读':'尚无解读'),remove);list.append(row);
   }
   selected.append(list);
  };
  selected.ontoggle=draw;draw();this.bulk.append(selected);
  const actionPick=select('批量整理操作',[['','选择操作'],['accept_suggestions','确认解读分类建议'],['read','标为已读'],['reading','标为在读'],['unread','标为未读'],['star','收藏'],['unstar','取消收藏']]);const apply=button('应用',async()=>{const a=actionPick.value;if(!a)throw Error('请选择操作。');return a==='accept_suggestions'?this.batch(a):['read','reading','unread'].includes(a)?this.batch('reading_state',{value:a}):this.batch('starred',{value:a==='star'});});apply.disabled=!this.selected.size;
  const tags=button('批量加标签',()=>this.manager.pick(this.selected,this.data.revision));tags.disabled=!this.selected.size;
  const project=select('批量归档目录',[['','选择个人项目目录'],...(this.data?.topics||[]).filter(t=>t.origin==='user').map(t=>[t.id,t.title])]);const add=button('加入目录',()=>this.batch('add_topic',{topic_id:project.value}));add.disabled=!this.selected.size;const remove=button('移出目录',()=>this.batch('remove_topic',{topic_id:project.value}),'text-button');remove.disabled=!this.selected.size;
  if(oldAction)actionPick.value=oldAction;
  if(oldProject&&[...project.options].some(i=>i.value===oldProject))project.value=oldProject;
  const compare=button('对照所选',this.onCompare);
  compare.disabled=this.selected.size>20;compare.title='最多对照 20 篇';
  const tools=el('div','catalogue-bulk-editor');
  if(this.selected.size<=100)tools.append(actionPick,apply,tags,project,add,remove,compare);
  else tools.append(el('span','help','批量整理每次最多 100 篇。'));
  this.bulk.append(tools);
 }
 renderList(){this.list.replaceChildren();if(!this.rows.length){
  if(this.filters.fulltext==='available' && this.data?.overall_counts?.total){
   this.list.append(el('p','quiet-empty','没有符合条件的可用 PDF。'),
    button('同时查看未关联正文的题录',()=>this.change({fulltext:'all'}),'text-button'));
  }else{
   this.list.append(el('p','quiet-empty','当前筛选没有文献。可以取消上方筛选条件。'));
  }
  const q=this.filters.q.trim();
  if(q){
   this.list.append(el('p','help',this.q.title));
   if(this.chips.querySelectorAll('.catalogue-chip').length>1)this.list.append(button('在全部文献中查找此关键词',()=>this.preset({q})));
  }
 }
  for(const paper of this.rows){const row=el('article','library-row catalogue-row'),check=field('选择 '+paper.title,'checkbox');check.checked=this.selected.has(paper.id);check.onchange=()=>{this.selectPaper(paper,check.checked);this.renderBulk();};const body=el('div','catalogue-row-body');const open=button(paper.title,async()=>{await this.onOpen(paper.id);},'library-title');
   body.append(open,el('p','help',[paper.year,paper.authors].filter(Boolean).join(' · ')),el('p','catalogue-paper-status',[paper.pdf_available?'PDF 可用':'无可用 PDF',paper.reading_id?'已有解读':'尚无解读',stateNames[paper.reading_state],paper.starred?'★ 收藏':''].filter(Boolean).join(' · ')));
   const tags=el('div','catalogue-row-tags'),active=paper.classification.filter(t=>t.status!=='rejected');for(const t of active.slice(0,4)){const tag=button(t.label,()=>this.change({facets:{...this.filters.facets,[t.facet]:[...new Set([...(this.filters.facets[t.facet]||[]),t.id])]}}),'catalogue-label '+t.status);tag.title=({confirmed:'人工确认 / 人工标签',imported:'导入标签',suggested:'解读建议'})[t.status];tags.append(tag);}if(active.length>4)tags.append(el('span','help','另 '+(active.length-4)+' 项'));if(!active.length)tags.append(el('span','catalogue-label unclassified','待补充分类'));body.append(tags);
   const read=button('阅读',()=>this.onRead(paper),'text-button');read.disabled=!paper.pdf_available&&!paper.reading_id;row.dataset.paperId=paper.id;row.append(check,body,read);this.list.append(row);
  }this.more.hidden=this.data?.next_offset==null;
  this.more.textContent=`加载更多文献（已显示 ${this.rows.length} / ${this.data.total}）`;
  this.highlightCurrentPaper();
 }
 highlightCurrentPaper(){for(const row of this.list.querySelectorAll('.catalogue-row'))row.classList.toggle('inspected',row.dataset.paperId===this.currentPaper);let note=this.detail.querySelector('.catalogue-selection-note');if(this.currentPaper&&!this.rows.some(p=>p.id===this.currentPaper)){if(!note){note=el('p','help catalogue-selection-note','当前详情来自之前的选择，未显示在当前列表中。点击列表中的论文可切换。');this.detail.prepend(note);}}else note?.remove();}
 async classify(root,pid){const editor=new ClassificationEditor(root,pid,()=>this.refreshAfterEdit(),this.onEvidence);await editor.load();}
}
