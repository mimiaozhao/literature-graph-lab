'use strict';
const test=require('node:test');
const assert=require('node:assert/strict');
const path=require('node:path'),os=require('node:os'),fs=require('node:fs');
const {BrowserWorker,challengeEvidence}=require('../litgraph/browser_worker.cjs');
const article='https://www.sciencedirect.com/science/article/pii/S0925838817335569';
const paper={title:'Illustrative article',doi:'10.1016/fixture.01',urls:{landing:article}};
const challenge={title:'ScienceDirect',h1:'Are you a robot?',text:'Please confirm you are a human by completing the captcha challenge below.\n陷入循环？请进行故障排除。\nReference number: private-value\nIP Address: 192.0.2.88',links:[]};
const pdf='https://pdf.sciencedirectassets.com/1-s2.0-S0925838817335569/main.pdf?signature=private-value';

function fixture(t,{intermediate=false}={}){
  const dir=fs.mkdtempSync(path.join(os.tmpdir(),'litgraph-sd-gate-'));
  t.after(()=>fs.rmSync(dir,{recursive:true,force:true}));
  const worker=new BrowserWorker();worker.state='connected';
  const request={paper,output_path:path.join(dir,'chapter.pdf'),timeout_seconds:2.8};
  const calls=[],tabs=[{type:'page',targetId:'article',title:paper.title,url:article}];
  const ready={title:paper.title,h1:paper.title,text:'Full text access',links:[{href:article+'/pdfft?token=private-value'}]};
  const state={solved:false,fetches:0,reads:0};
  worker.send=async(method,params)=>{
    calls.push(method);
    if(method==='Target.getTargets')return {targetInfos:structuredClone(tabs)};
    if(method==='Target.attachToTarget')return {sessionId:params.targetId};
    if(method==='Target.detachFromTarget')return {};
    if(method==='Target.createTarget'){
      assert.equal(params.background,true);
      tabs.push({type:'page',targetId:'child',title:intermediate?'Are you a robot?':'PDF',url:intermediate?'https://www.sciencedirect.com/verify?token=private-value':pdf});
      return {targetId:'child'};
    }
    throw Error('Unexpected browser command '+method);
  };
  worker.evaluate=async(expression,id)=>{
    if(expression.includes('article-info')){
      state.reads++;
      return (intermediate?id==='child':id==='article')&&!state.solved?challenge:ready;
    }
    if(expression.includes('pdf-document-info'))return {matches_target:true,allowed_host:true,ready_state:'complete'};
    if(expression.includes('fetch-pdf')){state.fetches++;return {http_status:200,bytes:5,signature:'%PDF-'};}
    if(expression.includes('pdf-chunk'))return Buffer.from('%PDF-').toString('base64');
    if(expression.startsWith('delete window'))return true;
    throw Error('Unexpected browser evaluation');
  };
  return {worker,tabs,calls,request,state};
}
test('recognizes a challenge with a localized loop widget without retaining private text',()=>{
  for(const info of [challenge,{...challenge,h1:'',links:[{href:article+'/pdfft'}]},{title:'ScienceDirect',text:'请确认您是真人，完成人机验证。陷入循环？'}]){
    const evidence=challengeEvidence(info);
    assert.equal(evidence.blocked,true);
    assert.doesNotMatch(JSON.stringify(evidence),/192\.0\.2\.88|private-value/);
  }
  assert.equal(challengeEvidence({title:'Human verification in robotics',text:'Research on CAPTCHA and browser challenges.',links:[{href:article+'/pdfft'}]}).blocked,false);
});
test('login redirect with the same challenge is not treated as a password failure',()=>{
  const vm=require('node:vm');
  const {loginPageEvidence}=require('../litgraph/browser_login.cjs');
  const {visibleLoginState}=require('../litgraph/library_login.cjs');
  const context={URL,location:{href:'https://auth.elsevier.com/login?private-value'},
    document:{readyState:'complete',title:'Log in',get body(){throw Error('Do not read login page prose');},
      querySelector:selector=>selector==='h1'?{innerText:challenge.h1}:null,querySelectorAll:()=>[]}};
  for(const inspect of [loginPageEvidence,visibleLoginState]){
    const info=vm.runInNewContext('('+inspect+')()',context);
    assert.equal(info.verification_visible,true);
    assert.ok(!info.confirmed);
    assert.doesNotMatch(JSON.stringify(info),/private-value|192\.0\.2\.88/);
  }
});
test('same-tab verification stops browser interaction and only rechecks on request',async t=>{
  const {worker,calls,request,state}=fixture(t);
  for(let i=1;i<=2;i++){
    const reply=await worker.download(request);
    assert.equal(reply.error,'publisher_verification_required');
    assert.equal(reply.status,'waiting_user');
    assert.equal(reply.diagnostics.automatic_retry.attempts,1);
    assert.equal(reply.diagnostics.verification.stage,'article');
    assert.equal(reply.diagnostics.verification.repeated,i>1);
    assert.equal(state.reads,i);
    assert.equal(worker.sessions.has('article'),false);
    assert.equal(calls.filter(x=>x==='Target.detachFromTarget').length,i);
    assert.equal(state.fetches,0);
    assert.ok(!fs.existsSync(request.output_path));
  }
  assert.ok(!calls.includes('Target.createTarget'));
  state.solved=true;
  assert.equal((await worker.download(request)).status,'success');
  assert.equal(state.fetches,1);
});
test('the exact background PDF tab may show the challenge on a different URL and later become the PDF',async t=>{
  const {worker,tabs,calls,request,state}=fixture(t,{intermediate:true});
  for(let i=0;i<2;i++){
    const reply=await worker.download(request);
    assert.equal(reply.error,'publisher_verification_required');
    assert.equal(reply.diagnostics.verification.stage,'pdf');
    assert.equal(reply.status,'waiting_user');
    assert.equal(state.fetches,0);
    assert.equal(worker.sessions.has('child'),false);
    assert.doesNotMatch(JSON.stringify(reply),/private-value|192\.0\.2\.88/);
  }
  assert.equal(calls.filter(x=>x==='Target.createTarget').length,1);
  state.solved=true;tabs[1].url=pdf;tabs[1].title='PDF';
  assert.equal((await worker.download(request)).status,'success');
  assert.equal(calls.filter(x=>x==='Target.createTarget').length,1);
  assert.equal(state.fetches,1);
});
test('closing the verification page does not cause an automatic replacement',async t=>{
  const {worker,tabs,calls,request}=fixture(t,{intermediate:true});
  assert.equal((await worker.download(request)).error,'publisher_verification_required');
  tabs.pop();
  const reply=await worker.download(request);
  assert.equal(reply.status,'waiting_user');
  assert.equal(reply.error,'publisher_verification_required');
  assert.equal(reply.diagnostics.verification.tab_missing,true);
  assert.equal(calls.filter(x=>x==='Target.createTarget').length,1);
});
