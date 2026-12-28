import {readerAPI} from './api.js';
import {el,action,notice,safeURL,remember,recalled} from './ui.js';
import {LibraryOverview} from './library_overview.js?v=20261024-reading-fields';
import {batchDisplayName} from './library_labels.js?v=20261024-batch-labels';
import {CorpusTree} from './corpus_tree.js?v=20261030-facets';
const origins={author_report:'作者报告',author_hypothesis:'作者假说',system_synthesis:'系统综合',system_inference:'系统推断'};
const dimensions={material:'材料',structure:'结构 / 构型',energy_mode:'能量与变形模式',loading:'载荷与边界条件',method:'方法',finding:'主要发现',limitation:'适用范围与局限'};
const relationLabels={supports:'支持',refutes:'反证',comparable:'可对照',different_conditions:'条件不同'};
const plainNote=html=>{const t=document.createElement('template');t.innerHTML=html;return t.content.textContent||'';};
const input=(label,type='text')=>{const node=el('input');node.type=type;node.setAttribute('aria-label',label);node.placeholder=label;return node;};
const select=(label,options)=>{const node=el('select');node.setAttribute('aria-label',label);for(const [value,text]of options){const o=el('option','',text);o.value=value;node.append(o);}return node;};

export class LibraryWorkspace{
 constructor({reading}){
  this.reading=reading;this.selected=new Set();this.cards=new Map();this.rows=[];this.topics=[];this.token=0;
  const view=document.querySelector('#view-library');this.root=view;
  const heading=el('div','page-heading');heading.append(el('h1','','文献库与研究方向'));view.append(heading);
  this.corpus=new CorpusTree({onPaper:async pid=>{this.archive.open=true;await this.initArchive();await this.open(pid);this.detail.scrollIntoView({behavior:'smooth',block:'start'});},onRead:pid=>{const paper=this.corpus.data?.snapshot?.papers?.find(p=>p.id===pid);return paper?.reading_id?this.reading.openID(paper.reading_id):this.reading.openPaper(pid);},onEvidence:e=>this.reading.openID(e.reading_id,{...(e.node_id?{node_id:e.node_id}:e.card_id?{card_id:e.card_id}:{}),page:e.page})});view.append(this.corpus.root);
  const root=this.archive=el('details','library-archive-tools');root.append(el('summary','','归档、标签与单篇整理'));view.append(root);root.ontoggle=()=>{if(root.open)action(null,()=>this.initArchive());};
  const help=el('p','help','正文可用即可阅读。分类树用于组织材料；知识卡保留版本与证据，支持或反证关系须结合条件核对。');root.append(help);
  this.overview=new LibraryOverview({onPaper:async pid=>{await this.open(pid);this.detail.scrollIntoView({behavior:'smooth',block:'start'});},onRead:pid=>this.reading.openPaper(pid),onEvidence:e=>this.reading.openID(e.reading_id,{...(e.node_id?{node_id:e.node_id}:{card_id:e.card_id}),page:e.page}),onInventory:data=>{this.inventory=data;this.fillCategories();},onMode:mode=>{if(this.classMode.value!==mode){this.classMode.value=mode;this.category.value='';this.fillCategories();action(null,()=>this.load());}}});root.append(this.overview.root);
  const bar=el('div','library-tools');this.q=input('标题、作者、DOI、标签或笔记');this.tag=input('精确标签');
  this.state=select('阅读状态',[['','全部阅读状态'],['unread','未读'],['reading','在读'],['read','已读']]);
  this.pdf=select('正文状态',[['available','有可用 PDF'],['missing','无可用 PDF'],['all','全部记录']]);
  this.topic=select('既有整理目录',[['','全部目录']]);this.classMode=select('分类方式',[['fields','按领域标签'],['batches','按入库批次']]);this.category=select('领域或批次',[['','全部领域']]);this.category.disabled=true;this.classMode.disabled=true;this.star=input('仅看收藏','checkbox');const star=el('label','checkbox-label','仅看收藏');star.prepend(this.star);
  const search=el('button','button primary','查找');search.onclick=()=>action(search,()=>this.load());
  bar.append(this.q,this.classMode,this.category,this.tag,this.state,this.pdf,star,search);root.append(bar);
  for(const n of [this.category,this.state,this.pdf,this.star])n.onchange=()=>action(n,()=>this.load());
  this.pdf.onchange=()=>action(this.pdf,()=>Promise.all([this.load(),this.overview.load(this.pdf.value)]));
  this.classMode.onchange=()=>{this.category.value='';this.overview.setMode(this.classMode.value);this.fillCategories();action(null,()=>this.load());};
  this.q.onkeydown=e=>{if(e.key==='Enter')action(null,()=>this.load());};
  const actions=el('div','inline-actions');const create=el('button','button secondary','新建主题'),compare=el('button','button secondary','对照所选文献'),network=el('button','button secondary','查看分类与证据网络');this.count=el('span','help');
  create.onclick=()=>this.topicEditor();compare.onclick=()=>action(compare,()=>this.compare());network.onclick=()=>action(network,()=>this.network());actions.append(create,compare,network,this.count);root.append(actions);
  this.topicForm=el('div','page-card');this.topicForm.hidden=true;root.append(this.topicForm);
  const layout=el('div','library-layout');this.list=el('section','page-card');this.detail=el('section','page-card library-detail');this.detail.append(el('p','help','选择论文，整理笔记、分类与证据。'));layout.append(this.list,this.detail);root.append(layout);
  this.more=el('button','button secondary','加载更多文献');this.more.onclick=()=>action(this.more,()=>this.load(true));root.append(this.more);
  this.panel=el('section','page-card library-analysis');this.panel.hidden=true;root.append(this.panel);
 }
 async init(){await this.corpus.load();if(this.archive.open)await this.initArchive(true);}
 async initArchive(refresh=false){if(this.archiveLoading)return this.archiveLoading;if(this.archiveLoaded&&!refresh)return;this.archiveLoading=Promise.all([this.loadTopics(),this.load(),this.overview.load(this.pdf.value)]);try{await this.archiveLoading;this.archiveLoaded=true;}finally{this.archiveLoading=null;}}
 fillCategories(){
  if(!this.category||!this.inventory)return;this.category.disabled=false;this.classMode.disabled=false;const current=this.category.value,fields=this.classMode.value==='fields',rows=this.inventory?.[fields?'fields':'batches']||[];
  this.category.replaceChildren();const add=(value,label)=>{const o=el('option','',label);o.value=value;this.category.append(o);};
  add('',fields?'全部领域':'全部入库批次');add('unclassified',fields?'待领域分类':'无批次记录');
  const index=new Map(rows.map(r=>[r.id,r]));for(const r of rows){const names=[fields?r.title:batchDisplayName(r)];let parent=r.parent_id;const seen=new Set([r.id]);while(parent&&!seen.has(parent)){seen.add(parent);const n=index.get(parent);if(!n)break;names.unshift(n.title);parent=n.parent_id;}add(r.id,names.join(' › ')+(Number.isFinite(r.count)?' · '+r.count+' 篇':''));}
  this.category.value=current;if(this.category.selectedIndex<0)this.category.value='';
 }
 async loadTopics(){const current=this.topic.value;const data=await readerAPI('/knowledge/topics');this.topics=data.topics;this.topic.replaceChildren();const all=el('option','','全部分类');all.value='';this.topic.append(all);const unclassified=el('option','','尚未归类');unclassified.value='unclassified';this.topic.append(unclassified);const byId=new Map(this.topics.map(t=>[t.id,t]));for(const t of this.topics){const path=[t.title];let parent=t.parent_id;const seen=new Set([t.id]);while(parent&&!seen.has(parent)){seen.add(parent);const p=byId.get(parent);if(!p)break;path.unshift(p.title);parent=p.parent_id;}const o=el('option','',(({zotero:'Zotero',review:'综述',novelty:'查新',user:'个人'})[t.origin]||'分类')+' · '+path.join(' › ')+' · '+t.papers);o.value=t.id;this.topic.append(o);}this.topic.value=current;}
 async load(more=false){const token=++this.token;this.count.textContent='正在读取文献…';const params=new URLSearchParams({q:this.q.value,field:this.classMode.value==='fields'?this.category.value:'',batch:this.classMode.value==='batches'?this.category.value:'',tag:this.tag.value,state:this.state.value,starred:this.star.checked,fulltext:this.pdf.value,offset:more?this.rows.length:0,limit:30});const data=await readerAPI('/library?'+params);if(token!==this.token)return;this.rows=more?this.rows.concat(data.papers):data.papers;this.total=data.total;this.more.hidden=data.next_offset==null;this.render();}
 render(){this.list.replaceChildren();this.count.textContent=`${this.total} 篇 · 已选 ${this.selected.size} 篇`;if(!this.rows.length)this.list.append(el('p','help','当前筛选没有文献。'));for(const p of this.rows){const row=el('article','library-row'),check=input('对照 '+p.title,'checkbox');check.checked=this.selected.has(p.id);check.onchange=()=>{check.checked?this.selected.add(p.id):this.selected.delete(p.id);this.count.textContent=`${this.total} 篇 · 已选 ${this.selected.size} 篇`;};const open=el('button','library-title',p.title);open.onclick=()=>action(open,()=>this.open(p.id));const body=el('div');body.append(open,el('p','help',[p.year,p.doi,p.download?.status==='downloaded'?'PDF 可用':p.download?.status==='unverified'?'待核验':'无可用 PDF',p.annotation?.starred?'★ 收藏':'',({unread:'未读',reading:'在读',read:'已读'})[p.annotation?.reading_state||'unread']].filter(Boolean).join(' · ')),el('p','help',(p.tags||[]).join(' / ')));row.append(check,body);this.list.append(row);}}
 topicEditor(){const root=this.topicForm;root.hidden=false;root.replaceChildren();const title=input('新主题名称'),description=el('textarea');description.placeholder='研究问题或分类边界';description.setAttribute('aria-label','主题说明');const parent=select('父主题',[['','顶层主题'],...this.topics.map(t=>[t.id,t.title])]);parent.value=this.topic.value;const nodeType=select('分类节点类型',[['topic','主题'],['question','研究问题'],['concept','概念'],['method','方法'],['condition','条件']]);const save=el('button','button primary','保存主题');save.onclick=()=>action(save,async()=>{const t=await readerAPI('/knowledge/topics',{method:'POST',body:{title:title.value,description:description.value,parent_id:parent.value||null,node_type:nodeType.value}});await this.loadTopics();this.topic.value=t.id;root.hidden=true;await this.load();await this.overview.load(this.pdf.value);});const close=el('button','text-button','收起');close.onclick=()=>root.hidden=true;root.append(el('h3','','建立研究分类'),title,parent,nodeType,description,save,close);}
 async open(pid){const token=this.detailToken=(this.detailToken||0)+1;const d=await readerAPI('/library/detail?paper_id='+encodeURIComponent(pid));if(token!==this.detailToken)return;this.current=d;const root=this.detail;root.replaceChildren(el('h2','',d.paper.title));
  const read=el('button','button primary','阅读 PDF 与解读');read.disabled=!d.reading_id&&d.paper.download?.status!=='downloaded';read.onclick=()=>action(read,()=>d.reading_id?this.reading.openID(d.reading_id):this.reading.openPaper(pid));const network=el('button','button secondary','查看本文证据网络');network.onclick=()=>action(network,()=>this.network(pid));root.append(read,network);
  this.drafts??=new Map();
  const draft=this.drafts.get(pid)||recalled('annotation-draft:'+pid);
  const a={...d.annotation,...draft?.changes};
  const tags=input('个人标签（逗号分隔）');tags.value=(a.tags||[]).join(', ');const note=el('textarea');note.rows=6;note.value=a.note||'';note.setAttribute('aria-label','阅读笔记');note.placeholder='阅读笔记、疑问与后续线索';const state=select('本文阅读状态',[['unread','未读'],['reading','在读'],['read','已读']]);state.value=a.reading_state||'unread';const starred=input('收藏本文','checkbox');starred.checked=!!a.starred;const sl=el('label','checkbox-label','收藏本文');sl.prepend(starred);
  const topics=select('归入主题',this.topics.map(t=>[t.id,t.title]));topics.multiple=true;topics.size=5;for(const o of topics.options)o.selected=(a.topic_ids||[]).includes(o.value);
  const fields={};root.append(el('h3','','个人整理'),el('p','help','以下是你的笔记与分类，和作者原文、模型解读分开保存。'),tags,state,sl,topics,note,el('h3','','归纳字段'));
  const fieldsBox=el('details','library-fields');fieldsBox.append(el('summary','','展开归纳字段 · 用于跨文献对照'));const fieldRoot=el('div','library-fields-grid');fieldsBox.append(fieldRoot);root.append(fieldsBox);for(const [key,label]of Object.entries(dimensions)){const field=el('textarea');field.rows=2;field.value=a.comparison?.[key]||'';field.placeholder=label;field.setAttribute('aria-label',label);fields[key]=field;fieldRoot.append(el('label','help',label),field);}
  const save=el('button','button primary','保存整理'),progress=el('p','help');
  const collect=()=>({
   tags:tags.value.split(/[,，]/).map(s=>s.trim()).filter(Boolean),note:note.value,
   reading_state:state.value,starred:starred.checked,topic_ids:[...topics.selectedOptions].map(o=>o.value),
   comparison:{...a.comparison,...Object.fromEntries(Object.entries(fields).map(([k,v])=>[k,v.value]))}
  });
  const controls=[tags,note,state,starred,topics,...Object.values(fields)];
  const original=collect();
  if(draft){
   for(const key of Object.keys(draft.changes)){
    original[key]=key==='comparison'?Object.fromEntries(Object.keys(fields).map(k=>[k,d.annotation.comparison?.[k]||''])):d.annotation[key];
   }
  }
  const changes={...draft?.changes};
  const update=()=>{
   for(const [key,value] of Object.entries(collect())){
    if(JSON.stringify(value)!==JSON.stringify(original[key]))changes[key]=value;
    else delete changes[key];
   }
   if(Object.keys(changes).length){
    this.drafts.set(pid,{changes:{...changes},revision:draft?.revision??d.revision});
    remember('annotation-draft:'+pid,this.drafts.get(pid));
    progress.textContent='未保存的修改已暂存到本机。';
   }else{this.drafts.delete(pid);remember('annotation-draft:'+pid,null);progress.textContent='';}
  };
  for(const control of controls)control.addEventListener('input',update);
  if(draft)progress.textContent='已恢复本页尚未保存的修改。';
  save.onclick=()=>action(save,async()=>{
   update();
   if(draft&&draft.revision!==d.revision&&Object.keys(changes).length&&
      !confirm('该篇整理已更新。仅将本页修改的字段写入最新版本？'))return;
   for(const control of controls)control.disabled=true;
   try{
    await readerAPI('/library/annotation',{method:'PUT',body:{
     paper_id:pid,expected_revision:d.revision,data:{...d.annotation,...changes}
    }});
    this.drafts.delete(pid);remember('annotation-draft:'+pid,null);progress.textContent='已保存';notice('整理已保存');
    if(token===this.detailToken)await this.open(pid);
    if(!this.catalog)await this.loadTopics();
    await this.load();await this.overview.load(this.pdf.value);
   }finally{for(const control of controls)control.disabled=false;}
  });root.append(progress,save);
  if(d.versions.some(v=>v.status==='ready')){const versions=select('阅读版本',d.versions.filter(v=>v.status==='ready').map(v=>[v.id,(v.created_at||'')+' · '+v.processing_version]));versions.value=d.reading_id||'';const open=el('button','text-button','打开所选版本');open.onclick=()=>action(open,()=>this.reading.openID(versions.value));root.append(el('h3','','阅读版本'),versions,open);}
  for(const e of a.evidence||[]){const button=el('button','text-button','收藏证据 '+e.card_id);button.onclick=()=>action(button,()=>this.reading.openID(e.reading_id,{card_id:e.card_id}));root.append(button);}for(const n of d.source_notes||[]){const details=el('details');details.append(el('summary','','Zotero 来源笔记'),el('p','',plainNote(n.note||'')));root.append(details);}
 }
 async compare(){if(!this.selected.size)throw Error('请先选择要对照的文献（最多 20 篇）。');const data=await readerAPI('/knowledge/compare',{method:'POST',body:{paper_ids:[...this.selected]}});const root=this.panel;root.hidden=false;this.root.querySelector('.library-layout').before(root);root.replaceChildren(el('h2','','跨文献对照'),el('p','help',data.comparison_policy));this.cards.clear();const table=el('table','comparison-table'),head=el('tr');head.append(el('th','','对照维度'));for(const d of data.papers)head.append(el('th','',d.paper.title));table.append(head);
  for(const [key,label]of Object.entries(dimensions)){const row=el('tr');row.append(el('th','',label));for(const d of data.papers)row.append(el('td','',d.annotation.comparison?.[key]||'尚未整理'));table.append(row);}const wrap=el('div','table-scroll');wrap.append(table);root.append(wrap);
  const claims=el('tr');claims.append(el('th','','已保存论点（核对原文）'));for(const d of data.papers){const cell=el('td');for(const c of d.cards.slice(0,3))cell.append(el('p','',(origins[c.origin]||'待核对')+'：'+(c.claim||c.title)));claims.append(cell);}table.append(claims);const cardPick=el('div','library-card-pick');for(const d of data.papers){const group=el('details');group.append(el('summary','',d.paper.title+' · '+d.cards.length+' 张知识卡'));for(const c of d.cards){const label=el('label','library-card-option'),check=input('选择关系证据 '+d.paper.title+' '+c.card_id,'checkbox');check.onchange=()=>check.checked?this.cards.set(c.key,c):this.cards.delete(c.key);label.append(check,el('span','',(origins[c.origin]||'来源待核查')+' · '+(c.claim||c.title)));group.append(label);const read=el('button','text-button','查看原文证据');read.onclick=()=>action(read,()=>this.reading.openID(c.reading_id,{card_id:c.card_id}));group.append(read);const save=el('button','text-button','收藏此证据');save.onclick=()=>action(save,async()=>{const detail=await readerAPI('/library/detail?paper_id='+encodeURIComponent(d.paper.id));const evidence=detail.annotation.evidence||[];if(!evidence.some(e=>e.reading_id===c.reading_id&&e.card_id===c.card_id))evidence.push({reading_id:c.reading_id,card_id:c.card_id});await readerAPI('/library/annotation',{method:'PUT',body:{paper_id:d.paper.id,expected_revision:detail.revision,data:{...detail.annotation,evidence}}});notice('证据已按阅读版本收藏。');});group.append(save);}cardPick.append(group);}root.append(cardPick);
  const kind=select('关系类型',Object.entries(relationLabels)),reason=el('textarea'),conditions=el('textarea');reason.placeholder='关系判定依据（必填）';reason.setAttribute('aria-label','关系判定依据');conditions.placeholder='适用条件、差异与不能推论的范围';conditions.setAttribute('aria-label','关系适用条件');const save=el('button','button primary','保存两张卡片的人工关系');save.onclick=()=>action(save,async()=>{if(this.cards.size!==2)throw Error('请选择两张知识卡，按勾选顺序从第一张指向第二张。');const [source,target]=[...this.cards.keys()];await readerAPI('/knowledge/relations',{method:'POST',body:{source,target,kind:kind.value,reason:reason.value,conditions:conditions.value}});notice('人工关系已保存，原文证据与版本已绑定。');});root.append(el('h3','','建立可追溯关系'),el('p','help','选择两张卡片，按勾选顺序连接；这表示你的判断，不会自动改写为论文原文或公认结论。'),kind,reason,conditions,save);const close=el('button','text-button','收起对照与网络');close.onclick=()=>root.hidden=true;root.append(close);root.scrollIntoView({behavior:'smooth'});
 }
 async network(pid=null,offset=0){
  const token=this.networkToken=(this.networkToken||0)+1,pageSize=12;
  const data=await readerAPI('/knowledge/network?'+new URLSearchParams({topic:this.topic.value,include_citations:this.citations===true,...(pid?{paper_id:pid}:{}),offset,limit:pageSize}));
  if(token!==this.networkToken)return;
  const root=this.panel;root.hidden=false;this.root.querySelector('.library-layout').before(root);this.cy?.destroy();this.cy=null;
  root.replaceChildren(el('h2','','分类与证据网络'),el('p','help',data.scope),el('p','help',`已连接 ${data.counts.publications} 篇阅读成果 · ${data.counts.cards} 张版本化知识卡 · ${data.counts.relations} 条比较关系。`));
  const chooseTopic=id=>action(null,async()=>{
   if(this.catalog)await this.catalog.change({topic:id==='unclassified'?'unfiled':id});
   else{this.topic.value=id;await this.load();}
   await this.network();
  });
  const detail=el('div','knowledge-network-detail');
  const showNode=n=>{
    detail.replaceChildren(el('h3','',n.label));
    if(n.kind==='topic'){detail.append(el('p','',n.description||''));const b=el('button','button secondary','查看本主题');b.onclick=()=>chooseTopic(n.id);detail.append(b);}
    if(n.kind==='paper'){const b=el('button','button secondary','展开本文论点与证据');b.onclick=()=>action(b,()=>this.network(n.paper_id));detail.append(b);}
    if(n.card){detail.append(el('p','',(origins[n.card.origin]||'来源待核查')+' · '+JSON.stringify(n.card.conditions||[])));const b=el('button','button secondary','核对原文');b.onclick=()=>action(b,()=>this.reading.openID(n.card.reading_id,{card_id:n.card.id}));detail.append(b);}
    if(n.conditions)detail.append(el('p','',typeof n.conditions==='string'?n.conditions:JSON.stringify(n.conditions)));
    if(n.evidence){detail.append(el('blockquote','',n.evidence.source_exact_span||n.evidence.quote||''));const b=el('button','button secondary','定位原文');b.onclick=()=>action(b,()=>this.reading.openID(n.evidence.reading_id,n.evidence));detail.append(b);}
  };
  const showEdge=e=>{
    const labels={user_review:'人工判断',model_comparison:'模型比对',citation_index:'引用索引',review:'综述选文',zotero:'Zotero 分类',novelty:'查新归类',user:'个人分类'};
    detail.replaceChildren(el('h3','',relationLabels[e.kind]||'已保存关系'),el('p','',e.data?.reason||e.data?.supports||e.data?.differences||''),el('p','help','来源：'+(labels[e.data?.origin||e.origin]||'分类/证据链接')+'；分类和引用不等于科学支持。'));
    if(e.data?.conditions)detail.append(el('p','',typeof e.data.conditions==='string'?e.data.conditions:JSON.stringify(e.data.conditions)));
    for(const rid of e.data?.reading_ids||(e.data?.reading_id?[e.data.reading_id]:[])){const b=el('button','text-button','打开当时引用的阅读版本');b.onclick=()=>action(b,()=>this.reading.openID(rid));detail.append(b);}
  };
  if(!pid&&!this.topic.value){
    root.append(el('p','help','先展开分类，再选择一个主题查看论文。每篇论文可属于多个分支；关系图作为可选视图。'));
    const groups={user:'个人研究主题',review:'综述目录与历史',novelty:'查新研究问题',zotero:'Zotero 文献分类'};
    const tree=el('div','knowledge-tree');
    const renderTopic=(t,ancestors=new Set())=>{
      const box=el('details','knowledge-topic'),summary=el('summary','',t.title+' · '+t.papers+' 篇');box.append(summary);
      const b=el('button','text-button','查看本主题的文献与关系');b.onclick=()=>chooseTopic(t.id);box.append(b);
      if(t.description)box.append(el('p','help',t.description));
      const seen=new Set([...ancestors,t.id]);for(const child of this.topics.filter(c=>c.parent_id===t.id&&!seen.has(c.id)))box.append(renderTopic(child,seen));
      return box;
    };
    for(const [origin,label]of Object.entries(groups)){
      const topics=this.topics.filter(t=>t.origin===origin),ids=new Set(topics.map(t=>t.id));if(!topics.length)continue;
      const section=el('details','knowledge-topic-group');section.open=origin==='user'||origin==='review';section.append(el('summary','',label+' · '+topics.length+' 个节点'));
      for(const t of topics.filter(t=>!t.parent_id||!ids.has(t.parent_id)))section.append(renderTopic(t));tree.append(section);
    }
    const unclassified=el('button','text-button','查看尚未归类的论文');unclassified.onclick=()=>chooseTopic('unclassified');tree.append(unclassified);root.append(tree);
  }else if(pid){
    const paper=data.nodes.find(n=>n.kind==='paper');if(paper)root.append(el('h3','',paper.label));
    const claims=data.nodes.filter(n=>n.kind==='claim'&&n.card?.paper_id===pid);
    if(!claims.length)root.append(el('p','help','本文尚无已发布的知识卡，可先阅读 PDF。'));
    for(const n of claims){
      const c=n.card,box=el('details','knowledge-claim');box.append(el('summary','',(origins[c.origin]||'来源待核查')+' · '+(c.title||c.claim||'知识卡')));
      box.append(el('p','',c.claim||''),el('p','help','适用条件：'+(Array.isArray(c.conditions)?c.conditions.join('；'):JSON.stringify(c.conditions||{}))));
      for(const e of c.evidence||[]){const entry=el('div','knowledge-evidence');entry.append(el('blockquote','',e.source_exact_span||e.quote||''));const read=el('button','text-button','原文第 '+(e.page||'?')+' 页');read.onclick=()=>action(read,()=>this.reading.openID(c.reading_id,e));entry.append(read);box.append(entry);}root.append(box);
    }
  }else{
    const topic=this.topics.find(t=>t.id===this.topic.value);root.append(el('h3','',topic?.title||'尚未归类'));
    const papers=el('div','knowledge-paper-list');for(const n of data.nodes.filter(n=>n.kind==='paper')){const b=el('button','library-title',n.label+' → 论点与证据');b.onclick=()=>action(b,()=>this.network(n.paper_id));papers.append(b);}root.append(papers);
    root.append(el('p','help',`本页 ${data.total_papers?offset+1:0}—${Math.min(offset+pageSize,data.total_papers)} / ${data.total_papers} 篇。`));
  }
  const comparisons=data.edges.filter(e=>relationLabels[e.kind]);if(comparisons.length){const list=el('details','knowledge-relations');list.append(el('summary','','查看本页已保存的比较关系 · '+comparisons.length));const names=new Map(data.nodes.map(n=>[n.id,n.label]));for(const e of comparisons){const b=el('button','text-button',`${names.get(e.source)||'研究问题'} → ${names.get(e.target)||'知识卡'} · ${relationLabels[e.kind]}`);b.onclick=()=>showEdge(e);list.append(b);}root.append(list);}
  const graph=el('details','knowledge-graph-view');graph.append(el('summary','','关系图视图 · 可缩放、拖动与点击查看'));const canvas=el('div','knowledge-canvas');canvas.setAttribute('aria-label','知识关系图');graph.append(el('p','help','滚轮缩放；点击节点查看完整内容，点击关系核对来源。'),canvas);root.append(graph,detail);
  graph.ontoggle=()=>{
    if(!graph.open||this.cy)return;if(!window.cytoscape)return;
    const nodeIds=new Set(data.nodes.map(n=>n.id));
    this.cy=window.cytoscape({container:canvas,elements:[...data.nodes.map(n=>({data:{...n,label:n.label?.slice(0,70)||n.id}})),...data.edges.filter(e=>nodeIds.has(e.source)&&nodeIds.has(e.target)).map((e,i)=>({data:{...e,id:e.id||'edge-'+i,label:relationLabels[e.kind]||({classified:'归类',unclassified:'待归类',reports:'论点',anchored_in:'原文证据',under_conditions:'条件',subtopic:'子问题',citation:'引用'})[e.kind]||e.kind}}))],layout:{name:'breadthfirst',directed:true,padding:30,spacingFactor:1.5,nodeDimensionsIncludeLabels:true},style:[{selector:'node',style:{label:'data(label)','text-wrap':'wrap','text-max-width':130,'font-size':12,'background-color':'#d7e6dc',color:'#203f2e',width:28,height:28}},{selector:'node[kind="topic"]',style:{'background-color':'#71957a',shape:'round-rectangle'}},{selector:'node[kind="claim"]',style:{'background-color':'#c9b483'}},{selector:'edge',style:{width:1,'line-color':'#b8cabc','target-arrow-color':'#b8cabc','target-arrow-shape':'triangle','curve-style':'bezier',label:'data(label)','font-size':9}}]});
    this.cy.on('tap','node',e=>showNode(e.target.data()));this.cy.on('tap','edge',e=>showEdge(e.target.data()));
  };
  const citationLabel=el('label','checkbox-label','包含引用关系（不等于支持）'),citation=input('显示引用关系','checkbox');citation.checked=!!this.citations;citation.onchange=()=>{this.citations=citation.checked;action(citation,()=>this.network(pid,offset));};citationLabel.prepend(citation);root.append(citationLabel);
  if(data.next_offset!=null&&(pid||this.topic.value)){const more=el('button','button secondary','下一页文献');more.onclick=()=>action(more,()=>this.network(pid,data.next_offset));root.append(more);}
  const back=el('button','button secondary','返回全部主题');back.onclick=()=>chooseTopic('');const close=el('button','text-button','收起对照与网络');close.onclick=()=>root.hidden=true;root.append(back,close);root.scrollIntoView({behavior:'smooth'});
 }
}
