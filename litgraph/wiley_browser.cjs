'use strict';
// Wiley provider for the existing browser worker and durable download queue.
const fs = require('node:fs');
const path = require('node:path');
const { performance } = require('node:perf_hooks');
const { savePdfBuffer } = require('./browser_pdf.cjs');
const MAX_BYTES = 100 * 1024 * 1024;
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));

function wileyDoi(value) {
  try {
    const u = new URL(value);
    if (u.protocol !== 'https:' || u.username || u.password ||
        !(u.hostname === 'onlinelibrary.wiley.com' || u.hostname.endsWith('.onlinelibrary.wiley.com'))) return '';
    return decodeURIComponent(u.pathname).match(/^\/doi\/(?:(?:abs|full|pdf|epdf|pdfdirect)\/)?(10\.\d{4,9}\/[^?#]+?)\/?$/i)?.[1]?.toLowerCase() || '';
  } catch { return ''; }
}

function supportsWiley(paper = {}) {
  const doi = String(paper.doi || paper.ids?.doi || '').trim().replace(/^https?:\/\/(?:dx\.)?doi\.org\//i,'').toLowerCase();
  return /^10\.(?:1002|1111)\/.+/i.test(doi) || (!!doi &&
    [...Object.values(paper.urls || {}),paper.url].some(u => wileyDoi(u) === doi));
}

function pageInfo() {
  const visible = e => e.getClientRects().length > 0 && e.getAttribute('aria-disabled') !== 'true';
  const controls = [...document.querySelectorAll('a[href],button,[role="button"]')].filter(visible);
  const links = controls.filter(e => e.href).map(e => ({ href: e.href, text: String(e.innerText || '').slice(0,160) }));
  // The ePDF viewer hides its own download link in its responsive toolbar.
  // Use only the publisher-marked PDF anchor, still restricted to this DOI.
  for (const e of document.querySelectorAll('a[href][data-download-files-key="pdf"]')) {
    if (e.getAttribute('aria-disabled') !== 'true' && !links.some(l => l.href === e.href)) links.push({href:e.href,text:'PDF download'});
  }
  for (const e of document.querySelectorAll('iframe[src],embed[src]')) if (visible(e)) links.push({href:e.src,text:'embedded PDF'});
  return {title:document.title,h1:document.querySelector('h1')?.innerText || '',ready:document.readyState,document_url:location.href,
    text:controls.map(e => e.innerText || '').join('\n').slice(0,4000),links,
    access:{controls:controls.map(e => String(e.innerText || '').trim()),panels:[]}};
}

async function fetchLinkedPdf(documentUrl, pdfUrl, bufferKey, maxBytes, timeoutMs) {
  const sanitize = value => { try { const u = new URL(value); return `${u.protocol}//${u.host}${u.pathname}`; } catch { return ''; } };
  const allowed = value => {
    try {
      const u = new URL(value), expected = new URL(pdfUrl);
      return u.protocol === 'https:' && !u.username && !u.password &&
        (u.hostname === 'onlinelibrary.wiley.com' || u.hostname.endsWith('.onlinelibrary.wiley.com')) &&
        !!decodeURIComponent(expected.pathname).match(/^\/doi\/(?:(?:abs|full|pdf|epdf|pdfdirect)\/)?(10\.\d{4,9}\/[^?#]+?)\/?$/i) &&
        decodeURIComponent(u.pathname).match(/^\/doi\/(?:(?:abs|full|pdf|epdf|pdfdirect)\/)?(10\.\d{4,9}\/[^?#]+?)\/?$/i)?.[1]?.toLowerCase() ===
          decodeURIComponent(expected.pathname).match(/^\/doi\/(?:(?:abs|full|pdf|epdf|pdfdirect)\/)?(10\.\d{4,9}\/[^?#]+?)\/?$/i)?.[1]?.toLowerCase();
    } catch { return false; }
  };
  if (location.href !== documentUrl || !allowed(documentUrl) || !allowed(pdfUrl)) return {error:'pdf_document_changed'};
  const observed = location.href === pdfUrl || [...document.querySelectorAll('a[href],iframe[src],embed[src]')]
    .some(e => (e.href || e.src) === pdfUrl && (e.getClientRects().length > 0 ||
      (e.tagName === 'A' && e.getAttribute('data-download-files-key') === 'pdf')) && e.getAttribute('aria-disabled') !== 'true');
  if (!observed) return {error:'pdf_link_changed'};
  const controller = new AbortController(), timer = setTimeout(() => controller.abort(),timeoutMs);
  window[bufferKey+'_abort'] = controller;
  try {
    const r = await fetch(pdfUrl,{credentials:'include',cache:'no-store',signal:controller.signal});
    const meta = {http_status:r.status,source_url:sanitize(r.url),content_type:r.headers.get('content-type') || ''};
    if (!allowed(r.url)) return {...meta,error:'publisher_redirect_requires_user'};
    if (r.status !== 200) return meta;
    if (Number(r.headers.get('content-length') || 0) > maxBytes) return {...meta,error:'pdf_too_large'};
    if (!/application\/pdf|octet-stream/i.test(meta.content_type)) {
      let gate = null;
      // A publisher HTML response is not by itself a login/challenge. Inspect
      // only a bounded inert title/heading, never return form data or tokens.
      if (r.body?.getReader && typeof DOMParser !== 'undefined') {
        const reader = r.body.getReader(), parts=[]; let size=0;
        while (size < 24000) { const item=await reader.read();if(item.done)break;parts.push(item.value);size+=item.value.length; }
        await reader.cancel();
        const bytes=new Uint8Array(Math.min(size,24000));let offset=0;
        for(const part of parts){const slice=part.subarray(0,bytes.length-offset);bytes.set(slice,offset);offset+=slice.length;if(offset===bytes.length)break;}
        const doc=new DOMParser().parseFromString(new TextDecoder().decode(bytes),'text/html');
        const heading=`${doc.title}\n${doc.querySelector('h1')?.textContent||''}`;
        if(/just a moment|verify you are human|security verification|captcha|正在进行安全验证|请稍候/i.test(heading))gate='verification';
        else if(/^(?:log ?in|sign ?in|institutional login)/i.test(heading.trim()))gate='login';
      }
      return {...meta,error:'not_a_pdf',gate};
    }
    const reader = r.body.getReader(), parts = []; let size = 0;
    while (true) {
      const {done,value} = await reader.read(); if (done) break;
      size += value.length;
      if (size > maxBytes) { await reader.cancel(); return {...meta,error:'pdf_too_large'}; }
      parts.push(value);
    }
    const bytes = new Uint8Array(size); let offset = 0;
    for (const part of parts) { bytes.set(part,offset); offset += part.length; }
    const signature = String.fromCharCode(...bytes.slice(0,5));
    if (signature === '%PDF-') window[bufferKey] = bytes;
    return {...meta,bytes:size,signature};
  } catch (error) { return {error:error.name === 'AbortError' ? 'pdf_fetch_timeout' : 'pdf_fetch_failed'}; }
  finally { clearTimeout(timer); delete window[bufferKey+'_abort']; }
}

async function fetchWithPolling(worker,session,documentUrl,pdfUrl,bufferKey,budget,remaining) {
  const resultKey=bufferKey+'_result',deadline=performance.now()+budget;
  const bounded=()=>Math.min(3000,remaining());
  try {
    await worker.evaluate(`/*litgraph:wiley-fetch-start*/(()=>{window[${JSON.stringify(resultKey)}]={pending:true};(${fetchLinkedPdf})(${JSON.stringify(documentUrl)},${JSON.stringify(pdfUrl)},${JSON.stringify(bufferKey)},${MAX_BYTES},${budget}).then(r=>window[${JSON.stringify(resultKey)}]=r).catch(()=>window[${JSON.stringify(resultKey)}]={error:'pdf_fetch_failed'});return true})()`,session,bounded);
    while(performance.now()<deadline) {
      const meta=await worker.evaluate(`/*litgraph:wiley-fetch-status*/window[${JSON.stringify(resultKey)}]||{error:'pdf_document_changed'}`,session,bounded);
      if(!meta?.pending)return meta || {error:'pdf_document_changed'};
      await sleep(Math.min(200,Math.max(1,deadline-performance.now()),remaining()));
    }
    return {error:'pdf_fetch_timeout'};
  } catch(error) {
    if(error.message==='browser_command_timeout')return {error:'pdf_fetch_timeout'};
    throw error;
  } finally {
    try { await worker.evaluate(`/*litgraph:wiley-fetch-cleanup*/(()=>{window[${JSON.stringify(bufferKey+'_abort')}]?.abort();delete window[${JSON.stringify(resultKey)}];return true})()`,session,()=>Math.min(1000,remaining())); } catch {}
  }
}

async function downloadWiley(worker,request,helpers) {
  const {safeUrl,challengeEvidence,noPermissionEvidence} = helpers;
  const started = performance.now(), timeout = Math.min(180,Math.max(2,Number(request.timeout_seconds) || 40))*1000;
  const remaining = () => { const left = started + timeout - performance.now(); if (left <= 0) throw new Error('download_timeout'); return left; };
  const paper = request.paper || {}, doi = String(paper.doi || paper.ids?.doi || '').replace(/^https?:\/\/(?:dx\.)?doi\.org\//i,'').toLowerCase();
  let targetId = worker.paperTargets.get(doi), source = '', session, bufferKey;
  const diagnostics = {};
  const result = (status,error='',extra={}) => ({status,error,provider:'authenticated_browser:wiley',source_url:safeUrl(source),
    elapsed_ms:Math.round(performance.now()-started),browser_status:worker.state,connection_generation:worker.generation,diagnostics,...(targetId?{tab_id:targetId}:{}),...extra});
  const waiting = async error => {
    if (require('./browser_retry.cjs').TRANSIENT.has(error)) return result('unavailable',error,{retryable:true});
    return result('waiting_user',error);
  };
  if (!/^10\.\d{4,9}\/[a-z0-9._;()/:-]+$/i.test(doi) || !supportsWiley(paper)) return result('unavailable','unsupported_publisher');
  if (!request.output_path || !path.isAbsolute(request.output_path)) return result('configuration_required','absolute_output_path_required');
  if (fs.existsSync(request.output_path)) return result('unavailable','output_path_exists');
  if (worker.state !== 'connected') return result('waiting_user','browser_connection_required');
  try {
    const visited = new Set();
    let challengeStarted = null;
    while (remaining() > 0) {
      const targets = ((await worker.send('Target.getTargets',{},undefined,remaining())).targetInfos || []).filter(t=>worker.ownedTargets.has(t.targetId));
      const tracked = targets.find(t => t.targetId === targetId);
      let target = targets.find(t => t.type === 'page' && wileyDoi(t.url) === doi && t.targetId === targetId) ||
        targets.find(t => t.type === 'page' && wileyDoi(t.url) === doi) || tracked;
      if (!target) {
        source = [paper.urls?.landing,paper.urls?.pdf,paper.url].find(u => wileyDoi(u) === doi && !/\/doi\/(?:e?pdf|pdfdirect)\//i.test(u)) || `https://onlinelibrary.wiley.com/doi/${doi}`;
        await worker.pagePacer.acquire(remaining);
        targetId = (await worker.createBackgroundTarget(source,remaining)).targetId;
        worker.paperTargets.set(doi,targetId);
        await sleep(Math.min(250,remaining())); continue;
      }
      targetId = target.targetId; worker.paperTargets.set(doi,targetId); source = target.url;
      if (wileyDoi(source) !== doi) {
        if (source === 'about:blank' || /^https:\/\/doi.org\//i.test(source)) { await sleep(Math.min(250,remaining())); continue; }
        return await waiting('institution_login_required');
      }
      session = await worker.session(targetId,remaining);
      const info = await worker.evaluate(`/*litgraph:wiley-info*/(${pageInfo})()`,session,remaining);
      diagnostics.document = {url:safeUrl(info.document_url),ready:info.ready};
      if (info.document_url && (info.document_url !== source || info.ready === 'loading')) {
        await sleep(Math.min(200,remaining()));continue;
      }
      const challenge = challengeEvidence(info);
      if (challenge.blocked) {
        // Some publisher interstitials clear on their own during navigation.
        // Observe only: never click, fetch, navigate or submit through a gate.
        challengeStarted ??= performance.now();
        diagnostics.challenge = {...challenge, wait_ms:Math.round(performance.now()-challengeStarted)};
        if (performance.now()-challengeStarted < 8000 && remaining() > 1000) {
          await sleep(Math.min(250,remaining()-750)); continue;
        }
        return await waiting('publisher_verification_required');
      }
      if (challengeStarted !== null) {
        // Fetch only after a fresh observation of this DOI's committed document
        // confirms that the gate is gone and the new page has finished loading.
        if (info.ready !== 'complete' || info.document_url !== source) {
          if (remaining() > 1000) { await sleep(200); continue; }
          return await waiting('publisher_verification_required');
        }
        diagnostics.challenge = {blocked:false, cleared_after_ms:Math.round(performance.now()-challengeStarted)};
        challengeStarted = null;
      }
      const fullText = (info.links || []).find(l=>wileyDoi(l.href)===doi && /\/doi\/full\//i.test(l.href));
      if (/\/doi\/abs\//i.test(source) && fullText && !visited.has(fullText.href)) {
        visited.add(fullText.href);diagnostics.full_text_landing=safeUrl(fullText.href);
        await worker.pagePacer.acquire(remaining);
        targetId=(await worker.createBackgroundTarget(fullText.href,remaining)).targetId;worker.paperTargets.set(doi,targetId);session=undefined;
        await sleep(Math.min(300,remaining()));continue;
      }
      const links = (info.links || []).filter(l => wileyDoi(l.href) === doi && /\/doi\/(?:e?pdf|pdfdirect)\//i.test(l.href));
      diagnostics.pdf_link_count = new Set(links.map(l=>l.href)).size;
      const denial = noPermissionEvidence({...info,links});
      if (denial) return result('unavailable','library_no_permission',{access_evidence:denial,retryable:false});
      let link = links.find(l => /\/doi\/(?:pdf|pdfdirect)\//i.test(l.href));
      if (!link && /\/doi\/(?:pdf|pdfdirect)\//i.test(source)) link = {href:source};
      if (link) {
        bufferKey = `__litgraphPdf_${process.pid}_${Date.now()}`;
        const fetchBudget = Math.max(500,Math.min(12000,remaining()-2000));
        const meta = await fetchWithPolling(worker,session,source,link.href,bufferKey,fetchBudget,remaining);
        diagnostics.fetch = {source_url:meta.source_url,http_status:meta.http_status,content_type:meta.content_type,error:meta.error,gate:meta.gate};
        if (meta.signature === '%PDF-' && Number.isInteger(meta.bytes) && meta.bytes >= 5 && meta.bytes <= MAX_BYTES) {
          await savePdfBuffer(worker,session,bufferKey,meta.bytes,path.resolve(request.output_path),remaining);
          source = meta.source_url;
          return result('success','',{path:path.resolve(request.output_path),bytes:meta.bytes,http_status:200,content_type:meta.content_type});
        }
        if (meta.error === 'publisher_redirect_requires_user' || meta.gate === 'login') return await waiting('institution_login_required');
        if (meta.http_status === 401 || meta.http_status === 403 || ['not_a_pdf','pdf_fetch_timeout','pdf_fetch_failed'].includes(meta.error)) {
          const viewer = links.find(l=>/\/doi\/epdf\//i.test(l.href) && l.href !== source && !new URL(l.href).hash && !visited.has(l.href));
          // Try the real ePDF viewer before retrying from a committed inline PDF
          // document. Remove only the explicit attachment flag, never auth data.
          const inline = new URL(link.href);inline.searchParams.delete('download');
          const next = viewer?.href || inline.href;
          if (!visited.has(next) && next !== source) {
            visited.add(next);
            await worker.pagePacer.acquire(remaining);
            targetId=(await worker.createBackgroundTarget(next,remaining)).targetId;
            worker.paperTargets.set(doi,targetId);session=undefined;
            if (meta.gate === 'verification') return await waiting('publisher_verification_required');
            await sleep(Math.min(400,remaining())); continue;
          }
          if (meta.gate === 'verification') return await waiting('publisher_verification_required');
          return result('unavailable',meta.error === 'not_a_pdf' ? 'pdf_document_not_ready' : meta.error || 'pdf_fetch_http_'+meta.http_status,{retryable:true});
        }
        return result('unavailable',meta.error || 'pdf_fetch_http_'+(meta.http_status || 'unknown'),{retryable:true});
      }
      const viewer = links.find(l=>l.href !== source && !new URL(l.href).hash && !visited.has(l.href));
      if (viewer) {
        visited.add(viewer.href);
        await worker.pagePacer.acquire(remaining);
        targetId=(await worker.createBackgroundTarget(viewer.href,remaining)).targetId;worker.paperTargets.set(doi,targetId);session=undefined;
      } else if (info.ready === 'complete' && /institutional login|log in to your institution|sign in (?:to|via) your institution/i.test(info.text || '')) {
        return await waiting('institution_login_required');
      }
      await sleep(Math.min(400,remaining()));
    }
  } catch (error) {
    const code = ['browser_disconnected','browser_command_timeout','download_timeout','pdf_chunk_incomplete','browser_evaluation_failed'].includes(error.message) ? error.message : 'browser_download_failed';
    return await waiting(code);
  } finally {
    if (bufferKey && session && worker.state === 'connected') try { await worker.evaluate(`delete window[${JSON.stringify(bufferKey)}]`,session,() => 1000); } catch {}
  }
}

async function inspectWiley(worker,request,helpers) {
  if (worker.state !== 'connected') return {status:'disconnected',error:'browser_connection_required',tabs:[]};
  const doi = String(request.paper?.doi || '').replace(/^https?:\/\/(?:dx\.)?doi\.org\//i,'').toLowerCase();
  const deadline = performance.now()+8000;
  const remaining = () => Math.max(1,deadline-performance.now());
  try {
    const targets = (await worker.send('Target.getTargets',{},undefined,remaining())).targetInfos || [], tabs=[];
    for (const target of targets.filter(t => t.type === 'page' && wileyDoi(t.url) === doi).slice(0,8)) {
      const session = await worker.session(target.targetId,remaining);
      const info = await worker.evaluate(`/*litgraph:wiley-info*/(${pageInfo})()`,session,remaining);
      tabs.push({tab_id:target.targetId,url:helpers.safeUrl(target.url),title:String(info.title||'').slice(0,500),
        ready:info.ready,document_url:helpers.safeUrl(info.document_url),challenge:helpers.challengeEvidence(info),
        pdf_links:[...new Set((info.links||[]).filter(l=>wileyDoi(l.href)===doi && /\/doi\/(?:e?pdf|pdfdirect)\//i.test(l.href)).map(l=>helpers.safeUrl(l.href)))],
        access:info.access});
    }
    return {status:'ok',doi,tabs,connection_generation:worker.generation};
  } catch(error) { return {status:'unavailable',error:error.message,tabs:[]}; }
}
module.exports = {downloadWiley,inspectWiley,wileyDoi,supportsWiley,pageInfo,fetchLinkedPdf,fetchWithPolling};
