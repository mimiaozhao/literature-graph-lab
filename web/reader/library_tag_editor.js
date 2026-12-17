import {readerAPI} from './api.js';
import {el,action,notice} from './ui.js';

const statusNames={confirmed:'人工确认',imported:'导入标签',suggested:'解读建议',rejected:'已排除'};
const originName=source=>source==='reading'?'已有知识卡 / 原文':source==='user'?'个人标签':source==='zotero'?'Zotero 标签':'导入元数据';
const button=(text,fn,style='text-button')=>{const b=el('button',style,text);b.type='button';b.onclick=()=>action(b,fn);return b;};
const select=(name,rows)=>{const n=el('select');n.setAttribute('aria-label',name);rows.forEach(([id,label])=>{const o=el('option','',label);o.value=id;n.append(o);});return n;};

export class ClassificationEditor{
 constructor(root,paperID,onChanged,onEvidence){Object.assign(this,{root,paperID,onChanged,onEvidence});}
 async load(){this.data=await readerAPI('/library/catalog/paper?paper_id='+encodeURIComponent(this.paperID));this.render();}
 async change(actionName,tagID){await readerAPI('/library/catalog/batch',{method:'POST',body:{paper_ids:[this.paperID],action:actionName,tag_ids:[tagID],expected_revision:this.data.revision}});await this.onChanged();}
 render(){this.root.replaceChildren(el('h3','','分类与依据'),el('p','help','蓝色为导入标签，虚线为解读建议，绿色为人工确认。分类用于查找，不代表性能结论已被证实。'));
  for(const facet of this.data.facets){const rows=this.data.paper.classification.filter(t=>t.facet===facet.id);const section=el('section','classification-dimension');section.append(el('h4','',facet.label));
   if(!rows.length)section.append(el('p','help','暂无明确分类，可手动补充。'));
   for(const term of rows){const row=el('article','classification-entry '+term.status),line=el('div','classification-entry-head');line.append(el('strong','',term.label),el('span','help',statusNames[term.status]));
    if(['suggested','imported'].includes(term.status))line.append(button('确认',()=>this.change('accept',term.id)));
    if(term.status==='rejected')line.append(button('恢复',()=>this.change('restore',term.id)));
    else{line.append(button('排除',()=>this.change('reject',term.id)));if(term.manual)line.append(button('恢复原建议',()=>this.change('restore',term.id)));}
    row.append(line);const evidence=el('details');evidence.append(el('summary','','归类来源与依据'));
    if(!term.sources.length)evidence.append(el('p','help','由你手动添加到本地分类，不改原文或外部标签。'));
    for(const source of term.sources){evidence.append(el('p','help',originName(source.source)+(source.saved_at_confirmation?' · 确认时保存的依据':'')+' · 原标签：'+source.label));if(source.quote)evidence.append(el('blockquote','',source.quote));
     if(source.reading_id&&source.page&&this.onEvidence)evidence.append(button('定位知识卡 / PDF p.'+source.page,()=>this.onEvidence(source)));}
    row.append(evidence);section.append(row);
   }this.root.append(section);
  }
  const add=el('div','classification-add'),tag=select('为本文添加分类',this.data.terms.map(t=>[t.id,(this.data.facets.find(f=>f.id===t.facet)?.label||t.facet)+' · '+t.label]));
  add.append(tag,button('添加并确认',()=>this.change('accept',tag.value),'button secondary'));this.root.append(add);
  const originals=el('details');originals.append(el('summary','','查看原始标签（保留来源）'));
  for(const t of this.data.paper.tags||[])originals.append(el('p','help',originName(t.source)+'：'+t.label));this.root.append(originals);
 }
}

export class TagManager{
 constructor(root,getData,onChanged){this.root=root;this.getData=getData;this.onChanged=onChanged;this.dialog=el('dialog','catalogue-dialog');this.dialog.setAttribute('aria-label','标签与同义词管理');root.append(this.dialog);}
 frame(title){this.dialog.replaceChildren();const head=el('div','catalogue-dialog-head');head.append(el('h2','',title),button('关闭',()=>this.dialog.close()));this.dialog.append(head);}
 async open(){this.registry=await readerAPI('/library/catalog/registry');this.frame('标签与同义词管理');this.editID=null;
  this.dialog.append(el('p','help','同一标签使用稳定编号。重命名保留旧名称作为别名；合并仅限同一维度，不删除原始标签或文献。'));
  this.facet=select('标签所属维度',this.registry.facets.map(f=>[f.id,f.label]));this.name=el('input');this.name.placeholder='标签名称';this.name.setAttribute('aria-label','标签名称');this.aliases=el('textarea');this.aliases.rows=3;this.aliases.placeholder='同义词，每行一个';this.aliases.setAttribute('aria-label','同义词，每行一个');
  this.dialog.append(this.facet,this.name,this.aliases,button('保存标签',()=>this.save(),'button primary'));this.facet.onchange=()=>this.renderTerms();this.terms=el('div','catalogue-tag-list');this.dialog.append(this.terms);
  this.merge=el('div','catalogue-merge');this.dialog.append(el('h3','','合并同义标签'),this.merge);this.renderTerms();if(!this.dialog.open)this.dialog.showModal();
 }
 renderTerms(){this.terms.replaceChildren();const terms=this.registry.terms.filter(t=>!t.merged_into&&t.facet===this.facet.value);
  terms.forEach(t=>{const row=el('div');row.append(el('strong','',t.label),el('p','help',t.aliases.join('、')),button('编辑 '+t.label,async()=>{this.editID=t.id;this.name.value=t.label;this.aliases.value=t.aliases.join('\n');this.facet.disabled=true;}));this.terms.append(row);});
  const from=select('被合并标签',terms.map(t=>[t.id,t.label])),to=select('保留标签',terms.map(t=>[t.id,t.label]));this.merge.replaceChildren(from,el('span','','合并到'),to,button('合并标签',async()=>{if(from.value===to.value)throw Error('请选择两个不同的标签。');if(!window.confirm('将这两个标签统一显示并保留别名？原始标签与文献不会删除。'))return;await readerAPI('/library/catalog/tags/merge',{method:'POST',body:{source_id:from.value,target_id:to.value,expected_revision:this.registry.revision}});await this.onChanged();await this.open();notice('标签已合并，已有筛选仍可使用。');},'button secondary'));
 }
 async save(){await readerAPI('/library/catalog/tags',{method:'POST',body:{tag_id:this.editID,facet:this.facet.value,label:this.name.value,aliases:this.aliases.value.split(/\r?\n/).map(s=>s.trim()).filter(Boolean),expected_revision:this.registry.revision}});await this.onChanged();await this.open();notice('标签名称与同义词已保存。');}
 async pick(selected,revision){const ids=[...selected];if(!ids.length||ids.length>100)throw Error('请选择 1–100 篇文献。');this.registry=await readerAPI('/library/catalog/registry');this.frame('为 '+ids.length+' 篇文献添加分类');const picked=new Set();
  const facet=select('批量标签维度',this.registry.facets.map(f=>[f.id,f.label])),search=el('input');search.placeholder='筛选标签';search.setAttribute('aria-label','筛选批量标签');const body=el('div','catalogue-pick-tags');
  const draw=()=>{body.replaceChildren();for(const t of this.registry.terms.filter(t=>!t.merged_into&&t.facet===facet.value&&t.label.includes(search.value))){const label=el('label'),check=el('input');check.type='checkbox';check.checked=picked.has(t.id);check.onchange=()=>check.checked?picked.add(t.id):picked.delete(t.id);label.append(check,document.createTextNode(t.label));body.append(label);}};
  facet.onchange=search.oninput=draw;this.dialog.append(facet,search,body,button('添加并确认所选标签',async()=>{if(!picked.size)throw Error('请选择标签。');await readerAPI('/library/catalog/batch',{method:'POST',body:{paper_ids:ids,action:'accept',tag_ids:[...picked],expected_revision:this.registry.revision}});this.dialog.close();await this.onChanged();notice('分类已添加，原始标签与阅读包保持不变。');},'button primary'));draw();if(!this.dialog.open)this.dialog.showModal();
 }
}
