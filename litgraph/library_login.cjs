'use strict';
const fs=require('node:fs'),path=require('node:path');
const VERSION='institution-login-v1';
function institutionConfig(){try{return JSON.parse(fs.readFileSync(path.join(__dirname,'../config.local.json'),'utf8').replace(/^\uFEFF/,'' )).institution||{};}catch{return {};}}
function loginEntry(platform,institution={}){
  const spec=platform.login||{kind:'unverified'};
  if(spec.kind!=='institution')return {kind:spec.kind,url:null,version:VERSION};
  const url=new URL(spec.url);if(url.protocol!=='https:'||url.username||url.password)throw Error('invalid_institution_entry');
  for(const [key,value] of Object.entries(spec.parameters||{}))url.searchParams.set(key,value);
  if(spec.institution_parameter){
    let entity;try{entity=new URL(institution.entity_id||institution.entry_url);}catch{return {kind:'institution_config_required',url:null,version:VERSION};}
    if(entity.protocol!=='https:'||entity.username||entity.password||entity.search||entity.hash||!entity.pathname.endsWith('/idp/shibboleth'))return {kind:'institution_config_required',url:null,version:VERSION};
    url.searchParams.set(spec.institution_parameter,entity.href);
  }
  return {kind:'institution',url:url.href,version:VERSION,institution_name:institution.name||''};
}
function visibleLoginState(){
  const visible=e=>!!e&&e.getClientRects().length>0;
  const inputs=[...document.querySelectorAll('input')].filter(visible);
  const title=String(document.title||'').slice(0,200);
  const heading=document.querySelector?.('h1')?.innerText||'';
  const challenge=/are you a robot|(?:confirm|verify) (?:that )?you are (?:a )?human|complet(?:e|ing) the captcha challenge|请完成(?:人机|安全)验证/i;
  return {title,ready:document.readyState,password_form_visible:inputs.some(e=>e.type==='password'),
    institution_selector_visible:inputs.some(e=>/institution|organisation|organization|school|university|机构|学校/i.test([e.placeholder,e.getAttribute('aria-label'),e.name,e.id].join(' '))),
    verification_visible:/just a moment|captcha|安全验证/i.test(title)||challenge.test(heading)||challenge.test(title)};
}
module.exports={VERSION,institutionConfig,loginEntry,visibleLoginState};
