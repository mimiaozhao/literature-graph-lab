import {el} from './ui.js';

export function browserSelection(state, options, preferred) {
  const browsers = options?.browsers || [];
  const active = ['connected', 'connecting'].includes(state.status);
  const available = id => browsers.find(browser => browser.id === id && browser.available);
  const current = active && browsers.find(browser => browser.id === state.browser);
  const selected = current || available(preferred) || available(options?.selected)
    || browsers.find(browser => browser.available);
  return {...state, options, selected, can_search_without_browser: options?.can_search_without_browser === true};
}

export function browserPicker(onChange) {
  const label = el('label', 'expansion-browser-choice', '机构登录浏览器');
  const select = el('select');
  label.hidden = true;
  label.append(select);
  select.onchange = () => onChange(select.value);
  function render(state, disabled) {
    const browsers = state?.options?.browsers || [];
    label.hidden = !browsers.length;
    if (label.hidden) return;
    const key = JSON.stringify(browsers);
    if (select.dataset.options !== key) {
      select.dataset.options = key;
      select.replaceChildren();
      if (!browsers.some(browser=>browser.available)) {
        const placeholder = el('option', '', '未检测到可用的浏览器');
        placeholder.value = '';
        select.append(placeholder);
      }
      for (const browser of browsers) {
        const option = el('option', '', browser.label + (browser.available ? '' : '（未检测到）'));
        option.value = browser.id;
        option.disabled = !browser.available;
        select.append(option);
      }
    }
    select.value = state.selected?.id || '';
    select.disabled = disabled || !state.selected || ['connected','connecting'].includes(state.status);
  }
  return {label, select, render};
}

export function browserControls(state = {}) {
  const {status, options, selected} = state;
  const active = status === 'connected' || status === 'connecting';
  const name = (active && state.browser_label) || selected?.label || (options ? '浏览器' : 'Edge');
  const unavailable = options ? !selected || options.node_available === false : status === 'disabled';
  const errors = {
    browser_status_unavailable: '连接状态暂时无法读取，请手动刷新后再开始检索。',
    browser_connection_timeout: '15 分钟内未建立浏览器连接，尚未打开登录页面。可以重新连接。',
    browser_connection_failed: `浏览器连接失败，尚未打开登录页面。请确认 ${name} 已打开，再重新连接。`,
    browser_disconnected: '浏览器连接已断开。请重新连接，随后继续原任务。',
    browser_worker_unavailable: '浏览器连接组件暂不可用，请重新连接。',
    browser_operation_timeout: '浏览器连接操作超时，请重新连接。',
    browser_endpoint_file_unavailable: '无法读取已配置的连接地址。请检查浏览器连接设置或选择其他浏览器。',
    browser_endpoint_file_invalid: '当前连接地址与配置不匹配，请检查设置或选择其他浏览器。',
    browser_not_installed: '未找到这款浏览器，请选择其他浏览器或安装后刷新。',
    browser_launch_failed: '浏览器启动失败，请关闭文献库专用窗口后重试，或换用其他浏览器。',
    browser_launch_timeout: '等待浏览器启动超时，请检查专用窗口后重试。',
    browser_busy: '浏览器正在执行任务，完成后才能切换。',
    node_runtime_not_found: '连接浏览器需要 Node.js，请让本机 Agent 安装后重启文献库。'
  };
  let message;
  if (status === 'connected') {
    message = `${name} 已连接。请在该窗口完成机构登录。`;
  } else if (status === 'connecting') {
    message = `正在连接 ${name}，尚未打开论文或登录页面。如果 ${name} 显示授权提示，请允许本次连接；最多等待 15 分钟。`;
  } else if (options?.node_available === false) {
    message = errors.node_runtime_not_found;
  } else if (options && !selected) {
    message = '未检测到可连接的浏览器。请安装 Edge、Chrome 等受支持的浏览器，再刷新连接状态。';
  } else if (errors[state.error]) {
    message = errors[state.error];
  } else if (selected?.id && selected.id !== 'configured') {
    message = `连接将打开 ${name} 的文献库专用窗口。请在该窗口登录机构，完成后可断开连接并自行关闭窗口。`;
  } else if (status === 'disabled') {
    message = '校园浏览器通道未启用，请检查浏览器配置后刷新。';
  } else {
    message = `请打开 ${name}，点击连接后在浏览器中确认授权。`;
  }
  return {message, name, active, unavailable};
}
