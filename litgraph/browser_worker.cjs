'use strict';
// Persistent, provider-scoped CDP transport. Authentication stays inside the browser.
const fs = require('node:fs');
const path = require('node:path');
const readline = require('node:readline');
const { performance } = require('node:perf_hooks');
const DEFAULT_ENDPOINT = 'ws://127.0.0.1:9222/devtools/browser';
const MAX_BYTES = 100 * 1024 * 1024;
const WebSocketClient = require('./vendor/ws');
class AuthorizedBrowserSocket extends WebSocketClient {
  constructor(url, {handshakeTimeout = 900000} = {}) {
    super(url, {handshakeTimeout, followRedirects: false, perMessageDeflate: false, maxPayload: MAX_BYTES});
  }
}
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
function wileyProvider() {
  // Provider code can be corrected without closing the user's authorized
  // browser connection. Requests are serialized by this worker's queue.
  const file = require.resolve('./wiley_browser.cjs');
  delete require.cache[file];
  return require(file);
}
function configuredPageInterval() {
  try {
    const config = JSON.parse(fs.readFileSync(path.join(__dirname, '..', 'config.local.json'), 'utf8').replace(/^\uFEFF/, ''));
    const value = Number(config.download?.browser?.page_open_interval_seconds ?? 10);
    if (Number.isFinite(value) && value >= 0 && value <= 300) return value;
  } catch {}
  return 10;
}
// Shared by all papers handled by this worker. Pace navigation starts, including
// links that open PDF tabs; read-only inspection and file chunks are unaffected.
class PagePacer {
  constructor(interval = () => 0, clock = () => performance.now(), wait = sleep) {
    this.interval = interval; this.clock = clock; this.wait = wait; this.lastStart = null;
  }
  async acquire(remaining) {
    const started = this.clock();
    while (this.lastStart !== null) {
      const delay = this.lastStart + this.interval() * 1000 - this.clock();
      if (delay <= 0) break;
      if (delay >= remaining()) throw new Error('download_timeout');
      await this.wait(delay);
    }
    remaining();
    this.lastStart = this.clock();
    return this.lastStart - started;
  }
}
const safeUrl = value => { try { const u = new URL(value); return `${u.protocol}//${u.host}${u.pathname}`; } catch { return ''; } };
const isArticleHost = value => { try { const u = new URL(value); return u.protocol === 'https:' && ['www.sciencedirect.com', 'sciencedirect.com'].includes(u.hostname); } catch { return false; } };
const isPdfHost = value => { try { const u = new URL(value); return u.protocol === 'https:' && u.hostname === 'pdf.sciencedirectassets.com'; } catch { return false; } };
const normalTitle = value => String(value || '').replace(/\s*[-–|]\s*ScienceDirect\s*$/i, '').normalize('NFKC').toLowerCase().replace(/[^\p{L}\p{N}]/gu, '');
// Legacy ScienceDirect articles use a 16-character PII without the later S prefix.
const PII_TOKEN = '(?:S[0-9A-Z]{16}|[0-9]{15}[0-9X])';
const PII_EXACT = new RegExp(`^${PII_TOKEN}$`, 'i');
const PII_IN_PATH = new RegExp(`(?:/pii/|/)(${PII_TOKEN})(?=[/?#.]|$)`, 'i');
const PDF_LINK = new RegExp(`/science/article/pii/${PII_TOKEN}/(?:pdfft|pdf)(?:[?#]|$)`, 'i');
const ARTICLE_ENTRY = new RegExp(`^/science/article/(?:abs/)?pii/${PII_TOKEN}/?$`, 'i');
const piiFrom = value => String(value || '').match(PII_IN_PATH)?.[1]?.toUpperCase() || '';
const isLinkingHub = value => {
  try {
    const u = new URL(value);
    return u.protocol === 'https:' && u.hostname === 'linkinghub.elsevier.com' && /^\/retrieve\/(?:pii|doi)\//i.test(u.pathname);
  } catch { return false; }
};
const CHALLENGE = /verify you are human|checking your browser|just a moment|are you a robot\??|robot check|captcha|unusual traffic|verify your identity|access denied|request unsuccessful|please enable javascript and cookies/i;
const CHALLENGE_PROMPT = /(?:verify|confirm) (?:that )?you are (?:a )?human|complet(?:e|ing) the captcha challenge|checking your browser|are you a robot\??|robot check|unusual traffic|verify your identity|please enable javascript and cookies|请(?:确认|验证)(?:您|你)是(?:真人|人类)|请完成(?:人机|安全)验证|[你您]是机器人吗/i;
function challengeEvidence(info = {}) {
  const headings = [info.title, info.h1].filter(Boolean).join('\n');
  const text = String(info.text || '');
  const headerMatch = CHALLENGE.exec(headings) || CHALLENGE_PROMPT.exec(headings);
  const promptMatch = CHALLENGE_PROMPT.exec(text);
  // A generic mention of CAPTCHA/access denial in article body or footer is
  // not a challenge screen. Actual prompt wording and headings still stop it.
  const briefPageMatch = text.length < 1200 && !(info.links || []).length ? CHALLENGE.exec(text) : null;
  const match = headerMatch || promptMatch || briefPageMatch;
  // A verification screen may also contain IP addresses, timestamps and challenge IDs.
  return match ? {blocked:true, matched:match[0], location:headerMatch?'title_or_h1':'visible_prompt'} : {blocked:false};
}

// Only collect visible access UI. Article prose and reference titles must never
// become entitlement evidence, even if they discuss purchases or access denial.
function visibleAccessUi(document) {
  const content = '#abstracts, #abstract, #body, #bibliography, #references, .Abstracts, .abstract, .References, .references, .article-body, [role="doc-abstract"], [role="doc-bibliography"]';
  const visible = e => e.getClientRects().length > 0 && e.getAttribute('aria-hidden') !== 'true' && e.getAttribute('aria-disabled') !== 'true' && !e.disabled && !e.closest?.(content);
  const controls = [...document.querySelectorAll('a[href], button, [role="button"]')]
    .filter(visible).map(e => String(e.innerText || '').trim().replace(/\s+/g, ' '))
    .filter(t => t && t.length <= 160).slice(0, 200);
  const panels = [...document.querySelectorAll('[class*="access" i], [id*="access" i], [class*="entitle" i], [id*="entitle" i], [role="dialog"]')]
    .filter(e => visible(e) && !e.querySelector?.(content))
    .map(e => String(e.innerText || '').trim()).filter(t => t && t.length <= 1200).slice(0, 30);
  return { controls, panels };
}

// Read-only diagnostics: never inspect form values or include article prose.
// Candidate URLs are hints for investigation, never permission to click them.
function visibleDownloadDiagnostics(document, acceptedPdfPattern) {
  const excluded = 'form, input, textarea, select, [contenteditable="true"], [role="textbox"], #abstracts, #abstract, #body, #bibliography, #references, .Abstracts, .abstract, .References, .references, .article-body, [role="doc-abstract"], [role="doc-bibliography"]';
  const visible = e => e.getClientRects().length > 0 && e.getAttribute('aria-hidden') !== 'true' && e.getAttribute('aria-disabled') !== 'true' && !e.disabled && !e.closest?.(excluded) && !e.querySelector?.(excluded);
  const elements = [...document.querySelectorAll('a[href], button, [role="button"]')].filter(visible);
  const labelOf = e => String(e.innerText || '').trim().replace(/\s+/g, ' ');
  const controls = elements.map(labelOf).filter(t => t && t.length <= 160).slice(0, 80);
  const panels = [...document.querySelectorAll('[class*="access" i], [id*="access" i], [class*="entitle" i], [id*="entitle" i], [role="dialog"]')]
    .filter(visible).map(e => String(e.innerText || '').trim()).filter(t => t && t.length <= 1200).slice(0, 12);
  const candidates = elements.filter(e => /\bpdf\b/i.test(labelOf(e)) && !acceptedPdfPattern.test(String(e.href || ''))).slice(0, 20).map(e => {
    let url = '';
    try { const u = new URL(e.href); if (['https:', 'http:'].includes(u.protocol) && !u.username && !u.password) url = `${u.protocol}//${u.host}${u.pathname}`; } catch {}
    return { tag: String(e.tagName || '').toLowerCase().slice(0, 20), label: labelOf(e).slice(0, 160), sanitized_url: url.slice(0, 800) };
  });
  return { access: { controls, panels }, unmatched_pdf_controls: candidates };
}
function institutionLoginRequired(info = {}) {
  const text = `${info.title || ''}\n${info.text || ''}`;
  if ((info.links || []).length || /full text access|view pdf|download pdf/i.test(text)) return false;
  const prompt = /sign in (?:to|via|through) your institution|institutional login|log in to your institution/i;
  return prompt.test(text) || (info.access?.controls || []).some(t => /^(?:(?:sign|log) in (?:to|via|through) your (?:institution|organization)|access through your (?:institution|organization)|check access)$/i.test(t));
}
function noPermissionEvidence(info = {}) {
  const access = info.access || {};
  const controls = access.controls || [];
  const panels = access.panels || [];
  const text = `${info.title || ''}\n${info.text || ''}`;
  // A working PDF/full-text affordance or an auth gate takes precedence over
  // subscription messages that may belong to another section of the page.
  if (challengeEvidence(info).blocked || institutionLoginRequired(info)) return null;
  if ((info.links || []).length || /(?:^|\n)\s*full text access\s*(?:\n|$)/i.test(text) || [...controls, ...panels].some(t => /\bfull text access\b/i.test(t))) return null;
  const denied = /^(?:you (?:do not|don't) have access to (?:this|the) (?:article|content)|your institution (?:does not|doesn't) (?:have access to|subscribe to) (?:this|the) (?:article|content|journal)|your institution(?:'s|’s) subscription does not include (?:this|the) (?:article|content|journal)|access to this article is not available through your institution)[.!]?$/i;
  for (const panel of panels) {
    for (const line of panel.split(/[\r\n]+/).map(t => t.trim())) {
      const match = denied.exec(line);
      if (match) return { kind: 'explicit_no_access', matched: match[0].slice(0, 160), location: 'visible_access_panel' };
    }
  }
  const purchase = /^(?:purchase (?:this )?(?:pdf|article)|buy (?:this )?article)(?:\s*(?:[—–:-]|for)?\s*(?:US\s*)?[$€£]\s*\d+(?:\.\d{2})?)?$/i;
  for (const control of controls) {
    const match = purchase.exec(control);
    if (match) return { kind: 'purchase_only', matched: match[0].slice(0, 160), location: 'visible_purchase_control' };
  }
  return null;
}

// These functions run inside the selected PDF page. Raw signed URLs are used
// only for the in-page equality check/fetch, and never leave the browser.
function pdfDocumentInfo(expectedUrl) {
  const url = new URL(location.href);
  const navigation = typeof performance !== 'undefined' && performance.getEntriesByType?.('navigation')?.[0];
  const headings = `${document.title || ''}\n${document.querySelector('h1')?.innerText || ''}`;
  const text = (document.body?.innerText || '').slice(0, 1200);
  const verification = /(?:verify|confirm) (?:that )?you are (?:a )?human|complet(?:e|ing) the captcha challenge|checking your browser|are you a robot\??|robot check|unusual traffic|verify your identity|please enable javascript and cookies|请(?:确认|验证)(?:您|你)是(?:真人|人类)|请完成(?:人机|安全)验证|[你您]是机器人吗/i;
  const challengeHeading = /captcha|just a moment/i;
  const login = /sign in (?:to|via|through) your institution|institutional login|log in to your institution/i;
  return {
    document_url: `${url.protocol}//${url.host}${url.pathname}`,
    ready_state: document.readyState,
    matches_target: location.href === expectedUrl,
    allowed_host: url.protocol === 'https:' && url.hostname === 'pdf.sciencedirectassets.com',
    initial_navigation_status: Number.isInteger(navigation?.responseStatus) && navigation.responseStatus > 0 ? navigation.responseStatus : null,
    gate: verification.test(`${headings}\n${text}`) || challengeHeading.test(headings) ? 'verification' : login.test(`${headings}\n${text}`) ? 'login' : null,
  };
}
async function fetchPdfInPage(expectedUrl, bufferKey, maxBytes, timeoutMs) {
  const sanitize = value => { try { const u = new URL(value); return `${u.protocol}//${u.host}${u.pathname}`; } catch { return ''; } };
  const meta = { request_url: sanitize(location.href), document_url: sanitize(location.href), ready_state: document.readyState };
  const url = new URL(location.href);
  // Navigation may change again after the readiness check. Do not fetch an
  // article, browser extension, about:blank or an older PDF document.
  if (location.href !== expectedUrl || url.protocol !== 'https:' || url.hostname !== 'pdf.sciencedirectassets.com' || document.readyState === 'loading') return { ...meta, error: 'pdf_document_changed' };
  const c = new AbortController();
  const timer = setTimeout(() => c.abort(), timeoutMs);
  try {
    const r = await fetch(location.href, { credentials: 'include', cache: 'no-store', signal: c.signal });
    Object.assign(meta, { http_status: r.status, response_url: sanitize(r.url), source_url: sanitize(r.url), content_type: r.headers.get('content-type') || '' });
    if (r.status !== 200) return meta;
    const length = Number(r.headers.get('content-length') || 0);
    if (length > maxBytes) return { ...meta, error: 'pdf_too_large' };
    const reader = r.body.getReader();
    const parts = []; let size = 0;
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      size += value.length;
      if (size > maxBytes) { await reader.cancel(); return { ...meta, error: 'pdf_too_large' }; }
      parts.push(value);
    }
    const bytes = new Uint8Array(size); let offset = 0;
    for (const part of parts) { bytes.set(part, offset); offset += part.length; }
    const signature = String.fromCharCode(...bytes.slice(0, 5));
    if (signature === '%PDF-') window[bufferKey] = bytes;
    return { ...meta, bytes: size, signature };
  } catch (error) {
    return { ...meta, error: error.name === 'AbortError' ? 'pdf_fetch_timeout' : 'pdf_fetch_failed' };
  } finally { clearTimeout(timer); }
}

function validatedEndpoint(value = DEFAULT_ENDPOINT) {
  const u = new URL(value);
  if (u.protocol !== 'ws:' || !['127.0.0.1', 'localhost'].includes(u.hostname) || u.username || u.password || u.search || u.hash || !/^\/devtools\/browser(?:\/[A-Za-z0-9_-]+)?\/?$/.test(u.pathname)) throw new Error('invalid_browser_endpoint');
  return u.href;
}
class BrowserWorker {
  // User approval happens in another window. Keep the request alive long enough
  // to switch apps and respond to an asynchronous prompt. No browser commands
  // are permitted before approval; this does not change download pacing.
  constructor(WebSocketClass = AuthorizedBrowserSocket, pageInterval = () => 0, connectTimeoutMs = 900000) {
    this.WebSocketClass = WebSocketClass;
    this.ws = null;
    this.state = 'disconnected';
    this.endpoint = '';
    this.error = '';
    this.generation = 0;
    this.seq = 0;
    this.pending = new Map();
    this.sessions = new Map();
    this.paperTargets = new Map();
    this.ownedTargets = new Set();
    this.verificationTabs = new Map();
    this.institutionConfig=()=>require('./library_login.cjs').institutionConfig();
    this.pagePacer = new PagePacer(pageInterval);
    this.libraryTargets = new Map();this.lastLibraryStart=null;
    this.connectTimeoutMs = connectTimeoutMs;
    this.connectTimer = null;
    this.connectStarted = null;
    this.closeCode = null;
    this.connectionDetail = '';
    this.connectionElapsed = 0;
  }
  status() { return { status: this.state, browser_status: this.state, error: this.error, navigation_policy:'background-owned-tabs-v1', connection_generation: this.generation, endpoint: this.endpoint || DEFAULT_ENDPOINT, page_open_interval_seconds: this.pagePacer.interval(), download_retry_policy: 'transient-v1', connection_timeout_seconds: this.connectTimeoutMs / 1000, connection_wait_ms: this.state === 'connecting' && this.connectStarted !== null ? Math.round(performance.now() - this.connectStarted) : 0, connection_close_code: this.closeCode, connection_error_detail: this.connectionDetail, connection_elapsed_ms: this.connectionElapsed, connection_transport: this.WebSocketClass === AuthorizedBrowserSocket ? 'ws-8.22.0' : 'injected' }; }
  clearConnectTimer() { if (this.connectTimer) clearTimeout(this.connectTimer); this.connectTimer = null; }
  clearPending(error) {
    for (const item of this.pending.values()) { clearTimeout(item.timer); item.reject(new Error(error)); }
    this.pending.clear();
    this.sessions.clear();
  }
  async connect(endpoint) {
    let wanted;
    try { wanted = validatedEndpoint(endpoint || this.endpoint || DEFAULT_ENDPOINT); }
    catch { return { status: 'configuration_required', error: 'invalid_browser_endpoint', browser_status: this.state }; }
    if (this.state === 'connected' || this.state === 'connecting') {
      if (wanted !== this.endpoint) return { ...this.status(), error: 'close_existing_connection_before_changing_endpoint' };
      return this.status();
    }
    if (!this.WebSocketClass) return { status: 'configuration_required', error: 'node_websocket_unavailable', browser_status: 'disconnected' };
    this.endpoint = wanted;
    this.state = 'connecting';
    this.error = '';
    this.closeCode = null;
    this.connectionDetail = '';
    this.connectionElapsed = 0;
    this.connectStarted = performance.now();
    let ws;
    try { ws = new this.WebSocketClass(wanted, {handshakeTimeout: this.connectTimeoutMs}); } catch { this.state = 'disconnected'; this.error = 'browser_connection_failed'; return this.status(); }
    this.ws = ws;
    this.clearConnectTimer();
    this.connectTimer = setTimeout(() => {
      if (this.ws !== ws || this.state !== 'connecting') return;
      // Invalidate the socket before closing so late events cannot erase the cause
      // or turn a timed-out connection into a connected session.
      this.ws = null; this.connectTimer = null;
      this.state = 'disconnected'; this.error = 'browser_connection_timeout';
      this.connectionElapsed = Math.round(performance.now() - this.connectStarted);
      this.clearPending('browser_connection_timeout');
      try { ws.close(); } catch {}
    }, this.connectTimeoutMs);
    this.connectTimer.unref?.();
    ws.addEventListener('open', () => {
      if (this.ws !== ws) return;
      this.clearConnectTimer();
      this.state = 'connected'; this.error = ''; this.generation += 1;
      this.connectionElapsed = Math.round(performance.now() - this.connectStarted);
    });
    ws.addEventListener('message', event => {
      if (this.ws !== ws) return;
      let response; try { response = JSON.parse(event.data); } catch { return; }
      const item = this.pending.get(response.id);
      if (!item) return;
      this.pending.delete(response.id); clearTimeout(item.timer);
      if (response.error) item.reject(new Error('browser_command_failed'));
      else item.resolve(response.result || {});
    });
    const disconnected = event => {
      if (this.ws !== ws) return;
      this.clearConnectTimer();
      const connecting = this.state === 'connecting';
      this.state = 'disconnected'; this.error = connecting ? 'browser_connection_failed' : this.error || 'browser_disconnected';
      if (Number.isInteger(event?.code)) this.closeCode = event.code;
      const parts = [];
      let error = event?.error;
      for (let i = 0; error && i < 3; i++, error = error.cause) {
        parts.push([error.code, error.message].filter(Boolean).join(': '));
      }
      if (event?.reason) parts.push(String(event.reason));
      if (parts.length) this.connectionDetail = parts.join(' | ').replace(/wss?:\/\/\S+/g, '[local browser endpoint]').slice(0, 600);
      this.connectionElapsed = this.connectStarted === null ? 0 : Math.round(performance.now() - this.connectStarted);
      this.clearPending('browser_disconnected');
    };
    ws.addEventListener('close', disconnected);
    ws.addEventListener('error', disconnected);
    const until = performance.now() + 1500;
    while (this.state === 'connecting' && performance.now() < until) await sleep(50);
    return this.status();
  }
  close() {
    this.clearConnectTimer();
    const ws = this.ws; this.ws = null;
    this.clearPending('browser_connection_closed');
    this.state = 'disconnected'; this.error = '';
    if (ws) try { ws.close(); } catch {}
    return this.status();
  }
  send(method, params = {}, sessionId, timeoutMs = 10000) {
    if (this.state !== 'connected' || !this.ws) return Promise.reject(new Error('browser_disconnected'));
    return new Promise((resolve, reject) => {
      const id = ++this.seq;
      const timer = setTimeout(() => { this.pending.delete(id); reject(new Error('browser_command_timeout')); }, Math.max(1, timeoutMs));
      this.pending.set(id, { resolve, reject, timer });
      try { this.ws.send(JSON.stringify({ id, method, params, ...(sessionId ? { sessionId } : {}) })); }
      catch { clearTimeout(timer); this.pending.delete(id); reject(new Error('browser_disconnected')); }
    });
  }
  async session(targetId, remaining) {
    if (!this.sessions.has(targetId)) {
      const result = await this.send('Target.attachToTarget', { targetId, flatten: true }, undefined, remaining());
      this.sessions.set(targetId, result.sessionId);
    }
    return this.sessions.get(targetId);
  }
  async evaluate(expression, sessionId, remaining) {
    const value = await this.send('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true, userGesture: false }, sessionId, remaining());
    if (value.exceptionDetails) throw new Error('browser_evaluation_failed');
    return value.result?.value;
  }
  async createBackgroundTarget(url, remaining) {
    const value=await this.send('Target.createTarget',{url,background:true},undefined,remaining());
    if(!value.targetId)throw new Error('background_target_not_created');
    this.ownedTargets.add(value.targetId);return value;
  }
  async followBackgroundLink(url, sourceId, kind, remaining) {
    // Follow the already verified publisher link in a new background tab.
    // Do not click page handlers: they may activate a popup or navigate a tab
    // the user is currently reading. No foreground fallback is permitted.
    return (await this.createBackgroundTarget(url,remaining)).targetId;
  }
  async releaseSession(id) {
    const sessionId=this.sessions.get(id);
    if(!sessionId)return;
    this.sessions.delete(id);
    // Leave the user's tab and its navigation alone. No automated interaction
    // remains attached to a human verification page.
    if(this.state==='connected')try{
      await this.send('Target.detachFromTarget',{sessionId},undefined,800);
    }catch{}
  }
  async pageInfo(target, remaining, includeDiagnostics = false) {
    const session = await this.session(target.targetId, remaining);
    const info = await this.evaluate(`/*litgraph:article-info*/(()=>({title:document.title,h1:document.querySelector('h1')?.innerText||'',text:(document.body?.innerText||'').slice(0,7000),access:(${visibleAccessUi})(document),links:[...document.querySelectorAll('a[href]')].filter(e=>${PDF_LINK}.test(e.href)&&e.getClientRects().length>0&&e.getAttribute('aria-disabled')!=='true').map(e=>({href:e.href,text:e.innerText}))${includeDiagnostics ? `,download_diagnostics:(${visibleDownloadDiagnostics})(document,${PDF_LINK})` : ''}}))()`, session, remaining);
    return { session, info: info || {} };
  }
  async inspectPaper(request) {
    if (wileyProvider().supportsWiley(request.paper)) {
      return wileyProvider().inspectWiley(this,request,{safeUrl,challengeEvidence});
    }
    if (this.state !== 'connected') return { status: 'disconnected', error: 'browser_connection_required', tabs: [] };
    const paper = request.paper || {};
    const doi = String(paper.doi || paper.ids?.doi || '').replace(/^https?:\/\/(?:dx\.)?doi\.org\//i, '').toLowerCase();
    const title = normalTitle(paper.title);
    const deadline = performance.now() + 8000;
    const remaining = () => { const left = deadline - performance.now(); if (left <= 0) throw new Error('inspection_timeout'); return left; };
    try {
      const targets = (await this.send('Target.getTargets', {}, undefined, remaining())).targetInfos || [];
      const tracked = targets.find(t => t.targetId === this.paperTargets.get(doi));
      let pii = piiFrom(paper.urls?.landing) || String(paper.pii || paper.ids?.pii || '').toUpperCase();
      if (!PII_EXACT.test(pii)) pii = '';
      if (!pii && tracked && (isArticleHost(tracked.url) || isLinkingHub(tracked.url))) pii = piiFrom(tracked.url);
      if (!pii && title) pii = piiFrom(targets.find(t => t.type === 'page' && isArticleHost(t.url) && normalTitle(t.title) === title)?.url);
      if (!pii) return { status: 'unavailable', error: 'exact_pii_not_identified', tabs: [] };
      const matches = targets.filter(t => t.type === 'page' && (isArticleHost(t.url) || isLinkingHub(t.url)) && piiFrom(t.url) === pii);
      const tabs = [];
      for (const target of matches.slice(0, 12)) {
        try {
          const { info } = await this.pageInfo(target, remaining, true);
          const links = (info.links || []).filter(link => isArticleHost(link.href) && piiFrom(link.href) === pii);
          const challenge = challengeEvidence(info);
          const generic = CHALLENGE.exec(`${info.title || ''}\n${info.h1 || ''}\n${info.text || ''}`);
          tabs.push({ tab_id: target.targetId, url: safeUrl(target.url), pii,
            title: String(info.title || '').slice(0, 500), h1: String(info.h1 || '').slice(0, 500),
            ready_pdf_links: links.length, challenge,
            access: info.download_diagnostics?.access || { controls: [], panels: [] },
            unmatched_pdf_controls: info.download_diagnostics?.unmatched_pdf_controls || [],
            keyword_match: generic ? { keyword: generic[0] } : null,
            selected_by_previous_download: target.targetId === tracked?.targetId });
        } catch (error) { tabs.push({ tab_id: target.targetId, url: safeUrl(target.url), error: error.message }); }
      }
      return { status: 'ok', pii, tabs, matched_tabs: matches.length, connection_generation: this.generation };
    } catch (error) { return { status: 'unavailable', error: error.message, tabs: [] }; }
  }
  async download(request) {
    // Reload this small policy between serialized requests without dropping
    // the already authorized browser session when retry policy changes.
    const policy=require.resolve('./browser_retry.cjs');delete require.cache[policy];
    return require(policy).downloadWithRetry(this,request,r=>this.downloadOnce(r));
  }
  async downloadOnce(request) {
    const institution=require('./institution_browser.cjs');
    if (wileyProvider().supportsWiley(request.paper)) {
      return wileyProvider().downloadWiley(this,request,{safeUrl,challengeEvidence,noPermissionEvidence});
    }
    if(institution.identify(request.paper))return institution.download(this,request,{safeUrl,challengeEvidence});
    const started = performance.now();
    const phases = {};
    const diagnostics = {};
    const timeout = Math.min(180, Math.max(2, Number(request.timeout_seconds) || 40)) * 1000;
    const remaining = (limit = 10000) => {
      const budget = started + timeout - performance.now();
      if (budget <= 0) throw new Error('download_timeout');
      return Math.min(limit, budget);
    };
    const pacePage = async () => {
      const waited = await this.pagePacer.acquire(() => remaining(timeout));
      phases.navigation_wait_ms = (phases.navigation_wait_ms || 0) + Math.round(waited);
    };
    let sourceUrl = ''; let articleId = ''; let output = ''; let temporary = '';
    const result = (status, error = '', extra = {}) => ({ status, error, provider: 'authenticated_browser:sciencedirect', source_url: sourceUrl, elapsed_ms: Math.round(performance.now() - started), browser_status: this.state, connection_generation: this.generation, timing: phases, diagnostics, ...(articleId ? { tab_id: articleId } : {}), ...extra });
    const paper = request.paper || {};
    const doi = String(paper.doi || paper.ids?.doi || '').replace(/^https?:\/\/(?:dx\.)?doi\.org\//i, '').toLowerCase();
    const landing = [paper.urls?.landing, paper.url, paper.source_url].flat().find(u => typeof u === 'string' && isArticleHost(u));
    if (!doi.startsWith('10.1016/') && !landing) return result('unavailable', 'unsupported_publisher');
    let pii = piiFrom(landing) || String(paper.pii || paper.ids?.pii || '').toUpperCase();
    if (pii && !PII_EXACT.test(pii)) pii = '';
    const title = normalTitle(paper.title);
    if (!pii && !title && !doi) return result('configuration_required', 'paper_identity_required');
    if (!request.output_path || !path.isAbsolute(request.output_path)) return result('configuration_required', 'absolute_output_path_required');
    output = path.resolve(request.output_path);
    if (fs.existsSync(output)) return result('unavailable', 'output_path_exists');
    if (this.state !== 'connected') return result('waiting_user', 'browser_connection_required');
    const paperKey = doi || pii || title;
    articleId = this.paperTargets.get(paperKey) || '';
    const saved = this.verificationTabs.get(paperKey);
    const pauseForVerification = async (id, stage, tabMissing=false) => {
      this.verificationTabs.set(paperKey,{id,stage,pii});
      diagnostics.verification = {stage,repeated:!!saved,tab_missing:tabMissing};
      await this.releaseSession(id);
      if(articleId && articleId!==id)await this.releaseSession(articleId);
      return result('waiting_user','publisher_verification_required',{kind:'verification',retryable:false});
    };
    if(saved?.pii&&!pii)pii=saved.pii;
    const isMatchingPdf = t => t.type === 'page' && isPdfHost(t.url) && (pii ? String(t.url).toUpperCase().includes(pii) : (title && normalTitle(t.title) === title));
    const isMatchingArticle = t => t.type === 'page' && isArticleHost(t.url) && (pii ? piiFrom(t.url) === pii : (title && normalTitle(t.title) === title));
    let clicked = false;
    let beforeClickTargets = new Map();
    let relayClicked = false;
    let pdfTab = saved?.stage==='pdf' ? saved.id : '';
    let checkSaved = !!saved;
    let pdfTarget;
    try {
      while (performance.now() - started < timeout) {
        const targets = (await this.send('Target.getTargets', {}, undefined, remaining())).targetInfos || [];
        if(checkSaved){
          const same=targets.find(t=>t.type==='page'&&t.targetId===saved.id);
          if(!same || !(isArticleHost(same.url)||isLinkingHub(same.url)||isPdfHost(same.url))
              || (pii&&piiFrom(same.url)&&piiFrom(same.url)!==pii)){
            return pauseForVerification(saved.id,saved.stage,true);
          }
          if(saved.stage==='pdf')clicked=true;
          else articleId=same.targetId;
          checkSaved=false;
        }
        // A /pdfft navigation can stop on a ScienceDirect verification page
        // before it reaches the PDF host. Only inspect the tab we opened.
        if(pdfTab && this.ownedTargets.has(pdfTab)){
          const child=targets.find(t=>t.type==='page'&&t.targetId===pdfTab);
          if(child&&isMatchingPdf(child)){
            pdfTarget=child;
            diagnostics.selection=saved?'resumed_pdf_target':'new_pdf_target';
            break;
          }
          if(child&&(isArticleHost(child.url)||isLinkingHub(child.url))){
            const {info}=await this.pageInfo(child,remaining);
            if(challengeEvidence(info).blocked)return pauseForVerification(pdfTab,'pdf');
            if(institutionLoginRequired(info))return result('waiting_user','institution_login_required',{kind:'login',tab_id:pdfTab});
          }
          if(saved?.stage==='pdf' && !child)return pauseForVerification(pdfTab,'pdf',true);
          await sleep(Math.min(350,remaining()));continue;
        }
        // A previous signed PDF tab can have expired while its TargetInfo URL
        // still looks valid. Accept only a target created/navigated by this click.
        pdfTarget = clicked ? targets.find(t => this.ownedTargets.has(t.targetId) && isMatchingPdf(t) && (!beforeClickTargets.has(t.targetId) || beforeClickTargets.get(t.targetId) !== t.url)) : undefined;
        if (pdfTarget) diagnostics.selection = beforeClickTargets.has(pdfTarget.targetId) ? 'navigated_pdf_target' : 'new_pdf_target';
        if (pdfTarget) break;
        if (articleId && !targets.some(t => t.targetId === articleId)) {
          this.sessions.delete(articleId); articleId = ''; clicked = false;
          this.paperTargets.delete(paperKey);
        }
        const tracked = targets.find(t => t.targetId === articleId);
        if (!pii && tracked && (isArticleHost(tracked.url) || isLinkingHub(tracked.url))) pii = piiFrom(tracked.url);
        // A relay can open the exact article in another tab. Prefer that article
        // over the already tracked relay; never adopt an unrelated open tab.
        let article = tracked && isArticleHost(tracked.url) ? tracked : targets.find(isMatchingArticle) || (tracked && !isPdfHost(tracked.url) ? tracked : undefined);
        let preloaded;
        // Inspect only duplicates for the exact PII. A verified-ready article
        // can coexist with an old challenge tab retained from an earlier try.
        const duplicates = pii ? targets.filter(t => t.type === 'page' && isArticleHost(t.url) && piiFrom(t.url) === pii) : [];
        if (!saved && (duplicates.length > 1 || (duplicates.length && article && !isArticleHost(article.url)))) {
          for (const candidate of duplicates.slice(0, 12)) {
            try {
              const page = await this.pageInfo(candidate, remaining);
              const ready = (page.info.links || []).some(link => isArticleHost(link.href) && piiFrom(link.href) === pii);
              const titleMatches = !title || [page.info.title, page.info.h1].some(value => normalTitle(value) === title);
              if (ready && titleMatches && !challengeEvidence(page.info).blocked) {
                if (articleId !== candidate.targetId) clicked = false;
                article = candidate; preloaded = page; break;
              }
            } catch (error) { if (error.message === 'download_timeout') throw error; }
          }
        }
        if (!article) {
          await pacePage();
          const created = await this.createBackgroundTarget(landing || `https://doi.org/${doi}`,remaining);
          articleId = created.targetId; clicked = false; relayClicked = false; this.paperTargets.set(paperKey, articleId);
          await sleep(Math.min(200, remaining())); continue;
        }
        articleId = article.targetId; this.paperTargets.set(paperKey, articleId); sourceUrl = safeUrl(article.url);
        if (!isArticleHost(article.url)) {
          // Only the selected article target is followed through its navigation.
          if (/^https?:\/\/(?:dx\.)?doi\.org\//i.test(article.url) || article.url === 'about:blank') { await sleep(Math.min(250, remaining())); continue; }
          if (isPdfHost(article.url)) { await sleep(Math.min(250, remaining())); continue; }
          if (isLinkingHub(article.url)) {
            const relayPii = piiFrom(article.url);
            if (pii && relayPii && pii !== relayPii) return result('unavailable', 'paper_identity_mismatch');
            pii = pii || relayPii;
            const relaySession = await this.session(articleId, remaining);
            let relayInfo;
            try {
              relayInfo = await this.evaluate(`/*litgraph:relay-info*/(()=>({title:document.title,h1:document.querySelector('h1')?.innerText||'',text:(document.body?.innerText||'').slice(0,7000),links:[...document.querySelectorAll('a[href]')].filter(e=>e.getClientRects().length>0&&e.getAttribute('aria-disabled')!=='true').map(e=>({href:e.href}))}))()`, relaySession, remaining);
            } catch (error) { if (error.message !== 'browser_evaluation_failed') throw error; await sleep(Math.min(250, remaining())); continue; }
            const relayText = `${relayInfo?.title || ''}\n${relayInfo?.text || ''}`;
            if (challengeEvidence(relayInfo).blocked) return pauseForVerification(articleId,'relay');
            if (/sign in to your institution|institutional login|log in to your institution/i.test(relayText)) return result('waiting_user', 'institution_login_required', { kind: 'login' });
            // Use only the relay's real visible link for its exact PII. Waiting
            // for navigation also supports relays that redirect automatically.
            const articleLink = pii && (relayInfo?.links || []).find(link => isArticleHost(link.href) && ARTICLE_ENTRY.test(new URL(link.href).pathname) && piiFrom(link.href) === pii);
            if (articleLink && !relayClicked) {
              await pacePage();
              relayClicked = await this.followBackgroundLink(articleLink.href,articleId,'relay',remaining);
              if(typeof relayClicked==='string'){
                articleId=relayClicked; this.paperTargets.set(paperKey,articleId);
              }
            }
            await sleep(Math.min(250, remaining())); continue;
          }
          return result('waiting_user', 'institution_login_required', { kind: 'login' });
        }
        pii = pii || piiFrom(article.url);
        let session; let info;
        try {
          const page = preloaded || await this.pageInfo(article, remaining);
          session = page.session; info = page.info;
        } catch (error) { if (error.message !== 'browser_evaluation_failed') throw error; await sleep(Math.min(250, remaining())); continue; }
        const pageText = `${info?.title || ''}\n${info?.text || ''}`;
        if (challengeEvidence(info).blocked) return pauseForVerification(articleId,'article');
        if (institutionLoginRequired(info)) return result('waiting_user', 'institution_login_required', { kind: 'login' });
        const titleMatches = !title || [info.title, info.h1].some(value => normalTitle(value) === title);
        const noPermission = titleMatches ? noPermissionEvidence(info) : null;
        if (noPermission) return result('unavailable', 'library_no_permission', { kind: 'access', retryable: false, access_evidence: noPermission });
        if (!clicked) {
          const pdfLink = (info?.links || []).find(link => isArticleHost(link.href) && (!pii || piiFrom(link.href) === pii));
          if (pdfLink) {
            await pacePage();
            phases.article_ready_ms = Math.round(performance.now() - started);
            const beforePdfClick = (await this.send('Target.getTargets', {}, undefined, remaining())).targetInfos || [];
            if (!beforePdfClick.some(t => t.targetId === articleId && t.url === article.url)) continue;
            beforeClickTargets = new Map(beforePdfClick.map(t => [t.targetId, t.url]));
            diagnostics.preexisting_pdf_tabs_ignored = beforePdfClick.filter(isMatchingPdf).length;
            const didClick = await this.followBackgroundLink(pdfLink.href,articleId,'pdf',remaining);
            if (didClick) {
              this.verificationTabs.delete(paperKey);
              if(typeof didClick==='string')pdfTab=didClick;
              clicked = true; phases.pdf_clicked_ms = Math.round(performance.now() - started);
            }
          } else if (/purchase pdf|get access|buy (?:this )?article/i.test(pageText) && !/full text access|view pdf|download pdf/i.test(pageText)) return result('waiting_user', 'full_text_access_required', { kind: 'access' });
        }
        await sleep(Math.min(400, remaining()));
      }
      if (!pdfTarget) return result('unavailable', clicked ? 'pdf_navigation_timeout' : 'article_pdf_link_not_ready', { kind: 'page_not_ready', retryable:true });
      sourceUrl = safeUrl(pdfTarget.url);
      diagnostics.target_url = sourceUrl;
      phases.pdf_tab_ready_ms = Math.round(performance.now() - started);
      const pdfSession = await this.session(pdfTarget.targetId, remaining);
      const commitDeadline = performance.now() + Math.min(8000, remaining(timeout));
      let committed = false;
      while (performance.now() < commitDeadline) {
        try {
          const info = await this.evaluate(`/*litgraph:pdf-document-info*/(${pdfDocumentInfo})(${JSON.stringify(pdfTarget.url)})`, pdfSession, remaining);
          diagnostics.document = info;
          if (info?.gate === 'verification') return pauseForVerification(pdfTarget.targetId,'pdf');
          if (info?.gate === 'login') return result('waiting_user', 'institution_login_required', { kind: 'login' });
          if (info?.matches_target && info.allowed_host && ['interactive', 'complete'].includes(info.ready_state)) { committed = true; break; }
        } catch (error) { if (error.message !== 'browser_evaluation_failed') throw error; }
        await sleep(Math.min(150, remaining()));
      }
      if (!committed) return result('unavailable', 'pdf_document_not_ready', { retryable: true });
      this.verificationTabs.delete(paperKey);
      phases.pdf_document_ready_ms = Math.round(performance.now() - started);
      const bufferKey = `__litgraphPdf_${process.pid}_${Date.now()}`;
      let meta;
      try {
        meta = await this.evaluate(`/*litgraph:fetch-pdf*/(${fetchPdfInPage})(${JSON.stringify(pdfTarget.url)},${JSON.stringify(bufferKey)},${MAX_BYTES},${remaining(timeout)})`, pdfSession, () => remaining(timeout));
        diagnostics.fetch = {
          request_url: safeUrl(meta?.request_url), response_url: safeUrl(meta?.response_url), document_url: safeUrl(meta?.document_url),
          ready_state: String(meta?.ready_state || '').slice(0, 20), http_status: meta?.http_status || null, content_type: String(meta?.content_type || '').slice(0, 120),
        };
        if (meta?.error) return result('unavailable', meta.error, { retryable: true });
        // A bare HTTP error is a failed transfer, not proof of an institution
        // subscription gap or a visible browser verification requirement.
        if (meta?.http_status !== 200) return result('unavailable', 'pdf_fetch_http_' + (meta?.http_status || 'unknown'), { kind: 'transfer', retryable: true });
        if (meta.signature !== '%PDF-' || !Number.isInteger(meta.bytes) || meta.bytes < 5 || meta.bytes > MAX_BYTES) return result('unavailable', 'not_a_pdf');
        phases.pdf_fetched_ms = Math.round(performance.now() - started);
        if (isPdfHost(meta.source_url) || isArticleHost(meta.source_url)) sourceUrl = safeUrl(meta.source_url);
        await require('./browser_pdf.cjs').savePdfBuffer(this,pdfSession,bufferKey,meta.bytes,output,() => remaining(timeout));
        phases.pdf_saved_ms = Math.round(performance.now() - started);
        return result('success', '', { path: output, bytes: meta.bytes, http_status: 200, content_type: meta.content_type, pdf_tab_id: pdfTarget.targetId });
      } finally {
        // A single bounded cleanup command may outlive the task deadline by at most 1 s.
        if (this.state === 'connected') try { await this.evaluate(`delete window[${JSON.stringify(bufferKey)}]`, pdfSession, () => 1000); } catch {}
      }
    } catch (error) {
      const known = ['browser_disconnected', 'browser_command_timeout', 'browser_evaluation_failed', 'download_timeout', 'pdf_chunk_incomplete'];
      const code = known.includes(error.message) ? error.message : 'browser_download_failed';
      return result(code==='browser_disconnected' ? 'waiting_user' : 'unavailable', code, {retryable:code!=='browser_disconnected'});
    } finally {
      if (temporary) try { fs.unlinkSync(temporary); } catch {}
    }
  }
  async handle(request) {
    switch (request.action) {
      case 'connect': return this.connect(request.endpoint);
      case 'status': return this.status();
      case 'download': return this.download(request);
      case 'inspect_paper': return this.inspectPaper(request);
      case 'open_library': return this.openLibrary(request);
      case 'inspect_library_login': return this.inspectLibraryLogin(request);
      case 'close': return this.close();
      default: return { status: 'configuration_required', error: 'unknown_action' };
    }
  }
  async openLibrary(request) {
    if(this.state!=='connected')return {status:'disconnected',error:'browser_connection_required'};
    const registry=JSON.parse(fs.readFileSync(path.join(__dirname,'library_platforms.json'),'utf8'));
    const platform=registry.find(p=>p.id===request.platform_id);
    if(!platform||typeof request.request_id!=='string'||!request.request_id||request.request_id.length>200)return {status:'unavailable',error:'invalid_library_target'};
    const {loginEntry}=require('./library_login.cjs');
    const entry=loginEntry(platform,this.institutionConfig());
    if(!entry.url)return {status:entry.kind==='open_access'?'not_required':'unavailable',platform_id:platform.id,entry_kind:entry.kind,error:entry.kind==='open_access'?null:'institution_entry_unavailable'};
    const previous=this.libraryTargets.get(request.request_id);
    if(previous&&previous.platform_id!==platform.id)return {status:'unavailable',error:'library_request_conflict'};
    const deadline=performance.now()+14000,remaining=()=>{const left=deadline-performance.now();if(left<=0)throw new Error('browser_operation_timeout');return left;};
    const targets=(await this.send('Target.getTargets',{},undefined,remaining())).targetInfos||[];
    const existing=targets.find(t=>t.type==='page'&&((previous?.entry_url===entry.url&&t.targetId===previous?.target_id)||t.url===entry.url));
    if(existing){this.libraryTargets.set(request.request_id,{platform_id:platform.id,target_id:existing.targetId,entry_url:entry.url});return {status:'reused',target_id:existing.targetId,platform_id:platform.id,entry_kind:'institution',entry_version:entry.version};}
    const interval=this.pagePacer.interval;
    this.pagePacer.interval=()=>this.pagePacer.lastStart!==null&&this.pagePacer.lastStart===this.lastLibraryStart?2:interval();
    try{await this.pagePacer.acquire(remaining);}finally{this.pagePacer.interval=interval;}
    this.lastLibraryStart=this.pagePacer.lastStart;
    const result=await this.createBackgroundTarget(entry.url,remaining);
    this.libraryTargets.set(request.request_id,{platform_id:platform.id,target_id:result.targetId,entry_url:entry.url});
    return {status:'opened',target_id:result.targetId,platform_id:platform.id,interval_seconds:2,entry_kind:'institution',entry_version:entry.version};
  }
  async inspectLibraryLogin(request){
    if(this.state!=='connected')return {status:'disconnected',error:'browser_connection_required'};
    const saved=this.libraryTargets.get(request.request_id);
    if(!saved||saved.platform_id!==request.platform_id||!saved.entry_url)return {status:'not_prepared'};
    const deadline=performance.now()+7000,remaining=()=>{const left=deadline-performance.now();if(left<=0)throw Error('browser_command_timeout');return left;};
    const target=((await this.send('Target.getTargets',{},undefined,remaining())).targetInfos||[]).find(t=>t.targetId===saved.target_id);
    if(!target)return {status:'closed'};
    const session=await this.session(target.targetId,remaining);
    const {visibleLoginState}=require('./library_login.cjs');
    const info=await this.evaluate(`/*litgraph:institution-login-state*/(${visibleLoginState})()`,session,remaining);
    if(info?.verification_visible)await this.releaseSession(target.targetId);
    return {status:'observed',platform_id:request.platform_id,target_id:target.targetId,url:safeUrl(target.url),...info};
  }
}
function run() {
  const worker = new BrowserWorker(AuthorizedBrowserSocket, configuredPageInterval);
  const lines = readline.createInterface({ input: process.stdin, terminal: false });
  let queue = Promise.resolve();
  lines.on('line', line => {
    queue = queue.then(async () => {
      let request;
      try { request = JSON.parse(line); if (!request || typeof request !== 'object') throw new Error(); }
      catch { process.stdout.write(JSON.stringify({ id: null, result: { status: 'configuration_required', error: 'invalid_json' } }) + '\n'); return; }
      let result;
      try { result = await worker.handle(request); }
      catch { result = { status: 'unavailable', error: 'browser_worker_failed' }; }
      process.stdout.write(JSON.stringify({ id: request.id ?? null, result }) + '\n');
    });
  });
  lines.on('close', () => queue.finally(() => worker.close()));
  process.on('SIGTERM', () => { worker.close(); process.exit(0); });
}
if (require.main === module) run();
module.exports = { BrowserWorker, PagePacer, configuredPageInterval, validatedEndpoint, normalTitle, piiFrom, safeUrl, isLinkingHub, PDF_LINK, challengeEvidence, visibleAccessUi, visibleDownloadDiagnostics, noPermissionEvidence, pdfDocumentInfo, fetchPdfInPage };
