import {el} from './ui.js';
import {treePath} from './library_tree.js?v=20261212-map';

const PREFERENCE='litreader.corpus.layout.v1';
const MODES=[['logic','单向逻辑树'],['outline','章节大纲树'],['columns','分栏浏览树']];
const PAGE_SIZE=30;
const authorText=paper=>Array.isArray(paper?.authors)?paper.authors.map(a=>typeof a==='string'?a:a?.name||a?.display_name||'').filter(Boolean).join(' · '):String(paper?.authors||'');
const paperMeta=paper=>[paper?.year,authorText(paper)].filter(Boolean).join(' · ');

export function savedDirectionLayout(){
 try{const value=globalThis.localStorage?.getItem(PREFERENCE);return MODES.some(([id])=>id===value)?value:'logic';}catch{return 'logic';}
}

/** Three presentations of one immutable snapshot and one selection/expansion state. */
export class DirectionViews{
 constructor(tree){
  this.tree=tree;this.mode=savedDirectionLayout();this.branch=tree.model.root;this.limit=PAGE_SIZE;this.members=new Map();this.positions=new Map();
  this.bar=el('div','corpus-view-switch');this.bar.setAttribute('role','group');this.bar.setAttribute('aria-label','总体视图布局');this.bar.append(el('span','corpus-view-label','布局'));
  for(const [mode,label]of MODES){const button=tree.button(label,()=>this.setMode(mode),'corpus-view-button');button.dataset.layoutMode=mode;this.bar.append(button);}
  this.hint=el('p','corpus-layout-hint');tree.description.before(this.bar);tree.description.after(this.hint);
  this.browse=el('div','corpus-browse');this.browse.setAttribute('aria-label','研究方向与文献目录');tree.canvas.after(this.browse);
  this.zoom=tree.root.querySelector('.library-tree-zoom');this.zoomButtons=[...this.zoom.children].slice(0,-1);
  tree.canvas.setAttribute('aria-label','单向逻辑树，滚轮缩放、拖动平移；可切换为大纲或分栏浏览');
  this.setMode(this.mode,false);
 }
 setMode(mode,persist=true){
  if(!MODES.some(([id])=>id===mode))return;
  const previous=this.mode;this.rememberScroll();this.mode=mode;this.tree.root.dataset.layout=mode;
  this.bar.querySelectorAll('button').forEach(button=>button.setAttribute('aria-pressed',String(button.dataset.layoutMode===mode)));
  this.tree.canvas.hidden=mode!=='logic';this.browse.hidden=mode==='logic';
  this.zoomButtons.forEach(control=>{control.hidden=mode!=='logic';});
  this.hint.textContent={logic:'从左到右逐层展开研究方向；点击末级论文，在右侧查阅解读与原文依据。',outline:'按目录层级展开研究方向和论文；完整题名保留在目录与右侧详情中。',columns:'左侧选择研究方向，中间浏览该方向全部论文，右侧核对解读和原文依据。'}[mode];
  this.render(true);
  if(mode==='logic')requestAnimationFrame(()=>{if(this.tree.root&&this.mode==='logic')this.tree.resize();});
  if(persist){try{globalThis.localStorage?.setItem(PREFERENCE,mode);}catch{}this.tree.status.textContent='已切换为'+MODES.find(([id])=>id===mode)[1]+'，保留当前节点与展开状态。';}
  if(previous!==mode)this.tree.root.dispatchEvent(new CustomEvent('corpus-layout-change',{detail:{layout:mode}}));
 }
 rememberScroll(){if(!this.browse)return;this.positions.set(this.mode,[...this.browse.querySelectorAll('[data-scroll-key]')].map(node=>[node.dataset.scrollKey,node.scrollTop]));}
 restoreScroll(){for(const [key,top]of this.positions.get(this.mode)||[]){const node=[...this.browse.querySelectorAll('[data-scroll-key]')].find(node=>node.dataset.scrollKey===key);if(node)node.scrollTop=top;}}
 paperNodes(id){
  if(this.members.has(id))return this.members.get(id);
  const papers=new Map(),visit=nid=>{const node=this.tree.model.nodes.get(nid);if(!node)return;if(node.paper_id&&!papers.has(node.paper_id))papers.set(node.paper_id,node.id);for(const child of node.children)visit(child);};visit(id);this.members.set(id,papers);return papers;
 }
 synchronizeBranch(){
  const {model,selected}=this.tree,node=model.nodes.get(selected);if(!node)return;
  let branch=this.branch;
  if(node.kind!=='paper')branch=node.id;
  else if(this.paperNodes(branch).get(node.paper_id)!==node.id||(branch===model.root&&this.mode!=='columns'))branch=[...treePath(model,node.id)].reverse().find(id=>['field','unclassified','root'].includes(model.nodes.get(id).kind))||model.root;
  if(node.paper_id&&!this.showAll&&this.semanticChildren(branch).length&&!this.directPapers(branch).has(node.paper_id))branch=[...treePath(model,node.id)].reverse().find(id=>['field','unclassified','root'].includes(model.nodes.get(id).kind))||model.root;
  if(branch!==this.branch){this.branch=branch;this.limit=PAGE_SIZE;this.showAll=false;}
  if(node.paper_id){
   const items=!this.showAll&&this.semanticChildren(this.branch).length?this.directPapers(this.branch):this.paperNodes(this.branch);
   const index=[...items.keys()].indexOf(node.paper_id);
   this.limit=Math.max(this.limit,Math.ceil((index+1)/PAGE_SIZE)*PAGE_SIZE);
  }
 }
 semanticChildren(id){const result=[],visit=child=>{const node=this.tree.model.nodes.get(child);if(node.kind==='group'){for(const next of node.children)visit(next);}else if(node.kind!=='paper')result.push(node);};for(const child of this.tree.model.nodes.get(id)?.children||[])visit(child);return result;}
 directPapers(id){const result=new Map(),visit=child=>{const node=this.tree.model.nodes.get(child);if(node.kind==='group'){for(const next of node.children)visit(next);}else if(node.paper_id&&!result.has(node.paper_id))result.set(node.paper_id,node.id);};for(const child of this.tree.model.nodes.get(id)?.children||[])visit(child);return result;}
 openBranch(id){const node=this.tree.model.nodes.get(id);if(node?.kind!=='paper')this.tree.expanded.add(id);this.tree.reveal(id);}
 row(node,depth,{branchesOnly=false}={}){
  const tree=this.tree,row=el('div','corpus-directory-row');row.dataset.nodeId=node.id;row.dataset.kind=node.kind;row.style.setProperty('--tree-depth',Math.min(depth,12));
  row.classList.toggle('is-selected',node.id===tree.selected);row.classList.toggle('is-current-branch',branchesOnly&&node.id===this.branch);
  const children=branchesOnly?this.semanticChildren(node.id).map(n=>n.id):node.children;
  if(children.length){const toggle=tree.button(tree.expanded.has(node.id)?'−':'+',()=>tree.activate(node.id),'corpus-directory-toggle',(tree.expanded.has(node.id)?'收起':'展开')+node.title);toggle.setAttribute('aria-expanded',String(tree.expanded.has(node.id)));toggle.dataset.focusKey='toggle:'+node.id;row.append(toggle);}
  else row.append(el('span','corpus-directory-marker',node.kind==='paper'?'文':'·'));
  const label=tree.button('',()=>this.openBranch(node.id),'corpus-directory-label');label.dataset.layoutNode=node.id;label.dataset.focusKey='label:'+node.id;label.setAttribute('aria-current',String(node.id===tree.selected));label.append(el('span','corpus-directory-title',node.title));
  if(node.kind==='paper'){const meta=paperMeta(tree.model.papers.get(node.paper_id));if(meta)label.append(el('small','corpus-directory-meta',meta));}
  else label.append(el('small','corpus-directory-meta',`${node.count} 篇不同文献`));
  label.onkeydown=event=>{if(event.key==='ArrowRight'&&children.length){event.preventDefault();if(!tree.expanded.has(node.id))tree.activate(node.id);else this.focus(children[0]);}else if(event.key==='ArrowLeft'){event.preventDefault();if(tree.expanded.has(node.id)&&node.id!==tree.model.root)tree.activate(node.id);else if(node.parent)tree.reveal(node.parent);}};
  row.append(label);return row;
 }
 directory(branchesOnly=false){
  const nav=el('nav','corpus-directory');nav.setAttribute('aria-label',branchesOnly?'研究方向目录':'研究方向与论文大纲');nav.dataset.scrollKey=branchesOnly?'directions':'outline';
  const visit=(id,depth)=>{const node=this.tree.model.nodes.get(id);if(branchesOnly&&node.kind==='paper')return;if(branchesOnly&&node.kind==='group'){for(const child of node.children)visit(child,depth);return;}nav.append(this.row(node,depth,{branchesOnly}));if(this.tree.expanded.has(id))for(const child of node.children)visit(child,depth+1);};visit(this.tree.model.root,0);return nav;
 }
 render(changingMode=false){
  if(!this.tree.root||this.mode==='logic')return;
  this.synchronizeBranch();const focused=document.activeElement?.closest('[data-focus-key]')?.dataset.focusKey;
  if(!changingMode)this.rememberScroll();
  this.browse.replaceChildren();
  if(this.mode==='outline')this.browse.append(this.directory());
  else{
   const left=el('section','corpus-directions-pane');left.append(el('h3','','研究方向'),this.directory(true));
   const middle=el('section','corpus-papers-pane'),branch=this.tree.model.nodes.get(this.branch),all=[...this.paperNodes(this.branch)],children=this.semanticChildren(this.branch),items=children.length&&!this.showAll?[...this.directPapers(this.branch)]:all,head=el('header','corpus-papers-heading');head.append(el('h3','',branch.title),el('p','',children.length&&!this.showAll?`汇总 ${all.length} 篇 · 先按 ${children.length} 个子类缩小范围`:`共 ${all.length} 篇 · 当前显示 ${Math.min(this.limit,all.length)} 篇`));middle.append(head);
   if(children.length){const toggle=this.tree.button(this.showAll?'返回子类导航':`查看本类全部 ${all.length} 篇`,()=>{this.showAll=!this.showAll;this.limit=PAGE_SIZE;this.render();},'text-button corpus-show-all');head.append(toggle);}
   const path=el('nav','corpus-column-path');path.setAttribute('aria-label','当前分类路径');for(const id of treePath(this.tree.model,this.branch)){const node=this.tree.model.nodes.get(id),button=this.tree.button(node.title,()=>this.tree.reveal(id),'library-tree-breadcrumb');path.append(button);}
   const list=el('div','corpus-column-papers');list.dataset.scrollKey='papers:'+this.branch;
   if(children.length&&!this.showAll){const navigation=el('nav','corpus-subdirections');navigation.setAttribute('aria-label','当前分类的具体子类');for(const child of children){const button=this.tree.button('',()=>this.openBranch(child.id),'corpus-subdirection');button.append(el('strong','',child.title),el('span','',`${child.count} 篇 →`));if(child.description)button.append(el('small','',child.description));navigation.append(button);}list.append(navigation);if(items.length)list.append(el('p','corpus-direct-heading',`直接归入本层 ${items.length} 篇`));else list.append(el('p','library-tree-tip','先选择子类，或在上方组合研究问题与研究对象。'));}
   for(const [pid,id]of items.slice(0,this.limit)){const paper=this.tree.model.papers.get(pid),button=this.tree.button('',()=>this.tree.reveal(id),'corpus-paper-choice');button.dataset.layoutNode=id;button.dataset.focusKey='paper:'+id;button.classList.toggle('is-selected',this.tree.model.nodes.get(this.tree.selected)?.paper_id===pid);button.setAttribute('aria-current',String(this.tree.model.nodes.get(this.tree.selected)?.paper_id===pid));button.append(el('span','',paper.title||pid),el('small','',paperMeta(paper)),el('small','corpus-paper-status',paper.reading_id?'已有解读':paper.pdf_available?'PDF 可读':'暂无可读 PDF'));list.append(button);}
   if(this.limit<items.length)list.append(this.tree.button(`再显示 ${Math.min(PAGE_SIZE,items.length-this.limit)} 篇`,()=>{this.limit+=PAGE_SIZE;this.render();},'button secondary corpus-papers-more'));
   if(!all.length)list.append(el('p','library-tree-tip','当前分支尚无文献。'));
   middle.append(path,list);this.browse.append(left,middle);
  }
  this.restoreScroll();if(focused){const button=[...this.browse.querySelectorAll('[data-focus-key]')].find(node=>node.dataset.focusKey===focused);button?.focus({preventScroll:true});}
 }
 select(id){this.synchronizeBranch();if(this.mode==='logic')return;this.render();}
 focus(id){if(this.mode==='logic')return;const button=[...this.browse.querySelectorAll('[data-layout-node]')].find(node=>node.dataset.layoutNode===id);button?.scrollIntoView({block:'nearest',inline:'nearest'});button?.focus({preventScroll:true});}
 destroy(){this.bar.remove();this.hint.remove();this.browse.remove();this.members.clear();}
}
