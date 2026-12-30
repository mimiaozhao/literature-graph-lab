import {readerAPI} from './api.js';
import {$, el, recalled, remember} from './ui.js';

const preference = 'expansion-guide-dismissed';

export class ExpansionGuide {
  constructor(workspace) {
    this.workspace = workspace;
    this.root = el('section', 'page-card expansion-guide');
    this.root.id = 'expansion-guide';
    this.root.hidden = true;
    this.root.setAttribute('aria-labelledby', 'expansion-guide-heading');
    this.toggle = el('button', 'button secondary', '使用引导');
    this.toggle.type = 'button';
    this.toggle.setAttribute('aria-controls', this.root.id);
    this.toggle.setAttribute('aria-expanded', 'false');
    this.toggle.onclick = () => this.show(this.root.hidden, true);
    this.root.innerHTML = `
      <h2 id="expansion-guide-heading" tabindex="-1">第一次扩充文献
        <button class="text-button" type="button" data-action="skip">跳过引导</button>
      </h2>
      <ol>
        <li><h3>检查主题检索所需的 Codex</h3>
          <p class="help" role="status"></p>
          <button class="text-button" type="button" data-action="settings">前往设置 ↗</button>
          <button class="text-button" type="button" data-action="refresh">重新检查</button>
        </li>
        <li><h3>写下研究需求</h3>
          <p class="help">可限定专著、书籍章节或学位论文。填入主题后核对关键词和年份。单独输入 ISBN、DOI 或 EPrints 链接，可直接匹配题录，无需生成主题策略。</p>
          <button type="button" class="text-button" data-action="example">填入示例</button>
        </li>
        <li><h3>确认策略，选择文献</h3>
          <p class="help">勾选平台和论文后即可获取全文。ScienceDirect 默认先找公开全文，需要订阅时可用日常浏览器打开，下载后点“导入本篇 PDF”。其他平台可在专用窗口完成学校登录。</p>
          <button type="button" class="text-button" data-action="institution">学校与机构登录 ↗</button>
          <button type="button" class="text-button" data-action="browser">查看浏览器连接</button>
        </li>
      </ol>
      <button type="button" class="button primary" data-action="done">开始填写需求</button>`;
    this.modelStatus = this.root.querySelector('[role=status]');
    const button = key => this.root.querySelector('[data-action=' + key + ']');
    this.settings = button('settings');
    this.settings.onclick = () => workspace.onSettings();
    this.refresh = button('refresh');
    this.refresh.onclick = () => this.checkModel();
    button('skip').onclick = () => this.show(false, true);
    button('done').onclick = () => {
      this.show(false);
      $('expansion-prompt').focus();
    };
    button('example').onclick = () => {
      const field = $('expansion-prompt');
      if (!field.value.trim()) {
        field.value = '查找 2020 年以来可重复使用的蜂窝结构，关注压缩后的形状恢复和循环吸能实验。';
        this.syncExample();
      }
      field.focus();
    };
    this.example = button('example');
    $('expansion-prompt').addEventListener('input', () => this.syncExample());
    button('institution').onclick = () => workspace.onSettings('institution');
    button('browser').onclick = () => workspace.focusBrowser();
  }

  syncExample() {
    this.example.hidden = !!$('expansion-prompt').value.trim();
  }

  firstVisit(hasHistory) {
    if (this.decided) return;
    this.decided = true;
    if (!hasHistory && !recalled(preference, false)) this.show(true);
  }

  show(open, focus = false) {
    this.decided = true;
    this.root.hidden = !open;
    this.toggle.setAttribute('aria-expanded', String(open));
    this.workspace.recent.hidden = !!this.workspace.session || (open && !this.workspace.knownSessions?.length);
    if (open) {
      this.syncExample();
      this.checkModel();
      if (focus) $('expansion-guide-heading').focus();
    } else {
      remember(preference, true);
      if (focus) this.toggle.focus();
    }
  }

  async checkModel() {
    if (this.refresh.disabled) return;
    this.refresh.disabled = true;
    this.modelStatus.textContent = '正在检查本机 Codex…';
    try {
      const model = await readerAPI('/codex/status');
      this.settings.hidden = !!model.ready;
      if (model.ready) {
        this.modelStatus.textContent = 'Codex 已登录，可以生成检索策略。';
      } else if (model.installed === false) {
        this.modelStatus.textContent = '未找到 Codex CLI。请让本机 Agent 安装并配置 Codex，登录后再检查。';
      } else {
        this.modelStatus.textContent = '请在设置里登录 Codex，再返回这里重新检查。';
      }
    } catch {
      this.settings.hidden = false;
      this.modelStatus.textContent = '暂时无法读取 Codex 状态。可先填写需求，稍后重新检查。';
    } finally {
      this.refresh.disabled = false;
    }
  }
}
