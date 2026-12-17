'use strict';
// A bounded policy shared by publisher adapters. Temporary page/transport
// failures never establish that a human login or verification is required.
const {performance} = require('node:perf_hooks');
const TRANSIENT = new Set(['browser_command_timeout','browser_evaluation_failed','browser_download_failed',
  'download_timeout','article_pdf_link_not_ready','pdf_navigation_timeout','pdf_document_not_ready',
  'pdf_document_changed','pdf_fetch_timeout','pdf_fetch_failed','pdf_chunk_incomplete','unconfirmed_login_gate','login_prompt_cleared']);
const HUMAN = new Set(['institution_login_required','publisher_verification_required','full_text_access_required',
  'browser_connection_required','browser_disconnected','browser_connection_failed','browser_connection_timeout']);

async function downloadWithRetry(worker, request, once, {clock=()=>performance.now(), wait=ms=>new Promise(r=>setTimeout(r,ms)),checkLogin}={}) {
  const loginModule=require.resolve('./browser_login.cjs');delete require.cache[loginModule];
  checkLogin=checkLogin||require(loginModule).reviewLogin;
  const started=clock(), budget=Math.min(180,Math.max(2,Number(request.timeout_seconds)||40))*1000;
  const history=[],accessChecks=[];let result;
  for(let attempt=1;attempt<=3;attempt++) {
    const remaining=budget-(clock()-started);
    if(attempt>1&&remaining<2000)break;
    result=await once({...request,timeout_seconds:remaining/1000});
    const reportedError=result.error;
    if(result.error==='full_text_access_required') {
      // A generic Get access/purchase entry is not an authentication screen.
      // Leave it unavailable so the adapter can try lawful alternative sources.
      result={...result,status:'unavailable',error:'publisher_fulltext_unavailable',kind:'access',retryable:false};
      delete result.next_action;delete result.resume_stage;
    }
    if(result.error==='institution_login_required') {
      const check=worker.state==='connected'?await checkLogin(worker,request,result,{remaining:()=>budget-(clock()-started),clock,wait}):{outcome:'disconnected'};
      accessChecks.push({attempt,...check});
      if(check.outcome==='ready'||check.outcome==='unconfirmed') {
        result={...result,status:'unavailable',kind:'transient',error:check.outcome==='ready'?'login_prompt_cleared':'unconfirmed_login_gate',retryable:true};
      } else if(check.outcome==='verification')result={...result,status:'waiting_user',kind:'verification',error:'publisher_verification_required'};
      else if(check.outcome==='disconnected')result={...result,status:'waiting_user',kind:'connection',error:'browser_disconnected'};
    }
    history.push({attempt,status:result.status,error:result.error||'',...(reportedError!==result.error?{reported_error:reportedError}:{}),elapsed_ms:Math.round(clock()-started)});
    const human=HUMAN.has(result.error)||['login','verification','access'].includes(result.kind)||result.access_evidence;
    if(human||!TRANSIENT.has(result.error)||result.status==='success')break;
    // Loss of the actual connection is distinct from a slow page. Never retry
    // an authorization/challenge screen or silently reconnect across a gate.
    if(worker.state!=='connected') {
      result={...result,status:'waiting_user',error:'browser_disconnected'};break;
    }
    result={...result,status:'unavailable',kind:'transient',retryable:true};
    delete result.next_action;delete result.resume_stage;
    if(attempt===3||budget-(clock()-started)<2250)break;
    if(result.error==='browser_evaluation_failed')worker.sessions.clear();
    await wait(250);
  }
  result=result||{status:'unavailable',error:'download_timeout',kind:'transient',retryable:true};
  return {...result,elapsed_ms:Math.round(clock()-started),diagnostics:{...result.diagnostics,access_checks:accessChecks,policy_version:'transient-login-v2',
    automatic_retry:{attempts:history.length,max_attempts:3,time_budget_ms:budget,
      exhausted:result.status==='unavailable'&&TRANSIENT.has(result.error),history}}};
}
module.exports={downloadWithRetry,TRANSIENT};
