import {readerAPI} from './api.js';
import {el,action,loading,notice,enc} from './ui.js';
import {go,scopeTools,budgets,grantTypes,discoveryPanel,coverageSummary,box} from './research_tools.js?v=20261218';
import {writingPanel,framework,goalFields} from './writing_tools.js?v=20261218';

const names = {decompose:'拆解问题',retrieve:'检索与原文定位',assess:'核对证据与缺口',answer:'形成回答',audit:'审核引用',
  language:'语言审查与复核',framework_review:'确认项目论证框架',awaiting_confirmation:'等待确认',draft:'草稿待完善',
  whole_audit:'核对全文与指南',final_check:'核对交付条件',edit_audit:'核查修改',reaudit:'重新审查',reaudit_done:'保存审查结果',
  evidence:'等待文献证据',map:'梳理目标与技术路线',sections:'分节写作',section_audit:'审核本节',complete:'已完成',
  queued:'排队中',running:'进行中',paused:'已暂停',failed:'需要处理',cancelled:'已取消',completed:'已完成',
  supported:'有支持',partial:'部分支持',missing:'缺少证据',disputed:'有分歧'};
const btn=(label,fn)=>{const b=el('button','button secondary',label);b.type='button';b.onclick=()=>action(b,fn);return b;};
const link=(label,url)=>{const a=el('a','button secondary',label);a.href=url;return a;};
const field=(label,input)=>{const f=el('label','');input.setAttribute('aria-label',label);f.append(document.createTextNode(label),input);return f;};
const select=(pairs)=>{const s=el('select','');for(const [v,l] of pairs)s.add(new Option(l,v));return s;};
const input=(type='text')=>{const n=el('input','');n.type=type;return n;};
const uid=()=>crypto.randomUUID();
const stops={covered:'已核对各子问题',no_new_evidence:'本轮没有新增证据',paper_budget:'已达到文献篇数上限',round_budget:'已完成计划轮次',no_new_query:'没有新的检索线索'};
const issue=value=>{
  const text=value?.message||String(value||'');
  if(/STALE|已更新/.test(text))return '任务已更新，请刷新后核对当前版本。';
  if(/PROJECT_MATERIAL_CHANGED/.test(text))return '项目材料的文件内容已变化，请重新核对原件。';
  if(/VERSION_CHANGED|ANCHOR_CHANGED/.test(text))return '所引用的原文版本或定位发生变化，请重新核对来源。';
  if(/Failed to fetch|AbortError|TimeoutError/.test(text))return '文献库连接中断或超时，请稍后重试。';
  return text;
};
function localDraft(key){
  try{return JSON.parse(sessionStorage.getItem(key))||{};}catch{return {};}
}
function storeDraft(key,value){
  try{
    if(value)sessionStorage.setItem(key,JSON.stringify(value));
    else sessionStorage.removeItem(key);
    return true;
  }catch{return false;}
}
const labels=[['problem','科学问题'],['objective','目标'],['activity','研究内容'],['method','技术路线'],['measure','验证指标'],['outcome','预期成果']];

export class EvidenceWorkspace {
  constructor(grant,reading,onReview) {
    this.onReview=onReview;this.ticket=0;this.initTicket=0;
    this.grant=grant;this.reading=reading;this.route=grant?'proposals':'trace';this.api=grant?'/proposals':'/evidence-traces';
    this.root=document.getElementById('view-'+this.route);this.workspace=uid();this.files=[];this.mapping=[];
  }
  leave(){++this.ticket;++this.initTicket;++this.historyTicket;this.controller?.abort();}
  prefill(query){
    if(!this.ready)this.setup();
    this.clear(false);
    if(query?.trim())this.question.value=query;
    this.persist();
    this.question.focus();
  }
  async init() {
    const epoch=++this.initTicket;
    if(!this.ready)this.setup();
    const needsTemplate=this.grant&&!this.template;
    const ready=await Promise.allSettled([this.history(),needsTemplate?readerAPI('/proposals/template?kind='+this.kind.value):null]);
    if(epoch!==this.initTicket||this.root.hidden)return;
    if(needsTemplate&&!this.template&&ready[1].status==='fulfilled')this.mapFields(ready[1].value,this.saved.mapping);
    const failure=ready.find(r=>r.status==='rejected');
    if(failure)this.initError.replaceChildren(el('p','ew-error',issue(failure.reason)),btn('重试加载',()=>this.init()));
    else this.initError.replaceChildren();
    const params=new URL(location.href).searchParams,id=params.get('task');
    if(id&&id.startsWith(this.grant?'reader_grant_proposals_':'reader_evidence_traces_')){
      await this.load(id,false,this.grant?params.get('proposal_version'):null);
    }else if(this.current||this.selectedId)this.clear(false);
  }
  routeTo(id,version=null,push=false){
    const u=new URL(location.href);
    if(u.searchParams.get('view')!==this.route||this.root.hidden)return;
    if(id)u.searchParams.set('task',id);else u.searchParams.delete('task');
    if(version)u.searchParams.set('proposal_version',version);else u.searchParams.delete('proposal_version');
    if(u.href!==location.href)history[push?'pushState':'replaceState'](history.state,'',u);
  }
  clear(push=true){
    ++this.ticket;this.controller?.abort();this.current=null;this.selectedId=null;
    this.recent.value='';this.renderStart();this.routeTo(null,null,push);
  }
  useContext(detail){
    if(!this.ready)this.setup();
    this.clear(false);
    if(detail.question)this.question.value=detail.question;
    const options={...this.options.options(),context_id:detail.context_id||null,
      directions:detail.directions||[],set_id:detail.set_id||null,review_id:detail.review_id||null,novelty_id:detail.novelty_id||null};
    const tools=scopeTools(options,this.grant?'proposal':'trace',this.depth);
    this.options.root.replaceWith(tools.root);this.options=tools;
    if(this.grant){
      if(detail.trace_id&&![...this.reuse.options].some(x=>x.value===detail.trace_id))
        this.reuse.add(new Option(detail.question||'关联追查',detail.trace_id));
      this.reuse.value=detail.trace_id||'';this.saved.reuse=this.reuse.value;
    }
    this.persist();this.question.focus();
  }
  persist(){
    const value={question:this.question.value,depth:this.depth.value,request:this.request,workspace:this.workspace,
      options:this.options.options(),kind:this.kind?.value};
    if(this.grant){
      Object.assign(value,{idea:this.idea.value,files:this.files,reuse:this.reuse.value||this.saved.reuse||'',
        mapping:!this.template?this.saved.mapping:this.mapping.map(row=>({key:row.key,title:row.title.value,checked:row.on.checked,
          instruction:row.hint.value,min_chars:row.min.value,max_chars:row.max.value}))});
    }
    this.saved=value;
    this.draftMessage.textContent=storeDraft(this.draftKey,value)?'已暂存到当前标签页，刷新可恢复':'浏览器暂存失败，请保留此页面。';
  }
  setup() {
    this.historyTicket=0;
    this.draftKey='litreader:writing:'+this.route;
    const saved=this.saved=localDraft(this.draftKey);
    this.workspace=saved.workspace||uid();this.files=saved.files||[];this.request=saved.request;
    this.ready=true;const title=this.grant?'项目申报书':'深度追查';
    this.root.append(el('h1','',title));
    const grid=el('div','review-grid'),aside=el('aside','page-card review-controls'),panel=el('section','page-card');
    this.initError=el('div','ew-alert');this.sync=el('div','ew-alert');
    grid.append(aside,panel);this.root.append(this.initError,this.sync,grid);this.panel=panel;
    this.question=el('textarea','');this.question.rows=3;
    this.question.placeholder=this.grant?'填写拟申报的项目题目':'输入一个具体问题，例如：蜂窝结构的吸能与哪些几何参数有关？';
    this.depth=select([['standard','标准 · 12 篇 / 2 轮'],...budgets.slice(1)]);
    this.question.maxLength=20000;this.question.value=saved.question||'';this.depth.value=saved.depth||(this.grant?'writing':'standard');
    this.options=scopeTools(saved.options,this.grant?'proposal':'trace',this.depth);
    if(this.grant){
      this.kind=select(grantTypes);this.kind.value=saved.kind||'science';
      this.kind.onchange=()=>action(null,async()=>{
        const choice=this.kind.value;
        if(!this.files.some(f=>f.role==='template')){
          const data=await readerAPI('/proposals/template?kind='+choice);
          if(this.kind.value!==choice||this.files.some(f=>f.role==='template'))return;
          this.mapFields(data);
        }
        this.persist();
      });
      aside.append(field('申报类型',this.kind));
    }
    aside.append(field(this.grant?'项目题目':'研究问题',this.question),field('追查范围',this.depth),this.options.root);
    if(this.grant){
      this.idea=el('textarea','');this.idea.rows=5;this.idea.placeholder='说明要解决的问题、已有基础和计划采用的方法。';
      this.idea.maxLength=20000;this.idea.value=saved.idea||'';
      aside.append(field('项目设想、目标与拟开展的工作',this.idea));
      this.reuse=select([['','根据本项目问题追查']]);aside.append(field('文献证据包',this.reuse));
      const role=select([['template','Word 填写模板'],['guide','本次指南'],['team','团队成果或条件'],['data','实验数据与设备条件'],['requirements','工程需求与指标'],['example','往年申请书（体例参考）']]);
      const file=input('file');file.accept='.docx,.pdf,.md,.txt';
      role.onchange=()=>{file.accept=role.value==='template'?'.docx':'.docx,.pdf,.md,.txt';};
      role.onchange();
      this.fileList=el('div','writing-files');this.mappingBox=el('div','writing-map');
      const materials=el('details','writing-materials');
      materials.append(el('summary','','添加模板或项目材料'),field('材料用途',role),field('选择材料',file),btn('添加材料',async()=>{
        if(!file.files.length)throw Error('请先选择文件。');
        if(this.uploading)return;
        if(file.files[0].size>30*1024*1024)throw Error('材料请控制在 30 MB 以内。');
        if(this.files.length>=30&&!(role.value==='template'&&this.files.some(x=>x.role==='template')))throw Error('项目最多可关联 30 份材料。');
        const ticket=this.ticket;
        this.uploading=true;file.disabled=role.disabled=true;
        try{
          const data=new FormData();data.set('workspace',this.workspace);data.set('role',role.value);data.set('file',file.files[0]);
          const asset=await readerAPI('/proposals/materials',{method:'POST',body:data});
          if(asset.role==='template')this.files=this.files.filter(x=>x.role!=='template');
          if(!this.files.some(x=>x.id===asset.id))this.files.push(asset);
          this.renderFiles();file.value='';
          if(asset.role==='template'){
            this.mapFields(asset);
            if(ticket===this.ticket&&this.current&&!this.root.hidden)this.clear();
          }
          this.persist();
        }finally{this.uploading=false;file.disabled=role.disabled=false;}
      }),this.fileList);
      aside.append(materials);
      this.file=file;this.renderFiles();
      const template=this.files.find(x=>x.role==='template');
      if(template)this.mapFields(template,saved.mapping);
      this.reuse.onchange=()=>{this.saved.reuse=this.reuse.value;this.persist();};
    }
    this.create=btn(this.grant?'生成申报书':'开始追查',async()=>{
      if(this.sending)return;
      if(this.uploading||this.file?.files.length)throw Error('先点击“添加材料”上传所选文件，或清空文件选择。');
      const q=this.question.value.trim();if(!q)throw Error('请填写题目或问题。');
      const body={question:q,depth:['deep','intensive'].includes(this.depth.value)?'deep':'standard',options:this.options.options()};
      if(this.grant){
        body.options.grant_type=this.kind.value;
        if(this.reuse.value&&body.options.set_id)throw Error('请选择证据集合或已有追查中的一种。');
        if((this.saved.reuse&&!this.reuse.value)||this.reuse.selectedOptions[0]?.disabled)throw Error('请先确认可用的文献证据包。');
        if(!this.mapping.some(x=>x.on.checked))throw Error('请选定至少一个模板填写位置。');
        for(const row of this.mapping.filter(x=>x.on.checked)){
          if(!row.title.value.trim())throw Error('请选择栏目标题或取消勾选此栏。');
          if(!row.min.validity.valid||!row.max.validity.valid||(row.max.value&&Number(row.min.value)>Number(row.max.value)))
            throw Error('请核对“'+row.title.value+'”的最少和最多字数。');
        }
        Object.assign(body,{idea:this.idea.value.trim(),workspace:this.workspace,assets:this.files.map(x=>x.id),
        trace_id:this.reuse.value||null,mapping:this.mapping.filter(x=>x.on.checked).map(x=>({key:x.key,title:x.title.value,
          instruction:x.hint.value,min_chars:x.min.value?Number(x.min.value):null,max_chars:x.max.value?Number(x.max.value):null}))});
        if(!body.idea)throw Error('请填写项目设想。');}
      const fingerprint=JSON.stringify(body);
      if(!this.request||this.request.fingerprint!==fingerprint)this.request={fingerprint,id:uid()};
      this.persist();
      const epoch=++this.ticket;
      this.sending=true;
      try{
        const r=await readerAPI(this.api,{method:'POST',body:{...body,request_id:this.request.id}});
        this.request=null;this.persist();
        if(epoch===this.ticket&&!this.root.hidden)await this.load(r.id,true);
        else notice('任务已创建，可从历史任务中打开。');
        if(!this.root.hidden)await this.history();
      }finally{this.sending=false;}
    });
    this.create.className='button primary';
    this.recent=select([['','选择任务']]);this.recent.onchange=()=>action(null,()=>this.recent.value?this.load(this.recent.value,true):this.clear());
    this.draftMessage=el('p','help',saved.question?'已恢复当前标签页的填写内容。':'');
    aside.append(this.create,this.draftMessage,field('历史任务',this.recent));
    aside.oninput=e=>{if(e.target!==this.recent&&e.target.type!=='file')this.persist();};
    if(this.mappingBox)this.mappingBox.oninput=()=>this.persist();
    this.renderStart();
  }
  renderFiles(){
    this.fileList.replaceChildren();
    for(const asset of this.files){
      const row=el('div','writing-file');
      const remove=btn('移除',async()=>{
        if(asset.role==='template'){
          const template=await readerAPI('/proposals/template?kind='+this.kind.value);
          if(!this.files.includes(asset))return;
          this.mapFields(template);
        }
        this.files=this.files.filter(f=>f!==asset);this.renderFiles();this.persist();
      });
      const role={team:'团队材料',data:'数据与条件',requirements:'工程需求',example:'体例参考',guide:'申报指南',template:'模板'}[asset.role];
      row.append(el('span','',role+' · '+asset.name),remove);this.fileList.append(row);
    }
  }
  renderStart(){
    this.panel.replaceChildren();
    this.sync.replaceChildren();
    if(this.grant){
      this.panel.append(this.mappingBox);
      return;
    }
    this.panel.append(el('h2','','近期追查'));
    if(!this.sessions?.length){
      this.panel.append(el('p','muted','提交问题后，这里会显示检索路径、支持材料、分歧和缺口。已完成的证据可以直接用于综述。'));
    }
    for(const task of (this.sessions||[]).slice(0,10)){
      const entry=btn(task.question,()=>this.load(task.id,true));entry.className='writing-recent';
      entry.append(el('small','',names[task.execution_status]||'已保存'));this.panel.append(entry);
    }
  }
  mapFields(asset,saved=[]){
    this.template=asset;
    this.mapping=[];this.mappingBox.replaceChildren(el('h2','','申报书栏目'),el('p','muted','勾选本次要写的栏目，展开“栏目要求”可调整内容和字数。'));
    const add=(f,on=true)=>{if(this.mapping.some(m=>m.key===f.key))return;
      const yes=input('checkbox');yes.checked=on;const title=input();title.value=f.title;
      const hint=input(),min=input('number'),max=input('number');hint.value=f.instruction||'';min.value=f.min_chars||'';max.value=f.max_chars||'';
      min.min=max.min=1;this.mapping.push({key:f.key,on:yes,title,hint,min,max});
      yes.setAttribute('aria-label','写入 '+f.title);title.setAttribute('aria-label','栏目名称 '+f.title);
      title.maxLength=400;hint.maxLength=3000;
      const row=el('div','writing-field');row.append(yes,title);const constraints=el('details','');constraints.append(el('summary','','栏目要求'),
        field('写作要求',hint),field('最少字数',min),field('最多字数',max));row.append(constraints);this.mappingBox.append(row);};
    const allowed=new Set([...asset.fields,...asset.paragraphs].map(v=>v.key));
    for(const f of saved||[])if(allowed.has(f.key))add(f,f.checked);
    asset.fields.forEach(f=>add(f));
    const manual=select(asset.paragraphs.map(p=>[p.key,p.title]));
    if(asset.paragraphs.length){
      const other=el('div','writing-other');
      other.append(field('其他可填写位置',manual),btn('添加选中位置',async()=>{
        const p=asset.paragraphs.find(i=>i.key===manual.value);
        if(this.mapping.some(m=>m.key===manual.value))throw Error('所选位置已列在上方的栏目中。');
        if(p){add(p);this.mappingBox.append(other);this.persist();}
      }));this.mappingBox.append(other);
    }
  }
  async history(){
    const epoch=++this.historyTicket;
    const r=await readerAPI(this.api,{signal:AbortSignal.timeout(15000)});
    if(this.historyTicket!==epoch)return;
    this.sessions=r.sessions.sort((a,b)=>(b.updated_at||'').localeCompare(a.updated_at||''));
    this.recent.replaceChildren(new Option(this.grant?'新建申报书':'新建追查',''));
    for(const s of this.sessions)this.recent.add(new Option(s.question+' · '+(names[s.execution_status]||s.execution_status),s.id));
    if(!this.current&&!this.selectedId&&!this.grant)this.renderStart();
    if(this.selectedId)this.recent.value=this.selectedId;
    if(this.grant){
      const traces=await readerAPI('/evidence-traces',{signal:AbortSignal.timeout(15000)});
      if(this.historyTicket!==epoch)return;
      const saved=this.reuse.value||this.saved.reuse;
      this.reuse.replaceChildren(new Option('根据本项目问题追查',''));
      for(const s of traces.sessions.filter(s=>s.execution_status==='completed')){
        this.reuse.add(new Option(s.question,s.id));
      }
      if(saved){
        if(![...this.reuse.options].some(o=>o.value===saved)){
          const missing=new Option('原证据包已失效，请重新选择',saved);
          missing.disabled=true;this.reuse.add(missing);
        }
        this.reuse.value=saved;
      }
    }
  }
  async load(id,route=false,version=null,poll=false){
    if(!id)return;
    const ticket=++this.ticket;this.loading=ticket;
    this.controller?.abort();
    const controller=this.controller=new AbortController();
    const timer=setTimeout(()=>controller.abort(),25000);
    const current=()=>this.ticket===ticket&&!this.root.hidden;
    this.selectedId=id;
    if(route)this.routeTo(id,version,true);
    if(!poll){
      this.current=null;
      this.panel.replaceChildren(loading('正在加载任务…'));
      this.sync.replaceChildren();
    }
    try{
      const path=this.api+'/'+enc(id);
      const read=suffix=>readerAPI(path+suffix,{signal:controller.signal});
      const data=await read(version?'?version='+enc(version):'');
      if(!current())return;
      if(data.id!==id)throw Error('返回的任务与当前选择不一致，请重试。');
      this.sync.replaceChildren();
      if(poll&&data.updated_at&&this.current?.updated_at===data.updated_at&&this.current.execution_status===data.execution_status)return;
      this.current=data;this.recent.value=id;
      const option=[...this.recent.options].find(o=>o.value===id);
      if(option&&!version)option.textContent=data.question+' · '+(names[data.execution_status]||data.execution_status);
      this.renderTask(data);
      if(data.phase==='framework_review'&&data.execution_status==='awaiting_confirmation'){
        this.panel.append(framework(data,payload=>this.mutate(data,'confirm',payload)));return;
      }
      if(!['completed','draft'].includes(data.execution_status))return;
      if(this.grant){this.renderGrant(data);return;}
      const result=await read('?view=answer');
      if(current())this.renderAnswer(data,result);
    }catch(error){
      if(!current())return;
      const target=poll?this.sync:this.panel;
      target.replaceChildren(el('p','ew-error',issue(error)),btn('重新加载',()=>this.load(id,false,version)));
      if(!poll)target.append(btn(this.grant?'返回栏目设置':'返回追查列表',()=>this.clear()));
    }finally{
      clearTimeout(timer);if(this.loading===ticket)this.loading=null;
    }
  }
  async mutate(data,path,fields){
    if(this.sending||this.selectedId!==data.id)return;
    const ticket=++this.ticket;
    this.controller?.abort();
    this.sending=true;
    try{
      await readerAPI(this.api+'/'+enc(data.id)+'/'+path,{method:'POST',body:{expected_revision:data.revision,...fields}});
      if(this.ticket===ticket&&!this.root.hidden)await this.load(data.id);
      return true;
    }catch(error){
      if(this.ticket===ticket)this.sync.replaceChildren(el('p','ew-error',issue(error)),btn('获取最新版本',()=>this.load(data.id)));
      return false;
    }finally{this.sending=false;}
  }
  renderTask(data){
    const status=names[data.execution_status]||data.execution_status;
    const progress=[status];
    if(!['complete','completed'].includes(data.phase))progress.push(names[data.phase]||data.phase);
    if(this.grant){
      progress.push('第 '+data.version+' 版');
      if(data.section_count)progress.push('已写 '+data.sections_completed+' / '+data.section_count+' 栏');
      if(data.section_title)progress.push(data.section_title);
    }else{
      if(data.round_limit&&data.phase!=='decompose')progress.push('第 '+(data.round+1)+' / '+data.round_limit+' 轮');
      if(data.batch_count)progress.push('已核对 '+data.batches_checked+' / '+data.batch_count+' 批');
      progress.push(data.papers_checked+' 篇文献',data.evidence_count+' 条原文');
    }
    this.panel.replaceChildren(el('h2','',data.question),el('p','ew-status',progress.join(' · ')));
    if(data.error)this.panel.append(el('p','ew-error',issue(data.error)));
    const versions=data.versions||[];
    const latest=data.latest_version??versions.at(-1);
    const historical=this.grant&&latest!=null&&data.version!==latest;
    if(this.grant&&versions.length>1){
      const picker=select([...versions].reverse().map(v=>[String(v),'第 '+v+' 版'+(v===latest?'（当前）':'')]));
      picker.value=String(data.version);
      picker.onchange=()=>action(null,()=>this.load(data.id,true,Number(picker.value)===latest?null:picker.value));
      this.panel.append(field('查看申报书版本',picker));
      if(historical)this.panel.append(el('p','help','正在查看历史版本。切回当前版本可继续编辑。'));
    }
    const actions=el('div','inline-actions ew-actions');this.panel.append(actions);
    actions.append(btn(this.grant?'返回栏目设置':'返回追查列表',()=>this.clear()));
    for(const op of ['pause','resume','cancel']){
      if(op==='pause'&&!['queued','running'].includes(data.execution_status))continue;
      if(op==='resume'&&!['paused','failed'].includes(data.execution_status))continue;
      if(['completed','draft','cancelled'].includes(data.execution_status))continue;
      actions.append(btn({pause:'暂停',resume:'从断点继续',cancel:'取消任务'}[op],async()=>{
        if(op==='cancel'&&!confirm('取消本任务？取消后不能继续生成。'))return;
        return this.mutate(data,'control',{action:op});
      }));
    }
    if(this.grant&&data.trace_id){
      actions.append(link('查看关联追查','/reader/?view=trace&task='+enc(data.trace_id)));
    }
    if(data.context_id&&!historical)actions.append(btn('研究记录',()=>go('contexts',{id:data.context_id})));
    if(!['completed','draft'].includes(data.execution_status))return;
    if(data.map_coverage){const d=box('方向覆盖情况');d.append(coverageSummary(data.map_coverage));this.panel.append(d);}
    if(data.context_id&&!historical)this.panel.append(discoveryPanel(data.context_id));
    if(!this.grant&&this.onReview&&data.evidence_count>0){
      const use=btn('用这些证据写综述',()=>this.onReview(data));use.className='button primary';actions.append(use);
      actions.append(btn('用于申报书',()=>go('proposals',{trace_id:data.id,question:data.question,context_id:data.context_id})));
    }
    const draft=data.execution_status==='draft';
    for(const format of this.grant?['docx','md','json']:['md','json']){
      const suffix=this.grant?'&version='+data.version+(draft?'&allow_draft=true':''):'';
      const exportButton=btn(({docx:draft?'导出 Word 草稿':'导出 Word',md:'导出 Markdown',json:'证据清单'})[format],async()=>{
        const response=await fetch('/api/v1/reader'+this.api+'/'+enc(data.id)+'/export?format='+format+suffix);
        if(!response.ok){
          const reason=await response.json().catch(()=>({}));
          throw Error(issue(reason.detail?.message||reason.detail||reason.error?.message||'导出失败，请核对引用版本后重试。'));
        }
        const file=await response.blob();if(!file.size)throw Error('导出结果为空，请重试。');
        const a=link('',URL.createObjectURL(file));
        const name=data.question.replace(/[\\/:*?"<>|\u0000-\u001f]/g,' ').slice(0,65);
        a.download=name+(this.grant?' - 第'+data.version+'版':'')+(draft?' - 草稿':'')+'.'+format;
        document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(a.href),60000);
      });
      if(format==='docx')exportButton.className='button primary';
      actions.append(exportButton);
    }
  }
  renderAnswer(data,result){
    const evidence=new Map((result.citations||[]).map(r=>[r.id,r]));
    if(stops[data.stop_reason])this.panel.append(el('p','help',stops[data.stop_reason]));
    if(result.warnings?.length){
      const d=el('details','ew-warnings');d.append(el('summary','','来源与检索提示（'+result.warnings.length+'）'));
      for(const text of result.warnings)d.append(el('p','help',text));
      this.panel.append(d);
    }
    for(const sentence of result.answer){
      const prefix={inference:'综合推断 · ',gap:'证据缺口 · ',fact:''}[sentence.kind];
      const p=el('p','ew-answer',prefix+sentence.text);this.panel.append(p);
      for(const id of new Set(sentence.evidence)){
        const record=evidence.get(id);
        if(record)p.append(this.citation(record));
        else p.append(el('span','ew-error','这条引用未能定位，请刷新后核对。'));
      }
    }
    this.panel.append(el('h3','','子问题与证据覆盖'));
    for(const c of result.coverage){
      const item=el('details','ew-need');
      item.append(el('summary','',(names[c.status]||c.status)+' · '+c.question));
      for(const f of c.findings||[])item.append(el('p','',[f.reason,f.conditions].filter(Boolean).join(' · ')));
      this.panel.append(item);
    }
    const path=this.api+'/'+enc(data.id);
    const log=el('details','ew-need');log.append(el('summary','','查看检索路径与原文'));this.panel.append(log);
    const area=el('div');log.append(area);
    const pageOfEvidence=async(offset=0)=>{
      const page=await readerAPI(path+'?view=evidence&limit=30&offset='+offset);
      if(!log.isConnected)return;
      if(page.next_offset!=null&&page.next_offset<=offset)throw Error('证据分页未前进，请重试。');
      for(const r of page.items){
        const d=el('details','ew-quote');
        d.append(el('summary','',r.paper.title+' · 第 '+r.page+' 页'),el('blockquote','',r.source_exact_span),this.citation(r));
        area.append(d);
      }
      if(page.next_offset!=null){
        const more=btn('加载更多原文',async()=>{await pageOfEvidence(page.next_offset);more.remove();});area.append(more);
      }
    };
    const load=async()=>{
      area.replaceChildren(loading('正在读取检索路径…'));
      try{
        const res=await readerAPI(path+'?view=trace');
        if(!log.isConnected)return;
        area.replaceChildren();
        for(const round of res.items){
          area.append(el('h3','','第 '+(round.round+1)+' 轮'),el('p','',round.queries.join(' · ')));
          for(const item of round.paths){
            const source=el('details','ew-quote');source.append(el('summary','',item.title||item.paper_id));
            for(const card of item.cards||[])source.append(el('p','',(card.title||card.id)+' · '+(card.claim||'')));
            for(const layer of item.layers||[])source.append(el('p','muted',layer.path+' · '+layer.title+' · '+layer.text));
            area.append(source);
          }
        }
        area.append(el('h3','','原文依据'));await pageOfEvidence();
      }catch(e){area.replaceChildren(el('p','ew-error',issue(e)),btn('重试读取',load));}
    };
    log.ontoggle=()=>{if(log.open&&!area.childElementCount)load();};
  }
  citation(r){
    const label=r.paper.title+' · 第 '+r.page+' 页';
    if(r.reading_id)return btn(label,()=>this.reading.openID(r.reading_id,{page:r.page,bbox:r.bbox,node_id:r.node_id,card_id:r.card_id}));
    return btn(label,()=>this.reading.openFileEvidence(r.file_id,{...r,title:r.paper.title}));
  }
  supplement(s){
    const panel=box('补交材料，更新指定栏目'),list=el('div','ux-stack'),output=el('p','ux-muted');
    const files=input('file'),role=select([['team','团队成果或条件'],['data','实验数据与设备条件']]);
    files.accept='.docx,.pdf,.md,.txt';files.multiple=true;
    const picks=[];
    for(const f of s.body_fields){
      const data=s.drafts[f.key],n=data?.missing?.length||0;
      const line=el('label','ux-check'),check=input('checkbox');
      line.append(check,document.createTextNode(f.title+(n?' · 有 '+n+' 条待补说明':'')));list.append(line);
      picks.push({key:f.key,check,n});
    }
    const toggle=el('div','ux-toolbar');
    toggle.append(btn('选择有待补说明的栏目',()=>picks.forEach(x=>x.check.checked=!!x.n)),
                  btn('全选',()=>picks.forEach(x=>x.check.checked=true)),btn('清空',()=>picks.forEach(x=>x.check.checked=false)));
    let key=uid();
    const reset=()=>key=uid();
    panel.onchange=reset;
    panel.append(el('p','ux-muted','保留现有目录、论证框架和原文依据。只重新撰写勾选的栏目，再核对全稿。上一版可随时查看。'),
        field('补充材料类型',role),field('选择补充材料（支持多选）',files),toggle,list,output);
    panel.append(btn('提交材料并核对所选栏目',async()=>{
      const keys=picks.filter(x=>x.check.checked).map(x=>x.key),chosen=Array.from(files.files);
      if(!chosen.length||!keys.length)throw Error('请选择材料和受影响的栏目。');
      files.disabled=role.disabled=true;
      const request=key,identity=this.ticket,ids=[];
      try{
        for(const [i,f] of chosen.entries()){
          output.textContent='读取材料 '+(i+1)+' / '+chosen.length;
          const data=new FormData();data.set('workspace',s.workspace);data.set('role',role.value);data.set('file',f);
          const result=await readerAPI('/proposals/materials',{method:'POST',body:data});
          if(!panel.isConnected||this.ticket!==identity||key!==request){output.textContent='选择已变动，没有开始写作。';return;}
          ids.push(result.id);
        }
        output.textContent='正在创建新版本…';
        if(!await this.mutate(s,'supplement',{assets:ids,sections:keys,request_id:request}))output.textContent='未创建版本，请检查提示。';
      }catch(e){output.textContent=e.message;throw e;}
      finally{files.disabled=role.disabled=false;}
    }));
    return panel;
  }
  renderGrant(s){
    const latest=s.latest_version??s.versions?.at(-1);
    const canEdit=!latest||latest===s.version;
    const caveats=[...new Set([...(s.missing||[]),...(s.options&&Array.isArray(s.missing)?[]:s.matrix.gaps||[]),
      ...Object.values(s.drafts).flatMap(d=>d.missing||[])])];
    if(canEdit){
      const editor=box('语言审查、局部编辑与版本对照');
      editor.ontoggle=()=>{if(editor.open&&editor.childElementCount===1)editor.append(writingPanel(s,true,()=>this.load(s.id)));};
      this.panel.append(editor);
    }
    if(caveats.length){
      const warnings=el('details','ew-warnings'),grouped=new Map();
      warnings.append(el('summary','','待补材料与说明（'+caveats.length+'）'));
      for(const f of s.sections){
        const item=s.drafts[f.key];if(!item)continue;
        for(const msg of [...(item.missing||[]),...item.paragraphs.flat().filter(p=>p.kind==='gap').map(p=>p.text)]){
          if(!grouped.has(msg))grouped.set(msg,[]);grouped.get(msg).push(f.title);
        }
      }
      const search=input('search'),items=el('div','ux-stack');
      search.placeholder='按栏目或关键词查找，如设备、预算';search.setAttribute('aria-label','筛选待补说明');
      const draw=()=>{
        items.replaceChildren();const buckets=new Map(),term=search.value.trim().toLowerCase();
        for(const gap of caveats){
          const title=[...new Set(grouped.get(gap)||[])].join(' / ')||'整份申请书';
          if(!(title+gap).toLowerCase().includes(term))continue;
          if(!buckets.has(title))buckets.set(title,[]);buckets.get(title).push(gap);
        }
        for(const [title,rows] of buckets){
          const group=box(title+' · '+rows.length+' 条',!!term||buckets.size===1);
          for(const gap of rows)group.append(el('p','',gap));items.append(group);
        }
        if(!buckets.size)items.append(el('p','ux-muted','没有找到匹配的说明。'));
      };
      search.oninput=draw;draw();warnings.append(search,items);this.panel.append(warnings);
    }
    if(canEdit&&s.options&&s.workspace&&s.body_fields?.length)this.panel.append(this.supplement(s));
    for(const [index,obj] of s.matrix.objectives.entries()){
      const key='litreader:grant-edit:'+s.id+':'+s.version+':'+index;
      const draft=localDraft(key);
      const d=el('details','ew-need');d.append(el('summary','',(canEdit?'调整目标 · ':'查看目标 · ')+obj.objective));
      const fields={};
      for(const [id,name] of s.grant_type?goalFields(s):labels){
        const t=el('textarea');t.value=canEdit?draft[id]??obj[id]:obj[id];
        t.readOnly=!canEdit;fields[id]=t;d.append(field(name,t));
      }
      d.append(el('p','muted','涉及栏目：'+s.sections.filter(f=>obj.sections.includes(f.key)).map(f=>f.title).join('、')));
      if(canEdit){
        const values=()=>Object.fromEntries(Object.entries(fields).map(([id,t])=>[id,t.value]));
        const note=el('p','help',Object.keys(draft).length?'已恢复本次修订的暂存内容。':'');
        d.oninput=()=>{note.textContent=storeDraft(key,values())?'已暂存本次修订':'本次修改未能暂存，请保留此页。';};
        d.append(note,btn('修订并更新相关章节',async()=>{
          const changes={...obj,...values()};
          if(Object.values(values()).some(value=>!value.trim()))throw Error('请先填写完整目标及验证指标。');
          if(await this.mutate(s,'revise',{objective:index,changes}))storeDraft(key,null);
        }));
      }
      this.panel.append(d);
    }
    for(const f of s.sections){
      const draft=s.drafts[f.key];if(!draft)continue;
      this.panel.append(el('h3','',f.title));
      const body=draft.paragraphs.flat();
      const n=body.reduce((total,r)=>total+[...r.text.trim()].length,0);
      const facts=body.filter(r=>r.kind==='literature'),bound=facts.filter(r=>r.refs?.length).length;
      this.panel.append(el('p','ux-muted',n+' 字'+(f.max_chars?' / 上限 '+f.max_chars+' 字':'')+
        (facts.length?' · 文献陈述已绑定 '+bound+' / '+facts.length:'')+
        (draft.missing?.length?' · 待补说明 '+draft.missing.length+' 条':'')));
      for(const para of draft.paragraphs){
        const text=para.map(st=>st.text).join('');
        this.panel.append(el('p','ew-answer',text));
        const ids=[...new Set(para.flatMap(st=>st.refs))];if(!ids.length)continue;
        const details=el('details','ew-quote'),area=el('div');
        details.append(el('summary','','核对本段依据（'+ids.length+'）'),area);this.panel.append(details);
        const load=async()=>{
          area.replaceChildren(loading('正在核对本段来源…'));
          try{
            const content=document.createDocumentFragment();
            for(const ref of ids){
              const src=await readerAPI('/proposals/'+enc(s.id)+'/sources/'+enc(ref)+'?version='+s.version);
              if(!details.isConnected)return;
              content.append(el('blockquote','',src.source_exact_span||src.text));
              if(src.role==='literature')content.append(this.citation(src));
              else content.append(el('p','muted',src.name+' · '+src.location));
            }
            area.replaceChildren(content);
          }catch(error){area.replaceChildren(el('p','ew-error',issue(error)),btn('重试核对',load));}
        };
        details.ontoggle=()=>{if(details.open&&!area.childElementCount)load();};
      }
    }
  }
  async poll(){
    if(!this.current||!['running','queued'].includes(this.current.execution_status)||
       this.busy||this.loading||this.sending||this.root.hidden||this.current.id!==this.selectedId)return;
    this.busy=true;
    try{await this.load(this.current.id,false,null,true);}finally{this.busy=false;}
  }
}
