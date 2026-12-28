import {readerAPI} from './api.js';
import {el,action,link,enc,loading,list,notice} from './ui.js';

export const endpoint='/dual-reviews';
export const levels={core:'核心',support:'支撑',background:'背景',application:'应用',adjacent:'相邻'};
export function button(label,fn,style='button secondary'){
  const node=el('button',style,label);
  node.type='button';
  node.onclick=()=>action(node,fn);
  return node;
}

export function field(label,input){
  const row=el('label','rv-field');
  input.setAttribute('aria-label',label);
  row.append(el('span','',label),input);
  return row;
}

export function paperLabel(p){
  return [p.author,p.year,p.doi].filter(Boolean).join(' · ');
}

export function statusName(s){
  if(s.execution_status==='cancelled')return '已取消';
  if(s.phase==='insufficient')return '证据不足';
  return ({queued:'排队中',running:'进行中',failed:'需处理',paused:'已暂停',waiting_user:'需处理',
    awaiting_confirmation:'待确认目录',completed:'已完成',draft:'待修订'})[s.execution_status]||'已保存';
}

export function dateLabel(iso,full=false){
  const d=new Date(iso);
  if(!iso||!Number.isFinite(+d))return '';
  return d.toLocaleDateString('zh-CN',{year:'numeric',month:'2-digit',day:'2-digit'})+
    (full?' '+d.toLocaleTimeString('zh-CN',{hour:'2-digit',minute:'2-digit',hour12:false}):'');
}

export function citationIndex(s){
  const papers=new Map();
  for(const chapter of list(s.drafts)){
    for(const paragraph of chapter.paragraphs){
      for(const cite of list(paragraph.citations)){
        if(!papers.has(cite.key))papers.set(cite.key,{...cite,number:papers.size+1,pages:new Map(),refs:new Set()});
        const entry=papers.get(cite.key);
        entry.pages.set(cite.url,cite.page);
        for(const ref of list(cite.refs))entry.refs.add(ref);
      }
    }
  }
  return papers;
}

function pageLinks(citations){
  const links=el('div','rv-page-links');
  const unique=new Map(citations.map(c=>[c.url,c.page]));
  for(const [url,page] of [...unique].sort((a,b)=>a[1]-b[1])){
    if(url)links.append(link('PDF 第 '+page+' 页 ↗',url));
  }
  return links;
}

export function showEvidence(s,paper,refs=[]){
  const dialog=el('dialog','rv-dialog');
  dialog.setAttribute('aria-label','核对原文依据');
  const header=el('div','rv-dialog-head');
  header.append(el('strong','','原文依据'),button('关闭',()=>dialog.close(),'text-button'));
  const content=el('div','rv-dialog-body'),body=el('div');
  content.append(el('h2','',paper.title),el('p','muted',paperLabel(paper)),body);
  dialog.append(header,content);
  document.body.append(dialog);
  dialog.onclose=()=>dialog.remove();
  dialog.onclick=e=>{if(e.target===dialog)dialog.close();};
  dialog.showModal();
  const load=async()=>{
    body.replaceChildren(loading('正在核对 PDF 与原文片段…'));
    try{
      const data=await readerAPI(endpoint+'/'+enc(s.id)+'/papers/'+enc(paper.key));
      if(!dialog.open)return;
      const selected=new Set(refs);
      const records=list(data.records).filter(r=>!selected.size||selected.has(r.id));
      body.replaceChildren();
      if(selected.size&&new Set(records.map(r=>r.id)).size!==selected.size)
        body.append(el('p','rv-warning','部分引用未能定位，请重新核对本段依据。'));
      if(!records.length)body.append(el('p','muted','本次未返回可核对的原文。'));
      for(const r of records){
        const entry=el('section','rv-quote');
        entry.append(pageLinks([r]),el('blockquote','',r.source_exact_span||r.text||''));
        body.append(entry);
      }
    }catch(e){
      body.replaceChildren(el('p','rv-warning',e.message),button('重新核对',load));
    }
  };
  return load();
}

function citeButton(s,paper,refs,number){
  const b=button('['+number+']',()=>showEvidence(s,paper,refs),'rv-cite');
  b.title=paper.title;
  b.setAttribute('aria-label','核对引文 '+number+' · '+paper.title);
  return b;
}

function statementCitations(s,refs,p,st){
  const groups=new Map(),targets=st?new Set(st.refs):null;
  for(const cite of list(p.citations)){
    const selected=list(cite.refs).filter(id=>!targets||targets.has(id));
    if(targets&&!selected.length)continue;
    if(!groups.has(cite.key))groups.set(cite.key,[]);
    groups.get(cite.key).push(...selected);
  }
  return [...groups].filter(([key])=>refs.has(key)).sort(([a],[b])=>refs.get(a).number-refs.get(b).number)
      .map(([key,ids])=>citeButton(s,refs.get(key),ids,refs.get(key).number));
}

export function renderClaims(s,refs,onEdit){
  const root=el('section','ux-stack'),tools=el('div','ux-toolbar'),results=el('div','ux-stack');
  const search=el('input'),kind=el('select'),count=el('span','ux-muted');
  search.type='search';search.placeholder='检索正文、依据或判断理由';search.setAttribute('aria-label',search.placeholder);
  kind.setAttribute('aria-label','核对范围');
  const rows=[];
  for(const [i,ch] of list(s.drafts).entries())for(const [j,p] of list(ch.paragraphs).entries())
    for(const [k,t] of list(p.statements).entries())rows.push({i,j,k,p,t,title:ch.title});
  const label={fact:'原文事实',inference:'综合判断',insufficient:'依据不足'};
  const fits=(r,key)=>key==='all'||key==='risk'&&r.t.high_risk||r.t.verdict===key;
  for(const [key,name] of Object.entries({all:'全部句子',risk:'数值、因果与比较',...label})){
    const n=rows.filter(r=>fits(r,key)).length;
    kind.add(new Option(name+' · '+n,key));
    if(n&&key==='insufficient')kind.value=key;
  }
  const draw=()=>{
    const q=search.value.trim().toLowerCase();
    const matches=rows.filter(r=>fits(r,kind.value)&&[r.t.text,r.title,r.t.reason,
      ...r.p.citations.filter(c=>c.refs.some(id=>r.t.refs.includes(id))).map(c=>c.title)].join(' ').toLowerCase().includes(q));
    count.textContent=matches.length+' / '+rows.length+' 句';
    results.replaceChildren();
    for(const {i,j,k,t,p,title} of matches){
      const card=el('article','ux-item rv-statement'),top=el('div','ux-toolbar');
      top.append(el('strong',t.verdict==='insufficient'?'ux-error':'',(i+1)+'.'+(j+1)+'.'+(k+1)+'　'+label[t.verdict]),el('span','ux-muted',title));
      const reason=(t.reason||'').replace(/(?:\bE\d+\b(?:[、,，和与]\s*)?)+/g,'所引原文').replace(/所引原文所引原文/g,'所引原文');
      card.append(top,el('p','',t.text),el('p','ux-muted',reason));
      const sources=el('div','ux-toolbar');
      const buttons=statementCitations(s,refs,p,t);
      if(buttons.length)sources.append(el('span','ux-muted','核对原文'),...buttons);
      if(onEdit)sources.append(button('修改这一句',()=>onEdit([i,j,k]),'text-button'));
      card.append(sources);results.append(card);
    }
    if(!matches.length)results.append(el('p','ux-muted','当前筛选下没有符合条件的句子。'));
  };
  tools.append(kind,search,count);root.append(tools,results);
  kind.onchange=draw;search.oninput=draw;draw();return root;
}

export function renderArticle(s,refs){
  const article=el('div','rv-article'),main=el('article','rv-prose'),toc=el('nav','rv-toc');
  toc.setAttribute('aria-label','章节导航');toc.append(el('h3','','章节目录'));
  const mobile=el('select','rv-mobile-toc');
  mobile.setAttribute('aria-label','跳转章节');
  mobile.add(new Option('跳转章节',''));
  mobile.onchange=()=>{
    if(mobile.value!=='')sections[Number(mobile.value)].jump.click();
    mobile.value='';
  };
  toc.append(mobile);
  const sections=[];
  for(const [i,chapter] of list(s.drafts).entries()){
    const section=el('section','rv-section');
    section.id='review-chapter-'+i;
    const jump=button(chapter.title,()=>{
      section.scrollIntoView({block:'start'});highlight(i);
    },'rv-jump');
    toc.append(jump);mobile.add(new Option(chapter.title,String(i)));sections.push({section,jump});
    section.append(el('h2','',chapter.title));
    for(const paragraph of chapter.paragraphs){
      const p=el('p');
      if(paragraph.statements?.length&&s.claim_report){
        for(const st of paragraph.statements){
          const tail=st.text.match(/[。！？.!?]+[”’）)]*\s*$/)?.[0]||'';
          p.append(document.createTextNode(st.text.slice(0,st.text.length-tail.length)),
                   ...statementCitations(s,refs,paragraph,st));
          if(st.verdict==='insufficient')p.append(el('span','ux-error','〔待核〕'));
          p.append(document.createTextNode(tail));
        }
      }else p.append(document.createTextNode(paragraph.text),...statementCitations(s,refs,paragraph,null));
      section.append(p);
    }
    if(!chapter.paragraphs.length)section.append(el('p','rv-warning','这一章还没有通过核对的正文。'));
    if(chapter.gaps?.length){
      const gaps=el('details','rv-footnote');
      gaps.append(el('summary','','本章证据边界 · '+chapter.gaps.length));
      for(const g of chapter.gaps)gaps.append(el('p','',g));
      section.append(gaps);
    }
    main.append(section);
  }
  function highlight(index){
    sections.forEach(({jump},i)=>jump.setAttribute('aria-current',String(i===index)));
  }
  highlight(0);
  if(sections.length>1)article.append(toc);
  article.append(main);
  return {article,observe(){
    if(!globalThis.IntersectionObserver||!sections.length)return;
    const observer=new IntersectionObserver(()=>{
      const index=sections.findLastIndex(({section})=>section.getBoundingClientRect().top<=innerHeight*.39);
      highlight(Math.max(0,index));
    },{rootMargin:'-18% 0px -62% 0px'});
    for(const {section} of sections)observer.observe(section);
    return observer;
  }};
}

export function renderSources(s,citations,all){
  const rows=all?list(s.sources):[...citations.values()];
  const root=el('section','rv-sources'),tools=el('div','rv-search-tools'),search=el('input'),results=el('div'),count=el('span','muted');
  search.type='search';search.placeholder='搜索题名、作者、年份或 DOI';search.setAttribute('aria-label',search.placeholder);
  const filter=el('select');filter.setAttribute('aria-label','证据分级');
  filter.add(new Option('全部分级',''));
  for(const [k,label] of Object.entries(levels)){
    const n=rows.filter(p=>p.level===k).length;
    if(n)filter.add(new Option(label+' · '+n,k));
  }
  tools.append(search);if(all)tools.append(filter);tools.append(count);
  if(all){
    const info=el('details','rv-footnote');
    info.append(el('summary','','检索轮次、研究分歧与证据缺口'));
    info.ontoggle=()=>{
      if(!info.open||info.dataset.loaded)return;
      info.dataset.loaded='yes';
      const detail=el('div'),leads=el('details','rv-leads');info.append(detail);
      const fetchPage=async(offset=0)=>{
        const data=await readerAPI(endpoint+'/'+enc(s.id)+'/discovery?offset='+offset);
        if(!offset){
          if(!data.ready){detail.append(el('p','muted','检索结果正在整理。'));return;}
          detail.append(el('p','','共检索 '+data.rounds+' 轮。'));
          const verdicts={agreement:'结论一致',different_conditions:'条件不同',insufficient:'证据不足',conflict:'结论有分歧'};
          const sources=new Map(rows.map(row=>[row.key,row]));
          for(const r of list(data.comparisons)){
            const comparison=el('div','rv-comparison');
            comparison.append(el('strong','',verdicts[r.status]||'待核对'),el('p','',r.reason));
            for(const k of (r.pair||'').split(' / ')){
              const paper=sources.get(k);
              if(paper)comparison.append(button(k+' · '+paper.title,()=>showEvidence(s,paper),'rv-source-title'));
            }
            detail.append(comparison);
          }
          for(const g of list(data.gaps))detail.append(el('p','',g.advice||g.label||g));
          if(data.total_uncollected){
            leads.append(el('summary','','查看库外 DOI 线索（'+data.total_uncollected+' 条，待核实）'));
            detail.append(leads);
          }
        }
        const items=list(data.uncollected);
        for(const paper of items){
          const doi=typeof paper==='string'?paper:paper.doi;
            if(doi){
              const row=el('div','rv-doi');
              if(/^10\.\d{4,9}\/\S{3,}$/i.test(doi))row.append(link(doi,'https://doi.org/'+doi));
              else row.append(el('span','',doi+'（标识不完整）'));
              if(paper.cited_by?.length)row.append(el('span','rv-hint',' · '+paper.cited_by.length+' 篇提及'));
              leads.append(row);
            }
        }
        if(items.length&&offset+items.length<data.total_uncollected){
          const more=button('更多 DOI 线索',async()=>{await fetchPage(offset+items.length);more.remove();});
          leads.append(more);
        }
      };
      action(null,async()=>{try{await fetchPage();}catch(e){detail.remove();info.open=false;delete info.dataset.loaded;throw e;}});
    };
    root.append(info);
  }
  const render=()=>{
    const q=search.value.toLowerCase().trim();
    const visible=rows.filter(p=>(!filter.value||filter.value===p.level)&&[p.title,paperLabel(p)].join(' ').toLowerCase().includes(q));
    count.textContent=visible.length+' 篇';results.replaceChildren();
    if(!visible.length)results.append(el('p','muted','没有符合条件的文献。'));
    for(const p of visible){
      const row=el('article','rv-source'),ref=citations.get(p.key);
      const title=button((ref?'['+ref.number+'] ':'')+p.title,()=>showEvidence(s,p,all?[]:[...ref.refs]),'rv-source-title');
      const meta=el('div','rv-source-meta');
      if(all&&p.level)meta.append(el('span','rv-level',levels[p.level]||p.level));
      meta.append(el('span','',paperLabel(p)));
      row.append(title,meta);
      if(ref)row.append(pageLinks([...ref.pages].map(([url,page])=>({page,url}))));
      results.append(row);
    }
  };
  search.oninput=filter.onchange=render;root.append(tools,results);render();return root;
}

export async function downloadReview(s,format){
  const path='/api/v1/reader'+endpoint+'/'+enc(s.id)+'/export?format='+format+'&allow_draft='+(s.execution_status==='draft');
  const response=await fetch(path);
  if(!response.ok){
    const data=await response.json().catch(()=>({}));
    const reason=data.detail?.message||data.error?.message||data.detail||'请检查原文是否可用后重试。';
    throw Error('导出失败，'+reason);
  }
  const blob=await response.blob();
  if(!blob.size||(!['json'].includes(format)&&blob.type.includes('application/json')))throw Error('导出文件不完整，请重试。');
  const a=el('a');
  const title=s.question.replace(/[\\/:*?"<>|\u0000-\u001f]/g,' ').trim().slice(0,80);
  a.download=(title||'文献综述')+(s.execution_status==='draft'?' - 草稿':'')+'.'+format;
  a.href=URL.createObjectURL(blob);document.body.append(a);a.click();a.remove();
  setTimeout(()=>URL.revokeObjectURL(a.href),60000);
  notice('已生成 '+a.download);
}
