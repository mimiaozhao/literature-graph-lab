import test from 'node:test';
import assert from 'node:assert/strict';
import {ExpansionAccessPanel} from '../web/reader/expansion_access.js';
import {candidateAssessment,lookupHint} from '../web/reader/expansion_materials.js';

test('separate exact lookups, skipped chapters and reviewable records',()=>{
 const s={phase:'completed',access_selection:{platform_ids:['books'],paper_ids:{one:true}}};
 const p={platform_id:'books',paper_id:'one'};
 assert.equal(candidateAssessment(s,{...p,paper_id:'two'})[0],'本轮未选');
 assert.equal(candidateAssessment(s,p)[0],'未筛选');
 assert.equal(candidateAssessment({...s,phase:'screening'},p),null);
 assert.equal(candidateAssessment(s,{...p,classification:'direct',screening_basis:'isbn'})[0],'题录匹配');
 assert.equal(candidateAssessment(s,{...p,classification:'uncertain',catalog_download_available:true})[0],'待核查');
 assert.equal(lookupHint('ISBN 978-1-003-21865-4'),'ISBN');
 assert.equal(lookupHint('https://etheses.whiterose.ac.uk/id/eprint/13667/'),'机构库记录');
 assert.equal(lookupHint('https://doi.org/10.1201/9781003218654-3'),'DOI');
 assert.equal(lookupHint('查找有关 ISBN 978-1-003-21865-4 的相似图书'),'');
});

class Node {
 constructor(tag='div'){this.tagName=tag;this.children=[];this.attrs={};this.classList={toggle(){}};}
 append(...nodes){this.children.push(...nodes);}replaceChildren(...nodes){this.children=nodes;}
 setAttribute(key,value){this.attrs[key]=value;}removeAttribute(key){delete this.attrs[key];}
 set textContent(value){this.text=String(value);this.children=[];}get textContent(){return (this.text||'')+this.children.map(x=>x.textContent||'').join('');}
}
function nodes(root,tag){return [root,...root.children.flatMap(n=>nodes(n,tag))].filter(n=>!tag||n.tagName===tag);}
test('zero results and interrupted access still allow revising the next search', t=>{
 const {session,root,panel}=setup(t);
 panel.render({...session,platforms:[],phase:'round_review',more_pages_available:false});
 assert.match(root.textContent,/本轮没有可选文献/);
 assert.ok(nodes(root,'button').some(b=>b.textContent==='按我的要求评估并生成新策略'&&!b.disabled));
 assert.ok(nodes(root,'button').find(b=>b.textContent==='原范围再检索一轮').disabled);
 panel.render({...session,platforms:[],phase:'waiting_sources'});
 assert.match(root.textContent,/原位置重试/);
 assert.equal(nodes(root,'button').length,0);
});
function setup(t){
 const old={document:globalThis.document,fetch:globalThis.fetch,setTimeout:globalThis.setTimeout,clearTimeout:globalThis.clearTimeout};
 globalThis.document={createElement:tag=>new Node(tag),getElementById:()=>new Node()};globalThis.setTimeout=()=>0;globalThis.clearTimeout=()=>{};t.after(()=>Object.assign(globalThis,old));
 const session={id:'fixture',revision:1,phase:'access_review',access_policy:{version:1},round:1,access_snapshot:'fixed',counts:{success:0},target_count:10,remaining:10,
  platforms:[{id:'wiley',name:'Wiley',url:'https://onlinelibrary.wiley.com/',total:64,this_round:64,accepted:0,unscreened:64,existing:2,doi_inferred:64}],platform_openings:[],more_pages_available:true};
 const workspace={session,render(){},history:async()=>{},startPrompt:{ask:async()=>true}},root=new Node(),panel=new ExpansionAccessPanel(root,workspace);return {session,workspace,root,panel};
}
test('platform table counts full candidate inventory and waits for an explicit choice',async t=>{
 const {session,root,panel}=setup(t),calls=[];globalThis.fetch=async(url,options)=>{calls.push([url,JSON.parse(options.body)]);return {ok:true,json:async()=>({...session,phase:'discovering'})};};
 panel.render(session);assert.equal(calls.length,0);assert.match(root.textContent,/全部候选/);assert.match(root.textContent,/64/);
 const choice=nodes(root,'input')[0];choice.checked=true;choice.onchange();
 await nodes(root,'button').find(b=>b.textContent==='在所选范围内自动筛选').onclick();
 assert.equal(calls.length,1);assert.ok(calls[0][0].endsWith('/platforms/select'));assert.deepEqual(calls[0][1].platform_ids,['wiley']);
});
test('the direct action includes every selected paper across pages without screening',async t=>{
 const {session,root,panel}=setup(t),calls=[];
 session.platforms[0].paper_ids=Array.from({length:120},(_,i)=>'p'+i);
 globalThis.fetch=async(url,opts)=>{calls.push(JSON.parse(opts.body));return {ok:true,json:async()=>({...session,phase:'downloading'})};};
 panel.render(session);
 nodes(root,'button').find(b=>b.textContent==='全选平台').onclick();
 await nodes(root,'button').find(b=>b.textContent==='下载并解读已选 120 篇').onclick();
 assert.equal(calls.length,1);assert.equal(calls[0].manual,true);assert.equal(new Set(calls[0].paper_ids).size,120);
});
test('round evaluation sends the user requirements without starting discovery',async t=>{
 const {session,root,panel}=setup(t),calls=[];session.phase='round_review';
 globalThis.fetch=async(url,options)=>{calls.push([url,JSON.parse(options.body)]);return {ok:true,json:async()=>({...session,phase:'round_planning'})};};
 panel.render(session);const text=nodes(root,'textarea')[0];text.value='保留原条件，只扩大同义词';text.oninput();
 await nodes(root,'button').find(b=>b.textContent==='按我的要求评估并生成新策略').onclick();
 assert.equal(calls.length,1);assert.ok(calls[0][0].endsWith('/next-round'));assert.equal(calls[0][1].action,'revise_scope');assert.equal(calls[0][1].requirements,text.value);
});
test('bulk selection spans pages and submits only the confirmed paper subset',async t=>{
 const {session,root,panel}=setup(t),calls=[];
 session.platforms[0].paper_ids=['first','second','off-page'];
 globalThis.fetch=async(url,opts)=>{calls.push(JSON.parse(opts.body));return {ok:true,json:async()=>({...session,phase:'discovering'})};};
 panel.render(session);
 const button=label=>nodes(root,'button').find(b=>b.textContent===label);
 button('全选平台').onclick();button('全不选所选平台文献').onclick();
 const submit=button('在所选范围内自动筛选');assert.equal(submit.disabled,true);
 const row=id=>nodes(panel.paperChoice({paper_id:id,title:id}),'input')[0];
 const one=row('first');one.checked=true;one.onchange();assert.equal(submit.disabled,false);
 button('全选所选平台文献').onclick();const two=row('second');two.checked=false;two.onchange();
 button('全不选平台').onclick();assert.equal(submit.disabled,true);button('全选平台').onclick();
 assert.equal(calls.length,0);await submit.onclick();
 assert.deepEqual(calls[0].paper_ids,['first','off-page']);
});
test('polling preserves unsaved platform choices and round requirements',t=>{
 const {session,root,panel}=setup(t);panel.render(session);const checkbox=nodes(root,'input')[0];checkbox.checked=true;checkbox.onchange();
 const field=nodes(root,'textarea')[0];field.value='用户尚未提交的要求';field.oninput();
 panel.render(structuredClone(session));assert.equal(nodes(root,'input')[0],checkbox);assert.equal(nodes(root,'textarea')[0].value,field.value);
 panel.render({...session,id:'different-task'});assert.equal(nodes(root,'textarea')[0].value,'');assert.equal(nodes(root,'input')[0].checked,false);
});
test('a late response never switches the user back to a previous task',async t=>{
 const {session,workspace,panel}=setup(t);let resolve;globalThis.fetch=()=>new Promise(r=>{resolve=r;});
 const pending=panel.apply('next-round',{expected_revision:1},session.id);workspace.session={...session,id:'new'};workspace.loadEpoch++;
 resolve({ok:true,json:async()=>session});await pending;assert.equal(workspace.session.id,'new');
});

test('the page checkbox changes the visible candidates only, across refreshes',t=>{
 const {session,root,panel}=setup(t);session.platforms[0].paper_ids=['first','second','other-page'];
 panel.render(session);nodes(root,'button').find(b=>b.textContent==='全选平台').onclick();
 const item=id=>nodes(panel.paperChoice({paper_id:id,title:id}),'input')[0];
 const first=item('first'),second=item('second'),toggle=nodes(panel.pageControls(),'input')[0];
 assert.equal(toggle.checked,true);first.checked=false;first.onchange();assert.equal(toggle.indeterminate,true);
 toggle.checked=false;toggle.onchange();assert.equal(second.checked,false);assert.equal(toggle.indeterminate,false);
 panel.paperChecks.clear();assert.equal(item('other-page').checked,true);
});

test('an unconfigured institution links to settings and refreshes without losing choices',t=>{
 const {session,workspace,root,panel}=setup(t);
 session.platforms[0].login_kind='institution_config_required';
 let target;
 workspace.onSettings=value=>{target=value;};
 panel.render(session);
 const checkbox=nodes(root,'input')[0];checkbox.checked=true;checkbox.onchange();
 nodes(root,'button').find(b=>b.textContent==='设置学校与机构登录 ↗').onclick();
 assert.equal(target,'institution');
 session.platforms[0].login_kind='institution';session.platforms[0].institution_name='示例大学';
 panel.render(session);
 assert.match(root.textContent,/示例大学/);
 assert.equal(nodes(root,'input')[0].checked,true);
});

test('recheck strictly targets current failures and preserves next-round text',async t=>{
 const {session,root,panel,workspace}=setup(t),calls=[];
 workspace.startPrompt.ask=async()=>{throw Error('unexpected browser start');};
 Object.assign(session,{phase:'round_review',round:2,execution_status:'waiting_user',
   results:[{status:'success'},{status:'failed',retryable_in_session:false},
     ...Array.from({length:5},(_,i)=>({status:'failed',retryable_in_session:true,paper_id:'p'+i,job_id:'j'+i}))]});
 globalThis.fetch=async(url,opts)=>{calls.push([url,JSON.parse(opts.body)]);return {ok:true,json:async()=>({...session,phase:'downloading'})};};
 panel.render(session);
 const field=nodes(root,'textarea')[0];field.value='保留原范围';field.oninput();
 const button=nodes(root,'button').find(b=>b.textContent==='复查失败项（5）');
 assert.ok(button);assert.equal(calls.length,0);
 await Promise.all([button.onclick(),button.onclick()]);
 assert.equal(calls.length,1);
 assert.ok(calls[0][0].endsWith('/expansions/fixture/recheck-failed'));
 assert.deepEqual(Object.keys(calls[0][1]).sort(),['expected_revision','expected_round','request_id']);
 assert.equal(calls[0][1].expected_round,2);
 panel.render(workspace.session);
 assert.doesNotMatch(root.textContent,/复查失败项/);
 panel.render({...session,remaining:3});
 assert.match(root.textContent,/复查失败项（3）/);
 assert.equal(nodes(root,'textarea')[0].value,'保留原范围');
});
