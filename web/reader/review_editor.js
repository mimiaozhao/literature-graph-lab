import {el,remember,recalled,list,notice} from './ui.js';
import {button,field,showEvidence,paperLabel} from './review_document.js?v=20261212';

function number(value,min,max){
  const control=el('input');
  Object.assign(control,{type:'number',min,max,required:true,value});
  return control;
}
const split=value=>[...new Set(value.split('\n').map(s=>s.trim()).filter(Boolean))];
export const formKey='review:new';
export function newReviewForm(traces,initial,submit,chooseLibrary){
  const root=el('section','rv-create'),form=el('form','rv-form'),message=el('p','rv-warning');
  const selected=initial.selected?.length?initial.selected:list(initial.reading_ids).map(reading_id=>({reading_id,title:reading_id}));
  let defaultMinimum=initial.defaultMinimum;
  const topic=el('textarea'),include=el('textarea'),exclude=el('textarea');
  Object.assign(topic,{rows:3,maxLength:4000,required:true,value:initial.question||'',placeholder:'输入研究问题，例如：机械超材料如何兼顾刚度、强度与吸能？'});
  include.rows=exclude.rows=3;
  include.placeholder='研究对象、材料、工况等，每行一项';
  exclude.placeholder='希望排除的主题、方法等，每行一项';
  include.value=list(initial.scope_in).join('\n');exclude.value=list(initial.scope_out).join('\n');
  const source=el('select'),language=el('select'),min=number(initial.min_chars??1500,30,100000),
    max=number(initial.max_chars??5000,30,100000),target=number(initial.minimum??(selected.length?Math.min(selected.length,10):10),1,200);
  target.oninput=()=>{defaultMinimum=false;};
  language.add(new Option('中文','zh'));language.add(new Option('English','en'));language.value=initial.language||'zh';
  source.add(new Option('检索本地文献库',''));
  if(selected.length)source.add(new Option('使用已选文献 · '+selected.length+' 篇','selection'));
  for(const t of traces)source.add(new Option('追查 · '+t.question,t.id));
  const choice=initial.source??(selected.length?'selection':initial.evidence_trace_id||'');
  if(choice&&![...source.options].some(o=>o.value===choice))source.add(new Option('原证据包暂不可用，请重新选择',choice));
  source.value=choice;
  const inventory=el('details','rv-footnote'),hint=el('p','rv-hint');
  if(selected.length){
    inventory.append(el('summary','','查看所选 '+selected.length+' 篇'));
    const names=el('ol','rv-selected');
    for(const item of selected)names.append(el('li','',item.title||item.reading_id));
    inventory.append(names);
  }
  const scope=el('details','rv-scope'),limits=el('div','rv-limits'),range=el('div','rv-range');
  range.append(field('最少字数',min),el('span','','至'),field('最多字数',max));
  scope.open=!!(include.value||exclude.value);
  scope.append(el('summary','','限定纳入与排除范围'),field('纳入范围',include),field('排除范围',exclude));
  limits.append(range,field('最低实际引用篇数',target),field('正文语言',language));
  const actions=el('div','rv-form-actions'),save=el('span','rv-hint'),start=el('button','button primary','检索证据并生成目录');
  start.type='submit';actions.append(save,start);
  const sources=el('div','rv-form-sources');
  sources.append(field('证据来源',source));
  if(chooseLibrary)sources.append(button('去文献库选文 ↗',()=>{
    persist();chooseLibrary();notice('勾选要使用的论文后，点击“用所选写综述”返回。');
  }));
  form.append(field('主题或研究问题',topic),sources,inventory,scope,limits,hint,message,actions);
  root.append(el('h1','','新建综述'),el('p','muted','先核对文献和章节论点，确认目录后再写正文。'),form);
  function get(){
    return {question:topic.value,language:language.value,scope_in:split(include.value),scope_out:split(exclude.value),
      minimum:target.value,min_chars:min.value,max_chars:max.value,source:source.value,selected};
  }
  const check=()=>{
    message.hidden=true;
    inventory.hidden=source.value!=='selection';
    hint.textContent=source.value==='selection'?'仅从所选文献中取证，实际引用数按论文去重。':'实际引用篇数按正文中引用的独立论文计算。';
    max.setCustomValidity(Number(max.value)<Number(min.value)?'最多字数不能小于最少字数。':'');
    target.setCustomValidity(source.value==='selection'&&Number(target.value)>selected.length?'引用目标超过所选论文数，请调整篇数或扩大选文范围。':'');
    source.setCustomValidity(source.value&&source.value!=='selection'&&!traces.some(t=>t.id===source.value)?'请重新选择一个已完成的证据包。':'');
    topic.setCustomValidity(topic.value&&!topic.value.trim()?'请填写具体的研究问题。':'');
    const problem=[source,min,max,target].find(input=>input.validity.customError);
    if(problem){message.textContent=problem.validationMessage;message.hidden=false;}
  };
  const persist=()=>{
    check();const data={...get(),defaultMinimum};remember(formKey,data);
    save.textContent=JSON.stringify(recalled(formKey))===JSON.stringify(data)?'已暂存到本机':'本机暂存失败，请保留本页';
  };
  form.oninput=persist;form.onchange=persist;check();
  form.onsubmit=async event=>{
    event.preventDefault();if(start.disabled)return;
    check();if(!form.reportValidity())return;
    const {source:mode,selected:items,...body}=get();
    body.question=body.question.trim();
    for(const key of ['minimum','min_chars','max_chars'])body[key]=Number(body[key]);
    if(mode==='selection')body.reading_ids=items.map(v=>v.reading_id);
    else if(mode)body.evidence_trace_id=mode;
    start.textContent='正在创建…';
    const controls=[...form.elements];controls.forEach(control=>control.disabled=true);
    try{await submit(body);}
    catch(e){message.textContent=e.message;message.hidden=false;}
    finally{controls.forEach(control=>control.disabled=false);start.textContent='检索证据并生成目录';}
  };
  return root;
}

function choosePapers(s,ch,apply){
  const dialog=el('dialog','rv-dialog'),header=el('div','rv-dialog-head'),body=el('div','rv-dialog-body');
  dialog.setAttribute('aria-label','选择代表文献');
  const chosen=new Set(ch.papers),results=el('div','rv-picker-list'),filter=el('input'),save=button('应用',()=>{
    ch.papers=[...chosen];dialog.close();apply();
  },'button primary');
  const sync=()=>{save.textContent='应用所选（'+chosen.size+'）';save.disabled=!chosen.size;};
  header.append(el('strong','','选择本章代表文献'),button('关闭',()=>dialog.close(),'text-button'));
  filter.type='search';filter.placeholder='按题名、作者或 DOI 筛选';filter.setAttribute('aria-label',filter.placeholder);
  function render(){
    const q=filter.value.trim().toLowerCase();results.replaceChildren();
    const rows=s.sources.filter(p=>(p.title+' '+paperLabel(p)).toLowerCase().includes(q));
    rows.sort((a,b)=>Number(chosen.has(b.key))-Number(chosen.has(a.key)));
    if(!rows.length)results.append(el('p','muted','没有符合条件的论文。'));
    for(const paper of rows){
      const option=el('label','rv-pick'),check=el('input');
      check.type='checkbox';check.checked=chosen.has(paper.key);
      check.onchange=()=>{if(check.checked)chosen.add(paper.key);else chosen.delete(paper.key);sync();};
      option.append(check,el('span','',paper.title));results.append(option);
    }
  }
  filter.oninput=render;render();sync();
  body.append(filter,results);const foot=el('div','rv-dialog-footer');foot.append(save);
  dialog.append(header,body,foot);document.body.append(dialog);dialog.onclose=()=>dialog.remove();dialog.showModal();
}

export const draftKey=s=>'review:edit:'+s.id+':'+s.outline_hash;
export function outlineEditor(s,send){
  const root=el('section','rv-editor'),toolbar=el('div','rv-editor-bar'),holder=el('div');
  const key=draftKey(s),saved=recalled(key);
  const chapters=structuredClone(saved?.chapters||s.outline.chapters);
  const sources=new Map(list(s.sources).map(p=>[p.key,p]));
  const message=el('span','rv-hint',saved?'已恢复本机修改':'目录已保存');
  const summary=el('p','rv-hint');let previous;
  const updateSummary=()=>{
    const used=new Set(chapters.flatMap(c=>c.papers));
    summary.textContent=chapters.length+' 章 · 已选 '+used.size+' 篇代表文献。其余证据由系统按论点分配，实际引用以通过核查的正文为准。';
  };
  const change=()=>{
    const copy={chapters};
    remember(key,copy);
    message.textContent=JSON.stringify(recalled(key))===JSON.stringify(copy)?'修改已暂存本机':'暂存失败，请保存目录';
    updateSummary();
  };
  const modify=(fn,index)=>{
    previous=structuredClone(chapters);fn();change();render();
    const target=holder.children[index];if(target)target.scrollIntoView({block:'nearest'});
  };
  const submit=async op=>{
    const data=structuredClone(chapters);
    for(const [index,ch] of data.entries()){
      ch.title=ch.title.trim();ch.claim=ch.claim.trim();
      if(!ch.title||!ch.claim||!ch.papers.length){
        holder.children[index].scrollIntoView({block:'center'});
        throw Error('请补全第 '+(index+1)+' 章的标题、论点和代表文献。');
      }
    }
    root.inert=true;
    try{await send(op,{outline_hash:s.outline_hash,outline:{chapters:data}});}
    finally{root.inert=false;}
  };
  const add=button('＋ 添加章节',()=>modify(()=>chapters.push({title:'',claim:'',gap:'',papers:[]}),chapters.length));
  const undo=button('撤销上一步',()=>{
    if(previous){chapters.splice(0,chapters.length,...previous);previous=null;change();render();}
  },'text-button');
  const tools=el('div','rv-actions');
  tools.append(undo,add);
  if(s.can_refresh_outline!==false)tools.append(button('重新生成目录',async()=>{
    if(!confirm('将用已核对的证据重新生成目录，当前目录会被替换。继续吗？'))return;
    await send('refresh-outline',{outline_hash:s.outline_hash});
  },'text-button'));
  toolbar.append(message,button('保存目录',()=>submit('save-outline')),
    button('确认目录并按章写作',()=>submit('confirm'),'button primary'));
  const render=()=>{
    holder.replaceChildren();add.disabled=chapters.length>=12;undo.hidden=!previous;
    for(const [index,ch] of chapters.entries()){
      const box=el('article','rv-chapter'),row=el('div','rv-chapter-top'),actions=el('div','rv-actions');
      row.append(el('strong','','第 '+(index+1)+' 章'),actions);
      for(const [step,label] of [[-1,'上移'],[1,'下移']]){
        const dest=index+step;
        if(dest<0||dest>=chapters.length)continue;
        actions.append(button(label,()=>modify(()=>{
          [chapters[index],chapters[dest]]=[chapters[dest],ch];
        },dest),'text-button'));
      }
      if(index>0)actions.append(button('并入上一章',()=>modify(()=>{
        const prev=chapters[index-1];prev.claim+=' '+ch.claim;
        prev.papers=[...new Set([...prev.papers,...ch.papers])];
        prev.gap=[prev.gap,ch.gap].filter(Boolean).join('；');chapters.splice(index,1);
      },index-1),'text-button'));
      if(chapters.length>1)actions.append(button('移除',()=>modify(()=>chapters.splice(index,1),Math.max(0,index-1)),'text-button rv-danger'));
      const title=el('input'),claim=el('textarea');title.value=ch.title;claim.value=ch.claim;claim.rows=3;
      title.oninput=()=>{ch.title=title.value;change();};claim.oninput=()=>{ch.claim=claim.value;change();};
      box.append(row,field('章节标题',title),field('章节论点',claim));
      if(ch.gap)box.append(el('p','rv-hint','证据缺口 · '+ch.gap));
      const refs=el('details','rv-footnote');
      refs.append(el('summary','','代表文献 · '+ch.papers.length+' 篇'));
      for(const k of ch.papers){
        const p=sources.get(k);if(p)refs.append(button(p.title,()=>showEvidence(s,p),'rv-source-title'));
      }
      const foot=el('div','rv-chapter-foot');
      foot.append(refs,button('调整选文',()=>{
        const before=structuredClone(chapters);choosePapers(s,ch,()=>{previous=before;change();render();});
      },'text-button'));
      box.append(foot);holder.append(box);
    }
  };
  updateSummary();
  root.append(toolbar,summary,holder,tools);render();return root;
}
