import {el,action,notice} from './ui.js';
import {readerAPI} from './api.js';

export class ExpansionAccessPanel {
  constructor(root,workspace){this.root=root;this.workspace=workspace;this.selected=new Set();this.requirements='';this.requests=new Map();}
  requestID(key){if(!this.requests.has(key))this.requests.set(key,crypto.randomUUID());return this.requests.get(key);}
  async apply(path,body,sessionID=this.workspace.session?.id){
    const w=this.workspace;if(this.busy)return;
    if(w.selecting||w.creating||w.controlling||w.saving)throw Error('正在更新当前任务，请稍后再试。');
    this.busy=true;w.accessBusy=true;
    try{
      if(w.session?.id!==sessionID)throw Error('已切换任务，请在当前任务重新选择。');
      const epoch=w.loadEpoch=(w.loadEpoch||0)+1;
      const result=await readerAPI(`/expansions/${encodeURIComponent(sessionID)}/${path}`,{method:'POST',body});
      if(w.loadEpoch!==epoch||w.session?.id!==sessionID)return;
      if(path==='catalog-downloads' && w.session.kind && w.session.kind!=='all') {
        await w.load(sessionID,false,w.offset,w.session.kind);
        return w.session;
      }
      w.session=result;w.offset=result.offset||0;this.key=null;w.render(true);await w.history();return result;
    }
    finally{this.busy=false;w.accessBusy=false;}
  }
  render(s){
    this.root.hidden=!s?.access_policy||['strategy_review','needs_input','planning'].includes(s.phase);
    if(this.root.hidden)return;
    if(this.sessionID!==s.id){this.sessionID=s.id;this.requirements='';this.selected=new Set();this.omitted=new Set();this.requests.clear();this.snapshot=null;}
    const openings=s.platform_openings||[],rows=s.platforms||[];
    const key=JSON.stringify([s.id,s.revision,s.phase,s.round,s.access_snapshot,s.counts.success,openings,
      this.failedKey(s),
      rows.map(x=>[x.id,x.total,x.accepted,x.unscreened,x.login_kind,x.institution_name])]);
    if(this.key===key)return;this.key=key;
    if(this.snapshot!==s.access_snapshot||s.access_selection){
      this.snapshot=s.access_snapshot;this.selected=new Set(s.access_selection?.platform_ids||[]);this.omitted=new Set();
    }
    this.root.replaceChildren(el('h2','','平台登录与选择'));
    this.root.append(el('p','help','全部候选按 DOI 和论文身份去重，每篇只计入一个主要平台。'));
    if(!rows.length){
      if(['access_review','round_review','partial'].includes(s.phase)){
        this.root.append(el('p','',s.stop_reason==='sources_unavailable'?'数据源暂时无法返回候选，已保留原检索条件和页码。':'本轮没有可选文献，可调整检索要求。'));
        this.roundChoice(s);
      }else if(s.phase==='waiting_sources'){
        this.root.append(el('p','','数据源暂时不可用。等待恢复后会从原位置重试，不需要登录下载平台。'));
      }else if(s.phase==='round_planning'){
        this.root.append(el('p','','正在根据补充要求生成下一轮检索策略。'));
      }else if(s.phase==='discovering'){
        this.root.append(el('p','','正在收集本轮候选。找到文献后将按平台展示。'));
      }
      return;
    }
    const opened=openings.filter(x=>['opened','reused'].includes(x.status)).length;
    const institution=rows.find(x=>x.institution_name)?.institution_name;
    if(s.phase==='opening_platforms')this.root.append(el('p','',`正在准备机构登录页 ${opened}/${openings.length}，请在已连接的浏览器中登录。`));
    if(s.phase==='access_review'&&rows.some(row=>row.login_kind==='manual')){
      this.root.append(el('p','','勾选平台，再跨页调整论文。直接下载会处理全部已选项，自动筛选只下载符合条件的论文。'));
    }else if(s.phase==='access_review')this.root.append(el('p','',s.scihub_fallback?
      '选择本轮要下载的平台及论文。优先使用已启用的 Sci-Hub 来源，找不到可用正文时转日常浏览器。':
      `请选择可访问的平台。${institution?'当前机构为'+institution+'。':''}开放获取平台无需登录。`));
    const checks=new Map(),platformFor=new Map();
    for(const row of rows)for(const id of row.paper_ids||[])platformFor.set(id,row.id);
    this.platformFor=platformFor;this.paperChecks=new Map();
    const controls=el('div','inline-actions'),count=el('span','help');count.setAttribute('aria-live','polite');
    let use,manual;
    const eligibleIds=()=>[...platformFor.keys()].filter(id=>this.selected.has(platformFor.get(id)));
    const update=()=>{
      const ids=eligibleIds(),chosen=ids.filter(id=>!this.omitted.has(id));
      count.textContent=`已选 ${this.selected.size} / ${rows.length} 个平台，${chosen.length} / ${ids.length} 篇候选文献`;
      for(const [id,check] of checks)check.checked=this.selected.has(id);
      for(const [id,check] of this.paperChecks){check.disabled=!this.selected.has(platformFor.get(id));check.checked=!check.disabled&&!this.omitted.has(id);}
      if(use)use.disabled=!this.selected.size||(platformFor.size>0&&!chosen.length);
      if(manual){manual.disabled=use.disabled;manual.textContent='下载并解读已选 '+chosen.length+' 篇';}
      this.syncPageChoices();
    };
    this.updateChoices=update;
    if(s.phase==='access_review'){
      for(const [label,change] of [
        ['全选平台',()=>{this.selected=new Set(rows.map(row=>row.id));}],
        ['全不选平台',()=>this.selected.clear()],
        ['全选所选平台文献',()=>eligibleIds().forEach(id=>this.omitted.delete(id))],
        ['全不选所选平台文献',()=>eligibleIds().forEach(id=>this.omitted.add(id))]]){
        const button=el('button','text-button',label);button.type='button';button.onclick=()=>{change();update();};controls.append(button);
      }
      controls.append(count);this.root.append(controls,el('p','help','可在候选文献列表逐篇调整。全选和全不选覆盖所选平台的所有分页。'));
    }
    const table=el('table','paper-table'),head=el('tr');
    for(const text of ['我可访问','文献平台','全部候选','本轮命中','筛选通过','待筛选','已有全文'])head.append(el('th','',text));
    const thead=el('thead');thead.append(head);table.append(thead);const body=el('tbody');
    for(const row of rows){
      const tr=el('tr'),choice=el('td'),check=el('input');check.type='checkbox';check.checked=this.selected.has(row.id);check.disabled=s.phase!=='access_review';check.setAttribute('aria-label','可访问 '+row.name);
      checks.set(row.id,check);check.onchange=()=>{if(check.checked)this.selected.add(row.id);else this.selected.delete(row.id);update();};choice.append(check);tr.append(choice);
      const platform=el('td');
      platform.append(el('span','',row.name));
      if(row.login_kind==='institution'){
        const login=el('button','text-button','打开机构登录页');login.type='button';login.disabled=!['access_review','paused','round_review','partial'].includes(s.phase);
        login.onclick=()=>action(login,()=>this.openLogins(s,[row.id]));platform.append(login);
      }else if(row.login_kind==='institution_config_required'){
        const settings=el('button','text-button','设置学校与机构登录 ↗');
        settings.type='button';
        settings.onclick=()=>this.workspace.onSettings('institution');
        platform.append(el('small','help','需要学校提供的机构认证入口。'),settings);
      }else if(row.login_kind==='manual'){
        platform.append(el('small','help','日常浏览器模式，不自动打开验证页。'));
      }else if(row.login_kind==='repository'){
        platform.append(el('small','help','机构库可直接检索，部分全文可能受限。'));
      }else platform.append(el('small','help',row.login_kind==='open_access'?'开放获取，无需机构登录':'机构入口待核实'));
      platform.append(el('small','help',row.browser_download_supported?'可尝试登录态或公开全文下载':'由日常浏览器逐篇打开，自动核对下载。'));
      if(row.doi_inferred)platform.append(el('small','help',` ${row.doi_inferred}篇依据 DOI 前缀归属，待原文核验`));
      tr.append(platform);for(const name of ['total','this_round','accepted','unscreened','existing'])tr.append(el('td','',row[name]));body.append(tr);
    }
    table.append(body);const scroll=el('div','table-scroll');scroll.append(table);
    if(['access_review','opening_platforms'].includes(s.phase)){this.root.append(scroll);}
    else{
      const details=el('details','expansion-platform-history');
      details.append(el('summary','',`已选 ${this.selected.size} 个平台 · 查看明细`),scroll);this.root.append(details);
    }
    const buttons=el('div','inline-actions');this.root.append(buttons);
    if(['access_review','paused','round_review','partial'].includes(s.phase)){
      if(rows.some(x=>x.login_kind==='institution')){
        const open=el('button','button secondary','打开全部机构登录页');open.type='button';open.onclick=()=>action(open,()=>this.openLogins(s));buttons.append(open);
      }
      if(s.phase==='access_review'){
      use=el('button','button secondary','在所选范围内自动筛选');use.type='button';
      manual=el('button','button primary','下载并解读已选项');manual.type='button';
      const submit=(btn,direct)=>action(btn,async()=>{
        const ids=[...this.selected].sort();if(!ids.length)throw Error('请勾选可访问的平台，或在下方调整检索要求。');
        const available=eligibleIds(),chosen=available.filter(id=>!this.omitted.has(id)).sort();
        if(available.length&&!chosen.length)throw Error('请选择至少一篇候选文献。');
        const subset=direct?{paper_ids:chosen,manual:true}:chosen.length===available.length?{}:{paper_ids:chosen};
        const models=this.workspace.models?.read();
        if(models)subset.models=models;
        const result=await this.apply('platforms/select',{expected_revision:s.revision,access_snapshot:s.access_snapshot,platform_ids:ids,
          ...subset,request_id:this.requestID(JSON.stringify(['select',s.id,s.access_snapshot,ids,subset]))},s.id);
        if(result)notice(direct?'已提交 '+chosen.length+' 篇，核验成功后自动解读。':'平台选择已保存，开始筛选这些平台的候选。');
      });manual.onclick=()=>submit(manual,true);use.onclick=()=>submit(use,false);
      this.use=manual;buttons.append(manual,use);update();
      }
    }
    if(['access_review','round_review','partial'].includes(s.phase))this.roundChoice(s);
    if(s.phase==='round_planning')this.root.append(el('p','',`原模型正在根据你的要求和可访问平台评估第${s.round+1}轮策略，尚未启动下一轮检索。`));
    if(s.round_rationale)this.root.append(el('p','',s.round_rationale));
  }
  pageControls(filteredIds){
    const tools=el('div','inline-actions expansion-page-choices');
    const toggle=el('input');toggle.type='checkbox';toggle.setAttribute('aria-label','选择本页可下载候选');
    const label=el('label','checkbox-label');label.append(toggle,el('span','','本页全选'));
    this.pageSummary=el('span','help');this.pageToggle=toggle;
    toggle.onchange=()=>{
      for(const [id,check] of this.paperChecks)if(!check.disabled){
        if(toggle.checked)this.omitted.delete(id);else this.omitted.add(id);
      }
      this.updateChoices();
    };
    const back=el('button','text-button','返回平台确认 ↑');back.type='button';
    back.onclick=()=>{this.use?.scrollIntoView({block:'center'});this.use?.focus({preventScroll:true});};
    tools.append(label,this.pageSummary);
    if(filteredIds?.length){
      const only=el('button','text-button','仅选此类（全部分页）');
      only.type='button';
      only.onclick=()=>{
        const keep=new Set(filteredIds.filter(id=>this.selected.has(this.platformFor.get(id))));
        if(!keep.size){notice('请先在上方选择该类文献对应的可访问平台。',true);return;}
        this.omitted=new Set([...this.platformFor.keys()].filter(id=>!keep.has(id)));
        this.updateChoices();
        notice('已从选中平台保留此类候选 '+keep.size+' 条，请返回上方确认。');
      };
      tools.append(only);
    }
    tools.append(back);this.syncPageChoices();return tools;
  }
  syncPageChoices(){
    if(!this.pageToggle)return;
    const eligible=[...this.paperChecks.values()].filter(c=>!c.disabled);
    const selected=eligible.filter(c=>c.checked).length;
    this.pageToggle.checked=!!selected&&selected===eligible.length;
    this.pageToggle.indeterminate=!!selected&&selected<eligible.length;
    this.pageToggle.disabled=!eligible.length;
    this.pageSummary.textContent=eligible.length?`本页已选 ${selected} / ${eligible.length} 篇`:'请先在上方勾选可访问平台';
  }
  paperChoice(candidate){
    const id=candidate.selection_paper_id||candidate.paper_id;
    if(!this.platformFor?.has(id))return null;
    const label=el('label','checkbox-label','纳入下载候选'),check=el('input');
    check.type='checkbox';check.disabled=!this.selected.has(this.platformFor.get(id));check.checked=!check.disabled&&!this.omitted.has(id);
    check.setAttribute('aria-label','纳入下载候选 '+candidate.title);this.paperChecks.set(id,check);
    check.onchange=()=>{if(check.checked)this.omitted.delete(id);else this.omitted.add(id);this.updateChoices();};
    label.append(check);return label;
  }
  async openLogins(s,platform_ids=null){
    const state=await this.workspace.refreshBrowser();
    if(state?.daily){this.workspace.focusBrowser();return;}
    return this.apply('platforms/open',{expected_revision:s.revision,platform_ids},s.id);
  }
  failedKey(s){
    if(s.phase!=='round_review'||s.execution_status!=='waiting_user')return [];
    return (s.results||[]).filter(row=>row.status==='failed'&&row.retryable_in_session)
      .map(row=>[row.paper_id,row.job_id]);
  }
  roundChoice(s){
    const failed=this.failedKey(s),count=Math.min(failed.length,5000,s.remaining||0);
    if(count){
      const check=el('section','expansion-round-choice');
      const button=el('button','button secondary','复查失败项（'+count+'）');
      button.type='button';
      const key=JSON.stringify(['recheck',s.id,s.revision,s.round,failed]);
      button.onclick=()=>action(button,()=>this.apply('recheck-failed',{
        expected_revision:s.revision,expected_round:s.round,request_id:this.requestID(key)
      },s.id));
      check.append(el('h3','','已选论文中还有 '+failed.length+' 篇未取得全文'),
        el('p','help','先核对本机文件，再按来源顺序查找，使用日常浏览器逐篇下载。需要验证时跳过该篇，复查后仍由你决定是否开启下一轮。'+
          (count<failed.length?'本次最多复查 '+count+' 篇，优先处理尚未复查的论文。':'')),button);
      this.root.append(check);
    }
    const box=el('section','expansion-round-choice');box.append(el('h3','',`是否需要第${s.round+1}轮检索？`),
      el('p','',`已取得新增全文 ${s.counts.success}/${s.target_count} 篇，还差 ${s.remaining} 篇。你可以继续原范围的后续结果，或提出范围调整要求。下一轮不会自动启动。`));
    const label=el('label','','下一轮要求'),input=el('textarea');input.rows=3;input.maxLength=12000;input.value=this.requirements;input.placeholder='例如：先判断是否需要扩大；保留研究对象，允许更宽年份，只选我能访问的平台……';label.append(input);box.append(label);
    input.oninput=()=>{this.requirements=input.value;};const actions=el('div','inline-actions');box.append(actions);
    for(const [choice,text] of [['same_scope','原范围再检索一轮'],['revise_scope','按我的要求评估并生成新策略'],['stop','结束本次扩充']]){
      const button=el('button','button secondary',text);button.type='button';button.disabled=choice==='same_scope'&&!s.more_pages_available;
      button.onclick=()=>action(button,async()=>{
        const requirements=choice==='revise_scope'?input.value.trim():'';
        if(choice==='revise_scope'&&!requirements)throw Error('请填写你的范围要求，原模型将据此判断是否扩大。');

        await this.apply('next-round',{expected_revision:s.revision,action:choice,requirements,
          request_id:this.requestID(JSON.stringify(['round',s.id,s.round,choice,requirements]))},s.id);
      });actions.append(button);
    }
    this.root.append(box);
  }
}
