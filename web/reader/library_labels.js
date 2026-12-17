/** Compact display text only; the saved batch title and prompt stay intact. */
export function batchDisplayName(record={}){
 const kind=({expansion:'扩充',download:'下载',zotero_import:'Zotero 导入',import:'导入'})[record.kind]||'入库';
 const raw=String(record.title||record.id||'未命名批次').trim();
 const title=raw.replace(/^(?:扩充|下载|Zotero\s*导入|PDF\s*\/\s*阅读包导入|导入)(?:批次)?\s*[·:：-]\s*/i,'');
 const first=title.split(/[。！？!?；;\r\n]/,1)[0].replace(/\s+/g,' ').trim(),chars=Array.from(first),excerpt=chars.slice(0,35).join('');
 const summary=excerpt+(chars.length>35||title.length>first.length?'…':'');
 const date=new Date(record.created_at||''),pad=n=>String(n).padStart(2,'0');
 const stamp=Number.isNaN(+date)?'':`${date.getFullYear()}-${pad(date.getMonth()+1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
 return [kind,stamp,summary||'未命名批次'].filter(Boolean).join(' · ');
}
