import {api} from './api.js';
import {el, enc, link, notice, statusText} from './ui.js';
import {button} from './research_tools.js?v=20261218';

const active = job => ['queued', 'running', 'pausing'].includes(job?.status);
const sourceOf = job => job?.result?.source_id || job?.params?.source_id;
const count = value => Number(value || 0).toLocaleString('zh-CN');

function fileSize(bytes) {
  if (!bytes) return '0 MB';
  if (bytes < 1024 ** 2) return '小于 1 MB';
  if (bytes < 1024 ** 3) return Math.ceil(bytes / 1024 ** 2) + ' MB';
  return (bytes / 1024 ** 3).toFixed(2) + ' GB';
}

export class ProcessingZotero {
  constructor({onSearch, onSelect, onImport}) {
    Object.assign(this, {onSearch, onSelect, onImport});
    this.root = el('section', 'page-card processing-zotero');
    this.root.id = 'processing-zotero';
    this.root.setAttribute('aria-label', '本机 Zotero 文献库');
    this.info = el('div', 'processing-zotero-info');
    this.menu = el('div', 'processing-zotero-actions');
    const heading = el('div', 'processing-zotero-heading');
    heading.append(this.info, this.menu);
    this.details = el('div', 'processing-zotero-details');
    this.message = el('p', 'processing-issue');
    this.message.setAttribute('role', 'status');
    this.root.append(heading, this.details, this.message);
    this.render();
  }

  setSelectionBusy(value) {
    this.selectionBusy = value;
    if (this.select) this.select.disabled = value;
  }

  async check() {
    if (this.pending) return;
    const wasRunning = active(this.job);
    this.pending = '正在检查连接…';
    this.preview = null;
    this.error = '';
    this.render();
    try {
      const data = await api('/imports/zotero/status');
      if (typeof data.ready !== 'boolean') throw Error('当前服务缺少 Zotero 连接信息，请重启文献库。');
      this.connection = data;
      this.job = data.latest_job;
      if (wasRunning && !active(this.job)) this.refreshPapers();
    } catch (error) {
      this.connection = null;
      this.error = error.message;
    } finally {
      this.pending = '';
      this.render();
    }
  }

  async inspect() {
    if (this.pending || active(this.job)) return;
    this.previewRequest = new AbortController();
    this.pending = '正在盘点题录和本机附件，大型文献库可能需要几分钟…';
    this.error = '';
    this.render();
    try {
      const data = await api('/imports/zotero/preview', {signal:this.previewRequest.signal});
      if (!data.source_id || data.source_id !== this.connection.source_id) {
        throw Error('Zotero 来源已变化，请重新检查连接并预览当前库。');
      }
      if (!Number.isInteger(data.totals?.bibliographic_items)) throw Error('预览未返回完整的文献清单，请重新预览。');
      this.preview = data;
    } catch (error) {
      if (error.name !== 'AbortError') this.error = error.message;
    } finally {
      this.previewRequest = null;
      this.pending = '';
      this.render();
    }
  }

  refreshPapers() {
    this.onImport().catch(error => notice('请刷新文献列表。' + error.message, true));
  }

  async updateJob(operation) {
    if (this.pending) return;
    const isNew = operation === 'import';
    if (isNew && (!this.preview || active(this.job))) return;
    const path = isNew ? '/imports/zotero' : '/jobs/' + enc(this.job.id) + '/' + operation;
    const body = isNew ? {source_id:this.preview.source_id} : undefined;
    this.pending = isNew ? '正在备份文献库并提交导入…' : '正在更新导入任务…';
    this.preview = null;
    this.error = '';
    this.render();
    try {
      const job = await api(path, {method:'POST', body});
      if (!job.id || job.kind !== 'zotero_import') throw Error('无法确认导入状态，请重新检查连接。');
      this.job = job;
      if (!active(job)) this.refreshPapers();
    } catch (error) {
      this.error = error.message;
    } finally {
      this.pending = '';
      this.render();
    }
    if (!this.error && !active(this.job)) await this.check();
  }

  // The processing page already polls while visible. Only track a running import.
  async poll() {
    if (!active(this.job) || this.pending || this.polling) return;
    this.polling = true;
    const previous = this.job;
    try {
      const job = await api('/jobs/' + enc(previous.id));
      if (this.job !== previous || this.pending) return;
      if (job.id !== previous.id) throw Error('导入进度暂不可用。');
      this.job = job;
      this.error = '';
      if (!active(job)) {
        this.refreshPapers();
        await this.check();
      } else {
        this.renderJob();
        this.message.hidden = true;
      }
    } catch (error) {
      if (this.job === previous && !this.pending) {
        this.message.textContent = '暂时无法刷新导入进度，正在重试。' + error.message;
        this.message.hidden = false;
      }
    } finally {
      this.polling = false;
    }
  }

  render() {
    const data = this.connection;
    const linked = data?.linked_count || 0;
    const connected = data?.ready && data.source_id;
    this.root.setAttribute('aria-busy', String(!!this.pending));
    this.info.replaceChildren(el('h2', '', '本机 Zotero'));
    this.menu.replaceChildren();
    this.details.replaceChildren();
    this.message.hidden = !this.error;
    this.message.textContent = this.error || '';
    if (this.pending) {
      this.info.append(el('p', 'help', this.pending));
      if (this.previewRequest) this.menu.append(button('停止等待预览', () => this.previewRequest.abort(), 'text-button'));
      return;
    }
    this.select = null;
    if (connected) {
      const name = data.source_label || '个人文献库';
      const last = data.last_synced_at ? ' · 上次导入 ' + new Date(data.last_synced_at).toLocaleString('zh-CN') : '';
      const info = el('p', 'help', '已连接 ' + name + ' · 已关联 ' + count(linked) + ' 条' + last);
      info.title = data.source_id;
      this.info.append(info);
      if (!active(this.job) && !this.preview) {
        if (linked) {
          this.select = button('选取此库待处理文献', () => this.onSelect(data.source_id));
          this.select.disabled = this.selectionBusy;
          this.menu.append(this.select);
        }
        if (this.job?.status !== 'paused' || (sourceOf(this.job) && sourceOf(this.job) !== data.source_id)) {
          const label = data.last_synced_at ? '预览更新' : '预览整库';
          this.menu.append(button(label, () => this.inspect(), linked ? 'button secondary' : 'button primary'));
        }
      }
    } else if (data) {
      const local = data.total_linked ? ' · 本地已关联 ' + count(data.total_linked) + ' 条' : '';
      this.info.append(el('p', 'help', (data.message || '未连接 Zotero') + local));
      if (!['api_disabled','timeout'].includes(data.code)) {
        this.info.append(el('p', 'help', '启动 Zotero，进入“设置 → 高级”启用本地 API，再检查连接。'));
      }
    }
    if (this.onSearch && (connected || data?.total_linked)) {
      this.menu.append(button(connected ? '从 Zotero 选文解读' : '查找已导入的题录', this.onSearch, 'text-button'));
    }
    this.menu.append(button('检查连接', () => this.check(), 'text-button'));
    if (this.preview) {
      this.renderPreview();
    } else if (this.job) {
      this.renderJob();
    } else if (connected && !data.last_synced_at) {
      this.info.append(el('p','help','首次整库导入时，先预览题录与 PDF 数量，再确认关联。也可直接选几篇解读。'));
    }
  }

  renderPreview() {
    const totals = this.preview.totals;
    const summary = el('div', 'processing-zotero-stats');
    for (const [key,label] of [['bibliographic_items','文献'],['local_pdf_files','可读 PDF'],
        ['missing_local_pdf','缺失 PDF'],['url_only','仅有链接']]) {
      const stat = el('span', '', label + ' ');
      stat.append(el('strong', '', count(totals[key])));
      summary.append(stat);
    }
    summary.append(el('span', '', '附件约 ' + fileSize(totals.local_pdf_bytes)));
    const actions = el('div', 'processing-zotero-actions');
    if (totals.bibliographic_items) {
      this.details.append(summary, el('p', 'help', '仅从 Zotero 读取题录、收藏夹、标签和笔记，并复制本机 PDF。已复制的文件会复用。导入后选中论文并点击“处理所选”，才会调用模型。'));
      actions.append(button('确认导入并关联', () => this.updateJob('import'), 'button primary'));
    } else {
      this.details.append(el('p', 'help', '个人库暂无文献，请先在 Zotero 添加题录并挂接 PDF，再重新预览。'));
    }
    actions.append(button('关闭预览', () => { this.preview = null; this.render(); }, 'text-button'));
    this.details.append(actions);
  }

  renderJob() {
    const job = this.job, source = sourceOf(job);
    const other = source && this.connection?.source_id && source !== this.connection.source_id;
    const summary = job.result?.summary;
    const controls = el('div', 'processing-zotero-actions');
    const stage = {pausing:'正在暂停', partial:'部分完成'}[job.status] || statusText(job.status);
    const prefix = other ? '其他 Zotero 库的导入' : '整库导入';
    const label = [prefix + ' · ' + stage];
    if (active(job) || job.status === 'paused') {
      label.push(job.message);
      if (job.status === 'running' || job.status === 'queued') controls.append(button('暂停导入', () => this.updateJob('pause')));
    } else if (summary) {
      for (const [key,name] of [['created','新增'],['linked','关联已有'],['duplicates','已存在'],
          ['verified_pdf','核验通过的 PDF'],['unverified_pdf','待核验 PDF'],['missing_local_pdf','缺失 PDF'],
          ['conflicts','身份冲突'],['failed','失败']]) {
        if (summary[key]) label.push(name + ' ' + count(summary[key]));
      }
    }
    this.details.replaceChildren(el('p', 'help', label.filter(Boolean).join(' · ')));
    if (active(job) || job.status === 'paused') {
      const progress = el('progress', 'processing-progress');
      progress.max = 100;
      progress.value = job.progress || 0;
      progress.setAttribute('aria-label', 'Zotero 导入进度');
      this.details.append(progress);
    }
    if (job.error) this.details.append(el('p', 'processing-issue', job.error));
    if (!other && (['paused','failed'].includes(job.status) || (job.status === 'partial' && summary?.failed))) {
      controls.append(button(job.status === 'paused' ? '继续导入' : '重试导入', () => this.updateJob('resume')));
    }
    if (job.status === 'paused' && !other) controls.append(button('结束此次导入并保留已导入内容', () => this.updateJob('cancel'), 'text-button'));
    if (job.result?.report_path) controls.append(link('下载逐条报告', '/api/v1/imports/zotero/' + enc(job.id) + '/report', 'text-button'));
    if (summary?.unverified_pdf || summary?.missing_local_pdf || summary?.conflicts) {
      controls.append(link('核对附件和正文 ↗', '/library', 'text-button'));
    }
    if (controls.childElementCount) this.details.append(controls);
  }
}
