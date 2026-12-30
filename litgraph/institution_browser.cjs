'use strict';
// User-connected publisher session. Only a visible PDF link on a positively
// identified, authorized article can supply a PDF, never a constructed file URL.
const fs=require('node:fs');
const path=require('node:path');
const {performance}=require('node:perf_hooks');
const {savePdfBuffer}=require('./browser_pdf.cjs');
const wait=ms=>new Promise(resolve=>setTimeout(resolve,ms));
const host={ieee:'ieeexplore.ieee.org',springer:'link.springer.com'};
const normalize=value=>String(value||'').normalize('NFKC').toLowerCase().replace(/[^\p{L}\p{N}]/gu,'');
function identify(paper={}){
  const doi=String(paper.doi||paper.ids?.doi||'').trim().replace(/^https?:\/\/(?:dx\.)?doi\.org\//i,'').toLowerCase();
  const m=/^10\.(1109|1007)\/[a-z0-9._()\/:;-]+$/.exec(doi);
  if(!m||doi.includes('..')||doi.startsWith('10.1007/978')||!paper.title)return null;
  return {publisher:m[1]==='1109'?'ieee':'springer',doi};
}
function official(value,kind){
  try{
    const u=new URL(value);
    if(u.protocol!=='https:'||u.hostname!==host[kind]||u.username||u.password||u.port)return null;
    return u;
  }catch{return null;}
}
function pageIdentity(url,kind,doi){
  const u=official(url,kind);
  if(!u)return null;
  try {
    const pathname=decodeURIComponent(u.pathname);
    if(kind==='springer')return pathname.replace(/^\/article\//,'').replace(/\/$/,'').toLowerCase()===doi?doi:null;
    return /^\/(?:abstract\/)?document\/(\d+)\/?$/.exec(pathname)?.[1]||null;
  }catch{return null;}
}
function boundLink(link,kind,identity,stage){
  const u=official(link.href,kind);
  if(!u)return false;
  if(kind==='springer'){
    try{return stage==='article'&&!link.frame&&decodeURIComponent(u.pathname).toLowerCase()==='/content/pdf/'+identity+'.pdf'&&/\bpdf\b/i.test(link.label);}
    catch{return false;}
  }
  if(u.searchParams.getAll('arnumber').length!==1||u.searchParams.get('arnumber')!==identity)return false;
  return stage==='article'?!link.frame&&u.pathname==='/stamp/stamp.jsp'&&/\bpdf\b/i.test(link.label):
    link.frame&&u.pathname==='/stampPDF/getPDF.jsp';
}

// Runs in a project-owned tab. It does not read inputs, cookies or page prose.
function visibleDocument(){
  const visible=e=>e.getClientRects().length>0&&!e.closest('[hidden],[aria-hidden="true"],[aria-disabled="true"]')&&getComputedStyle(e).visibility!=='hidden';
  const links=[...document.querySelectorAll('a[href],iframe[src],embed[src]')].filter(visible);
  const meta=[...document.querySelectorAll('meta[name="citation_doi" i],meta[name="dc.identifier" i],meta[name="prism.doi" i]')].map(n=>n.content);
  const canonical=links.filter(a=>/^https:\/\/(?:dx\.)?doi\.org\//i.test(a.href||'')&&!a.closest('section.references,#references,[role="doc-bibliography"]')).map(a=>a.href);
  return {title:document.title,h1:document.querySelector('h1')?.innerText||'',
    text:[...document.querySelectorAll('[role="alert"],[role="dialog"] h2')].filter(visible).map(e=>e.innerText).join(' ').slice(0,500),
    doi:(meta.length?meta:canonical).map(d=>String(d).replace(/^https?:\/\/(?:dx\.)?doi\.org\//i,'').trim().toLowerCase()).filter(d=>/^10\.\d+\//.test(d)).slice(0,5),
    current:location.href,ready:document.readyState,
    links:links.filter(a=>a.src||/pdf/i.test(a.innerText||a.getAttribute('aria-label')||'')).map(e=>({
      href:e.href||e.src,frame:!!e.src,label:(e.innerText||e.getAttribute('aria-label')||'').slice(0,100)
    }))};
}

async function readVisibleFile(from,href,bufferKey,timeout,limit){
  if(location.href!==from||new URL(href).origin!==location.origin)return {error:'publisher_link_changed'};
  const link=[...document.querySelectorAll('a[href],iframe[src],embed[src]')].find(e=>(e.href||e.src)===href&&e.getClientRects().length&&!e.closest('[hidden],[aria-hidden="true"],[aria-disabled="true"]'));
  if(!link)return {error:'publisher_link_changed'};
  const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),timeout);
  try{
    const reply=await fetch(href,{credentials:'same-origin',redirect:'error',signal:controller.signal});
    if(reply.status!==200)return {http_status:reply.status,error:[401,403].includes(reply.status)?'publisher_access_required':reply.status===429?'rate_limited':'publisher_http_error'};
    if(!/^(application\/pdf|application\/octet-stream)\b/i.test(reply.headers.get('Content-Type')||''))return {error:'publisher_pdf_not_returned'};
    if(Number(reply.headers.get('Content-Length')||0)>limit)return {error:'pdf_too_large'};
    const data=reply.body.getReader(),parts=[];
    let length=0;
    while(true){
      const {done,value}=await data.read();
      if(done)break;
      length+=value.length;
      if(length>limit){await data.cancel();return {error:'pdf_too_large'};}
      parts.push(value);
    }
    const bytes=new Uint8Array(length);let pos=0;
    for(const part of parts){bytes.set(part,pos);pos+=part.length;}
    if(String.fromCharCode(...bytes.subarray(0,5))!=='%PDF-')return {error:'not_a_pdf'};
    window[bufferKey]=bytes;
    return {bytes:length,http_status:200};
  }catch(err){return {error:err.name==='AbortError'?'publisher_transfer_timeout':'publisher_transfer_failed'};}
  finally{clearTimeout(timer);}
}

async function download(worker,request,helpers){
  const id=identify(request.paper);
  if(!id||!path.isAbsolute(request.output_path||'')||fs.existsSync(request.output_path))return {status:'unavailable',error:'invalid_publisher_request'};
  const {publisher,doi}=id;
  const started=performance.now();
  const deadline=started+Math.max(2,Math.min(180,Number(request.timeout_seconds)||40))*1000;
  const remaining=()=>{const left=deadline-performance.now();if(left<=0)throw Error('timeout');return left;};
  let source='',stage='article',identity=null,targetId=null,session=null,key=null;
  const result=(error,extra={})=>({status:error?'unavailable':'success',error,provider:'authorized_browser:'+publisher,
    source_url:helpers.safeUrl(source),browser_status:worker.state,connection_generation:worker.generation,
    elapsed_ms:Math.round(performance.now()-started),diagnostics:{publisher,stage},...extra});
  if(worker.state!=='connected')return result('browser_connection_required');
  try{
    const earlier=worker.paperTargets.get(doi);
    if(earlier&&worker.ownedTargets.has(earlier)){
      const tabs=(await worker.send('Target.getTargets',{},undefined,remaining())).targetInfos||[];
      if(tabs.some(t=>t.targetId===earlier&&pageIdentity(t.url,publisher,doi)))targetId=earlier;
    }
    if(!targetId){
      await worker.pagePacer.acquire(remaining);
      targetId=(await worker.createBackgroundTarget('https://doi.org/'+doi,remaining)).targetId;
      worker.paperTargets.set(doi,targetId);
    }
    while(remaining()>0){
      const tabs=(await worker.send('Target.getTargets',{},undefined,remaining())).targetInfos||[];
      const tab=tabs.find(t=>t.targetId===targetId&&t.type==='page'&&worker.ownedTargets.has(targetId));
      if(!tab||tab.url==='about:blank'||/^https:\/\/(?:dx\.)?doi\.org\//i.test(tab.url)){
        await wait(Math.min(260,remaining()));continue;
      }
      source=tab.url;
      if(!official(source,publisher))return result('publisher_redirect_requires_user');
      const documentId=pageIdentity(source,publisher,doi);
      if(stage==='article'&&!documentId)return result('publisher_access_required');
      if(stage==='viewer'&&!boundLink({href:source,label:'PDF'},publisher,identity,'article'))return result('publisher_link_changed');
      session=await worker.session(targetId,remaining);
      const info=await worker.evaluate('/*litgraph:connected-info*/('+visibleDocument+')()',session,remaining);
      if(info?.current!==source||info.ready==='loading'){await wait(Math.min(270,remaining()));continue;}
      if(helpers.challengeEvidence(info).blocked)return result('publisher_verification_required',{kind:'verification'});
      if(stage==='article'){
        const exactTitle=normalize(info.h1)===normalize(request.paper.title);
        const correctDoi=info.doi?.includes(doi);
        if(info.doi?.length&&!correctDoi)return result('paper_identity_mismatch');
        if(!correctDoi&&(!exactTitle||publisher==='ieee'&&!doi.endsWith('.'+documentId))){
          if(info.ready==='complete'&&info.h1)return result('paper_identity_mismatch');
          await wait(Math.min(300,remaining()));continue;
        }
        identity=documentId;
      }
      const matched=info.links.filter(l=>boundLink(l,publisher,identity,stage));
      const choices=[...new Set(matched.map(l=>l.href))];
      if(choices.length>1)return result('repository_multiple_files');
      if(!choices.length){
        if(info.ready==='complete'&&performance.now()-started>7000)return result('publisher_pdf_link_absent');
        await wait(Math.min(360,remaining()));continue;
      }
      const href=choices[0];
      if(publisher==='ieee'&&stage==='article'){
        await worker.pagePacer.acquire(remaining);
        const viewer=(await worker.createBackgroundTarget(href,remaining)).targetId;
        await worker.releaseSession?.(targetId);
        targetId=viewer;stage='viewer';continue;
      }
      key='__litgraphInstitutionPDF_'+process.pid+'_'+Date.now();
      const args=[source,href,key,Math.ceil(remaining()),100*1024*1024].map(x=>JSON.stringify(x)).join(',');
      const transfer=await worker.evaluate('/*litgraph:connected-pdf*/('+readVisibleFile+')('+args+')',session,remaining);
      if(!transfer||transfer.error||!Number.isSafeInteger(transfer.bytes)||transfer.bytes<5||transfer.bytes>100*1024*1024){
        return result(transfer?.error||'publisher_pdf_not_returned',{http_status:transfer?.http_status});
      }
      await savePdfBuffer(worker,session,key,transfer.bytes,request.output_path,remaining);
      return result('',{bytes:transfer.bytes,http_status:200,path:request.output_path});
    }
  }catch(e){return result(worker.state!=='connected'?'browser_disconnected':e.message==='timeout'?'publisher_transfer_timeout':'publisher_transfer_failed');}
  finally{
    if(session&&key)try{await worker.evaluate('delete window['+JSON.stringify(key)+']',session,()=>800);}catch{}
    if(targetId)await worker.releaseSession?.(targetId);
  }
  return result('publisher_pdf_link_absent');
}
module.exports={identify,official,pageIdentity,boundLink,visibleDocument,readVisibleFile,download};
