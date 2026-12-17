import {el} from './ui.js';

export const relevanceLabels={direct:'标题/摘要初筛：直接相关',background:'背景 / 方法',needs_review:'相关性待核查',out_of_scope:'标题/摘要尚未建立联系',retrieved:'检索命中'};
export function relevanceNote(row) {
  const value=row.relevance;if(!value)return null;
  const box=el('div','relevance-note '+value.status);box.append(el('strong','',relevanceLabels[value.status]||'待核查'),el('p','help',value.reason));
  if(value.missing_objectives?.length)box.append(el('p','help','尚未确认：'+value.missing_objectives.join('、')+'；不能据此声称各性能同时提升。'));
  return box;
}
