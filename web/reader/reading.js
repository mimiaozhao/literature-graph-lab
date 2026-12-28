import {relevanceNote} from './relevance.js';
import {api, readerAPI} from './api.js';
import {$, el, empty, loading, list, enc, notice, action, title, paperMeta, snippet, evidenceButton, richContent, remember, recalled} from './ui.js?v=20261218';
import {DocumentViewer} from './pdf.js?v=1227';
import {installReadingTools,collect} from './reading_tools.js?v=1227';

export class ReadingWorkspace {
  constructor({navigate, openGraph}) {
    this.navigate = navigate; this.openGraph = openGraph; this.results = []; this.current = null; this.level = 'L0'; this.token = 0;
    this.openRequest = 0; this.traceRequest = 0;
    this.pdf = new DocumentViewer((text, position) => this.selectPassage(text,position));
    this.initialTitle = $('document-title').textContent;
    this.initialMeta = $('document-meta').textContent;
    this.initialExplanation = [...$('explanation-content').childNodes];
    $('topic-query').addEventListener('search', () => {
      if (!$('topic-query').value && (this.query || this.pendingQuery)) action(null, () => this.search(''));
    });
    $('search-form').onsubmit = event => { event.preventDefault(); action(null, () => this.search($('topic-query').value.trim())); };
    $('search-field').onchange=()=>{
      const hints={auto:'主题、题名或 DOI',title:'输入题名中的关键词',author:'输入姓名或姓氏',doi:'完整 DOI 或 DOI 链接',phrase:'按连续短语检索'};
      $('topic-query').placeholder=hints[$('search-field').value]||'多个检索词用空格分开';
      if($('topic-query').value.trim() || this.query || this.pendingQuery)action(null,()=>this.search($('topic-query').value));
    };
    $('load-more-results').onclick = () => action($('load-more-results'), () => this.search(this.query, true));
    $('go-process').onclick = () => this.navigate('processing', {push:true});
    $('paper-graph').onclick = () => action($('paper-graph'), () => this.openGraph(this.current.paper_id));
    document.querySelectorAll('[data-level]').forEach(button => button.onclick = () => this.selectLevel(button.dataset.level));
    $('view-reading').append($('translation-popup'));
    this.translationToken = 0;
    $('translation-direction').onchange=$('translation-retry').onclick=()=>{
      const text=$('translation-original').textContent;
      if(text)this.translate(text);
    };
    $('translation-close').onclick = () => { $('translation-popup').hidden = true; $('view-reading').classList.remove('translation-docked'); this.translationToken++;
      if (this.translationCollapsedLeft) { this.collapse('left', false); this.translationCollapsedLeft = false; } this.pdf.refresh(); };
    $('copy-original').onclick = () => this.copy($('translation-original').textContent);
    $('copy-translation').onclick = () => this.copy($('translation-result').textContent);
    $('evidence-close').onclick = () => $('evidence-dialog').close();
    $('evidence-dialog').addEventListener('click', event => { if (event.target === $('evidence-dialog')) $('evidence-dialog').close(); });
    this.setupPanes();
    installReadingTools(this);
    const saved=this.embedded?null:recalled('reader-query-v2');
    if(saved){
      $('topic-query').value=saved.q||'';
      $('document-type').value=saved.filter||'';
      $('search-field').value=saved.field||'auto';
      this.operator.value=saved.operator||'all';this.directions=saved.directions||[];this.syncFilters();
    }
    if($('document-type'))$('document-type').onchange=()=>action(null,()=>this.search($('topic-query').value));
  }
  async init() {
    const route = new URLSearchParams(location.search);
    const results = await Promise.allSettled([this.search($('topic-query').value), this.restoreRoute(route, true)]);
    const failure = results.find(result => result.status === 'rejected');
    if (failure) throw failure.reason;
  }
  leave() {
    this.pdf?.flush?.();this.pdf?.motion?.reset();
    ++this.openRequest; ++this.traceRequest;
    if ($('evidence-dialog').open) $('evidence-dialog').close();
    if (!$('translation-popup').hidden) $('translation-close').click();
  }
  async restoreRoute(route = new URLSearchParams(location.search), initial = false) {
    const reading = route.get('reading');
    const paper = route.get('paper');
    const page = Number(route.get('pdf_page'));
    const match = Number.isSafeInteger(page) && page > 0 ? {page} : null;
    if (reading?.startsWith('pdf:') && paper) return this.openID(reading,{...match,paper_id:paper});
    if (reading) return this.openID(reading, match);
    if (paper) return this.openPaper(paper, match);
    const saved = initial && recalled('current-reading');
    if (saved) {
      try { await this.openID(saved); }
      catch (error) {
        if (error.status === 404) remember('current-reading', null);
        throw error;
      }
      return;
    }
    if (initial) {
      if (innerWidth<=760) this.collapse('left',false);
      return;
    }
    this.leave(); ++this.token; this.current = null;
    this.pdf.clear(); this.syncSelection();this.updateRecent?.();
    $('document-title').textContent = this.initialTitle;
    $('document-meta').textContent = this.initialMeta;
    $('paper-graph').disabled = true;
    $('explanation-content').replaceChildren(...this.initialExplanation);
    $('evidence-location').textContent = '';
    if (innerWidth <= 760) this.collapse('left', false);
  }
  async search(query, more = false) {
    query = String(query || '').trim();
    const field=$('search-field')?.value || 'auto',filter=$('document-type')?.value;
    if(more && (this.activeField!==field || this.activeFilter!==filter || query!==$('topic-query').value.trim())){
      return this.search($('topic-query').value);
    }
    const token = this.searchToken = (this.searchToken || 0) + 1;
    this.pendingQuery=query;
    $('search-button').setAttribute('aria-busy','true');
    this.searchController?.abort();
    this.searchController = new AbortController();
    $('load-more-results').hidden = true;
    if (!more) {
      $('search-results').replaceChildren(loading(query ? '正在检索已完成文献…' : '读取已完成文献…'));
      $('result-count').textContent = '检索中…';
    }
    try {
      const data = await readerAPI('/search', {method: 'POST', signal:this.searchController.signal,
        body: {query,compact:true,...(field==='auto'?{}:{field}),...(filter?{document_type:filter}:{}),
               operator:this.operator?.hidden?'all':this.operator?.value||'all',directions:this.directions||[],
               offset: more ? this.nextOffset : 0,limit:20}});
      if (token !== this.searchToken) return;
      if (!Array.isArray(data.results)) throw Error('检索结果不完整，请重新检索。');
      if(more && this.pageKey && this.pageKey!==data.page_key){
        notice('检索结果已更新，已从第一页重新显示。');
        return this.search(query);
      }
      this.pageKey=data.page_key;
      this.query = query;
      this.activeField=field;
      this.activeFilter=filter;
      if(!this.embedded)remember('reader-query-v2',{q:query,filter,field,operator:this.operator?.value,directions:this.directions});
      this.searchMode=data.search_mode;
      const offset = more ? this.nextOffset : 0;
      this.results = more ? [...new Map([...this.results,...data.results].map(p=>[p.reading_id,p])).values()] : data.results;
      this.nextOffset = offset + data.results.length;
      this.total = data.total ?? this.nextOffset;
      const mode={doi:'DOI 精确匹配',exact_title:'题名精确匹配',author:'作者匹配',title:'题名匹配',phrase:'精确短语',keyword_fallback:'语义服务暂不可用，已用关键词检索'}[this.searchMode];
      $('result-count').textContent = (mode?mode+' · ':'')+`${this.total} 篇` + (this.total > this.results.length ? ` · 已显示 ${this.results.length}` : '') +
        (data.screened_out_total ? ` · 待核查 ${data.screened_out_total} 篇` : '')+(data.index_refreshing?' · 索引更新中':'');
      $('load-more-results').hidden = !data.results.length || this.nextOffset >= this.total;
      this.renderResults(more);
    } catch (error) {
      if (token !== this.searchToken) return;
      if (more) {
        $('load-more-results').hidden = false;
        throw Error('后续结果暂未载入，已保留当前列表。'+error.message);
      }
      $('result-count').textContent = '检索未完成';
      const retry = el('button','text-button','重新检索');
      retry.onclick = () => action(retry, () => this.search($('topic-query').value));
      $('search-results').replaceChildren(empty(error.message),retry);
    } finally {
      if(token===this.searchToken){this.pendingQuery=null;$('search-button').removeAttribute('aria-busy');}
    }
  }
  syncSelection() {
    for (const row of $('search-results').querySelectorAll('.result-item')) {
      const active = row.dataset.readingId === this.current?.reading_id;
      row.classList.toggle('active',active);
      row.setAttribute('aria-current',String(active));
    }
  }
  renderResults(more = false) {
    const root = $('search-results'), scroll = more ? root.scrollTop : 0; root.replaceChildren();
    if (!this.results.length) {
      if (this.query || $('document-type')?.value || this.directions?.length) {
        const reset=el('button','text-button','清空条件，查看全部');
        reset.onclick=()=>action(reset,()=>{ $('topic-query').value=''; $('topic-query').placeholder='主题、题名或 DOI'; $('document-type').value=''; $('search-field').value='auto';this.directions=[];this.syncFilters();return this.search(''); });
        const reason=this.searchMode==='doi'?'没有匹配该 DOI 的已完成文献。请核对完整 DOI 或链接。':'当前条件下没有匹配的已完成文献。';
        root.append(empty(reason),reset);
        if(this.query && this.query.length<=1000){
          const full=el('button','button secondary','在全部题录中查找');
          full.onclick=()=>this.navigate('library',{push:true,catalogQuery:this.query});
          root.append(full);
        }
        if(this.activeFilter){
          const clear=el('button','text-button','保留检索词，取消资料类型限制');
          clear.onclick=()=>action(clear,()=>{ $('document-type').value='';return this.search($('topic-query').value); });
          root.append(clear);
        }
      } else root.append(empty('还没有可检索的文献。导入或处理原文后，它们会出现在这里。'));
      return;
    }
    this.results.forEach(result => {
      const paper = result.paper || result; const row = el('article', 'result-item'); row.tabIndex = 0; row.setAttribute('role', 'button');
      row.dataset.readingId = result.reading_id;
      row.append(el('h3', '', title(paper)), el('p', 'result-meta', paperMeta(paper)));
      if(paper.doi)row.append(el('p','result-doi','DOI '+paper.doi));
      const relevance=relevanceNote(result);if(relevance)row.append(relevance);
      const matches = list(result.matches), preview = snippet(matches[0]?.text || paper.abstract);
      if (preview) row.append(el('p', 'result-snippet', preview));
      const chips = el('div', 'result-match');
      matches.slice(0, 3).forEach(match => {
        const kind = match.level || (match.card_id ? '知识卡' : match.kind==='source' ? '原文' : match.kind==='metadata' ? '题录' : '相关解读');
        const label = kind + (match.page ? ' · PDF p.' + match.page : '');
        const button = el('button','evidence-chip',label);
        button.type = 'button';
        button.onclick = event => { event.stopPropagation(); action(null, () => this.open(result, match)); }; chips.append(button);
      });
      if (chips.children.length) row.append(chips);
      row.onclick = () => action(null, () => this.open(result)); row.onkeydown = event => { if (['Enter',' '].includes(event.key) && event.target === row) { event.preventDefault(); row.click(); } };
      root.append(row);
    });
    this.syncSelection(); root.scrollTop = scroll;
  }
  async openID(readingID, match = null) {
    const anchor=match?.locations?.[0]||match?.source_locations?.[0];
    if(anchor?.bbox)match={...match,bbox:anchor.bbox,page:anchor.pdf_page||anchor.page||match.page};
    const request = ++this.openRequest;
    const fromView = typeof location!=='undefined'?new URL(location.href).searchParams.get('view'):null;
    if(readingID?.startsWith('pdf:')){
      const fileID=readingID.slice(4).split('@')[0];
      return this.openFileEvidence(fileID, match||{}, readingID);
    }
    let result = this.current?.reading_id===readingID ? this.current : this.results.find(item => item.reading_id === readingID);
    if (!result) {
      const reading = await api('/readings/' + enc(readingID)).catch(error=>{
        if (request === this.openRequest) throw error;
      });
      if (request !== this.openRequest) return;
      if (fromView && new URL(location.href).searchParams.get('view')!==fromView) return;
      result = {reading_id: readingID, paper_id: reading.paper_id, paper: reading.paper || reading.metadata || {title: reading.title || reading.paper_id}, pdf_url: reading.pdf_url};
    }
    await this.open(result, match);
  }
  async openPaper(paperID, match = null){
    const request = ++this.openRequest;
    const fromView = new URL(location.href).searchParams.get('view');
    const data=await readerAPI('/library/detail?paper_id='+enc(paperID));
    if (request !== this.openRequest || new URL(location.href).searchParams.get('view')!==fromView) return;
    if(data.reading_id)return this.openID(data.reading_id, match);
    if(data.paper.download?.status!=='downloaded')throw Error('这篇文献尚无已核验的可用 PDF。');
    const p=data.paper,previous=location.href;this.navigate('reading');++this.token;this.current={paper_id:p.id,paper:p,reading_id:null};this.layers={};this.cards=[];
    this.setRoute(null,p.id,previous);this.resetDocument();$('document-title').textContent=title(p);$('document-meta').textContent=paperMeta(p);$('paper-graph').disabled=false;
    $('explanation-content').replaceChildren(empty('正文可直接阅读。此文献尚未生成解读，可在文献处理页选择处理。'));
    await this.pdf.load('paper:'+p.id,p.download.pdf_url,match);
  }
  async openFileEvidence(fileID,match,readingID='pdf:'+fileID){
    const previous=location.href;
    this.navigate('reading');++this.token;this.current={paper_id:match.paper_id||null,reading_id:null};this.layers={};this.cards=[];
    this.setRoute(readingID,match.paper_id,previous);this.resetDocument();
    $('document-title').textContent=match.title||'PDF 原文';$('document-meta').textContent=match.page?'PDF 第 '+match.page+' 页':'';
    $('paper-graph').disabled=!match.paper_id;
    $('explanation-content').replaceChildren(el('blockquote','',match.source_exact_span||'已核验的 PDF 原文'));
    await this.pdf.load('file:'+fileID,'/api/v1/files/'+enc(fileID),match.page?match:null);
  }
  resetDocument() {
    this.updateRecent?.();
    this.resetPoint?.();
    this.cardNext = null; this.explanationError = null; this.openingPDF = null;
    if (!$('translation-popup').hidden) $('translation-close').click();
    $('evidence-location').textContent = '';
    $('explanation-content').scrollTop = 0;
    for (const button of document.querySelectorAll('[data-level]')) button.disabled = !this.current?.reading_id;
    this.syncSelection();
    if (innerWidth <= 760) {this.collapse('left', true);this.collapse('right', true);}
  }
  setRoute(rid,pid,previous=location.href){
    const before=new URL(previous), url=new URL(location.href);
    const oldReading=before.searchParams.get('reading');
    const sameSource=oldReading ? oldReading===rid : !!pid && before.searchParams.get('paper')===pid;
    url.searchParams.set('view','reading');
    if(rid)url.searchParams.set('reading',rid);else url.searchParams.delete('reading');
    if(pid)url.searchParams.set('paper',pid);else url.searchParams.delete('paper');
    if(!sameSource)url.searchParams.delete('pdf_page');
    if(url.href===previous)return;
    if(sameSource && before.searchParams.get('view')==='reading'){
      history.replaceState(history.state,'',url);
      return;
    }
    history.replaceState(history.state,'',previous);history.pushState(null,'',url);
  }
  async open(result, match = null) {
    if (!result?.reading_id) throw new Error('这篇文献尚未有可阅读版本。请先处理原文。');
    const request = ++this.openRequest;
    const evidenceRequest = ++this.traceRequest;
    const previous=location.href;this.navigate('reading');
    if (this.current?.reading_id === result.reading_id) {
      if (typeof window!=='undefined' && window.innerWidth <= 760) this.collapse('left',true);
      this.setRoute(result.reading_id,result.paper_id,previous);
      if (this.openingPDF) {
        await this.openingPDF;
        if (request!==this.openRequest) return;
      }
      if (match?.level && this.layers?.[match.level]) this.selectLevel(match.level);
      if (match?.bbox) this.pdf.showEvidence(match);
      else if (match?.node_id || match?.card_id) await this.trace(match.node_id || match.card_id);
      else if (match?.page) this.pdf.showEvidence(match);
      this.pdf.refresh(); return;
    }
    const token = ++this.token; this.current = result; this.layers = {}; this.cards = []; this.cardNext = null;
    this.setRoute(result.reading_id,result.paper_id,previous);
    this.resetDocument();
    if(!this.embedded)remember('current-reading', result.reading_id); $('paper-graph').disabled = !result.paper_id;
    $('document-title').textContent = title(result.paper); $('document-meta').textContent = paperMeta(result.paper) || '已完成阅读包 · 可追溯原文';
    $('explanation-content').replaceChildren(loading('读取分层解读与知识卡…'));
    const routePage=Number(new URLSearchParams(location.search).get('pdf_page'));
    this.openingPDF = this.pdf.load(result.reading_id, result.pdf_url, match||(routePage>0?{page:routePage}:null));
    this.selectLevel(match?.level||recalled('reading-level:'+result.reading_id,'L0'));
    await Promise.all([this.loadExplanation(result, token), this.openingPDF]);
    if (token !== this.token) return;
    this.openingPDF = null;
    if (request === this.openRequest && evidenceRequest === this.traceRequest && match && !match.bbox && (match.node_id || match.card_id)) await this.trace(match.node_id || match.card_id);
  }
  async loadExplanation(result, token) {
    this.loadingExplanation = true;
    this.renderExplanation();
    const values = await Promise.allSettled([api('/readings/' + enc(result.reading_id) + '/layers'), api('/readings/' + enc(result.reading_id) + '/cards?limit=50')]);
    if (token !== this.token) return;
    this.loadingExplanation = false;
    this.explanationError = values.map(v=>v.status==='rejected'?v.reason.message:null);
    if (values[0].status === 'fulfilled') this.layers = values[0].value.levels || values[0].value.layers || {};
    if (values[1].status === 'fulfilled') {
      const data = values[1].value; this.cards = list(data.cards); this.cardNext = data.next_offset;
      if (data.metadata?.title) {
        result.paper={...(result.paper||{}),...data.metadata};
        $('document-title').textContent = data.metadata.title;
        this.updateRecent?.();
      }
      if (data.metadata) $('document-meta').textContent = paperMeta(data.metadata) || $('document-meta').textContent;
    }
    this.renderExplanation();
  }
  selectLevel(level) {
    if(!['L0','L1','L2','L3','L4','cards'].includes(level))level='L0';
    this.level=level;
    if(this.current?.reading_id)remember('reading-level:'+this.current.reading_id,level);
    document.querySelectorAll('[data-level]').forEach(button => { button.classList.toggle('active', button.dataset.level === level); button.setAttribute('aria-selected', String(button.dataset.level === level)); });
    this.renderExplanation();
  }
  renderExplanation() {
    if (!this.current?.reading_id) return;
    const root = $('explanation-content'); root.replaceChildren(); const trace = identifier => action(null, () => this.trace(identifier));
    if (this.loadingExplanation) { root.append(loading('读取解读与知识卡…'));return; }
    const error = this.explanationError?.[this.level==='cards'?1:0];
    if (error) {
      const retry = el('button','button secondary','重试读取');
      retry.onclick=()=>action(retry,()=>this.loadExplanation(this.current,this.token));
      root.append(empty('读取失败，'+error),retry);return;
    }
    if (this.level !== 'cards') {
      const content = this.layers[this.level];
      if (content) {
        root.append(richContent(content, {onEvidence: trace}));
        const cards=new Map(this.cards.map(c=>[c.id,c]));
        for(const btn of root.querySelectorAll('[data-reference]')){
          const c=cards.get(btn.dataset.reference);
          if(!c)continue;
          const page=c.evidence?.[0]?.page;
          btn.title=[c.title||c.claim,page?'第 '+page+' 页':''].filter(Boolean).join(' · ');
          btn.textContent=(c.title||c.claim||'知识卡').slice(0,22)+(page?' · p.'+page:'');
        }
      }
      else root.append(empty('当前阅读版本没有这一层内容。')); return;
    }
    if (!this.cards.length) root.append(empty('当前阅读版本没有知识卡。'));
    if (this.cards.length) root.append(el('p','help',`已载入 ${this.cards.length} 张知识卡 · 内容经模型提取，可逐条核对原文。`));
    this.cards.forEach(card => {
      const node = el('article', 'knowledge-card'); const header = el('div', 'card-meta'); header.append(el('span', '', card.id), el('span', '', (card.kind || '').replace('_card', ''))); node.append(header);
      const origin={author_report:'作者报告',author_hypothesis:'作者假说',system_synthesis:'系统综合',system_inference:'系统推断'}[card.origin]||'来源角色待核对';
      node.append(el('span','card-origin',origin),el('h3', '', card.title || card.claim || card.summary || card.description || card.meaning_zh || '知识卡'));
      if (card.title && card.claim && card.title!==card.claim) node.append(el('p','card-claim',card.claim));
      if (card.conditions && Object.keys(card.conditions).length) node.append(richContent({conditions: card.conditions}, {onEvidence: trace}));
      if (card.scope_note) node.append(el('p', 'help', card.scope_note));
      const evidence = list(card.evidence); const quote = evidence[0]?.quote || evidence[0]?.source_exact_span;
      if (quote) {
        const details=el('details','card-original');
        details.append(el('summary','','查看引文'+(evidence[0]?.page?' · 第 '+evidence[0].page+' 页':'')),el('blockquote','card-quote',quote));
        node.append(details);
      }
      node.append(evidenceButton(card.id, trace, '查看原文证据 ↗'));
      const save=el('button','text-button','加入证据清单');
      save.onclick=()=>action(save,()=>collect([{reading_id:this.current.reading_id,title:title(this.current.paper),card_id:card.id,
          node_id:evidence[0]?.node_id,page:evidence[0]?.page,quote:quote?.slice(0,8000)}]));
      node.append(save);
      root.append(node);
    });
    if (this.cardNext != null) { const more = el('button', 'button secondary full', '加载更多知识卡'); more.onclick = () => action(more, async () => {
      const token = this.token, result = await api('/readings/' + enc(this.current.reading_id) + '/cards?limit=50&offset=' + this.cardNext);
      if (token !== this.token) return; this.cards.push(...list(result.cards)); this.cardNext = result.next_offset; const scroll = root.scrollTop; this.renderExplanation(); root.scrollTop = scroll;
    }); root.append(more); }
  }
  async trace(identifier) {
    if (!this.current?.reading_id) return;
    const request = ++this.traceRequest, rid = this.current.reading_id; $('evidence-location').textContent = '定位原文证据…';
    let value;
    try {
      value = await api('/readings/' + enc(rid) + '/trace', {method: 'POST', body: {identifier}});
      if (this.openingPDF) await this.openingPDF;
    } catch(error) {
      if (request !== this.traceRequest) return;
      $('evidence-location').textContent='证据定位失败，请重试。'; throw error;
    }
    if (request !== this.traceRequest || this.current?.reading_id !== rid) return;
    const evidence = list(value.evidence); if (evidence[0]) {this.rememberPoint?.();this.pdf.showEvidence(evidence[0]);}
    else $('evidence-location').textContent='没有可定位的原文证据。';
    this.evidenceDialog(evidence.map(item => ({...item, reading_id: rid})), '原文证据 · ' + identifier);
  }
  evidenceDialog(evidence, heading = '原文证据') {
    $('evidence-dialog').querySelector('h2').textContent = heading; const root = $('evidence-dialog-content'); root.replaceChildren();
    if (!evidence.length) root.append(empty('没有可定位的原文证据。'));
    evidence.forEach(item => {
      const node = el('article', 'evidence-entry'); node.append(el('span', 'tag', '原文 p.' + (item.page || item.locations?.[0]?.pdf_page || '?')),
        el('blockquote', '', item.quote || item.source_exact_span || item.text || ''));
      node.append(el('p', 'help', [item.reading_id, item.node_id].filter(Boolean).join(' · ')));
      const button = el('button', 'button secondary', '定位原文 ↗'); button.onclick = () => action(button, async () => {
        await this.openID(item.reading_id || this.current?.reading_id, item); $('evidence-dialog').close();
      }); node.append(button); root.append(node);
    });
    if (!$('evidence-dialog').open) $('evidence-dialog').showModal();
  }
  async translate(text,position) {
    if(position)this.selectedPage=position.page;
    const token = this.translationToken = (this.translationToken || 0) + 1, popup = $('translation-popup');
    popup.hidden = false; $('view-reading').classList.add('translation-docked'); this.collapse('right', false);
    if (innerWidth < 1200 && !$('view-reading').classList.contains('left-collapsed')) { this.translationCollapsedLeft = true; this.collapse('left', true); }
    this.pdf.refresh();
    $('translation-original').textContent = text; $('translation-result').textContent = '正在使用本地模型翻译…'; $('translation-cache').textContent = ''; $('copy-translation').disabled = true;
    try {
      const direction=$('translation-direction').value;
      const chinese=(text.match(/[\u3400-\u9fff]/g)||[]).length;
      const english=(text.match(/[A-Za-z]+/g)||[]).length;
      const source=direction==='auto'?(chinese>english?'zh':'en'):direction;
      const target=source==='en'?'zh':'en';
      const data = await readerAPI('/translate', {method: 'POST', body: {text, source, target}});
      if (token !== this.translationToken) return;
      $('translation-result').textContent = data.translated_text || data.translation || '';
      $('translation-cache').textContent = (source==='en'?'英译中':'中译英')+' · '+(data.cached?'已缓存':'本地模型')+(data.linebreaks_normalized?' · 已合并排版断行':'');
      $('copy-translation').disabled = false;
    } catch (error) { if (token === this.translationToken) $('translation-result').textContent = error.message + '。可在设置中检查离线模型。'; }
  }
  async copy(text) { try { await navigator.clipboard.writeText(text); notice('已复制到剪贴板。'); } catch { notice('无法访问剪贴板，请手动选择并复制。', true); } }
  setupPanes() {
    const widths = recalled('pane-widths', {}); if (widths.left) document.documentElement.style.setProperty('--left', widths.left + 'px'); if (widths.right) document.documentElement.style.setProperty('--right', widths.right + 'px');
    const narrow=matchMedia('(max-width:760px)');
    const resetPanes=()=>{
      const saved = recalled('pane-collapse', {});
      this.collapse('left',narrow.matches ? !!this.current : !!saved.left,false);
      this.collapse('right',narrow.matches || !!saved.right,false);
    };
    narrow.addEventListener('change',resetPanes);
    resetPanes();
    $('collapse-results').onclick = () => this.collapse('left', true); $('expand-results').onclick = () => this.collapse('left', false);
    $('collapse-explanation').onclick = () => this.collapse('right', true); $('expand-explanation').onclick = () => this.collapse('right', false);
    [['left','left-divider'],['right','right-divider']].forEach(([side, nodeID]) => {
      const divider = $(nodeID); const setWidth = width => { const other = parseFloat(getComputedStyle(document.documentElement).getPropertyValue(side === 'left' ? '--right' : '--left')) || 300;
        const next = Math.min(Math.max(side === 'left' ? 220 : 250, width), Math.min(600, innerWidth - other - 350));
        document.documentElement.style.setProperty('--' + side, Math.max(220, next) + 'px'); remember('pane-widths', {left: $('result-pane').offsetWidth, right: $('explanation-pane').offsetWidth}); this.pdf.refresh(); };
      divider.onpointerdown = event => { const start = event.clientX, width = (side === 'left' ? $('result-pane') : $('explanation-pane')).offsetWidth;
        event.preventDefault();
        const anchor=this.pdf.point();let frame=0;
        divider.setPointerCapture(event.pointerId);const move=e=>{
          cancelAnimationFrame(frame);frame=requestAnimationFrame(()=>{
            const other=(side==='left'?$('explanation-pane'):$('result-pane')).offsetWidth;
            const size=Math.min(600,Math.max(side==='left'?220:250,Math.min(innerWidth-other-350,width+(e.clientX-start)*(side==='left'?1:-1))));
            document.documentElement.style.setProperty('--'+side,size+'px');
          });
        };
        const finish = () => {
          divider.removeEventListener('pointermove',move);divider.removeEventListener('pointerup',finish);divider.removeEventListener('pointercancel',finish);
          requestAnimationFrame(()=>{setWidth((side==='left'?$('result-pane'):$('explanation-pane')).offsetWidth);this.pdf.restore(anchor);});
        };
        divider.addEventListener('pointermove', move); divider.addEventListener('pointerup', finish); divider.addEventListener('pointercancel', finish);
      };
      divider.onkeydown = event => { if (['ArrowLeft','ArrowRight'].includes(event.key)) { event.preventDefault(); setWidth((side === 'left' ? $('result-pane') : $('explanation-pane')).offsetWidth + (event.key === 'ArrowRight' ? 20 : -20) * (side === 'left' ? 1 : -1)); } };
    });
    window.addEventListener('resize', () => this.pdf.refresh());
  }
  collapse(side, collapsed, save=true) {
    if(innerWidth<=760&&!collapsed){
      const opposite=side==='left'?'right':'left';
      if(!$('view-reading').classList.contains(opposite+'-collapsed'))this.collapse(opposite,true,false);
    }
    $('view-reading').classList.toggle(side + '-collapsed', collapsed);
    $(side === 'left' ? 'expand-results' : 'expand-explanation').hidden = !collapsed;
    if(save&&innerWidth>760)remember('pane-collapse', {left: $('view-reading').classList.contains('left-collapsed'), right: $('view-reading').classList.contains('right-collapsed')});
    setTimeout(() => this.pdf.refresh(), 0);
  }
}
