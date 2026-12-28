import {readerAPI,api} from './api.js';
import {action,el,enc,notice,recalled,remember} from './ui.js';
import {box,button,choice,dialog,go,post,uid} from './research_tools.js?v=20261218';

const url='/citation-map', fmt=v=>Number.isFinite(v)?v.toLocaleString('zh-CN'):'—';
const btn=(label,f,kind='button secondary')=>button(label,f,kind);
const origins={openalex:'OpenAlex',semantic_scholar:'Semantic Scholar',crossref:'Crossref',reference:'本地参考文献',local_pdf:'原文',graph:'已有图谱'};
const named=p=>[p.year||'年份待补',p.author||''].filter(Boolean).join('  ');
const input=(hint,type='search')=>{const n=el('input');n.type=type;n.placeholder=hint;n.setAttribute('aria-label',hint);return n;};
const access=p=>p.reading_id?'已解读':p.available?'有正文':p.stub?'待补题录':'未下载';
const make=(tag,attr)=>{
 const node=document.createElementNS('http://www.w3.org/2000/svg',tag);
 for(const [k,v] of Object.entries(attr))node.setAttribute(k,v);
 return node;
};
export function ranking(mode){
 return (a,b)=>{
  const value=p=>mode==='source'?Number(!!p.reference_verified):mode==='early'?(p.year?-p.year:-Infinity):mode==='late'?(p.year||-Infinity):
    mode==='journal'?(p.jif??-Infinity):mode==='local'?p.linked_by:(p.citations??-Infinity);
  return value(b)-value(a)||(b.citations??-1)-(a.citations??-1)||b.linked_by-a.linked_by||a.round-b.round||a.id.localeCompare(b.id);
 };
}
export function pathOf(node,lookup){
 const path=[],seen=new Set(),via=node?.via;
 while(node&&!seen.has(node.id)){seen.add(node.id);path.unshift(node);node=lookup.get((node.routes?.[via]||node.parents)[0]);}
 return path;
}

function featureGraph(state,lookup,sort,focusId,select){
 const columns=new Map(),focus=lookup.get(focusId),emphasized=new Set(pathOf(focus,lookup).map(p=>p.id));
 const shown=new Map();
 for(const p of state.papers){
   if(!columns.has(p.round))columns.set(p.round,[]);
   columns.get(p.round).push(p);
 }
 const count=state.max_round>8?1:3;
 function include(p){
   for(const x of pathOf(p,lookup))shown.set(x.id,x);
 }
 for(const docs of columns.values())for(const p of docs.sort(ranking(sort)).slice(0,count))include(p);
 if(focus)include(focus);
 const nodeW=178,step=216,dy=62,positions=new Map();
 const byRound=[...columns].map(([n,docs])=>[n,docs.filter(p=>shown.has(p.id))]);
 const max=Math.max(1,...byRound.map(([,docs])=>docs.length));
 const h=max*dy+36,w=state.max_round*step+nodeW+12;
 const board=el('div','ln-board');
 board.style.width=w+'px';board.style.height=h+'px';
 const svg=make('svg',{width:w,height:h,'aria-hidden':'true'});board.append(svg);
 for(const [n,docs] of byRound){
   const left=6+n*step;
   const header=el('span','ln-column',n?'第 '+n+' 轮 · '+columns.get(n).length+' 篇':'起点');
   header.style.left=left+'px';board.append(header);
   for(const [i,p] of docs.entries()){
     const top=30+(i+(max-docs.length)/2)*dy;
     positions.set(p.id,{left,top});
     const b=btn('',()=>select(p),'ln-card');b.style.left=left+'px';b.style.top=top+'px';
     b.setAttribute('aria-label','查看节点 '+p.title);b.title=p.title;
     b.classList.toggle('on-path',emphasized.has(p.id));b.setAttribute('aria-pressed',String(p.id===focusId));
     const value=sort==='journal'?'JIF '+fmt(p.jif):sort==='local'?'图内 '+fmt(p.linked_by):'被引 '+fmt(p.citations);
     b.append(el('strong','',(p.year||'待补')+'  '+(p.author||p.venue||'作者待补')),el('small','',value+' · '+p.title));
     board.append(b);
   }
 }
 for(const p of shown.values()){
   const b=positions.get(p.id);
   for(const id of p.parents){
     const a=positions.get(id);if(!a||a.left>=b.left)continue;
     const hot=emphasized.has(p.id)&&emphasized.has(id);
     const x=a.left+nodeW,y=a.top+25,X=b.left,Y=b.top+25,m=(x+X)/2;
     const path=make('path',{d:'M'+x+' '+y+' C '+m+' '+y+', '+m+' '+Y+', '+X+' '+Y,
       fill:'none',stroke:hot?'#b46520':'#9dbdb5','stroke-width':hot?2.5:1.4});
     if(p.via==='citations')path.setAttribute('stroke-dasharray','4 3');
     svg.append(path);
   }
 }
 return board;
}

export function citationDialog(initial,reading,navigate){
 const {body,d}=dialog('引文追溯');d.classList.add('lineage-dialog');
 const top=el('div','ln-tools'),list=el('div','ln-search-list'),message=el('p','ln-message'),view=el('section','ln-stage');
 const query=input('用题名或 DOI 选择起点'),direction=choice('追溯方向',[['references','追溯参考文献'],['citations','查看后续引用'],['both','前后双向关联']]);
 const depth=choice('追溯层数',[['1','一轮'],['2','两轮'],['3','三轮'],['5','五轮'],['0','所有可达轮次']],'0');
 const previous=btn('返回上个起点',async()=>{const prior=stack.pop();if(prior){direction.value=prior.direction;depth.value=String(prior.depth);await load(prior.seed,false,prior);}});
 let state,seed='',stack=[],ticket=0,searchId=0,selected=new Set(),focusId,round=0,all=[],lookup=new Map(),pollTimer,searchTimer,selectedOnly=false;
 let pending=false,graph=false,requestKey=uid(),loader=null;
 const bodyRow=el('div','ln-body'),left=el('div','ln-main'),inspect=el('aside','ln-side');
 const heading=el('div','ln-root'),diagram=el('div','ln-diagram'),filters=el('div','ln-tools ln-filter');
 const graphSwitch=btn('看关系图',()=>{graph=!graph;draw();},'button secondary'),graphNote=el('p','ln-message');
 const rows=el('div','ln-list'),buttons=el('div','ln-tools ln-batch'),counter=el('span','ux-muted');
 const sort=choice('节点排序',[['source','原文定位优先'],['cited','论文被引数'],['local','图内被引数'],['journal','期刊影响因子'],['early','年份从早到晚'],['late','年份从晚到早']]);
 const proof=el('input'),proofLabel=el('label','ln-proof');proof.type='checkbox';proofLabel.append(proof,'仅已定位');
 const find=input('过滤题名或期刊'),since=input('起始年','number'),until=input('截止年','number');
 const jif=input('最低 JIF','number');jif.min='0';jif.step='0.1';
 const downloadSelected=btn('下载所选',()=>submit([...selected]),'button primary'),downloadAll=btn('下载全部关联文献',()=>submit(all.filter(p=>!p.available).map(p=>p.id)));
 const grow=btn('联网补查引文',()=>fetchMore()),progress=el('div','ln-progress');
 const pickAll=btn('全选筛选结果',()=>{for(const p of visible())if(!p.available)selected.add(p.id);drawRows();},'text-button');
 const toggle=btn('只看已选',()=>{selectedOnly=!selectedOnly;drawRows();},'text-button');
 previous.hidden=true;message.setAttribute('role','status');list.hidden=true;
 top.append(previous,query,btn('查找起点',search),direction,depth,grow);
 body.append(top,list,message,progress,view);
 filters.append(sort,find,since,until,jif,proofLabel,btn('重置',()=>{[find,since,until,jif].forEach(n=>n.value='');proof.checked=false;round=0;selectedOnly=false;draw();},'text-button'));
 buttons.append(counter,pickAll,toggle,btn('清空',()=>{selected.clear();selectedOnly=false;drawRows();},'text-button'),downloadSelected,downloadAll);
 left.append(filters,buttons,rows);bodyRow.append(left,inspect);view.append(heading,graphNote,diagram,bodyRow);
 view.hidden=true;grow.disabled=true;
 const help=box('指标说明与期刊影响因子');
 help.append(el('p','','轮次按最短引用路径计算。第一轮是直接关联，第二轮经一篇中间论文，年份范围按实际出版年统计。多个路径只计一篇。图内被引数只计算当前可达范围内的直接引用。'));
 help.append(el('p','','论文被引数依次取 OpenAlex、Semantic Scholar 或 Crossref 的可用记录，不合计。JIF 属于期刊，按期刊全名或 ISSN 匹配最近一次导入的年份，未匹配时留空。'));
 help.append(el('p','','“所有可达轮次”会遍历当前已知的引用关系。联网补查只查题录，每批最多新增 250 个节点、发出 32 次请求。向前查至 20 轮，后续引用查至 10 轮。未完成的分支可以继续，或选中末端论文作为新起点。'));
 const upload=input('本地期刊指标表','file');upload.accept='.csv,.tsv,.txt';
 const review=el('p','ux-muted');
 help.append(el('p','','导入本地 CSV 或制表符分隔文件，首行可用“期刊名称,ISSN,年份,影响因子”。期刊名称与 ISSN 至少填一项。使用你有权使用的指标数据。'),upload,review);
 upload.onchange=()=>action(upload,async()=>{
   const file=upload.files[0];if(!file)return;
   if(file.size>6e6)throw Error('表格较大，请分开整理为不超过 6 MB 的文件。');
   const text=await file.text(),v=await post(url+'/factors',{text});
   const examples=v.sample.map(x=>(x.journal||x.issn)+' '+x.year+' '+x.value).join('\n');
   review.textContent='识别到 '+v.count+' 行';
   if(!confirm('已识别 '+v.count+' 行，将替换本机的期刊指标表。\n'+examples+'\n确认导入？'))return;
   await post(url+'/factors',{text,save:true});review.textContent='已导入 '+v.count+' 行。';
   if(seed)await load(seed,true,{round,focusId,selected});
 });
 body.append(help);
 const saved=recalled('last-citation-seed');
 if(initial&&initial!==saved?.id)load(initial);else if(saved?.id){direction.value=saved.direction||'references';depth.value=String(saved.depth??0);load(saved.id);}
 else action(null,search);
 function resetSearch(){clearTimeout(searchTimer);searchId++;list.hidden=true;}
 async function search(){
   const n=++searchId;const q=query.value.trim();
   const r=await readerAPI(url+'/search?'+new URLSearchParams({q}));
   if(!d.open||n!==searchId)return;
   list.replaceChildren();list.hidden=false;
   for(const item of r.items){
     const b=btn('',()=>{resetSearch();return start(item.id);},'ln-hit');
     b.append(el('span','',item.title||item.id),el('small','ux-muted',[item.year,item.doi,item.ready?'已解读':''].filter(Boolean).join('　')));
     list.append(b);
   }
   if(!r.items.length)list.append(el('p','ux-muted','没有找到题录。可换 DOI 或先在文献库导入。'));
 }
 query.oninput=()=>{clearTimeout(searchTimer);searchId++;searchTimer=setTimeout(()=>action(null,search),200);};
 query.onkeydown=e=>{if(e.key==='Enter'){e.preventDefault();clearTimeout(searchTimer);action(null,search);}if(e.key==='Escape'&&!list.hidden){e.preventDefault();resetSearch();}};
 d.addEventListener('close',()=>{ticket++;resetSearch();clearTimeout(pollTimer);loader?.abort();});
 function start(id){
   if(seed&&id!==seed&&state)stack.push({seed,depth:state.depth,direction:state.direction,round,focusId,selected:new Set(selected)});
   return load(id);
 }
 direction.onchange=()=>{selectedOnly=false;if(seed)load(seed,false,{round:0,focusId:seed,selected});};
 depth.onchange=()=>{if(seed)load(seed,false,{round,focusId,selected});};
 async function load(id,refresh=false,prior=null){
   const current=++ticket;clearTimeout(pollTimer);resetSearch();loader?.abort();
   loader=new AbortController();seed=id;view.hidden=true;grow.disabled=true;progress.replaceChildren();
   message.textContent='正在整理已有引用关系…';
   try{
     const v=await readerAPI(url+'?'+new URLSearchParams({seed:id,direction:direction.value,depth:depth.value,refresh}),{signal:loader.signal});
     if(current!==ticket||!d.open)return;
     state=v;seed=v.seed;lookup=new Map(v.papers.map(p=>[p.id,p]));all=v.papers.filter(p=>p.round);
     remember('last-citation-seed',{id:seed,direction:v.direction,depth:v.depth});
     selected=new Set([...(prior?.selected||[])].filter(k=>lookup.get(k)?.round&&!lookup.get(k).available));
     round=prior?.round<=v.max_round?prior.round:0;focusId=lookup.has(prior?.focusId)?prior.focusId:seed;
     if(!prior){[query,find,since,until,jif].forEach(n=>n.value='');selectedOnly=false;}
     jif.hidden=!v.factor_count;
     proofLabel.hidden=!all.some(p=>p.reference_verified);
     if(!prior||proofLabel.hidden)proof.checked=false;
     if(!refresh)grow.textContent='联网补查引文';
     previous.hidden=!stack.length;view.hidden=false;grow.disabled=false;
     const offline=v.further?'还有更深的本地关系，可增加轮次。':'已到当前索引能找到的边界。';
     message.textContent=({references:'向前追溯参考文献。',citations:'追踪后续引用。',both:'合并参考文献与后续引用，重复论文只计一次。'})[v.direction]+offline+' 查询结果受来源覆盖范围限制。';
     if(!v.factor_count)message.textContent+=' JIF 未导入。';
     draw();
   }catch(error){if(current===ticket){message.textContent='引文读取失败。'+error.message;view.hidden=true;}}
 }
 async function fetchMore(){
   if(!state||!seed)return;
   const req={seed,direction:state.direction,depth:state.depth},version=ticket;
   progress.replaceChildren(el('span','','正在查询公开引文题录，已有选择会保留。'));
   const was=await post(url+'/grow',req);if(version!==ticket||!d.open)return;
   grow.disabled=true;
   const poll=async()=>{
     if(version!==ticket||!d.open)return;
     let t;
     try{t=await readerAPI(url+'/tasks/'+enc(was.id));}catch(e){
       if(version===ticket&&d.open)progress.replaceChildren(el('span','',e.message),btn('重查进度',poll));
       return;
     }
     if(version!==ticket||!d.open)return;
     if(['queued','running','pausing'].includes(t.status)){
       progress.replaceChildren(el('span','',t.message||'在线补查中…'),btn('暂停补查',()=>api('/jobs/'+enc(t.id)+'/pause',{method:'POST'}),'text-button'));
       pollTimer=setTimeout(()=>action(null,poll),1600);return;
     }
     await load(req.seed,true,{round,focusId,selected});
     if(!d.open||seed!==req.seed)return;
     const note=t.status==='completed'?'已完成本次查询。':t.status==='paused'?'已暂停。':'部分来源或分支尚未完成。';
     const cautions=(t.warnings||[]).map(w=>String(w));
     const reason=t.error?' '+t.error:cautions.some(w=>/unlinked|missing|incomplete/.test(w))?
       ' 部分条目缺少可核对的题录，未强行连接。':cautions.length?' 部分平台暂时不可用，已保留取得的关系。':'';
     progress.replaceChildren(el('span','',note+' 新增节点 '+t.added+'，未完成分支 '+t.remaining+'。'+(t.metadata?' 待补题录 '+t.metadata+' 篇。':'')+reason));
     if(cautions.length){const log=box('数据源记录');for(const detail of new Set(cautions))log.append(el('div','ux-muted',detail));progress.append(log);}
     grow.textContent=['partial','paused'].includes(t.status)?'继续联网补查':'联网补查引文';
   };
   await poll();
 }
 grow.onclick=()=>action(null,async()=>{
   if(grow.disabled)return;
   grow.disabled=true;
   try{await fetchMore();}catch(e){grow.disabled=false;progress.replaceChildren(el('span','',e.message));throw e;}
 });
 function visible(){
   const q=find.value.trim().toLowerCase(),low=Number(since.value),high=Number(until.value);
   return all.filter(p=>(!selectedOnly||selected.has(p.id))&&(!round||p.round===round)&&(!proof.checked||p.reference_verified)&&
     (!q||[p.title,p.doi,p.venue,p.author].join(' ').toLowerCase().includes(q))&&
     (!low||p.year&&p.year>=low)&&(!high||p.year&&p.year<=high)&&
     (jif.hidden||!jif.value||Number.isFinite(p.jif)&&p.jif>=Number(jif.value))).sort(ranking(sort.value));
 }
 function draw(){
   const p=lookup.get(seed);
   const info=el('div','ln-head');info.append(el('small','ux-muted','起点　'+named(p)),el('h3','',p.title));
   graphSwitch.textContent=graph?'看轮次':'看关系图';graphSwitch.hidden=!state.max_round;
   heading.replaceChildren(info,el('span','ln-count',all.length+' 篇　'+state.max_round+' 轮'),graphSwitch);
   graphNote.hidden=!graph;
   graphNote.textContent='按当前排序显示每轮前 '+(state.max_round>8?'1':'3')+' 篇及连接路径。实线向前追溯，虚线追踪后续引用。完整结果见下表。';
   diagram.classList.toggle('ln-connected',graph);
   const groups=new Map();
   for(const x of all){if(!groups.has(x.round))groups.set(x.round,[]);groups.get(x.round).push(x);}
   const held=diagram.scrollLeft,topOffset=diagram.scrollTop;
   diagram.replaceChildren();
   if(graph){
     diagram.append(featureGraph(state,lookup,sort.value,focusId,p=>{focusId=p.id;draw();}));
     diagram.scrollLeft=held;diagram.scrollTop=topOffset;
     drawRows();inspectPaper(lookup.get(focusId),true);return;
   }
   const home=btn('全部轮次',()=>{round=0;draw();},'ln-round ln-home');home.setAttribute('aria-pressed',String(!round));
   diagram.append(home);
   for(const [num,docs] of groups){
     docs.sort(ranking(sort.value));
     const col=el('div','ln-round'),years=docs.map(r=>r.year).filter(Boolean);
     const title=btn('',()=>{round=round===num?0:num;draw();},'ln-round-title');
     col.setAttribute('aria-pressed',String(round===num));title.setAttribute('aria-pressed',String(round===num));
     title.append(el('strong','','第 '+num+' 轮'),el('span','',docs.length+' 篇'));
     col.append(title,el('small','ux-muted',years.length?Math.min(...years)+' – '+Math.max(...years)+(years.length===docs.length?'':'，部分待补'):'年份待补'));
     const dots=el('div','ln-dots');
     for(const r of docs.slice(0,4)){
       const dot=btn('',()=>{round=num;focusId=r.id;draw();},'ln-dot');
       dot.setAttribute('aria-label','第 '+num+' 轮 · '+r.title);dot.title=r.title;
       const weight=sort.value==='journal'?r.jif:sort.value==='local'?r.linked_by:r.citations;
       dot.style.setProperty('--d',Math.min(34,12+6*Math.log10(1+(weight||0)))+'px');
       dot.classList.toggle('ln-active',r.id===focusId);
       dots.append(dot);
     }
     const first=docs[0],metric=sort.value==='journal'?'JIF '+fmt(first.jif):sort.value==='local'?'图内 '+fmt(first.linked_by):fmt(first.citations)+' 引';
     const rankLabel=el('small','ln-first',(first.author||first.title)+' · '+metric);
     rankLabel.title=docs[0].title;col.append(dots,rankLabel);diagram.append(col);
   }
   diagram.scrollLeft=held;drawRows();inspectPaper(lookup.get(focusId),true);
 }
 function sync(){
   const hits=visible();counter.textContent='匹配 '+hits.length+' 篇　已选 '+selected.size;
   toggle.textContent=selectedOnly?'退出已选':'只看已选';
   downloadSelected.disabled=!selected.size||pending;
   downloadAll.disabled=pending||!all.some(p=>!p.available);
   pickAll.disabled=!hits.some(p=>!p.available);
   const pick=inspect.querySelector('.ln-pick');
   if(pick)pick.textContent=selected.has(focusId)?'移出所选':'选入下载';
   for(const cb of rows.querySelectorAll('input[type=checkbox]'))cb.checked=selected.has(cb.value);
 }
 function drawRows(){
   const hits=visible();rows.replaceChildren();
   const header=el('div','ln-item ln-labels');
   for(const label of ['','文献与期刊','被引','图内','JIF'])header.append(el('span','',label));
   rows.append(header);
   let cursor=0;
   const next=btn('再看 50 篇',()=>append(),'text-button');
   function append(){
     next.remove();
     for(const p of hits.slice(cursor,cursor+50)){
       const line=el('article','ln-item');line.dataset.pid=p.id;
       line.classList.toggle('ln-current',p.id===focusId);
       const cb=el('input');cb.type='checkbox';cb.value=p.id;cb.disabled=!!p.available;cb.checked=selected.has(p.id);
       cb.setAttribute('aria-label',(cb.disabled?'本地已有 ':'勾选 ')+p.title);
       cb.onchange=()=>{cb.checked?selected.add(p.id):selected.delete(p.id);if(selectedOnly)drawRows();else sync();};
       const b=btn('',()=>inspectPaper(p),'ln-paper');
       const way=state.direction==='both'?(p.via==='citations'?'后续':'参考'):'';
       b.append(el('span','',p.title),el('small','ux-muted',[way+'第 '+p.round+' 轮',p.year,p.venue,access(p),p.reference_verified?'已定位原文':''].filter(Boolean).join(' · ')));
       line.append(cb,b,el('span','ln-cited',fmt(p.citations)),el('span','ln-local',fmt(p.linked_by)),el('span','ln-jif',fmt(p.jif)));rows.append(line);
     }
     cursor+=50;if(cursor<hits.length)rows.append(next);
   }
   append();sync();
   if(!hits.length)rows.append(el('p','ux-muted',all.length?'当前没有符合条件的文献。':'暂无可达的引文。可联网补查或切换追溯方向。'));
 }
 function inspectPaper(p,fromDraw=false){
   focusId=p.id;inspect.replaceChildren();
   if(graph&&!fromDraw){draw();return;}
   for(const dot of diagram.querySelectorAll('.ln-dot'))dot.classList.toggle('ln-active',dot.title===p.title);
   for(const node of rows.querySelectorAll('.ln-item[data-pid]'))node.classList.toggle('ln-current',node.dataset.pid===focusId);
   const path=pathOf(p,lookup);
   inspect.append(el('small','ux-muted',p.round?'选中节点 · 第 '+p.round+' 轮':'起点论文'),el('h3','',p.title),el('p','ux-muted',[named(p),p.venue,p.doi].filter(Boolean).join(' · ')));
   const actions=el('div','ln-tools');inspect.append(actions);
   if(p.id!==seed)actions.append(btn('以此篇为起点',()=>start(p.id),'button primary'));
   if(p.round&&!p.available)actions.append(btn(selected.has(p.id)?'移出所选':'选入下载',()=>{
     selected.has(p.id)?selected.delete(p.id):selected.add(p.id);if(selectedOnly)drawRows();else sync();
   },'button secondary ln-pick'));
   if(p.reading_id||p.available)actions.append(btn('阅读原文',()=>{d.close();return p.reading_id?reading.openID(p.reading_id):reading.openPaper(p.id);}));
   if(p.doi){const doi=el('a','text-button','出版商 ↗');doi.href='https://doi.org/'+encodeURI(p.doi);doi.target='_blank';doi.rel='noopener noreferrer';actions.append(doi);}
   actions.append(btn('深度追查',()=>{d.close();go('trace',{question:'围绕《'+p.title+'》，哪些早期工作提供了直接依据？后续有哪些修正与验证？'});},'text-button'));
   const evidence=el('dl','ln-metrics');
   for(const [label,value] of [['论文被引',fmt(p.citations)],['图内被引',fmt(p.linked_by)],['期刊 JIF',fmt(p.jif)]]){const b=el('div');b.append(el('dt','',label),el('dd','',value));evidence.append(b);}
   inspect.append(evidence,el('small','ux-muted',[(origins[p.metric_source]||'被引数据未收录'),p.metric_date?.slice(0,10),p.jif_year?'JIF '+p.jif_year+' 年（本机表）':'无期刊指标'].filter(Boolean).join(' · ')));
   if(p.round){
     if(!p.reference_verified)inspect.append(el('p','ux-muted','本段关系来自图谱或外部平台，未在本地参考文献中定位。请核对题名和引用内容。'));
     inspect.append(el('h4','','最短引文路径'));
     const chain=el('div','ln-path');
     for(const [i,x] of path.entries()){
       if(i)chain.append(el('small','ux-muted',(p.via||direction.value)==='references'?'↓ 引用了':'↓ 被引用于'));
       chain.append(btn((x.year||'—')+'  '+x.title,()=>inspectPaper(x),'ln-path-step'));
     }
     inspect.append(chain);
     if(p.parents.length>1){
       const other=box('另有 '+(p.parents.length-1)+' 条直接连接');
       for(const id of p.parents.slice(1))other.append(btn(lookup.get(id).title,()=>inspectPaper(lookup.get(id)),'text-button'));inspect.append(other);
     }
     for(const x of p.source){
       const code=origins[x.source]||x.source;
       if(x.reading_id&&x.page){
         inspect.append(btn(code+' · 第 '+x.page+' 页 ↗',()=>{d.close();return reading.openID(x.reading_id,{page:x.page});},'text-button'));
         if(x.reference)inspect.append(el('p','ln-cite',x.reference));
       }
       else inspect.append(el('div','ux-muted','关系来源　'+code));
     }
   }else if(state.unmatched)inspect.append(el('p','ux-muted','原文另有 '+state.unmatched+' 条参考条目未能唯一匹配到本地题录。'));
   if(innerWidth<850&&p.round)inspect.scrollIntoView({block:'nearest'});
 }
 async function submit(ids){
   if(!ids.length||pending)return;
   const data=state,unique=[...new Set(ids)];
   const everything=ids.length===all.filter(p=>!p.available).length;
   const reason=everything?'当前已查到的 '+state.max_round+' 轮':'本次勾选的文献';
   const warning=everything&&visible().filter(p=>!p.available).length<unique.length?'\n此操作包含未在当前筛选中显示的关联文献。':'';
   if(!confirm('将“'+reason+'”中的 '+unique.length+' 篇交给文献扩充，按每批最多 10 篇下载。\n跳过已有正文，不会自动解读，也不会补入未选论文。'+warning+'\n确认下载？'))return;
   pending=true;sync();
   const fingerprint=JSON.stringify([data.snapshot,unique.slice().sort()]),key='lineage-submit-v1';
   const old=recalled(key);requestKey=old?.fingerprint===fingerprint?old.requestKey:uid();
   remember(key,{fingerprint,requestKey});
   try{
     const result=await post(url+'/download',{seed:data.seed,depth:data.depth,direction:data.direction,snapshot:data.snapshot,paper_ids:unique,request_id:requestKey});
     remember(key,null);notice('已交给文献扩充，共 '+result.count+' 篇。');
     if(d.open&&state===data){d.close();navigate('expansion',{push:true,taskID:result.id});}
   }finally{pending=false;sync();}
 }
 sort.onchange=draw;find.oninput=since.oninput=until.oninput=jif.oninput=drawRows;
 proof.onchange=drawRows;
}
