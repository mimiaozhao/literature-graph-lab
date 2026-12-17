import {api,readerAPI} from './api.js';
import {el,action,statusText,enc,list,recalled,remember} from './ui.js';

const pageSize=25;
const active=new Set(['queued','running','pausing']);

export function zoteroPicker(onRead,onProcessing){
  const panel=el('details','page-card'),search=el('form','zt-search');
  const input=el('input'),find=el('button','button primary','搜索 Zotero');
  input.type='search';
  input.maxLength=1000;
  input.placeholder='题名、作者或 DOI';
  input.setAttribute('aria-label',input.placeholder);
  find.type='submit';
  search.append(input,find);
  const pager=el('div','zt-toolbar'),choices=el('div','zt-toolbar');
  const pageInfo=el('span','help'),feedback=el('p','zt-message'),report=el('section','zt-report');
  const selected=new Map(),results=el('div','zt-results'),basket=el('details','zt-basket');
  const all=el('input'),allLabel=el('label','checkbox-label');
  all.type='checkbox';allLabel.append(all,el('span','','全选本页'));
  let page=[],query='',offset=0,request=0,loading=false,sending=false,snapshot,offline=false;
  let jobId=recalled('zotero-last-job'),timer,progressRequest=0;
  function button(label,fn,style='button secondary'){
    const b=el('button',style,label);
    b.type='button';
    b.onclick=()=>action(null,fn);
    return b;
  }
  const previous=button('上一页',()=>load(query,offset-pageSize,snapshot));
  const next=button('下一页',()=>load(query,offset+pageSize,snapshot));
  const clear=button('清空选择',()=>{selected.clear();sync();},'text-button');
  const submit=button('解读所选论文',async()=>{
    if(offline||sending||!selected.size||selected.size>100)return;
    sending=true;sync();
    const keys=[...selected.keys()];
    try{
      const job=await readerAPI('/zotero/read',{method:'POST',body:{keys}});
      if(!job.id)throw Error('导入任务没有返回编号，已保留选文。');
      clearTimeout(timer);
      jobId=job.id;remember('zotero-last-job',jobId);
      for(const key of keys)selected.delete(key);
      await progress(jobId);
    }catch(e){
      sending=false;sync();throw e;
    }
  },'button primary');
  function sync(){
    let onPage=0;
    for(const check of results.querySelectorAll('input')){
      check.checked=selected.has(check.value);
      check.disabled=sending||loading||(!check.checked&&selected.size>=100);
      if(check.checked)onPage++;
    }
    all.checked=!!page.length&&onPage===page.length;
    all.indeterminate=onPage>0&&onPage<page.length;
    all.disabled=sending||loading||!page.length;
    submit.textContent='解读所选论文（'+selected.size+'）';
    submit.disabled=offline||loading||sending||!selected.size;
    clear.disabled=sending||!selected.size;
    previous.disabled=next.disabled=loading;
    basket.hidden=!selected.size;
    basket.replaceChildren(el('summary','','已选 '+selected.size+' / 100 篇，查看清单'));
    for(const [key,p] of selected){
      const row=el('div','zt-item');
      const remove=button('移除',()=>{selected.delete(key);sync();},'text-button');
      remove.disabled=sending;row.append(el('span','',p.title),remove);basket.append(row);
    }
  }
  all.onchange=()=>{
    if(all.checked&&new Set([...selected.keys(),...page.map(p=>p.key)]).size>100){
      feedback.textContent='选取整页将超过 100 篇，请调整已选清单或先提交一批。';
    }else{
      for(const p of page)if(all.checked)selected.set(p.key,p);else selected.delete(p.key);
      feedback.textContent='';
    }
    sync();
  };
  async function load(text,start,token){
    const revision=++request;
    loading=true;sync();feedback.textContent='正在读取本机 Zotero…';
    const params=new URLSearchParams({q:text,offset:start,limit:pageSize,allow_cached:'true'});
    if(token)params.set('snapshot_id',token);
    try{
      const data=await readerAPI('/zotero/search?'+params);
      if(revision!==request)return;
      if(!Array.isArray(data.papers)||!Number.isInteger(data.total))throw Error('Zotero 返回的清单不完整，请重新搜索。');
      query=text;offset=start;snapshot=data.snapshot_id;page=data.papers;
      offline=data.source==='imported_only';
      feedback.textContent='';results.replaceChildren();
      if(offline){
        feedback.append(el('span','', 'Zotero 实时查询不可用，仅查找此前导入的 '+data.cached_count+' 条题录。启动 Zotero 并启用本地 API 后可恢复选文。'),
          button('重新连接',()=>load(input.value.trim(),0),'text-button'));
      }
      for(const p of page){
        const row=el(offline?'div':'label','zt-item'),check=el('input'),info=el('span');
        check.type='checkbox';check.value=p.key;
        check.onchange=()=>{if(check.checked)selected.set(p.key,p);else selected.delete(p.key);sync();};
        info.append(el('strong','',p.title||p.key),el('small','',[list(p.authors).join('、'),p.year,p.doi].filter(Boolean).join(' · ')));
        if(offline){
          const link=el('a','text-button','查看本地记录 ↗');
          link.href='/library?paper_id='+enc(p.paper_id);link.target='_blank';link.rel='noopener';
          row.append(info,link);
        }else row.append(check,info);
        results.append(row);
      }
      results.scrollTop=0;
      pageInfo.textContent=data.total?(offset+1)+'–'+(offset+page.length)+' / '+data.total+' 篇':'没有匹配的文献';
      previous.hidden=!offset;next.hidden=offset+page.length>=data.total;
      choices.hidden=offline||(!page.length&&!selected.size);
    }catch(e){
      if(revision!==request)return;
      feedback.replaceChildren(el('span','',e.message),button('重新搜索',()=>load(input.value.trim(),0),'text-button'));
      page=[];results.replaceChildren();pageInfo.textContent='';previous.hidden=next.hidden=true;
      choices.hidden=!selected.size;
    }finally{if(revision===request){loading=false;sync();}}
  }
  async function progress(id){
    const seq=++progressRequest;
    clearTimeout(timer);
    try{
      const job=await api('/jobs/'+enc(id));
      if(jobId!==id||progressRequest!==seq)return;
      const papers=list(job.papers);
      const jobActive=active.has(job.status);
      const batches=new Map();
      if(!jobActive){
        const ids=[...new Set(papers.map(p=>p.batch_id).filter(Boolean))];
        for(let n=0;n<ids.length;n+=6){
          if(jobId!==id||progressRequest!==seq)return;
          await Promise.all(ids.slice(n,n+6).map(async bid=>{
            try{batches.set(bid,await readerAPI('/batches/'+enc(bid)));}
            catch{batches.set(bid,null);}
          }));
        }
      }
      if(jobId!==id||progressRequest!==seq)return;
      sending=jobActive;sync();
      report.replaceChildren(el('h3','','最近一次选文'),el('p','',job.error||job.message||statusText(job.status)));
      for(const p of papers){
        const batch=batches.get(p.batch_id);
        const item=list(batch?.items).find(i=>i.paper_id===p.paper_id);
        const state=item?.status||batch?.status;
        const msg=item?.error||(state?statusText(state):p.message);
        const row=el('div','zt-item'),info=el('span');
        info.append(el('strong','',p.title||p.key),el('small','',p.batch_id&&!jobActive&&!batch?'暂时无法读取进度，可刷新重试':msg));
        row.append(info);
        const rid=p.reading_id||(item?.status==='completed'?item.reading_id:null);
        if(rid)row.append(button('打开解读',()=>onRead(rid),'text-button'));
        if(p.status==='needs_pdf'){
          const link=el('a','text-button','管理正文');link.href=p.paper_id?'/library?paper_id='+enc(p.paper_id):'/library';link.target='_blank';link.rel='noopener';row.append(link);
        }
        report.append(row);
      }
      if(papers.some(p=>p.batch_id||p.status==='busy'))report.append(button('查看解读进度',onProcessing));
      if(jobActive){
        if(panel.open)timer=setTimeout(()=>progress(id),1800);
      }else{
        if(['failed','paused'].includes(job.status))report.append(button('继续选文任务',async()=>{
          await api('/jobs/'+enc(id)+'/resume',{method:'POST'});await progress(id);
        }));
        report.append(button('刷新进度',()=>progress(id)));
      }
    }catch(e){
      if(jobId!==id||seq!==progressRequest)return;
      sending=false;sync();
      report.replaceChildren(el('p','',e.message),button('刷新进度',()=>progress(id)));
    }
  }
  panel.ontoggle=()=>{if(!panel.open)clearTimeout(timer);else if(jobId)progress(jobId);};
  search.onsubmit=e=>{e.preventDefault();load(input.value.trim(),0);};
  previous.hidden=next.hidden=choices.hidden=true;
  feedback.setAttribute('role','status');report.setAttribute('aria-live','polite');
  choices.append(allLabel,clear,submit);
  pager.append(pageInfo,previous,next);
  panel.append(el('summary','','从本机 Zotero 查找'),search,feedback,choices,basket,results,pager,report);
  sync();return panel;
}
