import {$, el, empty, notice, remember, recalled, safeURL} from './ui.js';

/** A thin host for the vendored PDF.js viewer: selection, search and links remain native. */
export class DocumentViewer {
  constructor(onSelection) {
    this.onSelection = onSelection; this.token = 0; this.highlight = null;
    this.initialEmpty = [...$('pdf-empty').childNodes];
    $('pdf-prev').onclick = () => this.go(this.viewer.currentPageNumber - 1);
    $('pdf-next').onclick = () => this.go(this.viewer.currentPageNumber + 1);
    $('pdf-page').onchange = () => this.go(Number($('pdf-page').value));
    $('pdf-zoom').onchange = () => { if (this.viewer) this.viewer.currentScaleValue = $('pdf-zoom').value; };
    $('pdf-zoom-in').onclick = () => this.zoom(1.2); $('pdf-zoom-out').onclick = () => this.zoom(1 / 1.2);
    $('pdf-find-form').onsubmit = event => { event.preventDefault(); this.find(false); };
    $('pdf-find-next').onclick = () => this.find(false, true); $('pdf-find-prev').onclick = () => this.find(true, true);
    $('pdf-toc-toggle').onclick = () => { $('pdf-toc').hidden = !$('pdf-toc').hidden; setTimeout(() => this.refresh(), 0); };
    $('pdf-container').addEventListener('mouseup', () => this.selection());
    $('pdf-container').addEventListener('keyup', event => { if (event.shiftKey) this.selection(); });
  }
  clear() {
    ++this.token; this.readingID = null; this.highlight = null;
    this.viewer?.setDocument(null); this.linkService?.setDocument(null);
    this.loadingTask?.destroy().catch(()=>{});
    this.loadingTask = null;
    $('pdf-loading').hidden = true; $('pdf-toolbar').hidden = true; $('pdf-toc').hidden = true;
    $('pdf-open').removeAttribute('href');
    $('pdf-empty').replaceChildren(...this.initialEmpty); $('pdf-empty').hidden = false;
  }
  async init() {
    if (this.initialized) return this.initialized;
    this.initialized = (async () => {
      const pdfjs = await import('/vendor/pdfjs/pdf.mjs'); globalThis.pdfjsLib = pdfjs;
      pdfjs.GlobalWorkerOptions.workerSrc = '/vendor/pdfjs/pdf.worker.mjs'; this.pdfjs = pdfjs;
      const {EventBus, PDFLinkService, PDFFindController, PDFViewer} = await import('/vendor/pdfjs/web/pdf_viewer.mjs');
      this.bus = new EventBus(); this.linkService = new PDFLinkService({eventBus: this.bus, externalLinkTarget: 2});
      this.findController = new PDFFindController({eventBus: this.bus, linkService: this.linkService});
      this.viewer = new PDFViewer({container: $('pdf-container'), viewer: $('pdf-viewer'), eventBus: this.bus,
        linkService: this.linkService, findController: this.findController, textLayerMode: 1,
        enableScripting: false, enableAutoLinking: false, imageResourcesPath: '/vendor/pdfjs/web/images/', removePageBorders: true});
      this.linkService.setViewer(this.viewer);
      this.bus.on('pagechanging', event => { $('pdf-page').value = event.pageNumber; this.persist(); });
      this.bus.on('scalechanging', event => { const value = String(event.presetValue || event.scale); this.setZoomSelection(value); this.persist(); });
      this.bus.on('updateviewarea', () => this.persist());
      this.bus.on('pagerendered', () => this.drawHighlight());
      const updateFindCount = event => { const matches = event.matchesCount || {}; if (matches.total) $('pdf-find-count').textContent = matches.current + '/' + matches.total; };
      this.bus.on('updatefindmatchescount', updateFindCount);
      this.bus.on('updatefindcontrolstate', event => {
        if (event.state === 1) $('pdf-find-count').textContent = '未找到';
        else if (event.state === 3) $('pdf-find-count').textContent = '查找中…';
        else { $('pdf-find-count').textContent = ''; updateFindCount(event); }
      });
      return this;
    })().catch(error => { this.initialized = null; throw error; });
    return this.initialized;
  }
  async load(readingID, url, match = null) {
    const token = ++this.token; $('pdf-loading').hidden = false; $('pdf-empty').hidden = true;
    this.readingID = null;
    $('pdf-toolbar').hidden = true; $('pdf-toc').hidden = true;
    $('pdf-open').removeAttribute('href');
    this.highlight = null; this.removeHighlight();
    try {
      await this.init(); if (token !== this.token) return;
      const previous = this.loadingTask;
      this.loadingTask = null;
      this.viewer.setDocument(null);
      if (previous) await previous.destroy().catch(()=>{});
      if (token !== this.token) return;
      const pdfURL = safeURL(url || '/api/v1/reader/readings/' + encodeURIComponent(readingID) + '/pdf');
      if (!pdfURL) throw new Error('原文链接无效。');
      $('pdf-open').href = pdfURL; $('pdf-toolbar').hidden = false; $('pdf-toc').hidden = true; $('pdf-find-input').value = ''; $('pdf-find-count').textContent = '';
      const loadingTask = this.pdfjs.getDocument({url: pdfURL, cMapUrl: '/vendor/pdfjs/cmaps/', cMapPacked: true,
        standardFontDataUrl: '/vendor/pdfjs/standard_fonts/', wasmUrl: '/vendor/pdfjs/wasm/', isEvalSupported: false});
      this.loadingTask = loadingTask;
      const pdf = await loadingTask.promise; if (token !== this.token) { await loadingTask.destroy(); return; }
      const ready = new Promise(resolve => { const callback = () => { this.bus.off('pagesinit', callback); resolve(); }; this.bus.on('pagesinit', callback); });
      this.viewer.setDocument(pdf); this.linkService.setDocument(pdf, null); await ready;
      if (token !== this.token) return;
      const saved = recalled('position:' + readingID, {page: 1, scale: 'page-width'});
      this.viewer.currentScaleValue = saved.scale || 'page-width'; this.go(match?.page || saved.page || 1);
      this.readingID = readingID;
      $('pdf-page').value = this.viewer.currentPageNumber; this.persist();
      $('pdf-page').max = pdf.numPages; $('pdf-page-count').textContent = '/ ' + pdf.numPages;
      this.renderOutline([],token);
      pdf.getOutline().then(outline=>this.renderOutline(outline,token)).catch(()=>{});
      if (match && (match.page || match.locations?.length || match.source_locations?.length)) this.showEvidence(match);
      $('pdf-loading').hidden = true;
    } catch (error) {
      if (token !== this.token) return;
      $('pdf-loading').hidden = true; $('pdf-empty').hidden = false; $('pdf-toolbar').hidden=true;
      $('pdf-empty').replaceChildren(el('h3', '', '原文暂时无法打开'), el('p', '', error.message), this.retryButton(readingID, url, match));
      notice('PDF 载入失败：' + error.message, true);
    }
  }
  retryButton(readingID, url, match) { const button = el('button', 'button secondary', '重新载入'); button.onclick = () => this.load(readingID, url, match); return button; }
  go(page) {
    if (!this.viewer?.pagesCount) return;
    this.viewer.currentPageNumber = Math.min(this.viewer.pagesCount, Math.max(1, Math.trunc(Number(page)) || 1));
    $('pdf-page').value = this.viewer.currentPageNumber;
  }
  zoom(factor) { if (this.viewer?.pagesCount) this.viewer.currentScale = Math.min(4, Math.max(.3, this.viewer.currentScale * factor)); }
  refresh() { if (!this.viewer?.pagesCount) return; if (['page-width','page-fit'].includes(this.viewer.currentScaleValue)) this.viewer.currentScaleValue = this.viewer.currentScaleValue; this.viewer.update(); this.drawHighlight(); }
  setZoomSelection(value) {
    const select = $('pdf-zoom'); [...select.options].filter(option => option.dataset.dynamic).forEach(option => option.remove());
    if (![...select.options].some(option => option.value === value)) { const option = el('option', '', Math.round(Number(value) * 100) + '%'); option.value = value; option.dataset.dynamic = 'true'; select.append(option); }
    select.value = value;
  }
  persist() {
    if (!this.readingID || !this.viewer?.pagesCount) return;
    const page = this.viewer.currentPageNumber, scale = this.viewer.currentScaleValue;
    const url = new URL(location.href), params = url.searchParams;
    const reading = params.get('reading');
    const expected = reading?.startsWith('pdf:') ? 'file:'+reading.slice(4).split('@')[0] : reading || 'paper:'+params.get('paper');
    if (params.get('view')!=='reading' || expected!==this.readingID) return;
    const stamp = JSON.stringify([this.readingID,page,scale]);
    if (this.positionStamp!==stamp) {
      remember('position:' + this.readingID,{page,scale});
      this.positionStamp=stamp;
    }
    if (params.get('pdf_page')!==String(page)) {
      params.set('pdf_page',page);history.replaceState(history.state,'',url);
    }
  }
  find(backwards, again = false) {
    if (!this.bus || !$('pdf-find-input').value.trim()) return;
    this.bus.dispatch('find', {source: this, type: again ? 'again' : '', query: $('pdf-find-input').value, phraseSearch: true,
      caseSensitive: false, entireWord: false, highlightAll: true, findPrevious: backwards, matchDiacritics: false});
  }
  renderOutline(outline, token) {
    if (token !== this.token) return; $('pdf-toc').replaceChildren(el('h3', '', '文档目录'));
    const visit = (entries, depth = 0) => entries.forEach(entry => {
      const button = el('button', 'toc-entry', entry.title || '章节'); button.style.paddingLeft = (depth * 12 + 4) + 'px';
      button.onclick = () => { if (entry.dest) this.linkService.goToDestination(entry.dest); else if (entry.url) { const url = safeURL(entry.url); if (url) window.open(url, '_blank', 'noopener'); } };
      $('pdf-toc').append(button); if (entry.items?.length) visit(entry.items, depth + 1);
    });
    if (outline?.length) visit(outline); else $('pdf-toc').append(empty('这份 PDF 没有内置目录。'));
  }
  showEvidence(evidence) {
    const location = evidence.locations?.[0] || evidence.source_locations?.[0] || evidence;
    this.highlight = {page: location.pdf_page || evidence.page || location.page, bbox: location.bbox || evidence.bbox, scrollPending: true};
    this.go(this.highlight.page); this.drawHighlight();
    $('evidence-location').textContent = ['原文 p.' + (this.highlight.page || '?'), evidence.label || evidence.card_id || evidence.node_id].filter(Boolean).join(' · ');
  }
  removeHighlight() { document.querySelectorAll('.evidence-highlight').forEach(node => node.remove()); }
  drawHighlight() {
    this.removeHighlight(); if (!this.highlight?.bbox || !this.viewer) return;
    const view = this.viewer.getPageView(this.highlight.page - 1); if (!view?.viewport || !view.div) return;
    const [x0, y0, x1, y1] = this.highlight.bbox; const height = view.pdfPage?.view?.[3]; if (!height) return;
    const rect = [...view.viewport.convertToViewportPoint(x0, height - y1), ...view.viewport.convertToViewportPoint(x1, height - y0)];
    const box = el('div', 'evidence-highlight'); box.style.left = Math.min(rect[0], rect[2]) + 'px'; box.style.top = Math.min(rect[1], rect[3]) + 'px';
    box.style.width = Math.abs(rect[2] - rect[0]) + 'px'; box.style.height = Math.abs(rect[3] - rect[1]) + 'px'; view.div.append(box);
    if (this.highlight.scrollPending) { box.scrollIntoView({block:'center'}); this.highlight.scrollPending = false; }
  }
  selection() {
    const selection = window.getSelection(); if (!selection?.rangeCount || selection.isCollapsed) return;
    const range = selection.getRangeAt(0); if (!$('pdf-container').contains(range.commonAncestorContainer)) return;
    const text = selection.toString().trim(); if (!text || text.length < 2) return;
    const rect = range.getBoundingClientRect(); this.onSelection(text, {x: rect.left, y: rect.bottom});
  }
}
