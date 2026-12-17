import {el, list, id, evidenceButton} from './ui.js';

export function outlineNodes(plan) {
  return list(plan.outline).length ? structuredClone(plan.outline) : list(plan.paragraphs).map(p=>({id:p.id,level:1,title:p.question,summary:p.intent,paragraph_ids:[p.id]}));
}

export function numbered(nodes) {
  const count=[0,0,0,0];
  return nodes.map(node=>{const level=Math.max(1,Math.min(4,node.level)); count[level-1]++; count.fill(0,level);
    return {...node,number:count.slice(0,level).join('.'),label:level===1?'第 '+count[0]+' 章':count.slice(0,level).join('.')};});
}

export function renderOutline(root,plan,onEvidence) {
  const paragraphs=new Map(list(plan.paragraphs).map(p=>[p.id,p]));
  const tree=el('div','thesis-outline');
  numbered(outlineNodes(plan)).forEach(node=>{
    const section=el('section','outline-section'); section.dataset.level=node.level;
    section.append(el('h'+Math.min(6,node.level+2),'outline-heading',node.label+'　'+node.title),el('p','outline-summary',node.summary));
    if(node.evidence_gap)section.append(el('p','warning-box','证据缺口：'+node.evidence_gap));
    const evidence=[...new Set(node.paragraph_ids.flatMap(pid=>list(paragraphs.get(pid)?.sentences).flatMap(s=>list(s.evidence_ids))))];
    if(evidence.length)section.append(evidenceButton(node.id,()=>onEvidence(evidence),'查看本节依据 · '+evidence.length+' 条'));
    tree.append(section);
  }); root.append(tree);
}

export function outlineEditor(plan,onSave) {
  let nodes=outlineNodes(plan); const editor=el('details','outline-editor');editor.append(el('summary','','修改目录与章节说明'));
  editor.append(el('p','help','最多四级。标题不必手写编号；正文段落沿用已核对的证据。增加新的论述内容，请在下方提交修改意见重新生成。'));
  const fields=el('div'),preview=el('div','outline-live-preview');editor.append(fields,preview);
  const endOf=index=>{let end=index+1;while(end<nodes.length&&nodes[end].level>nodes[index].level)end++;return end;};
  const previousSibling=index=>{for(let i=index-1;i>=0;i--){if(nodes[i].level<nodes[index].level)return -1;if(nodes[i].level===nodes[index].level)return i;}return -1;};
  const move=(index,direction)=>{
    const end=endOf(index);
    if(direction<0){const previous=previousSibling(index);if(previous<0)return;nodes.splice(previous,end-previous,...nodes.slice(index,end),...nodes.slice(previous,index));}
    else {if(end>=nodes.length||nodes[end].level!==nodes[index].level)return;const nextEnd=endOf(end);nodes.splice(index,nextEnd-index,...nodes.slice(end,nextEnd),...nodes.slice(index,end));}
    render();
  };
  const render=()=>{
    fields.replaceChildren();
    numbered(nodes).forEach((node,index)=>{
      const row=el('section','outline-edit-row');row.dataset.outlineNode=node.id;
      const level=el('select');level.setAttribute('aria-label','标题级别 '+node.id);
      [1,2,3,4].forEach(n=>{const option=el('option','',n+' 级标题');option.value=n;level.append(option);});level.value=node.level;
      const heading=el('input');heading.value=node.title;heading.setAttribute('aria-label','大纲标题 '+node.id);
      const summary=el('textarea');summary.rows=3;summary.value=node.summary;summary.setAttribute('aria-label','章节内容 '+node.id);
      heading.oninput=()=>{nodes[index].title=heading.value;drawPreview();};summary.oninput=()=>{nodes[index].summary=summary.value;drawPreview();};
      level.onchange=()=>{nodes[index].level=Number(level.value);render();};
      const bindings=el('details','outline-bindings');bindings.append(el('summary','help','关联证据段落 · '+node.paragraph_ids.length));
      list(plan.paragraphs).forEach(p=>{
        const label=el('label','check-row'),check=el('input');check.type='checkbox';check.checked=node.paragraph_ids.includes(p.id);
        check.onchange=()=>{nodes.forEach(n=>n.paragraph_ids=n.paragraph_ids.filter(pid=>pid!==p.id));if(check.checked)nodes[index].paragraph_ids.push(p.id);render();};
        label.append(check,el('span','',p.id+' · '+p.question));bindings.append(label);
      });
      const buttons=el('div','inline-actions');
      const button=(label,callback,disabled=false)=>{const b=el('button','text-button',label);b.type='button';b.disabled=disabled;b.onclick=callback;buttons.append(b);};
      button('上移',()=>move(index,-1),previousSibling(index)<0);
      const next=endOf(index);button('下移',()=>move(index,1),next>=nodes.length||nodes[next].level!==node.level);
      button('增加下级',()=>{nodes.splice(index+1,0,{id:id('heading'),level:node.level+1,title:'新节标题',summary:'请说明本节讨论内容。',paragraph_ids:nodes[index].paragraph_ids});nodes[index].paragraph_ids=[];render();},node.level===4);
      button('删除标题',()=>{if(node.paragraph_ids.length)throw new Error('请先把本节段落关联到其他标题，再删除标题。');nodes.splice(index,1);render();},node.paragraph_ids.length>0||nodes.length===1);
      row.append(el('strong','',node.label),level,el('label','','标题'),heading,el('label','','本章 / 本节讲什么'),summary,bindings,buttons);fields.append(row);
    });drawPreview();
  };
  const drawPreview=()=>{preview.replaceChildren(el('h3','','目录预览'));numbered(nodes).forEach(n=>{const p=el('p','',n.label+'　'+n.title);p.style.paddingLeft=(n.level-1)*16+'px';preview.append(p);});};
  const save=el('button','button secondary','保存大纲修改');save.type='button';save.onclick=()=>onSave(nodes.map(n=>({...n,title:n.title.trim(),summary:n.summary.trim()})),save);
  editor.append(save);render();return editor;
}
