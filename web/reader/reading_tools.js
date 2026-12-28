import {readerAPI} from './api.js';
import {$,el,action,enc,notice,remember,recalled,title} from './ui.js';
import {button,choice,control,dialog,go,post,uid} from './research_tools.js?v=20261218';

const basketKey='evidence-basket-v2';
export function collect(entries){
  const map=new Map();
  for(const x of [...recalled(basketKey,[]),...entries]){
    if(!x.reading_id)continue;
    const key=JSON.stringify([x.reading_id,x.node_id,x.card_id,x.page,x.quote]);
    map.set(key,x);
  }
  const next=[...map.values()];
  remember(basketKey,next);
  if(JSON.stringify(next)!==JSON.stringify(recalled(basketKey)))throw Error('本机空间不足，证据未能保存。请先将已有选择保存为集合。');
  notice('证据清单共 '+next.length+' 条，可在阅读页或研究记录中查看。');
  document.dispatchEvent(new Event('evidence-changed'));
}
export function basket(){
  const {body,d}=dialog('证据清单');
  const name=el('input');name.placeholder='例如 蜂窝热恢复实验';
  const records=el('div','ux-stack'),line=el('div','ux-toolbar');
  let request=uid();
  const draw=()=>{
    const rows=recalled(basketKey,[]);records.replaceChildren();
    if(!rows.length)records.append(el('p','ux-muted','在阅读页添加知识卡或划选文字，也可从文献库批量加入。'));
    for(const [index,x] of rows.entries()){
      const item=el('article','ux-item'),info=el('small','ux-muted',[x.page?'第 '+x.page+' 页':'',x.card_id].filter(Boolean).join(' · '));
      const goTo=button(x.title||x.reading_id,()=>{d.close();go('reading',{entry:x});},'text-button');
      const remove=button('移除',()=>{rows.splice(index,1);remember(basketKey,rows);request=uid();draw();document.dispatchEvent(new Event('evidence-changed'));},'text-button');
      item.append(goTo,info);
      if(x.quote)item.append(el('blockquote','',x.quote));
      item.append(remove);records.append(item);
    }
    line.replaceChildren();
    if(!rows.length)return;
    const save=async where=>{
      if(!name.value.trim()){name.focus();throw Error('请先为证据集合命名。');}
      const result=await post('/evidence-sets',{request_id:request,title:name.value.trim(),entries:rows.map(({reading_id,node_id,card_id,page,quote})=>({reading_id,node_id,card_id,page,quote}))});
      remember(basketKey,[]);document.dispatchEvent(new Event('evidence-changed'));d.close();
      if(where)go(where,{set_id:result.id});
      else notice('证据集合已保存，写作时可再次使用。');
    };
    line.append(button('保存集合',()=>save()),button('用于综述',()=>save('review'),'button primary'),
      button('用于申报书',()=>save('proposals')),button('深度追查',()=>save('trace')));
  };
  name.oninput=()=>{request=uid();};
  body.append(control('集合名称',name),el('p','ux-muted','选整篇时使用已有知识卡。选卡片或划选文字时只提取相应原文，无法定位时会标明缺口。集合保留所选文献版本。'),line,records);draw();
}

export function compare(entries){
  const items=[...new Map(entries.filter(x=>x.reading_id).map(p=>[p.reading_id,p])).values()];
  if(items.length!==2)throw Error('请选择两篇有解读版本的论文进行对照。');
  const {body,d}=dialog('双篇对照');d.classList.add('ux-wide');
  body.classList.add('ux-compare');
  for(const p of items){
    const col=el('div','ux-col'),iframe=el('iframe');
    const params=new URLSearchParams({view:'reading',reading:p.reading_id,compare:'1'});
    if(p.page)params.set('pdf_page',p.page);
    iframe.src='/reader/?'+params;iframe.title=p.title||p.reading_id;
    col.append(iframe);body.append(col);
  }
}
export async function noteDialog(pid,text=''){
  if(!pid)throw Error('请先打开文献。');
  const data=await readerAPI('/library/detail?paper_id='+enc(pid));
  const key='annotation-draft:'+pid,previous=recalled(key);
  const {body,d}=dialog('阅读笔记'),note=el('textarea'),msg=el('p','ux-muted');
  note.rows=10;
  note.value=[previous?.changes?.note??data.annotation.note??'',text].filter(Boolean).join('\n\n');
  const persist=()=>{
    const entry={revision:previous?.revision??data.revision,changes:{...previous?.changes,note:note.value}};
    remember(key,entry);
    msg.textContent=recalled(key)?.changes?.note===note.value?'已暂存到本机，可稍后继续。':'草稿保存失败，请复制内容后再试。';
  };
  note.oninput=persist;if(text)persist();
  else if(previous)msg.textContent='已恢复未保存的笔记。';
  const save=button('保存笔记',async()=>{
    if(previous&&previous.revision!==data.revision&&!confirm('笔记已有较新版本。确认将当前文本保存为最新笔记？'))return;
    const next=await readerAPI('/library/annotation',{method:'PUT',body:{paper_id:pid,expected_revision:data.revision,
      data:{...data.annotation,note:note.value}}});
    const rest={...previous?.changes};delete rest.note;
    remember(key,Object.keys(rest).length?{revision:next.revision,changes:rest}:null);
    document.dispatchEvent(new CustomEvent('reading-note-saved',{detail:{pid}}));notice('已保存笔记');d.close();
  },'button primary');
  body.append(el('strong','',data.paper.title||pid),control('笔记内容',note),msg,save);note.focus();
}

export function installReadingTools(w){
  const host=$('view-reading');
  const pair=new URLSearchParams(location.search).get('compare')==='1'&&window.self!==window.top;
  if(pair){host.classList.add('ux-comparing');document.body.classList.add('ux-embedded');w.embedded=true;}
  const bar=el('div','ux-reading-bar'),back=button('返回定位前',()=>{
    const point=w.lastPosition;if(!point||point.rid!==w.current?.reading_id)return;
    w.pdf.highlight=null;w.pdf.drawHighlight();w.pdf.go(point.page);
    if(point.point){w.pdf.viewer.currentScaleValue=point.point.scale;w.pdf.restore(point.point);}
    else requestAnimationFrame(()=>{$('pdf-container').scrollTop=point.scroll;});
    w.lastPosition=null;back.hidden=true;
  },'text-button');
  back.hidden=true;
  w.rememberPoint=()=>{
    if(!w.current?.reading_id||!w.pdf.viewer?.pagesCount)return;
    w.lastPosition={rid:w.current.reading_id,page:w.pdf.viewer.currentPageNumber,scroll:$('pdf-container').scrollTop,point:w.pdf.point()};back.hidden=false;
  };
  w.resetPoint=()=>{back.hidden=true;w.lastPosition=null;};
  let prior=null;
  const focus=button('专注',()=>{
    if(!prior){
      prior=['left','right'].map(x=>host.classList.contains(x+'-collapsed'));
      if(!$('translation-popup').hidden)$('translation-close').click();
      w.collapse('left',true,false);w.collapse('right',true,false);focus.textContent='退出专注';
    }else{
      w.collapse('left',prior[0],false);w.collapse('right',prior[1],false);prior=null;focus.textContent='专注';
    }
    w.pdf.refresh();
  },'text-button');
  const open=button('证据清单',basket,'text-button');
  const paint=()=>{const count=recalled(basketKey,[]).length;open.textContent='证据清单'+(count?' '+count:'');};
  document.addEventListener('evidence-changed',paint);window.addEventListener('storage',paint);paint();
  const selectPair=button('对照',()=>{
    if(!w.current?.reading_id)throw Error('请先打开一篇有解读的文献。');
    const current={...w.current,title:title(w.current.paper),page:w.pdf.viewer?.currentPageNumber};
    const {d,body}=dialog('选择第二篇论文'),input=el('input'),results=el('div','ux-stack');
    input.type='search';input.placeholder='题名或 DOI';
    let token=0;
    const find=async()=>{
      const seq=++token;
      const q=input.value.trim();
      const res=await post('/search',{query:q,field:/^(?:doi\s*:|10\.|https?:\/\/)/i.test(q)?'auto':'title',limit:30,compact:true});
      if(seq!==token)return;
      results.replaceChildren();
      for(const p of res.results)if(p.reading_id!==current.reading_id){
        results.append(button(title(p.paper),()=>{d.close();compare([current,{...p,title:title(p.paper)}]);},'text-button'));
      }
      if(!results.children.length)results.textContent='没有匹配的第二篇论文。';
    };
    body.append(el('p','ux-muted','当前文献　'+current.title),input,button('查找',find),results);
    input.onkeydown=e=>{if(e.key==='Enter'){e.preventDefault();action(null,find);}};input.focus();return find();
  },'text-button');
  bar.append(focus,back,button('笔记',()=>noteDialog(w.current?.paper_id),'text-button'),open);
  if(!pair)bar.append(selectPair);
  const help=button('操作',()=>{
    const {body}=dialog('阅读操作');
    const shortcuts=el('dl','motion-help');
    for(const [keys,task] of [['S','选择文字。松开鼠标后可复制、翻译、摘录或追查。'],
          ['H','切换到手形工具，按住鼠标左键移动页面。'],
          ['空格 + 拖动','临时移动页面，松开空格后恢复原工具。鼠标中键也可拖动。'],
          ['Z','框住图表放大，松开后自动返回原工具。'],
          ['Ctrl + 滚轮','以鼠标所指位置缩放。触屏可双指捏合。'],
          ['Ctrl + 0','恢复适合宽度。可用 Ctrl 加加号或减号缩放。'],
          ['Ctrl + F','查找 PDF 中的文字。'],
          ['Esc','取消框选或关闭选文菜单。']]){
      shortcuts.append(el('dt','',keys),el('dd','',task));
    }
    body.append(shortcuts,el('small','ux-muted','在 PDF 上使用快捷键。最近阅读在本机保留 8 篇，各自记住上次阅读位置。'));
  },'text-button');
  help.title='快捷键与手势';bar.append(help);
  $('evidence-location').parentNode.lastElementChild.replaceWith(bar);
  const quick=el('div','ux-toolbar');
  const selected=()=>{
    if(!w.current?.reading_id)throw Error('此文件没有可绑定的阅读版本。');
    return {reading_id:w.current.reading_id,title:title(w.current.paper),page:w.selectedPage||w.pdf.viewer?.currentPageNumber,quote:$('translation-original').textContent};
  };
  quick.append(button('加入证据清单',()=>collect([selected()]),'text-button'),
    button('摘录至笔记',()=>noteDialog(w.current?.paper_id,'第 '+selected().page+' 页\n'+selected().quote),'text-button'),
    button('追查选文',()=>go('trace',{question:$('translation-original').textContent}),'text-button'));
  $('translation-popup').querySelector('.translation-tools').after(quick);
  const passage=el('div','passage-tools');passage.setAttribute('role','toolbar');passage.setAttribute('aria-label','选文操作');
  passage.hidden=true;host.append(passage);
  const hide=w.pdf.dismiss=()=>{passage.hidden=true;};
  passage.addEventListener('mousedown',e=>e.preventDefault());
  document.addEventListener('pointerdown',e=>{if(!passage.contains(e.target))hide();},true);
  w.selectPassage=(text,position)=>{
    const token=w.token,r=w.current;
    if(!r||host.hidden)return;
    const choice=(label,callback)=>button(label,()=>{hide();if(token===w.token)return callback();},'passage-action');
    passage.replaceChildren(choice('复制',()=>w.copy(text)),choice('翻译',()=>w.translate(text,position)));
    if(r.reading_id)passage.append(choice('加入证据',()=>collect([{reading_id:r.reading_id,title:title(r.paper),
      page:position.page,quote:text}])));
    if(r.paper_id)passage.append(choice('摘录',()=>noteDialog(r.paper_id,'第 '+position.page+' 页\n'+text)));
    passage.append(choice('追查',()=>go('trace',{question:text})));
    passage.hidden=false;
    const b=passage.getBoundingClientRect();
    passage.style.left=Math.max(6,Math.min(innerWidth-b.width-6,position.x-b.width/2))+'px';
    passage.style.top=Math.max(6,position.y+b.height+12<innerHeight?position.y+7:position.top-b.height-7)+'px';
  };
  if(!pair){
    const recent=el('div','reader-recent'),key='reader-recent-v1',opened=new Map();
    recent.hidden=true;$('pdf-toolbar').before(recent);
    w.updateRecent=()=>{
      const current=w.current;
      if($('paper-lineage'))$('paper-lineage').hidden=!current?.paper_id;
      const entry=current?.reading_id?{id:current.reading_id,paper:current.paper_id,title:title(current.paper)}
        :current?.paper_id&&current.paper?{id:'paper:'+current.paper_id,paper:current.paper_id,title:title(current.paper)}:null;
      const rows=recalled(key,[]).filter(x=>x.id!==entry?.id&&(!entry?.paper||entry.paper!==x.paper));
      if(entry)rows.unshift(entry);rows.length=Math.min(8,rows.length);remember(key,rows);
      // Retain only immutable reading identifiers and display metadata for
      // fast tab switches. PDF bytes and evidence are still loaded afresh.
      if(current?.reading_id)opened.set(current.reading_id,{
        reading_id:current.reading_id,paper_id:current.paper_id,paper:current.paper,pdf_url:current.pdf_url
      });
      for(const id of opened.keys())if(!rows.some(x=>x.id===id))opened.delete(id);
      recent.replaceChildren();recent.hidden=rows.length<2||!entry;
      if(recent.hidden)return;
      recent.append(el('small','ux-muted','最近阅读'));
      for(const x of rows){
        const b=button(x.title,()=>{
          if(x.id.startsWith('paper:'))return w.openPaper(x.paper);
          if(opened.has(x.id))return w.open(opened.get(x.id));
          return w.openID(x.id);
        },'recent-doc');
        b.setAttribute('aria-current',String(x.id===entry.id));b.title=x.title;
        if(x.id===entry.id)b.disabled=true;
        recent.append(b);
      }
      const clear=button('清空',()=>{opened.clear();remember(key,[entry]);recent.hidden=true;w.pdf.refresh();},'text-button');
      clear.title='清空最近阅读，保留每篇的阅读位置';recent.append(clear);
    };
  }
  if(pair){w.collapse('left',true,false);w.collapse('right',true,false);}
  const select=choice('关键词组合',[['all','全部包含'],['any','任一包含']]);
  const field=$('search-field');
  for(const [key,label] of [['content','关键词组合'],['source','全文片段'],['card','知识卡'],['layer','逻辑结构']])field.add(new Option(label,key));
  const more=el('div','ux-field-select');
  const set=button('限定方向',async()=>{
    const {d,body}=dialog('按研究方向查找');
    const data=await readerAPI('/research-contexts');
    const checks=[];
    body.append(el('p','ux-muted','可同时选择多个方向。清空后包含尚未归类的文献。'));
    for(const m of data.directions){
      const row=el('label','ux-check'),cb=el('input');cb.type='checkbox';cb.value=m.id;cb.checked=w.directions.includes(m.id);
      row.style.marginLeft=12*(m.level-1)+'px';row.append(cb,document.createTextNode(m.title+' · '+m.count));checks.push(cb);body.append(row);
    }
    body.prepend(button('使用所选方向',()=>{w.directions=checks.filter(x=>x.checked).map(x=>x.value);d.close();return run();},'button primary'),
                 button('清空方向',()=>{w.directions=[];d.close();return run();}));
  },'text-button');
  const run=()=>{sync();return w.search($('topic-query').value);};
  const sync=()=>{
    select.hidden=!['content','source','card','layer'].includes(field.value);
    set.textContent=w.directions.length?'已选 '+w.directions.length+' 个方向 ×':'限定方向';
  };
  w.directions=[];w.operator=select;w.syncFilters=sync;
  more.append(set,select);$('search-form').append(more);
  select.onchange=()=>action(select,run);field.addEventListener('change',sync);sync();
}
