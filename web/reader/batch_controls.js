import {readerAPI} from './api.js';
import {el,notice} from './ui.js';

const levels=[['low','较低'],['medium','中等'],['high','高'],['xhigh','更高'],['max','最高']];
export function batchControls(before,defaults,includeScreen=false){
  const box=el('details','batch-models'), summary=el('summary');
  box.append(summary);
  const inputs={}, changed=new Set();
  let saved={};
  const update=()=>{
    summary.textContent='本批模型与思考等级 · '+(inputs.model.value||'使用默认')+' / '+(inputs.reasoning_effort.selectedOptions[0]?.textContent||'');
  };
  const fill=(values,force=false)=>{
    saved={...values};
    for(const [key,input] of Object.entries(inputs)){
      if(force||!changed.has(key))input.value=values[key]??values[key.replace('screen_','')]??'';
    }
    update();
  };
  for(const prefix of includeScreen?['screen_','']:['']){
    const group=el('div','batch-fields');
    for(const key of ['model','reasoning_effort']){
      const name=prefix+key,label=el('label','help',(prefix?'题录初筛':'全文解读')+(key==='model'?'模型':'思考等级'));
      const input=el(key==='model'?'input':'select');
      if(key==='model'){input.placeholder='账号可用模型标识';input.maxLength=120;}
      else for(const [v,title] of levels){const opt=el('option','',title);opt.value=v;input.append(opt);}
      input.name=name;
      input.oninput=input.onchange=()=>{changed.add(name);update();};
      inputs[name]=input;label.append(input);group.append(label);
    }
    box.append(group);
  }
  const reset=el('button','text-button','使用默认配置');reset.type='button';
  reset.onclick=()=>{changed.clear();fill(saved,true);};
  box.append(reset,el('span','help','仅修改本次提交，后续批次沿用设置页默认值。'));
  before.before(box);fill(defaults||{});
  return {
    fill,reset:()=>{changed.clear();fill(saved,true);},
    read(){
      const values={};
      for(const key of changed){
        const value=inputs[key].value.trim();
        if(!value)throw Error('请填写模型标识，或使用默认配置');
        values[key]=value;
      }
      return changed.size?values:undefined;
    }
  };
}

export async function promptRecovery(){
  const data=await readerAPI('/interrupted');
  if(!data.tasks?.length)return;
  const dialog=el('dialog','resume-dialog');
  dialog.setAttribute('aria-label','上次任务中断');
  const title=el('h2','','上次任务中断');
  dialog.append(title,el('p','help','确认前不会下载或调用模型。结果不确定的条目单独保留，不重复执行。'));
  const list=el('div','resume-list');
  for(const task of data.tasks){
    const item=el('p');
    item.append(el('strong','',task.title),el('div','help',task.summary));
    list.append(item);
  }
  const later=el('button','button secondary','暂不继续'), go=el('button','button primary','继续未完成任务');
  const actions=el('div','inline-actions');actions.append(later,go);
  const answer=async resume=>{
    if(go.disabled)return;
    later.disabled=go.disabled=true;
    try{
      const result=await readerAPI('/interrupted',{method:'POST',body:{tokens:data.tasks.map(t=>t.token),resume}});
      dialog.close();dialog.remove();
      notice(resume?'已恢复 '+result.resumed+' 个任务。状态不确定的条目请在历史任务中核对。':'进度已保留，可从历史任务继续。');
    }catch(e){notice(e.message,true);go.disabled=later.disabled=false;}
  };
  later.onclick=()=>answer(false);go.onclick=()=>answer(true);
  dialog.oncancel=e=>{e.preventDefault();answer(false);};
  dialog.append(list,actions);document.body.append(dialog);dialog.showModal();
}
