'use strict';
const test=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs'),os=require('node:os'),path=require('node:path');
const {BrowserWorker}=require('../litgraph/browser_worker.cjs');
const {identify,official,pageIdentity,boundLink,readVisibleFile}=require('../litgraph/institution_browser.cjs');

const IEEE='https://ieeexplore.ieee.org';
const SPR='https://link.springer.com';
const url=IEEE+'/document/12345678/';
const doi='10.1109/fixture.2025.12345678';
const springer='10.1007/s12345-000-12345-6';
const title='Test paper about numerical mesh generation';

test('only exact publisher hosts and bound article links can be selected',()=>{
  assert.equal(identify({doi,title}).publisher,'ieee');
  assert.equal(identify({doi:springer,title}).publisher,'springer');
  assert.equal(identify({doi:'10.1007/978-3-222',title}),null);
  assert.equal(pageIdentity(url,'ieee',doi),'12345678');
  for(const u of [IEEE+'.example/document/12345678/',IEEE+':4443/document/12345678/','https://a@ieeexplore.ieee.org/','http://ieeexplore.ieee.org/'])assert.ok(!official(u,'ieee'));
  const link={href:IEEE+'/stamp/stamp.jsp?tp=&arnumber=12345678',label:'View PDF'};
  assert.ok(boundLink(link,'ieee','12345678','article'));
  assert.ok(!boundLink({...link,href:link.href+'&arnumber=9'},'ieee','12345678','article'));
  assert.ok(!boundLink(link,'ieee','12345677','article'));
  assert.ok(!boundLink(link,'ieee','12345678','viewer'));
  assert.ok(!boundLink({...link,label:'Buy now'},'ieee','12345678','article'));
  assert.ok(!boundLink({href:SPR+'/content/pdf/'+springer+'.pdf',label:'PDF'},'springer',springer+'2','article'));
});

function setup(t,kind='ieee',mode='normal'){
  const folder=fs.mkdtempSync(path.join(os.tmpdir(),'institution-browser-'));
  t.after(()=>fs.rmSync(folder,{recursive:true,force:true}));
  const worker=new BrowserWorker();worker.state='connected';
  const links=[],calls=[];
  const tabs=[{type:'page',targetId:'personal',url}];
  const request={paper:{title,doi:kind==='ieee'?doi:springer},timeout_seconds:3,output_path:path.join(folder,'paper.pdf')};
  worker.send=async(method,params)=>{
    calls.push(method);
    if(method==='Target.getTargets')return {targetInfos:structuredClone(tabs)};
    if(method==='Target.createTarget'){
      assert.equal(params.background,true);
      const targetId='app-'+links.length;
      const address=links.length?params.url:kind==='ieee'?url:SPR+'/article/'+springer;
      tabs.push({type:'page',targetId,url:address});
      links.push(params.url);
      return {targetId};
    }
    if(method==='Target.detachFromTarget')return {};
    assert.fail(method);
  };
  let reads=0;
  worker.session=async id=>{assert.notEqual(id,'personal');return id;};
  worker.evaluate=async(expression,id)=>{
    if(expression.includes('connected-info')){
      const current=tabs.find(t=>t.targetId===id).url;
      const frame=id==='app-1';
      return {current,title,h1:mode==='gate'?'Are you a robot?':title,
        ready:'complete',doi:[mode==='wrong'?'10.1234/wrong':request.paper.doi],
        text:mode==='gate'?'Please confirm you are a human':'',
        links:[{href:kind==='springer'?SPR+'/content/pdf/'+springer+'.pdf':
          frame?IEEE+'/stampPDF/getPDF.jsp?arnumber=12345678&token=secret':
          IEEE+'/stamp/stamp.jsp?tp=&arnumber=12345678',label:'PDF',frame}]};
    }
    if(expression.includes('connected-pdf')){
      reads++;
      if(mode==='html')return {error:'publisher_pdf_not_returned'};
      return {bytes:5,http_status:200};
    }
    if(expression.includes('pdf-chunk'))return Buffer.from('%PDF-').toString('base64');
    if(expression.startsWith('delete window'))return true;
    assert.fail('unexpected evaluation');
  };
  return {request,worker,links,calls,reads:()=>reads};
}
for(const kind of ['ieee','springer']){
  test(kind+' uses the live publisher controls in project-owned tabs',async t=>{
    const {request,worker,links,reads}=setup(t,kind);
    const reply=await worker.download(request);
    assert.equal(reply.status,'success',JSON.stringify(reply));
    assert.equal(links.length,kind==='ieee'?2:1);
    assert.equal(reads(),1);
    assert.equal(fs.readFileSync(request.output_path,'utf8'),'%PDF-');
    assert.doesNotMatch(JSON.stringify(reply),/token=|secret|arnumber=/);
  });
  for(const mode of ['gate','wrong','html']){
    test(kind+' '+mode+' never saves or automatically repeats the request',async t=>{
      const {request,worker,reads}=setup(t,kind,mode);
      const reply=await worker.download(request);
      assert.equal(reply.status,'unavailable');
      assert.equal(reads(),mode==='html'?1:0);
      assert.equal(reply.diagnostics.automatic_retry.attempts,1);
      assert.equal(fs.existsSync(request.output_path),false);
      assert.equal(reply.error,{gate:'publisher_verification_required',wrong:'paper_identity_mismatch',html:'publisher_pdf_not_returned'}[mode]);
    });
  }
}
test('the browser refuses changed links and sign-in responses without exposing HTML',async()=>{
  const vm=require('node:vm');
  const pdf=SPR+'/content/pdf/'+springer+'.pdf',from=SPR+'/article/'+springer;
  const context={location:new URL(from),URL,AbortController,setTimeout,clearTimeout,
    document:{querySelectorAll:()=>[{href:pdf,getClientRects:()=>[{}],closest:()=>false}]},
    fetch:async (href,options)=>{
      assert.equal(options.credentials,'same-origin');
      assert.equal(options.redirect,'error');
      return {status:200,headers:{get:()=> 'text/html'}};
    }};
  async function check(href){
    return vm.runInNewContext('('+readVisibleFile+')('+[from,href,'key',2000,100].map(x=>JSON.stringify(x)).join(',')+')',context);
  }
  assert.equal((await check(pdf)).error,'publisher_pdf_not_returned');
  assert.equal((await check(pdf+'2')).error,'publisher_link_changed');
});
