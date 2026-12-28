import {readerAPI} from './api.js';
import {el,notice,safeURL} from './ui.js';
import {dialog,button,post} from './research_tools.js?v=20261218';

const proofNames={publication_xmp:'出版元数据',iop_cover_and_body:'封面链接和正文',wiley_repeated_imprint:'多页出版标识',front:'首页标识',arxiv_id_equivalence:'预印本编号'};
const endpoint='/local-recovery';
Object.assign(proofNames,{book_doi:'整书 DOI',book_isbn:'整书 ISBN',chapter_doi:'章节 DOI',chapter_imprint:'章节书目信息'});

export function recoveryButton(){
  return button('找回本机 PDF',openRecovery,'button secondary');
}

function openRecovery(){
  const {d,body}=dialog('找回本机 PDF');
  const controller=new AbortController(),records=new Map(),chosen=new Set(),finished=new Set();
  const bar=el('div','recovery-bar'),list=el('div','recovery-list'),status=el('p','help','查找以前下载但未能核验的文件…');
  const meter=el('progress','recovery-meter');meter.setAttribute('aria-label','本机核验进度');
  const all=button('全选',()=>{for(const [id] of records)if(!finished.has(id))chosen.add(id);sync();},'text-button');
  const none=button('全不选',()=>{chosen.clear();sync();},'text-button');
  const restore=el('button','button primary','找回所选');restore.type='button';
  let scanning=true,writing=false;
  bar.hidden=true;status.setAttribute('role','status');
  d.addEventListener('close',()=>controller.abort());
  bar.append(all,none,restore);
  body.append(el('p','','在本机复核已有文件的题名、DOI 或 ISBN，并检查整书完整性。确认后，所选副本会作为已核验正文出现在文献库。'),meter,status,bar,list);
  function sync(){
    for(const [id,r] of records){
      r.check.disabled=writing||finished.has(id);r.check.checked=chosen.has(id);
    }
    bar.hidden=!records.size;all.disabled=none.disabled=writing;
    restore.disabled=scanning||writing||!chosen.size;
    restore.textContent=writing?'正在找回…':'找回所选（'+chosen.size+'）';
  }
  async function scan(){
    const {ids=[]}=await readerAPI(endpoint,{signal:controller.signal});
    const byPaper=new Set();meter.max=ids.length||1;meter.value=0;
    for(let i=0;i<ids.length&&d.open;i+=12){
      const group=ids.slice(i,i+12);
      status.textContent='已复核 '+i+' / '+ids.length+' 份，找到 '+records.size+' 篇。';
      const {items}=await readerAPI(endpoint+'/inspect',{method:'POST',body:{ids:group},signal:controller.signal});
      if(!d.open)return;
      for(const row of items){
        if(byPaper.has(row.paper_id))continue;
        byPaper.add(row.paper_id);
        const card=el('article','recovery-paper'),label=el('label'),check=el('input'),reason=el('small','ux-muted');
        check.type='checkbox';check.onchange=()=>{check.checked?chosen.add(row.id):chosen.delete(row.id);sync();};
        label.append(check,el('strong','',row.title));
        reason.textContent=[row.year,row.doi,row.isbns?.length?'ISBN '+row.isbns.join(' / '):'',row.pages+' 页',proofNames[row.proof]||'原文标识'].filter(Boolean).join('　');
        card.append(label,reason);list.append(card);records.set(row.id,{row,check,card});
      }
      sync();meter.value=i+group.length;
    }
    scanning=false;meter.hidden=true;
    status.textContent=records.size?'已复核 '+ids.length+' 份历史文件，可找回 '+records.size+' 篇。其余文件不会自动入库。':'当前没有可自动找回的正文。未核验通过的文件保持原样。';
    sync();
  }
  restore.onclick=async()=>{
    if(writing||!chosen.size||scanning)return;
    const ids=[...chosen];let saved=0,skipped=0;
    if(!confirm('确认找回 '+ids.length+' 篇本机正文？保留原文件及历史下载记录，不启动解读。'))return;
    try{
      writing=true;sync();
      for(let i=0;i<ids.length&&d.open;i+=10){
        status.textContent='正在逐篇复核并保存，已完成 '+(saved+skipped)+' / '+ids.length+'。';
        const rows=ids.slice(i,i+10).map(id=>({id,snapshot:records.get(id).row.snapshot}));
        const response=await post(endpoint+'/restore',{rows});
        for(const {id} of rows){
          const r=records.get(id),result=response.items.find(v=>v.id===id);
          chosen.delete(id);finished.add(id);
          if(result){
            const link=el('a','text-button','已找回，打开 PDF ↗');
            link.href=safeURL(result.pdf_url);link.target='_blank';link.rel='noopener noreferrer';r.card.append(link);saved++;
          }else{r.card.append(el('small','help','已存在正文或复核状态变化，本次跳过。'));skipped++;}
        }
      }
      status.textContent='已找回 '+saved+' 篇，跳过 '+skipped+' 篇。关闭窗口后可在文献库查看。';
      if(!d.open)notice('已找回 '+saved+' 篇。其余项目可再次复核。');
    }catch(e){status.textContent='已保存 '+saved+' 篇。'+e.message;}
    finally{writing=false;sync();}
  };
  scan().catch(e=>{if(d.open){meter.hidden=true;status.textContent='复核未完成。'+e.message;}});
}
