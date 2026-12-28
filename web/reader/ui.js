export const $ = id => document.getElementById(id);
export const enc = encodeURIComponent;
export const list = value => Array.isArray(value) ? value : [];
export function el(tag, className = '', text = null) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text != null) node.textContent = String(text);
  return node;
}
export function empty(text) { return el('p', 'page-placeholder', text); }
export function loading(text = '正在读取…') {
  const node = el('div', 'loading-text'); node.append(el('span', 'spinner'), el('span', '', text)); return node;
}
let noticeTimer;
export function notice(text, error = false) {
  clearTimeout(noticeTimer); $('notice').textContent=''; $('notice').append(el('span','notice-message',text)); $('notice').classList.toggle('error', error); $('notice').hidden = false;
  const close=el('button','notice-dismiss','×');close.type='button';close.setAttribute('aria-label','关闭提示');
  close.onclick=()=>{$('notice').hidden=true;};
  $('notice').append(close);
  noticeTimer = setTimeout(() => { $('notice').hidden = true; }, error ? 11000 : 5500);
}
export async function action(button, work) {
  if (button?.disabled) return;
  if (button) { button.disabled = true; button.setAttribute('aria-busy', 'true'); }
  try { return await work(); } catch (error) { notice(error.message || String(error), true); }
  finally { if (button) { button.disabled = false; button.removeAttribute('aria-busy'); } }
}
export function safeURL(value) {
  try { const url = new URL(value, location.href); return ['http:', 'https:'].includes(url.protocol) ? url.href : null; } catch { return null; }
}
export function link(text, href, className = 'safe-link') {
  const node = el('a', className, text); const url = safeURL(href);
  if (url) { node.href = url; node.target = '_blank'; node.rel = 'noopener noreferrer'; }
  return node;
}
export function remember(key, value) { try { localStorage.setItem('litreader:' + key, JSON.stringify(value)); } catch {} }
export function recalled(key, fallback = null) { try { return JSON.parse(localStorage.getItem('litreader:' + key)) ?? fallback; } catch { return fallback; } }
export function title(paper) { return paper?.title || paper?.metadata?.title || paper?.paper_id || paper?.id || '未命名文献'; }
export function authors(paper) {
  return list(paper?.authors).map(author => typeof author === 'string' ? author : author.name || author.display_name || '').filter(Boolean).slice(0, 3).join(' · ');
}
export function paperMeta(paper) { return [authors(paper), paper?.year, paper?.journal || paper?.venue].filter(Boolean).join(' · '); }
export function snippet(text) {
  if (typeof text !== 'string' || !text.trim().startsWith('{')) return text || '';
  try { const value = JSON.parse(text); return value.claim || value.summary || value.overview || value.description || value.text || text; } catch {
    const match = text.match(/"(?:claim|summary|overview|description|text)"\s*:\s*"((?:[^"\\]|\\.)*)"/);
    if (match) { try { return JSON.parse('"' + match[1] + '"'); } catch {} } return text;
  }
}
export function id(prefix = 'ui') { return prefix + '-' + (globalThis.crypto?.randomUUID?.() || Date.now() + '-' + Math.random().toString(36).slice(2)); }
const statusNames = {
  ready: '已完成', completed: '已完成', processing: '处理中', queued: '已排队', running: '进行中', paused: '已暂停',
  attention: '需处理问题', failed: '失败', error: '失败', cancelled: '已取消', waiting_login: '等待登录', waiting_user: '需用户处理',
  needs_attention: '需处理问题', pending: '待处理', unprocessed: '未处理', awaiting_generation: '等待生成', leased: '生成中',
  awaiting_contract: '等待确认范围', awaiting_plan: '等待确认提纲', awaiting_judgment: '等待判断', awaiting_plan_confirmation: '等待确认提纲',
  awaiting_contract_approval:'等待确认主题', awaiting_plan_approval:'等待确认大纲', awaiting_judgment_approval:'等待核读判断',
  awaiting_draft:'生成正文中', awaiting_audit:'审核中', awaiting_repair:'修订中', needs_evidence:'准备原文证据',
};
export function statusText(status) { return statusNames[status] || status || '未处理'; }
export function statusTag(status) { return el('span', 'status-tag ' + String(status || 'unprocessed').replace(/[^\w-]/g, ''), statusText(status)); }
export function downloadJSON(value, filename) {
  const blob = new Blob([JSON.stringify(value, null, 2)], {type: 'application/json'}), url = URL.createObjectURL(blob);
  const node = el('a'); node.href = url; node.download = filename; node.click(); setTimeout(() => URL.revokeObjectURL(url), 1000);
}
export function evidenceButton(identifier, callback, label = null) {
  if(!label){const match=String(identifier).match(/:P0*(\d+)-/);label=match?'原文 p.'+match[1]:'查看证据';}
  const button = el('button', 'evidence-chip', label); button.type = 'button'; button.addEventListener('click', () => callback(identifier)); return button;
}
const labels = {
  overview: '概览', summary: '摘要', key_points: '要点', findings: '主要发现', methods: '方法', limitations: '限制与边界',
  conditions: '条件', assumptions: '假设', interpretation: '解释', content: '内容', description: '说明', text: '内容', claim: '论断',
  motivation: '研究动机', research_question: '研究问题', approach: '研究路线', results: '结果', mechanism: '机制', mechanisms: '机制',
  experimental_conditions: '实验条件', applicability: '适用范围', scope: '范围', contributions: '贡献', conclusions: '结论',
  caveats: '注意事项', symbols: '符号', formula: '公式', latex: '公式', explanation: '解读', notes: '说明', equations: '公式', figures: '图',
  sections: '章节', entries: '条目', evidence: '证据', source_locations: '原文位置', scope_note: '适用边界', meaning_zh: '含义',
  comparison: '比较', structure: '结构', narrative: '论述', purpose: '目的', title: '标题', steps: '步骤', reading_guide: '阅读指南',
  full_text: '原文', statement: '表述', question: '问题', body: '正文', paragraph: '段落', argument: '论证', relevance: '与主题的关系',
};
const technical = new Set(['id','origin','paper_id','source_version_id','fingerprint','metadata','source_file','raw_layout_anchor','bbox','locations','page_width','page_height','node_id','source_exact_span','node_char_span','char_start','char_end','unit','coordinate_system','source_map_sha256','knowledge_sha256']);
/** Render generated prose as text; identifiers remain clickable, never executable HTML. */
export function richContent(value, {onEvidence = () => {}, depth = 0} = {}) {
  const root = el('div', 'rich-content');
  if (value == null) return root;
  if (typeof value !== 'object') { root.append(el('p', 'prose-block', value)); return root; }
  if (Array.isArray(value)) {
    value.forEach(item => { const section = el('div', 'content-section'); section.append(richContent(item, {onEvidence, depth: depth + 1})); root.append(section); });
    return root;
  }
  if (value.title && depth < 4) root.append(el(depth ? 'h4' : 'h3', 'layer-title', value.title));
  const proseOrder = {overview:0,summary:1,text:0,content:1,claim:0,description:1,card_ids:2,key_points:3};
  for (const [key, item] of Object.entries(value).sort(([a],[b]) => (proseOrder[a] ?? 4) - (proseOrder[b] ?? 4))) {
    if (item == null || technical.has(key) || key === 'title' || (key === 'summary' && item === value.overview)) continue;
    if (['card_ids','evidence_node_ids','source_node_ids','node_ids'].includes(key)) {
      const ids=[...new Set(list(item))];
      if(!ids.length)continue;
      const chips = el('div','ux-evidence-list');
      ids.forEach((id,n)=>{
        const page=String(id).match(/:P0*(\d+)-/);
        const label=page?'原文 p.'+page[1]:(key==='card_ids'?'知识卡 ':'原文 ')+(n+1);
        const item=evidenceButton(id,onEvidence,label);item.title=String(id);item.dataset.reference=id;chips.append(item);
      });
      if(ids.length>4){
        const more=el('details','card-original');more.append(el('summary','','展开 '+ids.length+' 条原文依据'),chips);root.append(more);
      }else root.append(chips);
      continue;
    }
    if (key === 'evidence' && Array.isArray(item)) {
      const chips = el('div'); item.forEach(entry => { if (entry.node_id) chips.append(evidenceButton(entry.node_id, onEvidence, entry.page ? '原文 p.' + entry.page : '原文证据')); }); root.append(chips); continue;
    }
    if (typeof item === 'object') {
      const section = el('div', 'content-section'); if (key !== 'content' && key !== 'text') section.append(el('span', 'content-key', labels[key] || key.replaceAll('_', ' ')));
      section.append(richContent(item, {onEvidence, depth: depth + 1})); root.append(section);
    } else {
      if (!['text','content','overview','summary','claim'].includes(key)) root.append(el('span', 'content-key', labels[key] || key.replaceAll('_', ' ')));
      root.append(el('p', 'prose-block', item));
    }
  }
  return root;
}
