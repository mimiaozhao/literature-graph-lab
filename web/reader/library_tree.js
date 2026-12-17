import {el} from './ui.js';
import {batchDisplayName} from './library_labels.js?v=20261024-batch-labels';

const BRANCH_SIZE=40,MAX_VISIBLE=600,ZOOM_STEP=1.12;
const array=value=>Array.isArray(value)?value:[];
const authorText=paper=>typeof paper.authors==='string'?paper.authors:array(paper.authors).map(a=>typeof a==='string'?a:a?.name||a?.display_name||'').filter(Boolean).join(' · ');
const tagText=tag=>typeof tag==='string'?tag:tag?.label||tag?.tag||'';
const sourceLabels={zotero:'Zotero 标签',source:'来源关键词',keyword:'来源关键词',user:'个人标签',reading:'已完成解读补充',paper:'文献关键词',annotation:'个人标签','metadata:tags':'来源标签','metadata:keywords':'来源关键词','metadata:subjects':'来源学科','metadata:concepts':'来源概念','metadata:fields_of_study':'来源研究领域'};

/** Each mode uses explicit saved membership. Old collection names, review
 * headings and near-identical paper titles are not research-field evidence. */
export function buildLibraryTree(data={},mode='fields'){
 const nodes=new Map(),papers=new Map(),occurrences=new Map(),memberships=new Map();let seq=0;
 const add=(kind,title,parent=null,extra={})=>{const node={id:'lt-'+seq++,kind,title:String(title||'未命名'),parent,children:[],count:0,...extra};nodes.set(node.id,node);if(parent)nodes.get(parent).children.push(node.id);return node;};
 const root=add('root','现有文献');
 for(const paper of array(data.papers))if(paper?.id!=null&&!papers.has(String(paper.id)))papers.set(String(paper.id),{...paper,id:String(paper.id)});
 const isBatch=mode==='batches',records=new Map(array(isBatch?data.batches:data.fields).filter(r=>r?.id!=null).map(r=>[String(r.id),r]));
 for(const [id,record]of records)memberships.set(id,add(isBatch?'batch':'field',isBatch?batchDisplayName(record):record.title,null,{membership_id:id,field_id:isBatch?null:id,batch_id:isBatch?id:null,full_title:isBatch?String(record.title||record.id||''):null,level:record.level,description:record.description||'',created_at:record.created_at,origin:record.kind}));
 for(const [id,record]of records){
  const node=memberships.get(id),parentId=isBatch||record.parent_id==null?null:String(record.parent_id);let parent=memberships.get(parentId),cursor=parentId,seen=new Set([id]);
  while(parent&&cursor!=null){if(seen.has(cursor)){parent=null;break;}seen.add(cursor);const next=records.get(cursor);cursor=next?.parent_id==null?null:String(next.parent_id);}
  node.parent=(parent||root).id;nodes.get(node.parent).children.push(node.id);
 }
 const unclassified=add('unclassified',isBatch?'未记录入库批次':'待领域分类',root.id);
 for(const paper of papers.values()){
  const parents=[...new Set(array(isBatch?paper.batch_ids:paper.field_ids).map(String))].map(id=>memberships.get(id)).filter(Boolean);
  for(const parent of parents.length?parents:[unclassified]){const node=add('paper',paper.title||paper.doi||paper.id,parent.id,{paper_id:paper.id,pdf_available:!!paper.pdf_available,reading_id:paper.reading_id||null});if(!occurrences.has(paper.id))occurrences.set(paper.id,[]);occurrences.get(paper.id).push(node.id);}
 }
 const sets=new Map();
 const count=id=>{const node=nodes.get(id),ids=new Set(node.paper_id?[node.paper_id]:[]);for(const child of node.children)for(const paper of count(child))ids.add(paper);node.count=ids.size;sets.set(id,ids);return ids;};count(root.id);
 for(const node of nodes.values())node.children=node.children.filter(id=>nodes.get(id).count>0);
 if(isBatch)root.children.sort((a,b)=>{const x=nodes.get(a),y=nodes.get(b);if(x.kind==='unclassified')return 1;if(y.kind==='unclassified')return -1;return String(y.created_at||'').localeCompare(String(x.created_at||''))||x.title.localeCompare(y.title,'zh-CN');});
 for(const node of [...nodes.values()])while(node.children.length>BRANCH_SIZE){
  const children=node.children.slice();node.children=[];
  for(let start=0;start<children.length;start+=BRANCH_SIZE){const slice=children.slice(start,start+BRANCH_SIZE),onlyPapers=slice.every(id=>nodes.get(id).kind==='paper');const group=add('group',`${onlyPapers?'文献':'分支'} ${start+1}–${Math.min(start+BRANCH_SIZE,children.length)}`,node.id);const ids=new Set();for(const child of slice){nodes.get(child).parent=group.id;group.children.push(child);for(const id of sets.get(child)||[])ids.add(id);}group.count=ids.size;sets.set(group.id,ids);}
 }
 return {nodes,papers,occurrences,root:root.id,counts:data.counts||{},total:papers.size,mode:isBatch?'batches':'fields'};
}

export function treePath(model,id){const path=[],seen=new Set();while(id&&model.nodes.has(id)&&!seen.has(id)){seen.add(id);path.unshift(id);id=model.nodes.get(id).parent;}return path;}

// Approximate display columns for Latin/CJK text. Explicit lines keep the box
// height, line height and tree spacing in agreement at every zoom level.
export function wrapTreeLabel(value,columns=28,maxLines=4){
 const text=String(value||'').replace(/\s+/g,' ').trim(),tokens=text.match(/[\p{Script=Latin}\p{Number}]+(?:[-‐‑–—/.'’][\p{Script=Latin}\p{Number}]+)*[,;:!?)\]]*|\s+|[^\s]/gu)||[],lines=[];
 const size=char=>/[\u0000-\u00ff]/.test(char)?0.56:1,measure=word=>Array.from(word).reduce((sum,char)=>sum+size(char),0);let line='',width=0,space=false;
 const flush=()=>{if(line)lines.push(line.trim());line='';width=0;};
 for(const token of tokens){
  if(/^\s+$/.test(token)){space=!!line;continue;}
  const tokenWidth=measure(token),gap=space&&line?' ':'';
  if(tokenWidth<=columns){if(line&&width+measure(gap)+tokenWidth>columns)flush();if(line&&space){line+=' ';width+=0.56;}line+=token;width+=tokenWidth;}
  else{
   // A single word longer than the entire node is the only Latin token that
   // may need to split. Ordinary words and hyphenated terms stay intact.
   flush();for(const char of Array.from(token)){if(line&&width+size(char)>columns)flush();line+=char;width+=size(char);}
  }
  space=false;
 }
 flush();if(!lines.length)return '';
 if(lines.length>maxLines){const shown=lines.slice(0,maxLines);let last=shown[maxLines-1].replace(/[\s,.，。;；]+$/,'');
  while(last&&measure(last)+1>columns){const word=last.match(/[\p{Script=Latin}\p{Number}]+(?:[-‐‑–—/.'’][\p{Script=Latin}\p{Number}]+)*$/u);last=word?last.slice(0,-word[0].length).trimEnd():Array.from(last).slice(0,-1).join('');}
  shown[maxLines-1]=last+'…';return shown.join('\n');
 }
 return lines.join('\n');
}

export function nodePresentation(node,expanded=false){
 const paper=node.kind==='paper',root=node.kind==='root',width=paper?334:root?242:292,fontSize=root?22:18;
 const title=wrapTreeLabel(node.title,paper?17:root?9:14,paper?4:3);
 const label=paper?title:`${node.children.length?(expanded?'− ':'+ '):''}${title}\n${node.count} 篇`;
 return {label,width,fontSize,height:Math.max(root?88:76,label.split('\n').length*fontSize*1.25+24)};
}

export function visibleTree(model,expanded=new Set(),present=nodePresentation){
 const nodes=[],edges=[],sizes=new Map(),widths=[];
 const measure=(id,depth)=>{const node=model.nodes.get(id),presentation=present(node,expanded.has(id));widths[depth]=Math.max(widths[depth]||0,presentation.width);const children=expanded.has(id)?node.children:[];const heights=children.map(child=>measure(child,depth+1));const height=Math.max(presentation.height,heights.reduce((sum,n)=>sum+n,0)+Math.max(0,children.length-1)*24);sizes.set(id,{height,presentation});return height;};
 measure(model.root,0);const columns=[0];for(let i=1;i<widths.length;i++)columns[i]=columns[i-1]+widths[i-1]/2+84+widths[i]/2;
 const visit=(id,depth,top)=>{const node=model.nodes.get(id),{height,presentation}=sizes.get(id),item={...node,...presentation,depth,x:columns[depth],y:top+height/2};nodes.push(item);const children=expanded.has(id)?node.children:[];let cursor=top+(height-children.reduce((sum,child)=>sum+sizes.get(child).height,0)-Math.max(0,children.length-1)*24)/2;for(const child of children){visit(child,depth+1,cursor);cursor+=sizes.get(child).height+24;edges.push({id:'edge-'+child,source:id,target:child});}};
 visit(model.root,0,0);return {nodes,edges};
}

export class LibraryTree{
 constructor({onPaper=()=>{},onRead=()=>{},onMode=()=>{},onEvidence=null}={}){this.onPaper=onPaper;this.onRead=onRead;this.onMode=onMode;this.onEvidence=onEvidence;this.searchLimit=30;this.mode='fields';}
 mount(container,data){
  this.destroy();this.container=container;this.data=data;this.model=buildLibraryTree(data,this.mode);this.expanded=new Set([this.model.root]);this.selected=this.model.root;this.searchLimit=30;
  const root=this.root=el('section','library-tree-view');root.setAttribute('aria-label','可缩放文献分类树');
  const heading=el('div','library-tree-heading'),headingText=el('div');headingText.append(el('span','eyebrow','LIBRARY AT A GLANCE'),el('h2','','文献领域与入库树'));this.enlarge=this.button('放大视图',()=>this.toggleEnlarge(),'library-tree-enlarge');this.enlarge.setAttribute('aria-pressed','false');heading.append(headingText,this.enlarge);
  this.modes=el('div','library-tree-modes');this.modes.setAttribute('aria-label','树图分类方式');for(const [mode,label]of [['fields','按领域标签'],['batches','按入库批次']]){const b=this.button(label,()=>this.setMode(mode,true));b.dataset.mode=mode;b.setAttribute('aria-pressed',String(mode===this.mode));this.modes.append(b);}
  this.description=el('p','library-tree-description');this.describe();
  const tools=el('div','library-tree-toolbar'),zoom=el('div','library-tree-zoom');this.scale=el('span','library-tree-scale','100%');this.scale.setAttribute('aria-live','off');zoom.append(this.button('−',()=>this.zoomBy(1/ZOOM_STEP),'','缩小树图'),this.scale,this.button('+',()=>this.zoomBy(ZOOM_STEP),'','放大树图'),this.button('100% 阅读',()=>this.readable()),this.button('适合画布',()=>this.fit()),this.button('收起分支',()=>this.collapse()));
  const form=el('form','library-tree-search');this.searchInput=el('input');this.searchInput.type='search';this.searchInput.placeholder='标题、作者、DOI、领域或真实标签';this.searchInput.setAttribute('aria-label','在文献树中查找论文');const search=el('button','button secondary','查找');search.type='submit';form.append(this.searchInput,search);form.onsubmit=event=>{event.preventDefault();this.searchLimit=30;this.search();};this.searchInput.oninput=()=>{clearTimeout(this.searchTimer);this.searchTimer=setTimeout(()=>{this.searchLimit=30;this.search();},180);};tools.append(zoom,form);
  this.results=el('div','library-tree-search-results');this.results.hidden=true;
  const layout=el('div','library-tree-layout');this.canvas=el('div','library-tree-canvas');this.canvas.tabIndex=0;this.canvas.setAttribute('aria-label','文献树图，滚轮缓慢缩放、拖动平移，点击分支展开；右侧目录可以查阅全部文献');this.canvas.onkeydown=event=>{if(['+','=','-','Home','0'].includes(event.key)){event.preventDefault();if(event.key==='Home')this.fit();else if(event.key==='0')this.readable();else this.zoomBy(event.key==='-'?1/ZOOM_STEP:ZOOM_STEP);}};
  this.side=el('aside','library-tree-inspector');this.side.setAttribute('aria-label','文献树节点详情');layout.append(this.canvas,this.side);
  this.status=el('p','library-tree-status');this.status.setAttribute('role','status');this.footer=el('p','library-tree-footer');root.append(heading,this.modes,this.description,tools,this.results,layout,this.status,this.footer);container.replaceChildren(root);
  this.escape=event=>{if(event.key==='Escape'&&root.classList.contains('is-enlarged'))this.toggleEnlarge();};document.addEventListener('keydown',this.escape);
  if(globalThis.cytoscape){this.cy=globalThis.cytoscape({container:this.canvas,elements:[],layout:{name:'preset'},minZoom:0.04,maxZoom:2.4,wheelSensitivity:0.055,boxSelectionEnabled:false,autoungrabify:true,style:[
   {selector:'node',style:{shape:'round-rectangle',width:'data(width)',height:'data(height)','background-color':'#e4eee4','border-color':'#bad1bf','border-width':1.3,label:'data(label)',color:'#294a37','font-family':'system-ui, sans-serif','font-size':'data(fontSize)','font-weight':550,'line-height':1.25,'text-wrap':'wrap','text-max-width':316,'text-valign':'center','text-halign':'center'}},
   {selector:'node[kind="root"]',style:{'background-color':'#315c45',color:'#fff','font-weight':650}},
   {selector:'node[kind="field"][level=1],node[kind="batch"],node[kind="unclassified"]',style:{'background-color':'#c7dcc9','font-weight':650}},
   {selector:'node[kind="paper"]',style:{'background-color':'#fbfcf6','border-color':'#a9c3af','font-weight':500}},
   {selector:'node[kind="paper"][!pdf_available]',style:{'background-color':'#f4f1e9','border-color':'#d9ceb9','border-style':'dashed',color:'#6c6557'}},
   {selector:'node.selected',style:{'border-color':'#2e754f','border-width':3,'overlay-opacity':0}},
   {selector:'edge',style:{width:1.6,'line-color':'#b5cbb9','curve-style':'taxi','taxi-direction':'rightward','taxi-turn':'50%','target-arrow-shape':'none'}}
  ]});this.cy.on('tap','node',event=>this.activate(event.target.id()));this.cy.on('zoom',()=>this.updateScale());}
  else this.canvas.append(el('p','library-tree-fallback','树图组件暂不可用，仍可使用右侧目录和上方查找查阅全部文献。'));
  this.lastCanvasSize={width:this.canvas.clientWidth,height:this.canvas.clientHeight};this.observer=globalThis.ResizeObserver?new ResizeObserver(()=>this.resize()):null;this.observer?.observe(this.canvas);
  this.render(true);this.inspect(this.model.root);root.dataset.ready='true';return this;
 }
 button(label,handler,className='',ariaLabel=null){const b=el('button',className||'button secondary',label);b.type='button';if(ariaLabel)b.setAttribute('aria-label',ariaLabel);b.onclick=handler;return b;}
 describe(){this.description.textContent=this.mode==='fields'?'优先使用已有真实标签；无法归类时，再从已完成解读补充一级、二级、三级研究领域。同一文献可属于多个领域，右侧区分标签来源并可查阅依据，未能归类的记录单独收纳。':'按实际入库来源与批次查阅文献，同一文献可出现在多个批次中。批次连线表示入库归属，不代表论文之间的科学关联。';}
 setMode(mode,notify=false){mode=mode==='batches'?'batches':'fields';if(mode===this.mode)return;const paper=this.model?.nodes.get(this.selected)?.paper_id;this.mode=mode;if(this.root&&this.data){this.model=buildLibraryTree(this.data,mode);this.expanded=new Set([this.model.root]);this.selected=this.model.root;this.modes.querySelectorAll('button').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.mode===mode)));this.describe();this.render(true);this.inspect(this.selected);this.search();if(paper)this.revealPaper(paper);else this.status.textContent=mode==='fields'?'正在按真实领域标签浏览。':'正在按实际入库批次浏览。';}if(notify)this.onMode(mode);}
 presentation(node,expanded){return nodePresentation(node,expanded);}
 render(initial=false,anchorId=null){
  const anchor=this.cy&&anchorId?this.cy.getElementById(anchorId):null,position=anchor?.length?{...anchor.renderedPosition()}:null,level=this.cy?.zoom();const view=visibleTree(this.model,this.expanded,(node,expanded)=>this.presentation(node,expanded));this.visible=view;
  if(this.cy){this.cy.batch(()=>{this.cy.elements().remove();this.cy.add([...view.nodes.map(node=>({data:{id:node.id,kind:node.kind,level:node.level,pdf_available:node.pdf_available,label:node.label,width:node.width,height:node.height,fontSize:node.fontSize},position:{x:node.x,y:node.y},classes:node.id===this.selected?'selected':''})),...view.edges.map(edge=>({data:edge}))]);});if(position){const next=this.cy.getElementById(anchorId).position();this.cy.pan({x:position.x-next.x*level,y:position.y-next.y*level});}else if(initial){this.fit();if(this.cy.zoom()<0.75){this.cy.zoom(0.85);const root=this.cy.getElementById(this.model.root).position();this.cy.pan({x:145-root.x*0.85,y:this.canvas.clientHeight/2-root.y*0.85});}}}
  this.footer.textContent=`共 ${this.model.total} 篇不同文献 · 当前展开 ${view.nodes.length} 个节点。${this.mode==='fields'?'论文可归入多个领域':'论文可出现在多个入库批次'}，分支篇数不能直接相加。`;this.updateScale();
 }
 fit(){if(!this.cy)return;this.cy.resize();this.cy.fit(undefined,35);if(this.cy.zoom()>1)this.cy.zoom(1);this.cy.center();this.updateScale();}
 readable(){if(!this.cy)return;this.cy.zoom(1);this.cy.center(this.cy.getElementById(this.selected));this.updateScale();this.status.textContent='已切换为 100% 阅读大小，拖动画布可查看相邻分支。';}
 resize(){
  if(!this.cy||!this.canvas.clientWidth||!this.canvas.clientHeight)return;
  const next={width:this.canvas.clientWidth,height:this.canvas.clientHeight},before=this.lastCanvasSize;
  if(!before?.width||!before?.height){
   this.lastCanvasSize=next;this.fit();return;
  }
  const level=this.cy.zoom(),pan=this.cy.pan();
  this.cy.resize();
  this.cy.pan({x:pan.x+(next.width-before.width)/2,y:pan.y+(next.height-before.height)/2});
  this.lastCanvasSize=next;
 }
 updateScale(){if(this.scale&&this.cy)this.scale.textContent=Math.round(this.cy.zoom()*100)+'%';}
 zoomBy(factor){if(!this.cy)return;this.cy.zoom({level:Math.max(this.cy.minZoom(),Math.min(this.cy.maxZoom(),this.cy.zoom()*factor)),renderedPosition:{x:this.canvas.clientWidth/2,y:this.canvas.clientHeight/2}});this.updateScale();}
 collapse(){this.expanded=new Set([this.model.root]);this.selected=this.model.root;this.render(true);this.inspect(this.model.root);this.status.textContent='已收起到首层分支，可逐层展开。';}
 activate(id){const node=this.model.nodes.get(id);if(!node)return;this.selected=id;if(node.kind!=='paper'&&node.children.length){if(this.expanded.has(id)&&id!==this.model.root)this.expanded.delete(id);else this.expanded.add(id);if(visibleTree(this.model,this.expanded).nodes.length>MAX_VISIBLE){this.expanded.delete(id);this.status.textContent='当前展开内容较多，请先收起其他分支，或使用查找定位论文。';}else this.status.textContent=this.expanded.has(id)?`已展开“${node.title}”，视角和字号保持不变。`:`已收起“${node.title}”。`;this.render(false,id);}this.highlight(id);this.inspect(id);}
 highlight(id){if(!this.cy)return;this.cy.nodes().removeClass('selected');this.cy.getElementById(id).addClass('selected');}
 revealPaper(pid){const id=this.model.occurrences.get(String(pid))?.[0];if(id){this.reveal(id);if(this.results)this.results.hidden=true;}}
 reveal(id){const path=treePath(this.model,id);for(const parent of path.slice(0,-1))this.expanded.add(parent);if(visibleTree(this.model,this.expanded).nodes.length>MAX_VISIBLE)this.expanded=new Set(path.slice(0,-1));this.selected=id;this.render(false);this.inspect(id);this.focusNode(id);this.status.textContent='已定位：'+this.model.nodes.get(id).title;}
 focusNode(id){if(!this.cy)return;const node=this.cy.getElementById(id);if(!node.length)return;if(this.cy.zoom()<0.85)this.cy.zoom(0.85);this.cy.center(node);this.highlight(id);}
 inspect(id){
  const node=this.model.nodes.get(id);if(!node)return;this.side.replaceChildren();const crumb=el('div','library-tree-path');for(const ancestor of treePath(this.model,id).slice(0,-1)){const n=this.model.nodes.get(ancestor),b=this.button(n.title,()=>{this.inspect(ancestor);this.selected=ancestor;this.highlight(ancestor);},'library-tree-breadcrumb');crumb.append(b,el('span','','/'));}this.side.append(crumb,el('h3','',node.title));
  if(node.kind==='paper'){
   const paper=this.model.papers.get(node.paper_id),meta=[paper.year,authorText(paper)].filter(Boolean).join(' · ');if(meta)this.side.append(el('p','library-tree-meta',meta));if(paper.doi)this.side.append(el('p','library-tree-doi','DOI '+paper.doi));
   const badges=el('div','library-tree-badges');badges.append(el('span',paper.pdf_available?'has-pdf':'no-pdf',paper.pdf_available?'PDF 可读':'暂无可读 PDF'));if(paper.reading_id)badges.append(el('span','','已有解读'));if(paper.starred)badges.append(el('span','','已收藏'));const readLabels={unread:'未读',reading:'阅读中',read:'已读'};if(readLabels[paper.reading_state])badges.append(el('span','',readLabels[paper.reading_state]));this.side.append(badges);
   const actions=el('div','library-tree-paper-actions');actions.append(this.button('文献详情',()=>this.invoke(this.onPaper,paper.id),'button secondary'));const read=this.button(paper.reading_id?(paper.pdf_available?'打开 PDF / 解读':'查看已有解读'):'打开 PDF',()=>this.invoke(this.onRead,paper.id),'button primary');read.disabled=!paper.pdf_available&&!paper.reading_id;read.title=paper.reading_id?'打开已有阅读成果及其保留原文':paper.pdf_available?'打开原文':'此记录尚无可读 PDF，可先打开文献详情';actions.append(read);this.side.append(actions);
   const paths=this.model.occurrences.get(paper.id)||[];if(paths.length>1){this.side.append(el('h4','',this.mode==='fields'?'所属领域':'所属入库批次'));for(const occurrence of paths){const parent=treePath(this.model,occurrence).slice(1,-1).map(n=>this.model.nodes.get(n)).filter(n=>n.kind!=='group');this.side.append(this.button(parent.map(n=>n.title).join(' / '),()=>this.reveal(occurrence),'library-tree-child'));}}
   this.evidence(paper);
   return;
  }
  const prefix=node.kind==='field'&&node.level?`${['','一级领域','二级领域','三级领域'][node.level]||'领域'} · `:'';this.side.append(el('p','library-tree-meta',`${prefix}${node.count} 篇不同文献 · ${node.children.length} 个直接分支`));if(node.created_at){const date=new Date(node.created_at);this.side.append(el('p','library-tree-meta','批次创建：'+(Number.isNaN(+date)?node.created_at:date.toLocaleString('zh-CN'))));}if(node.description)this.side.append(el('p','library-tree-meta',node.description));if(node.kind==='root')this.side.append(el('p','library-tree-tip','滚轮缓慢缩放，拖动空白处平移。点击分支展开时保留当前位置和字号；“适合画布”查看全貌，“100% 阅读”恢复清晰字号。'));
  if(node.kind==='batch'&&node.full_title){const details=el('details','library-tree-batch-request');details.append(el('summary','','查看完整批次说明'),el('p','',node.full_title));this.side.append(details);}
  if(node.id!==this.model.root&&node.children.length){const toggle=this.button(this.expanded.has(id)?'收起这个分支':'展开这个分支',()=>this.activate(id),'button secondary');toggle.setAttribute('aria-expanded',String(this.expanded.has(id)));this.side.append(toggle);}
  const children=el('nav','library-tree-children');children.setAttribute('aria-label',node.title+'的子项');for(const childId of node.children){const child=this.model.nodes.get(childId),b=this.button('',()=>{if(child.kind==='paper')this.reveal(childId);else{const path=treePath(this.model,childId);for(const p of path.slice(0,-1))this.expanded.add(p);this.render(false,id);this.activate(childId);this.focusNode(childId);}},'library-tree-child');b.append(el('span','',child.title),el('small','',child.kind==='paper'?(child.pdf_available?'PDF':'暂无 PDF'):`${child.count} 篇 →`));children.append(b);}this.side.append(children);if(!node.children.length)this.side.append(el('p','library-tree-tip','当前范围内还没有文献。'));
 }
 evidence(paper){
  const tags=array(paper.tags).map(tag=>({...((typeof tag==='object'&&tag)?tag:{}),label:tagText(tag),source:typeof tag==='string'?'':tag.source})).filter(t=>t.label);
  const original=tags.filter(t=>t.source!=='reading'),derived=tags.filter(t=>t.source==='reading');
  if(original.length){this.side.append(el('h4','','原有标签与来源'));const list=el('ul','library-tree-tag-evidence');for(const tag of original)list.append(el('li','',`${tag.label}${tag.source?' · '+(sourceLabels[tag.source]||tag.source):''}`));this.side.append(list);}
  if(derived.length){this.side.append(el('h4','library-tree-derived-heading','已完成解读补充（机器归纳）'));const list=el('ul','library-tree-tag-evidence library-tree-derived-tags');for(const tag of derived)list.append(el('li','',tag.label));this.side.append(list);}
  const evidence=array(paper.field_evidence);
  if(evidence.length&&this.mode==='fields'){
   this.side.append(el('h4','','领域归类依据'));const list=el('ul','library-tree-tag-evidence library-tree-classification-evidence');
   for(const item of evidence){const field=array(this.data.fields).find(f=>String(f.id)===String(item.field_id)),row=el('li',item.source==='reading'?'library-tree-derived-evidence':'');row.append(el('span','',`${item.tag||item.label||'已保存标签'} → ${field?.title||'领域标签'}`));
    if(item.source==='reading'){
     row.append(el('span','library-tree-derived-label','已完成解读补充 · 机器归纳'));
     const method=item.derivation_kind==='validated_card_concept'?'已校验知识卡中的概念匹配':'已完成解读内容匹配';
     const location=[item.card_id?'知识卡 '+item.card_id:'',item.page?'第 '+item.page+' 页':''].filter(Boolean).join(' · ');row.append(el('p','library-tree-evidence-meta',[method,item.status==='machine_derived_not_human_verified'?'未经人工核定':'',location].filter(Boolean).join(' · ')));
     if(item.quote)row.append(el('blockquote','library-tree-evidence-quote',String(item.quote).length>280?String(item.quote).slice(0,279)+'…':String(item.quote)));
     if(item.reading_id){const open=this.button('查看标签依据',()=>this.invoke(this.onEvidence,{...item,paper_id:paper.id}),'text-button library-tree-evidence-open');open.disabled=typeof this.onEvidence!=='function';open.title='打开保存的解读版本，核对标签来源和对应知识卡';row.append(open);}
    }else if(item.source)row.append(el('span','library-tree-evidence-source',sourceLabels[item.source]||item.source));list.append(row);
   }
   this.side.append(list);if(evidence.some(item=>item.source==='reading'))this.side.append(el('p','library-tree-tip','解读补充标签用于文献整理，来自保存的阅读内容；原有标签保持不变。可打开依据核对具体语境。'));
  }else if(this.mode==='fields'&&!array(paper.field_ids).length)this.side.append(el('p','library-tree-tip',original.length?'这些真实标签尚未映射到研究领域，且没有可用的解读补充依据；未按标题或收藏夹名称猜测归类。':'此文献尚无可用领域标签或解读补充依据，可在文献详情中补充真实研究标签。'));
 }
 async invoke(callback,id){try{if(this.root.classList.contains('is-enlarged'))this.toggleEnlarge();await callback(id);}catch(error){this.status.textContent=error?.message||String(error);}}
 search(){
  const query=this.searchInput.value.trim().toLocaleLowerCase();this.results.replaceChildren();this.results.hidden=!query;if(!query)return;
  const matches=[...this.model.papers.values()].filter(p=>{const paths=(this.model.occurrences.get(p.id)||[]).flatMap(id=>treePath(this.model,id).map(n=>this.model.nodes.get(n)).filter(n=>['field','batch'].includes(n.kind)).flatMap(n=>[n.title,n.full_title]));return [p.title,p.doi,authorText(p),...array(p.tags).map(tagText),...paths].some(value=>String(value||'').toLocaleLowerCase().includes(query));});const header=el('div','library-tree-search-heading');header.append(el('strong','',`找到 ${matches.length} 篇文献`),this.button('清除',()=>{this.searchInput.value='';this.search();this.searchInput.focus();},'text-button'));this.results.append(header);
  if(!matches.length)this.results.append(el('p','library-tree-tip','没有找到匹配的文献、领域、批次或真实标签。'));
  const list=el('div','library-tree-search-list');for(const p of matches.slice(0,this.searchLimit)){const b=this.button('',()=>this.revealPaper(p.id),'library-tree-search-hit');b.append(el('span','',p.title||p.id),el('small','',[p.year,p.pdf_available?'PDF 可读':'暂无 PDF',p.doi].filter(Boolean).join(' · ')));list.append(b);}this.results.append(list);if(matches.length>this.searchLimit)this.results.append(this.button(`再显示 ${Math.min(30,matches.length-this.searchLimit)} 篇`,()=>{this.searchLimit+=30;this.search();},'button secondary'));
 }
 toggleEnlarge(){const enabled=this.root.classList.toggle('is-enlarged');this.enlarge.textContent=enabled?'退出大图':'放大视图';this.enlarge.setAttribute('aria-pressed',String(enabled));requestAnimationFrame(()=>{if(this.root)this.resize();});}
 destroy(){clearTimeout(this.searchTimer);this.observer?.disconnect();if(this.escape)document.removeEventListener('keydown',this.escape);this.cy?.destroy();this.cy=null;this.root?.remove();this.root=null;this.lastCanvasSize=null;}
}
