import {el} from './ui.js';
import {treePath} from './library_tree.js?v=20261212-map';

const AXES={object:new Set(['object']),question:new Set(['question','mechanism'])};
const normalize=value=>String(value??'').normalize('NFKC').toLowerCase().replace(/[\u00ad\u200b\ufeff]/g,'').replace(/[‐‑‒–—−]/g,'-').trim();
// Keep meaningful punctuation in decimal values, DOI fragments and names like C++.
const words=value=>normalize(value).normalize('NFD').replace(/\p{M}/gu,'')
 .replace(/\.(?![\p{L}\p{N}])/gu,' ').replace(/[^\p{L}\p{N}.+#]+/gu,' ').trim();
export const authorText=paper=>Array.isArray(paper.authors)?paper.authors.map(a=>typeof a==='string'?a:a?.name||a?.display_name||[a?.given||a?.firstName,a?.family||a?.lastName].filter(Boolean).join(' ')).filter(Boolean).join(' · '):paper.authors||'';

function doiText(value){
 let doi=normalize(value).replace(/^(?:doi\s*:?\s*)?(?:https?:\/\/)?(?:dx\.)?doi\.org\//,'').replace(/^doi\s*:\s*/,'');
 if(!/^10\.\d{4,9}(?:\/|%2f)/.test(doi))return '';
 doi=doi.split(/[?#]/)[0];
 try{doi=decodeURIComponent(doi);}catch{} // Incomplete percent escapes while typing.
 return normalize(doi).replace(/[.,;，。；]+$/,'');
}

function paperText(p){
 const doi=doiText(p.doi),title=words(p.title);
 return {doi,title,text:[title,words(authorText(p)),words(p.year),words(p.doi)].join(' '),paths:[]};
}

/** Cache metadata and the published paths once per snapshot, not once per keystroke. */
export function mapSearchIndex(model){
 const records=new Map();
 for(const [id,p] of model.papers){
  const record=paperText(p);
  record.paths=model.occurrences.get(id).map(nodeId=>{
   const nodes=treePath(model,nodeId).map(n=>model.nodes.get(n)).filter(n=>n.kind==='field'||n.kind==='unclassified');
   const title=nodes.map(n=>n.title).join(' / ');
   return {nodeId,title,text:words(title),ancestors:nodes.map(n=>n.id),fields:nodes.map(n=>n.field_id)};
  });
  record.text+=' '+record.paths.map(n=>n.text).join(' ');
  records.set(id,record);
 }
 return records;
}

export function mapQuery(value){
 const query=normalize(value).replace(/\bdoi\s*:\s*/g,'doi:');
 const tokens=query.split(/\s+/),dois=[],rest=[];
 for(const token of tokens){
  const doi=doiText(token);
  if(doi)dois.push({value:doi,exact:!token.startsWith('10.')});
  else rest.push(token);
 }
 const terms=words(rest.join(' ')).split(' ').filter(Boolean);
 return {
  terms,
  matches:record=>!query||((terms.length>0||dois.length>0)&&terms.every(t=>record.text.includes(t))&&
    dois.every(doi=>doi.exact?record.doi===doi.value:record.doi.startsWith(doi.value))),
  exact:record=>dois.length?dois.some(d=>record.doi===d.value):record.title===terms.join(' ')
 };
}

/** Membership comes from the published tree, never title keywords or a domain whitelist. */
export function directionMembership(snapshot){
 const directions=new Map((snapshot.directions||[]).map(d=>[String(d.id),d]));
 const members=new Map([...directions.keys()].map(id=>[id,new Set()]));
 for(const paper of snapshot.papers||[])for(const direction of paper.direction_ids||[]){
  let id=String(direction);const seen=new Set();
  while(directions.has(id)&&!seen.has(id)){seen.add(id);members.get(id).add(String(paper.id));const parent=directions.get(id).parent_id;if(parent==null)break;id=String(parent);}
 }
 return members;
}

export function selectFacetPapers(papers,members,{scope=null,object='',question='',query='',index}={}){
 const search=mapQuery(query);
 return new Set(papers.filter(p=>{
  const id=String(p.id);if(scope&&!scope.has(id))return false;
  if(object&&!members.get(object)?.has(id))return false;
  if(question&&!members.get(question)?.has(id))return false;
  return !query||search.matches(index?.get(id)||paperText(p));
 }).map(p=>String(p.id)));
}

/** Keep original node IDs so layout changes and expanded paths remain stable. */
export function filterTreeModel(model,ids){
 const nodes=new Map(),papers=new Map([...model.papers].filter(([id])=>ids.has(id))),occurrences=new Map();
 const visit=id=>{const original=model.nodes.get(id),members=new Set(),children=[];
  if(original.paper_id&&ids.has(original.paper_id))members.add(original.paper_id);
  for(const child of original.children){const childMembers=visit(child);if(childMembers.size){children.push(child);for(const pid of childMembers)members.add(pid);}}
  if(members.size||id===model.root){nodes.set(id,{...original,children,count:members.size});if(original.paper_id){if(!occurrences.has(original.paper_id))occurrences.set(original.paper_id,[]);occurrences.get(original.paper_id).push(id);}}
  return members;
 };visit(model.root);
 return {...model,nodes,papers,occurrences,total:papers.size};
}

export class DirectionFilters{
 constructor(tree){
  this.tree=tree;this.fullModel=tree.model;this.snapshot=tree.data.snapshot;this.members=directionMembership(this.snapshot);this.axes=new Map();this.scopeId=null;this.values={object:'',question:'',query:''};this.controller=new AbortController();
  this.index=mapSearchIndex(this.fullModel);
  this.panel=el('section','corpus-facet-panel');this.panel.setAttribute('aria-label','组合筛选研究问题与研究对象');
  const heading=el('div','corpus-facet-heading');heading.append(el('strong','','缩小查找范围'));this.scopeLabel=el('span','corpus-facet-scope','范围：全部已发布文献');heading.append(this.scopeLabel);
  this.scopeButton=tree.button('只看当前分类',()=>this.scopeToSelection(),'text-button');this.clearButton=tree.button('清除筛选',()=>this.clear(),'text-button');heading.append(this.scopeButton,this.clearButton);
  const controls=el('div','corpus-facet-controls');this.selects={};
  for(const [axis,label]of [['question','研究问题 / 机制'],['object','研究对象 / 结构']]){
   const wrap=el('label','corpus-facet-field');wrap.append(el('span','',label));const select=el('select');select.setAttribute('aria-label',label);select.onchange=()=>{this.values[axis]=select.value;this.apply();};wrap.append(select);controls.append(wrap);this.selects[axis]=select;
  }
  const wrap=el('label','corpus-facet-field corpus-facet-query');wrap.append(el('span','','按关键词筛选文献'));this.query=el('input');this.query.type='search';this.query.placeholder='题名、方向、作者、年份或 DOI';this.query.setAttribute('aria-label','在当前分类和组合筛选内查找');
  this.query.oninput=event=>{
   clearTimeout(this.timer);
   if(!event.isComposing)this.timer=setTimeout(()=>this.apply(),160);
  };
  this.query.onkeydown=event=>{if(event.key==='Enter'&&!event.isComposing){event.preventDefault();this.apply();}};
  wrap.append(this.query);controls.append(wrap);
  this.result=el('p','corpus-facet-result');this.result.setAttribute('role','status');this.result.setAttribute('aria-live','polite');this.panel.append(heading,controls,this.result);tree.views.bar.after(this.panel);
  for(const direction of this.snapshot.directions||[])if(Array.isArray(direction.facets))this.axes.set(String(direction.id),direction.facets);
  this.renderOptions();this.loadLegacyAxes();
 }
 async loadLegacyAxes(){
  if((this.snapshot.directions||[]).every(d=>Array.isArray(d.facets)&&d.facets.length))return;
  try{
   const response=await fetch('/reader/corpus_facet_axes.json?v=20261030',{signal:this.controller.signal});if(!response.ok)return;const saved=await response.json();
   if(this.controller.signal.aborted||saved.snapshot_id!==this.snapshot.id||saved.corpus_hash!==this.snapshot.corpus_hash)return;
   for(const direction of this.snapshot.directions||[]){const row=saved.directions?.[direction.id];if(row?.title===direction.title&&!this.axes.get(direction.id)?.length)this.axes.set(String(direction.id),row.facets||[]);}
   this.renderOptions();
  }catch{} // Old or independently generated snapshots still expose unlabelled choices.
 }
 scopeMembers(){
  if(!this.scopeId)return null;const result=new Set(),visit=id=>{const n=this.fullModel.nodes.get(id);if(!n)return;if(n.paper_id)result.add(n.paper_id);for(const child of n.children)visit(child);};visit(this.scopeId);return result;
 }
 selection(overrides={}){return selectFacetPapers([...this.fullModel.papers.values()],this.members,{...this.values,index:this.index,scope:this.scopeMembers(),...overrides});}
 renderOptions(){
  const all=this.snapshot.directions||[];let unknown=0;
  for(const d of all)if(!this.axes.get(String(d.id))?.length)unknown++;
  for(const axis of Object.keys(this.selects)){
   const select=this.selects[axis];select.replaceChildren();const any=el('option','',axis==='object'?'全部研究对象 / 结构':'全部研究问题 / 机制');any.value='';select.append(any);
   const candidates=this.selection({[axis]:''}),known=el('optgroup'),unlabelled=el('optgroup');known.label=axis==='object'?'已标注的研究对象与结构':'已标注的研究问题与机制';unlabelled.label='未标注维度的方向（仍可选择）';
   for(const d of all){const facets=this.axes.get(String(d.id))||[],count=[...(this.members.get(String(d.id))||[])].filter(id=>candidates.has(id)).length;
    if(facets.length&&!facets.some(f=>AXES[axis].has(f))&&String(d.id)!==this.values[axis])continue;
    const option=el('option','',`${'　'.repeat(Math.min(4,Math.max(0,(d.level||1)-1)))}${d.title}（${count}）`);option.value=String(d.id);option.disabled=count===0&&option.value!==this.values[axis];(facets.length?known:unlabelled).append(option);
   }
   if(known.children.length)select.append(known);if(unlabelled.children.length)select.append(unlabelled);select.value=this.values[axis];
  }
  const scope=this.scopeMembers(),scopeTotal=scope?.size??this.fullModel.total,selected=this.selection();this.scopeLabel.textContent='范围：'+(this.fullModel.nodes.get(this.scopeId)?.title||'全部已发布文献');
  const unclassified=[...selected].filter(id=>!this.fullModel.papers.get(id)?.direction_ids?.length).length;
  this.result.textContent=`当前 ${selected.size} / ${scopeTotal} 篇 · 两个维度取交集，跨方向文献只计一次。${unknown?` ${unknown} 个方向尚未标注维度，仍可选择。`:''}${unclassified?` 结果含 ${unclassified} 篇待核定或待归纳文献。`:''}`;
  this.clearButton.disabled=!this.scopeId&&!Object.values(this.values).some(Boolean);this.updateSelection();
 }
 updateSelection(){const node=this.fullModel.nodes.get(this.tree.selected);this.scopeButton.disabled=!node||node.id===this.fullModel.root;}
 get active(){return !!this.scopeId||Object.values(this.values).some(Boolean);}
 scopeToSelection(){const path=treePath(this.fullModel,this.tree.selected);this.scopeId=[...path].reverse().find(id=>['field','unclassified'].includes(this.fullModel.nodes.get(id).kind))||null;this.apply();}
 apply(){
  clearTimeout(this.timer);
  this.values.query=this.query.value.trim();
  const tree=this.tree,selected=tree.selected,ids=this.selection();tree.model=filterTreeModel(this.fullModel,ids);
  if(!tree.model.nodes.has(selected))tree.selected=tree.model.nodes.has(this.scopeId)?this.scopeId:tree.model.root;
  tree.views.members.clear();tree.views.limit=30;if(!tree.model.nodes.has(tree.views.branch))tree.views.branch=tree.selected;
  tree.render(true);tree.inspect(tree.selected);this.renderOptions();
  tree.searchLimit=30;
  tree.search();
  tree.status.textContent=this.active?'当前筛选命中 '+ids.size+' 篇文献。':'已恢复全部文献。';
  if(!ids.size)tree.status.textContent='当前条件没有匹配文献，可清除一个筛选条件继续查找。原始文献和归属均保留。';
 }
 clear(){clearTimeout(this.timer);this.scopeId=null;this.values={object:'',question:'',query:''};this.tree.searchInput.value=this.query.value='';this.apply();}
 destroy(){clearTimeout(this.timer);this.controller.abort();this.panel.remove();}
}
