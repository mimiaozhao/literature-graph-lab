import {readerAPI} from './api.js';
import {el,action,enc,notice,list,remember,recalled} from './ui.js';
export const uid=()=>crypto.randomUUID();
export const go=(where,detail={})=>document.dispatchEvent(new CustomEvent('research-open',{detail:{where,...detail}}));
export function button(text,fn,cls='button secondary'){
  const b=el('button',cls,text);b.type='button';b.onclick=()=>action(b,fn);return b;
}
export function choice(label,options,value){
  const select=el('select');select.setAttribute('aria-label',label);
  for(const [key,name] of options)select.add(new Option(name,key));
  if(value!=null&&options.some(([k])=>k===value))select.value=value;
  return select;
}
export function control(label,input){
  const node=el('label','ux-control');node.append(el('span','',label),input);
  input.setAttribute('aria-label',label);return node;
}
export function box(title,open=false){
  const d=el('details','ux-block');d.open=open;d.append(el('summary','',title));return d;
}
export function dialog(title){
  const d=el('dialog','ux-dialog'),header=el('header'),body=el('div','ux-body');
  d.setAttribute('aria-label',title);
  header.append(el('h2','',title),button('关闭',()=>d.close(),'text-button'));
  d.append(header,body);document.body.append(d);
  d.onclose=()=>d.remove();d.showModal();return {d,body};
}
export const post=(url,body)=>readerAPI(url,{method:'POST',body});
export const budgets=[['quick','快速 · 12 篇 / 2 轮'],['deep','深入 · 30 篇 / 3 轮'],['writing','写作 · 60 篇 / 4 轮'],['intensive','全面 · 120 篇 / 6 轮'],['custom','自定义核查预算']];
const typeNames={science:'自然科学基金',engineering:'重点工程项目',general:'通用项目'};
export const grantTypes=Object.entries(typeNames);

export function scopeTools(initial={},type='review',existingDepth=null){
  const saved=initial||{};
  const root=el('section','ux-options');
  const level=existingDepth||choice('核查预算',budgets,saved.mode||'writing');
  if(!existingDepth)root.append(control('核查预算',level));
  const style=choice('综述组织方式',[['auto','自动推荐'],['mechanism','研究机制'],['route','技术路线'],['timeline','发展演进'],['problem','问题驱动']],saved.structure||'auto');
  if(type==='review')root.append(control('综述组织方式',style));
  const custom=el('div','ux-pair'),n=el('input'),rounds=el('input');
  Object.assign(n,{type:'number',value:saved.papers||60,min:1,max:500});
  Object.assign(rounds,{type:'number',value:saved.rounds||4,min:1,max:10});
  custom.append(control('核查篇数',n),control('最多轮次',rounds));root.append(custom);
  const sync=()=>{custom.hidden=level.value!=='custom';n.disabled=rounds.disabled=custom.hidden;};
  level.addEventListener('change',sync);sync();
  const advanced=box('研究范围与已有成果'),summary=el('p','ux-muted');
  const contexts=choice('研究记录',[['','自动新建研究记录']]);
  const sets=choice('固定证据集合',[['','不指定集合']]);
  const directions=el('div','ux-directions');
  const prior=choice('已有综述',[['','不关联综述']]),novelty=choice('查新记录',[['','不关联查新']]);
  const ext=el('input'),external=el('label','ux-check');
  ext.type='checkbox';ext.checked=saved.external!==false;
  external.append(ext,document.createTextNode('查到缺口时自动外检候选'));
  root.append(advanced,summary,external,el('small','ux-muted','只发送脱敏的技术词组。下载、纳入及解读均需单独操作。'));
  let ready=false,busy=false;
  const mapTags=box('限定研究方向（可多选）');
  mapTags.append(el('p','ux-muted','默认检索全库，地图辅助排序。多选合并各分支，固定选文优先。'),directions);
  function options(){
    const opt={mode:level.value==='standard'?'quick':level.value,external:ext.checked,
      papers:level.value==='custom'?Number(n.value):60,rounds:level.value==='custom'?Number(rounds.value):4,
      context_id:ready?contexts.value||null:saved.context_id||null,
      set_id:ready?sets.value||null:saved.set_id||null,
      directions:ready?[...directions.querySelectorAll('input:checked')].map(i=>i.value):saved.directions||[]};
    if(type==='review')opt.structure=style.value;
    if(type==='proposal')Object.assign(opt,{review_id:ready?prior.value||null:saved.review_id||null,
                                          novelty_id:ready?novelty.value||null:saved.novelty_id||null});
    return opt;
  }
  function describe(){
    const o=options(),tags=[];
    if(o.context_id)tags.push('续接已有研究');
    if(o.set_id)tags.push('仅用固定集合');
    if(o.directions.length&&!o.set_id)tags.push('已选 '+o.directions.length+' 个方向');
    if(o.review_id)tags.push('已关联综述');
    if(o.novelty_id)tags.push('已关联查新');
    summary.textContent=tags.join(' · ');summary.hidden=!tags.length;
  }
  function addOptions(select,items,value){
    for(const [v,label] of items)select.add(new Option(label,v));
    if(value&&!items.some(t=>t[0]===value))select.add(new Option('原记录已失效，请重新选择',value));
    select.value=value||'';
  }
  async function load(){
    if(ready||busy)return;busy=true;
    const area=el('div','ux-stack','正在加载已保存的研究…');advanced.append(area);
    try{
      const [data,savedSets]=await Promise.all([readerAPI('/research-contexts'),readerAPI('/evidence-sets')]);
      addOptions(contexts,list(data.items).map(x=>[x.id,x.question]),saved.context_id);
      addOptions(sets,list(savedSets.items).map(x=>[x.id,x.title+'（'+x.items.length+' 条）']),saved.set_id);
      area.replaceChildren(control('研究记录',contexts),control('固定证据集合',sets),mapTags);
      if(type==='proposal'){
        addOptions(prior,list(data.reviews).filter(x=>x.phase==='delivered').map(x=>[x.id,x.question]),saved.review_id);
        addOptions(novelty,list(data.novelty).filter(x=>['completed','completed_with_gaps'].includes(x.execution_status)).map(x=>[x.id,x.proposition]),saved.novelty_id);
        area.append(control('已有综述',prior),control('查新记录',novelty),el('small','ux-muted','关联成果只用于发现问题，正式陈述仍须引证原文。'));
      }
      for(const d of list(data.directions)){
        const label=el('label','ux-check'),check=el('input');check.type='checkbox';check.value=d.id;
        check.checked=list(saved.directions).includes(d.id);label.style.paddingLeft=(d.level-1)*12+'px';
        label.append(check,document.createTextNode(d.title+' · '+d.count));directions.append(label);
      }
      if(!directions.children.length)directions.append(el('small','','尚无已发布地图，可继续使用全库。'));
      ready=true;describe();
    }catch(e){area.replaceChildren(el('p','ux-error',e.message),button('重新加载',()=>{area.remove();return load();}));}
    finally{busy=false;}
  }
  advanced.ontoggle=()=>{if(advanced.open)load();};
  root.addEventListener('change',describe);describe();
  return {root,options,load};
}

export function coverageSummary(stats){
  const wrap=el('div','ux-coverage');
  if(!stats)return wrap;
  const grid=el('div','ux-stats');
  for(const [k,title] of [['eligible','可检索'],['candidates','候选'],['checked','已核查'],['cited','实引']]){
    const stat=el('div');stat.append(el('span','ux-muted',title),el('strong','',String(stats[k]??'—')));grid.append(stat);
  }
  wrap.append(grid);
  if(!stats.snapshot_id){wrap.append(el('p','ux-muted','没有可用地图。本次检索直接使用本地证据。'));return wrap;}
  const table=el('table'),header=el('tr');
  for(const label of ['方向','候选','核查','实引'])header.append(el('th','',label));table.append(header);
  for(const d of [...stats.directions,{title:'未在地图中归类',level:1,...stats.unmapped}]){
    if(!d.checked&&!d.preferred&&!d.candidates)continue;
    const tr=el('tr'),title=el('td','',d.title);title.style.paddingLeft=((d.level-1)*10+4)+'px';
    if(d.preferred)tr.classList.add('preferred');tr.append(title);
    for(const k of ['candidates','checked','cited'])tr.append(el('td','',String(d[k])));table.append(tr);
  }
  wrap.append(el('p','ux-muted','着色行是优先方向。跨方向文献只计一次总数，各行不能直接相加。'),table);
  return wrap;
}

export function discoveryPanel(contextId){
  const block=box('补检记录与外部候选'),target=el('div','ux-stack');
  if(!contextId){block.hidden=true;return block;}
  block.append(target);
  let epoch=0;
  const reload=async()=>{
    const seq=++epoch;target.replaceChildren(el('div','ux-muted','正在读取候选…'));
    try{
      const data=await readerAPI('/research-contexts/'+enc(contextId)+'/discovery');
      if(seq!==epoch)return;
      target.replaceChildren(button('刷新记录',reload,'text-button'));
      if(!data.items.length)target.append(el('p','ux-muted','没有外检记录。可在下方指定技术关键词补检。'));
      for(const job of data.items){
        const sub=box(job.reason+' · '+job.candidates.length+' 篇',true);
        sub.append(el('p','ux-muted','实际发送词组　'+(job.queries.join(' / ')||'未发送')));
        if(job.error)sub.append(el('p','ux-error',job.error));
        const log=box('查看各来源进度');sub.append(log);
        for(const line of job.log)log.append(el('p','ux-muted',line.provider+' · 第 '+line.round+' 轮 · '+line.query+' · '+(line.error||line.count+' 条')));
        if(job.candidates.length){
          const area=el('div','ux-scroll'),selected=new Set();
          const download=button('确认下载所选 PDF',async()=>{
            if(!selected.size)throw Error('请先勾选候选文献。');
            const result=await post('/discovery/'+enc(job.id)+'/downloads',{expected_revision:job.revision,selected:[...selected],request_id:uid()});
            notice('已提交 '+result.paper_ids.length+' 篇下载。未启动解读，未更改文稿范围。');
          });
          const sync=()=>{download.disabled=!selected.size;download.textContent='确认下载所选 PDF（'+selected.size+'）';};
          const toggle=on=>{for(const b of area.querySelectorAll('input')){b.checked=on;on?selected.add(b.value):selected.delete(b.value);}sync();};
          sub.append(el('p','ux-muted','题录仅作线索。取得原文后可在文献库核对，再纳入新的选文版本。'),button('全选',()=>toggle(true),'text-button'),button('全不选',()=>toggle(false),'text-button'),area,download);
          for(const p of job.candidates){
            const row=el('label','ux-check'),b=el('input'),info=el('span','',p.title);
            b.type='checkbox';b.value=p.key;b.onchange=()=>{b.checked?selected.add(p.key):selected.delete(p.key);sync();};
            info.append(el('small','ux-muted',[p.year,p.doi,p.sources.join(' / '),p.reason].filter(Boolean).join(' · ')));
            row.append(b,info);area.append(row);
          }
          sync();
        }
        target.append(sub);
      }
      const input=el('input');input.placeholder='例如 mechanical metamaterials energy absorption';
      target.append(control('补检技术词组（英文）',input),button('脱敏后补检',async()=>{
        if(!input.value.trim())return;
        const d=await readerAPI('/research-contexts/'+enc(contextId)+'/coverage');
        await post('/research-contexts/'+enc(contextId)+'/discovery',{keywords:[input.value],expected_revision:d.context.revision,request_id:uid()});
        await reload();
      }));
    }catch(e){target.replaceChildren(el('p','ux-error',e.message),button('重试',reload));}
  };
  block.ontoggle=()=>{if(block.open)reload();};return block;
}

export function planView(s){
  const wrap=el('div','ux-stack');
  if(s.coverage)wrap.append(coverageSummary(s.coverage));
  wrap.append(discoveryPanel(s.context_id));
  for(const [index,plan] of Object.entries(s.chapter_plans||{})){
    const chapter=box('第 '+(Number(index)+1)+' 章 · '+s.outline.chapters[index].title);
    chapter.append(el('small','ux-muted',plan.source_count+' 篇 · '+plan.evidence_count+' 条原文'));
    for(const line of plan.lines){
      const a=el('article','ux-item');a.append(el('strong','',line.question));
      for(const [label,k] of [['已有解释','explanation'],['比较条件','conditions'],['结论','conclusion'],['缺口','gap']])
        if(line[k])a.append(el('p','',label+'　'+line[k]));
      a.append(el('small','ux-muted','支持 '+line.support.length+' 条 · 反例 '+line.counter.length+' 条'));
      chapter.append(a);
    }
    wrap.append(chapter);
  }
  return wrap;
}
