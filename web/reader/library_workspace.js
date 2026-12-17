import {readerAPI} from './api.js';
import {zoteroPicker} from './zotero.js?v=20261215-search';
import {el,action,notice} from './ui.js';
import {LibraryWorkspace as ExistingPaperTools} from './library.js?v=20261212';
import {LibraryCatalog} from './library_catalog.js?v=20261215-search';
import {CorpusTree} from './corpus_tree.js?v=20261215-search';

// Keep the existing annotation, comparison and evidence-network workflows.
export class LibraryWorkspace{
 constructor({reading,navigate}){
  this.reading=reading;this.navigate=navigate;this.root=document.querySelector('#view-library');
  this.selected=new Set();this.cards=new Map();this.rows=[];this.topics=[];this.token=0;
  this.topic={value:''};this.pdf={value:'all'};this.overview={load:async()=>{}};
  this.catalog=new LibraryCatalog({root:this.root,selected:this.selected,
   onOpen:pid=>this.open(pid),onRead:p=>p.reading_id?reading.openID(p.reading_id):reading.openPaper(p.id),
   onCompare:()=>this.compare(),onNetwork:()=>this.network(),onNewTopic:t=>this.topicEditor(t),
   onReview:reviewSelection=>navigate('review',{push:true,reviewSelection}),
   onData:data=>{this.rows=this.catalog.rows;this.topics=data.topics;this.total=data.total;this.topic.value=data.filters.topic==='unfiled'?'unclassified':data.filters.topic;},
   onMap:()=>navigate('research-map',{push:true}),onEvidence:e=>reading.openID(e.reading_id,{...(e.node_id?{node_id:e.node_id}:{card_id:e.card_id}),page:e.page})});
  this.detail=this.catalog.detail;this.list=this.catalog.list;this.panel=this.catalog.panel;this.topicForm=this.catalog.topicForm;
  const picker=zoteroPicker(id=>reading.openID(id),()=>navigate('processing',{push:true}));
  const toggle=el('button','button secondary','从本机 Zotero 查找');
  picker.classList.add('catalogue-zotero');
  picker.hidden=true;
  toggle.setAttribute('aria-expanded','false');
  toggle.onclick=()=>{
   picker.hidden=!picker.hidden;picker.open=!picker.hidden;
   toggle.setAttribute('aria-expanded',String(picker.open));
   if(picker.open)picker.querySelector('input').focus();
  };
  this.showZotero=()=>{
    if(picker.hidden)toggle.click();
    picker.scrollIntoView({block:'start'});
  };
  this.catalog.actions.prepend(toggle);this.catalog.toolbar.before(picker);
 }
 async init(){
  if(this.initializing)return this.initializing;
  this.initializing = this.catalog.init();
  try {await this.initializing;} finally {this.initializing=null;}
 }
 load(more=false){return this.catalog.load(more);}
 async loadTopics(){
  const data=await readerAPI('/knowledge/topics');
  this.topics=data.topics;
 }
 async open(pid){
  const request=this.openRequest=(this.openRequest||0)+1;
  this.detail.hidden=false;
  this.detail.setAttribute('aria-busy','true');
  try {await ExistingPaperTools.prototype.open.call(this,pid);}
  finally {if(request===this.openRequest)this.detail.removeAttribute('aria-busy');}
  if(request!==this.openRequest)return;
  this.catalog.currentPaper=this.current.paper.id;const personalTopics=new Set(this.topics.filter(t=>t.origin==='user').map(t=>t.id));const topicSelect=this.detail.querySelector('select[aria-label="归入主题"]');if(topicSelect)for(const option of [...topicSelect.options])if(!personalTopics.has(option.value)){if(option.selected){option.disabled=true;option.textContent='来源归档（保留）：'+option.textContent;}else option.remove();}const children=[...this.detail.children],personal=el('details','catalogue-personal');personal.append(el('summary','','笔记、阅读标记与阅读版本'),...children.slice(3));
  const classification=el('section','catalogue-classification');this.detail.replaceChildren(...children.slice(0,3),personal,classification);
  const close=el('button','text-button catalogue-close','收起详情');
  close.onclick=()=>{
   this.detail.hidden=true;
   const selected=this.list.querySelector('.catalogue-row.inspected .library-title');
   if(selected){selected.focus({preventScroll:true});selected.scrollIntoView({block:'center'});}
  };
  this.detail.prepend(close);
  this.detail.scrollTop=0;
  personal.open=this.drafts?.has(pid)||false;
  this.catalog.highlightCurrentPaper();
  if(window.innerWidth<=1050)this.detail.scrollIntoView({behavior:'smooth',block:'start'});
  await this.catalog.classify(classification,this.current.paper.id);
 }
 compare(){return ExistingPaperTools.prototype.compare.call(this);}
 network(pid=null,offset=0){
  this.topic.value=this.catalog.filters.topic==='unfiled'?'unclassified':this.catalog.filters.topic;
  return ExistingPaperTools.prototype.network.call(this,pid,offset);
 }
 topicEditor(topic=null){const root=this.topicForm;root.hidden=false;root.replaceChildren();const title=el('input');title.placeholder='项目目录名称';title.setAttribute('aria-label','项目目录名称');title.value=topic?.title||'';
  const description=el('textarea');description.placeholder='这个目录用于哪个项目、章节或用途';description.setAttribute('aria-label','项目目录用途');description.value=topic?.description||'';
  const parent=el('select');parent.setAttribute('aria-label','父项目目录');for(const item of [{id:'',title:'顶层项目'},...this.topics.filter(t=>t.origin==='user'&&t.id!==topic?.id)]){const option=el('option','',item.title);option.value=item.id;parent.append(option);}parent.value=topic?.parent_id||'';
  const save=el('button','button primary','保存项目目录');save.onclick=()=>action(save,async()=>{const r=await readerAPI('/knowledge/topics',{method:'POST',body:{title:title.value,description:description.value,parent_id:parent.value||null,node_type:'topic',topic_id:topic?.id||null,expected_revision:topic?.revision||0}});await this.loadTopics();root.hidden=true;await this.catalog.change({topic:r.id});notice('项目目录已保存。');});
  const close=el('button','text-button','取消');close.onclick=()=>root.hidden=true;root.append(el('h2','',topic?'编辑项目目录':'新建项目目录'),title,description,parent,save,close);root.scrollIntoView({behavior:'smooth',block:'nearest'});
 }
 async initMap(){if(!this.corpus){const root=document.querySelector('#view-research-map');const head=el('div','page-heading'),text=el('div');text.append(el('span','eyebrow','全库研究分布'),el('h1','','研究地图'),el('p','help','这是已完成文献的分析快照。项目目录与日常筛选在文献库中维护，更新地图不会重写个人归档。'));const back=el('button','button secondary','返回文献库');back.onclick=()=>this.navigate('library');head.append(text,back);root.append(head);
   this.corpus=new CorpusTree({onPaper:async pid=>{this.navigate('library');await this.init();await this.open(pid);this.detail.scrollIntoView({behavior:'smooth',block:'nearest'});},onRead:pid=>{const paper=this.corpus.data?.snapshot?.papers?.find(p=>p.id===pid);return paper?.reading_id?this.reading.openID(paper.reading_id):this.reading.openPaper(pid);},onEvidence:e=>this.reading.openID(e.reading_id,{...(e.node_id?{node_id:e.node_id}:{card_id:e.card_id}),page:e.page})});root.append(this.corpus.root);
  }await this.corpus.load();}
}
