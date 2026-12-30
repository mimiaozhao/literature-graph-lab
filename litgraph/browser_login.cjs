'use strict';
const {performance}=require('node:perf_hooks');

// Runs in the tracked page. Return only form visibility and prompt metadata;
// never read input values, cookies, passwords or authentication tokens.
function loginPageEvidence() {
  const visible=e=>{
    if(!e||!e.getClientRects().length||e.getAttribute('aria-hidden')==='true'||e.closest?.('[aria-hidden="true"],[hidden]'))return false;
    if(typeof getComputedStyle==='function')for(let node=e;node;node=node.parentElement){
      const style=getComputedStyle(node);
      if(style.display==='none'||['hidden','collapse'].includes(style.visibility)||Number(style.opacity)===0)return false;
    }
    return true;
  };
  const prompt=/\b(?:sign[ -]?in|log[ -]?in|institutional login|find your institution|choose your institution|select your institution)\b|统一身份认证|统一身份验证|机构登录|用户登录/i;
  const heading=[document.title,document.querySelector('h1')?.innerText].filter(Boolean).join('\n');
  const dialogs=[...document.querySelectorAll('[role="dialog"]')].filter(visible);
  const dialogPrompt=dialogs.some(d=>prompt.test(d.getAttribute('aria-label')||d.querySelector('h1,h2')?.innerText||''));
  const password=[...document.querySelectorAll('input[type="password"]')].some(visible);
  const selector=[...document.querySelectorAll('form select,form [role="combobox"],input[name*="institution" i],input[name*="organization" i]')].some(visible);
  const loginForm=[...document.querySelectorAll('form')].some(form=>visible(form)&&
    [...form.querySelectorAll('input[type="email"],input[name="username"],input[autocomplete="username"]')].some(visible));
  const url=new URL(location.href);
  const authRoute=/\/(?:login|signin|sign-in|sign_in|auth|authenticate|sso|shibboleth)(?:\/|$)/i.test(url.pathname);
  const headingPrompt=prompt.test(heading);
  const verification=/are you a robot|(?:confirm|verify) (?:that )?you are (?:a )?human|complet(?:e|ing) the captcha challenge|请完成(?:人机|安全)验证/i;
  const verification_visible=verification.test(heading)||dialogs.some(d=>verification.test(d.querySelector('h1,h2')?.innerText||''));
  const confirmed=document.readyState==='complete'&&(password||((headingPrompt||dialogPrompt)&&(selector||loginForm||authRoute)));
  return {confirmed:confirmed&&!verification_visible,verification_visible,ready_state:document.readyState,url:`${url.protocol}//${url.host}${url.pathname}`,
    password_form_visible:password,institution_selector_visible:selector,login_form_visible:loginForm,
    login_heading:headingPrompt,login_dialog:dialogPrompt,auth_route:authRoute};
}

async function reviewLogin(worker,request,result,{remaining,clock=()=>performance.now(),wait=ms=>new Promise(r=>setTimeout(r,ms))}) {
  const {safeUrl,normalTitle,piiFrom,challengeEvidence}=require('./browser_worker.cjs');
  const paper=request.paper||{},doi=String(paper.doi||paper.ids?.doi||'').replace(/^https?:\/\/(?:dx\.)?doi\.org\//i,'').toLowerCase();
  const targetId=result.tab_id||worker.paperTargets?.get(doi);
  if(!targetId||typeof worker.send!=='function')return {outcome:'unconfirmed',reason:'no_bound_page'};
  const deadline=clock()+Math.max(0,Math.min(5000,remaining()-1500));
  let last={outcome:'unconfirmed',reason:'navigation_not_ready'};
  const budget=(limit=1500)=>{const left=Math.min(deadline-clock(),remaining());if(left<=0)throw Error('login_inspection_timeout');return Math.min(limit,left);};
  while(clock()<deadline) {
    try {
      if(worker.state!=='connected')return {outcome:'disconnected'};
      const targets=(await worker.send('Target.getTargets',{},undefined,budget())).targetInfos||[];
      const pdfGate=result.diagnostics?.document?.gate==='login'&&result.diagnostics?.target_url;
      const pdfTargets=pdfGate?targets.filter(t=>safeUrl(t.url)===result.diagnostics.target_url):[];
      const target=pdfGate?(pdfTargets.length===1?pdfTargets[0]:null):targets.find(t=>t.targetId===targetId);
      if(target) {
        const session=await worker.session(target.targetId,budget);
        const evidence=await worker.evaluate(`/*litgraph:login-evidence*/(${loginPageEvidence})()`,session,budget);
        // No redirect, generic institution access button, or article-body word
        // can substitute for visible evidence of an actual authentication step.
        const committed=!!evidence?.url&&safeUrl(evidence.url)===safeUrl(target.url);
        if(committed&&evidence.verification_visible){
          await worker.releaseSession?.(target.targetId);
          return {outcome:'verification',evidence:{blocked:true,location:'login_page'}};
        }
        if(committed&&evidence.confirmed)return {outcome:'login',evidence};
        last={outcome:'unconfirmed',reason:committed?'no_visible_login_gate':'navigation_not_committed',url:safeUrl(target.url),ready_state:evidence?.ready_state};
        if(committed&&/^https:\/\/(?:www\.)?sciencedirect\.com\//i.test(target.url)) {
          const {info}=await worker.pageInfo(target,budget);
          const challenge=challengeEvidence(info);
          if(challenge.blocked)return {outcome:'verification',evidence:challenge};
          const expectedPii=piiFrom(paper.urls?.landing)||String(paper.pii||paper.ids?.pii||'').toUpperCase();
          const exactTitle=!!paper.title&&[info.title,info.h1].some(t=>normalTitle(t)===normalTitle(paper.title));
          const exactIdentity=expectedPii?piiFrom(target.url)===expectedPii:exactTitle;
          const links=(info.links||[]).filter(l=>piiFrom(l.href)===piiFrom(target.url));
          if(exactIdentity&&links.length)return {outcome:'ready',reason:'exact_paper_pdf_available',url:safeUrl(target.url)};
        } else if(committed&&doi.startsWith('10.1002/')) {
          const wiley=require('./wiley_browser.cjs');
          if(wiley.wileyDoi(target.url)===doi) {
            const info=await worker.evaluate(`/*litgraph:wiley-info*/(${wiley.pageInfo})()`,session,budget);
            const challenge=challengeEvidence(info);
            if(challenge.blocked)return {outcome:'verification',evidence:challenge};
            if((info.links||[]).some(l=>wiley.wileyDoi(l.href)===doi&&/\/doi\/(?:e?pdf|pdfdirect)\//i.test(l.href)))
              return {outcome:'ready',reason:'exact_paper_pdf_available',url:safeUrl(target.url)};
          }
        }
      }
      await wait(Math.min(300,budget()));
    } catch(error) {
      if(worker.state!=='connected')return {outcome:'disconnected'};
      last={...last,error:['browser_command_timeout','browser_evaluation_failed','login_inspection_timeout'].includes(error.message)?error.message:'login_inspection_failed'};
      if(clock()>=deadline)break;
      await wait(Math.min(300,Math.max(0,deadline-clock())));
    }
  }
  return last;
}
module.exports={loginPageEvidence,reviewLogin};
