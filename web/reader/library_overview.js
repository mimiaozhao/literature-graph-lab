import {readerAPI} from './api.js';
import {el,action} from './ui.js';
import {LibraryTree} from './library_tree.js?v=20261024-reading-fields';

const scopes={available:'有可用 PDF 的文献',missing:'无可用 PDF 的记录',all:'全部文献记录（含无 PDF）'};
const number=n=>Number(n||0).toLocaleString('zh-CN');

export class LibraryOverview{
 constructor({onPaper,onRead,onEvidence,onInventory=()=>{},onMode=()=>{}}){
  this.token=0;this.fulltext='available';this.shown=false;this.mode='fields';this.onInventory=onInventory;this.onMode=onMode;
  this.root=el('section','library-overview');this.root.setAttribute('aria-label','文献库统计与树图');
  const heading=el('div','library-overview-heading'),intro=el('div');
  intro.append(el('span','eyebrow','LIBRARY AT A GLANCE'),el('h2','','文献库概览'));
  const actions=el('div','inline-actions');this.refresh=el('button','text-button','刷新统计');this.refresh.onclick=()=>action(this.refresh,()=>this.load(this.fulltext));
  this.generate=el('button','button primary','生成文献树图');this.generate.disabled=true;
  this.generate.onclick=()=>action(this.generate,()=>this.toggleTree());actions.append(this.refresh,this.generate);heading.append(intro,actions);
  this.status=el('p','help');this.status.setAttribute('role','status');this.status.setAttribute('aria-live','polite');
  this.metrics=el('div','library-stat-grid');this.provenance=el('p','help library-label-summary');this.provenance.hidden=true;this.breakdown=el('details','library-stat-breakdown');
  this.graph=el('section','library-tree-section');this.graph.hidden=true;
  this.tree=new LibraryTree({onPaper:async pid=>{await onPaper(pid);},onRead,onEvidence,onMode:mode=>this.setMode(mode)});
  this.root.append(heading,this.status,this.metrics,this.provenance,this.breakdown,this.graph);
 }
 async load(fulltext='available'){
  const token=++this.token;this.fulltext=fulltext;this.generate.disabled=true;
  this.status.textContent='正在统计文献、PDF 与现有分类…';this.root.setAttribute('aria-busy','true');
  try{
   const data=await readerAPI('/library/inventory?'+new URLSearchParams({fulltext}));
   if(token!==this.token)return;
   if(!Array.isArray(data.papers)||!data.counts)throw Error('统计数据暂不可用，请稍后刷新统计。');
   if(!Array.isArray(data.fields)||!Array.isArray(data.batches))throw Error('领域标签与入库批次分类需要后台更新后启用');
   this.data=data;this.onInventory(data);this.render();if(this.shown)this.tree.mount(this.graph,data);
  }catch(e){
   if(token!==this.token)return;
   this.data=null;this.metrics.replaceChildren();this.provenance.hidden=true;this.breakdown.replaceChildren();this.graph.hidden=true;this.tree.destroy();
   this.status.textContent=e.status===404?'统计与树图需要后台更新后启用；当前文献列表和处理任务仍可使用。':'统计未能加载：'+(e.message||String(e))+'；下方文献列表仍可使用。';
  }finally{if(token===this.token){this.root.removeAttribute('aria-busy');this.generate.disabled=!this.data;}}
 }
 render(){
  const fields=this.mode==='fields',c={...this.data.counts,unclassified:this.data.classification_counts?.[this.mode]?.unclassified??this.data.counts.unclassified};this.metrics.replaceChildren();
  for(const [key,label,hint] of [
   ['total','范围内文献','按论文身份去重'],['pdf_available','可用 PDF','已核验且文件可用'],
   ['reading_ready','已有解读','已完成的阅读版本'],['unclassified',fields?'待领域分类':'无批次记录',fields?'无可映射的领域标签':'来源批次未记录']]){
   const box=el('div','library-stat');box.dataset.metric=key;
   box.append(el('span','library-stat-label',label),el('strong','library-stat-value',number(c[key])),el('span','help',hint));this.metrics.append(box);
  }
  const overall=this.data.overall_counts,stamp=new Date().toLocaleTimeString('zh-CN',{hour:'2-digit',minute:'2-digit'});
  this.status.textContent=`统计范围：${scopes[this.fulltext]}。与下方“正文状态”同步，不受标题、标签或分类筛选影响。${overall?`全库 ${number(overall.total)} 条记录，其中 ${number(overall.pdf_available)} 篇有可用 PDF。`:''}更新于 ${stamp}。`;
  const supplement=this.data.reading_supplementation;this.provenance.hidden=!fields||!supplement?.paper_count;
  this.provenance.textContent=supplement?.paper_count?`现有标签优先；本范围有 ${number(supplement.paper_count)} 篇文献从已完成解读补充了 ${number(supplement.tag_count)} 个领域标签，可在树图中查看原文依据。`:'';
  const wasOpen=this.breakdown.open;this.breakdown.replaceChildren(el('summary','',`年份与阅读整理 · 已读 ${number(c.read)} · 在读 ${number(c.reading)} · 未读 ${number(c.unread)} · 收藏 ${number(c.starred)}`));
  this.breakdown.append(el('p','help','“已读 / 在读”来自个人阅读标记，与模型是否完成解读分开统计。领域优先采用真实主题标签；缺少明确领域时，从已完成解读及其原文证据补充，可点击标签依据核对。流程状态和目录名称不作为领域标签；同一文献跨领域出现时，总数不重复计算。'));
  const years=el('div','library-year-bars'),rows=this.data.years||[],max=Math.max(1,...rows.map(r=>r.count));
  for(const r of rows){const row=el('div','library-year-row');row.append(el('span','',r.year||'年份未知'));const track=el('div','library-year-track'),bar=el('span');bar.style.width=(r.count/max*100)+'%';track.append(bar);row.append(track,el('strong','',number(r.count)));years.append(row);}
  if(!rows.length)years.append(el('p','help','当前范围内没有文献。'));this.breakdown.append(years);this.breakdown.open=wasOpen;
  if(this.data.hierarchy_warnings?.length)this.breakdown.append(el('p','help','部分旧分类的父节点缺失或存在循环，已在树图中作为独立分支展示；原始分类未被修改。'));
  this.graph.hidden=!this.shown;this.generate.textContent=this.shown?'收起文献树图':'生成文献树图';
 }
 setMode(mode){
  if(!['fields','batches'].includes(mode))return;this.mode=mode;this.tree.setMode(mode);if(this.data)this.render();this.onMode(mode);
 }
 toggleTree(){
  if(!this.data)return;this.shown=!this.shown;this.graph.hidden=!this.shown;
  this.generate.textContent=this.shown?'收起文献树图':'生成文献树图';
  if(this.shown){this.tree.mount(this.graph,this.data);this.graph.scrollIntoView({behavior:'smooth',block:'start'});}else this.tree.destroy();
 }
}
