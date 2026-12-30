import {readerAPI} from './api.js';
import {$, el, loading, list, notice, action, downloadJSON, id} from './ui.js';

const stageNames = {outline:'目录与证据需求',section_screen:'章节原文核对',candidate_screen:'联网候选初筛',common:'通用要求',cards:'知识卡与页面检查',layers:'L0–L4 分层解读',plan:'综述规划',draft:'逐段正文',audit:'逐句审核',repair:'修订'};
const functionNames = {frame:'界定问题',report:'报告证据',explain:'解释机制',compare:'比较',synthesize:'综合',qualify:'限定范围',transition:'衔接'};
const defaultsLabels = {language:'默认语言',min_chars:'最少字数',max_chars:'最多字数',target_papers:'目标篇数',auto_download:'自动下载并处理候选',max_downloads:'每轮自动下载上限',max_replenish_rounds:'自动补检轮数',screen_model:'题录初筛模型',screen_reasoning_effort:'初筛思考等级',model:'全文解读模型',reasoning_effort:'解读思考等级',concurrency:'全文同时解读上限（1–32）'};
const settingsDraft='litreader:settings-draft';
const maxima={min_chars:100000,max_chars:100000,target_papers:200,max_downloads:100,max_replenish_rounds:10,concurrency:32};
function settingsError(error){
  const message=error.message||'配置请求失败';
  if(message.includes('PROFILE_REVISION_CONFLICT'))return '其他窗口已保存新版本。你的编辑仍在这里，可先导出草稿，再重新读取最新配置。';
  if(message.includes('PROFILE_INVALID')||message.includes('NOVELTY_'))return '配置格式或取值不正确。请核对必填项与数值范围。'+message;
  return message;
}
export class SettingsWorkspace {
  constructor({onDefaults, onStatus, onBatch, applyReview}) {
    this.onDefaults = onDefaults; this.onStatus = onStatus; this.onBatch = onBatch; this.applyReview = applyReview; this.dirty = false;
    $('config-save').onclick = () => this.editOperation(()=>this.save());
    $('config-reset').onclick = () => this.editOperation(async () => {
      if(!confirm('将恢复全部默认配置并保存为新版本，当前未保存的编辑会被替换。继续吗？'))return;
      this.accept(await readerAPI('/config/reset', {method:'POST',body:{expected_revision:this.envelope.revision}}));
      this.forgetDraft();notice('默认配置已恢复并保存为新版本。');
    });
    $('config-export').onclick = () => downloadJSON(this.dirty || this.extended ? this.profile : this.envelope, this.dirty ? 'reader-profile-draft.json' : 'reader-profile-v' + this.envelope.revision + '.json');
    $('config-import').onchange=()=>this.editOperation(async()=>{
      try{await this.importFile($('config-import').files?.[0]);}finally{$('config-import').value='';}
    });
    $('template-add').onclick = () => { const template = {id: 'custom_' + id().replaceAll('-','_'), name:'自定义段落', description:'按研究问题组织证据，解释结果并保留限制。', functions:['frame','report','qualify'], required_functions:['frame','qualify']}; this.profile.templates.push(template); this.renderTemplates(); this.changed(); };
    $('refresh-status').onclick = () => action($('refresh-status'), () => this.refreshStatus());
    $('codex-login').onclick = () => action($('codex-login'), async () => { const result = await readerAPI('/codex/login', {method:'POST'}); notice(result.message || '登录已启动，请在浏览器中完成登录。'); });
    $('translation-install').onclick = () => action($('translation-install'), async () => { await readerAPI('/translation/install', {method:'POST'}); await this.onBatch?.(); notice('已安排英中离线模型安装，可在文献处理页查看进度。'); });
    $('config-apply-review').onclick = () => action($('config-apply-review'), async () => { if (this.dirty) await this.save(); await this.applyReview(); });
    const reload = el('button', 'text-button full', '重新读取已保存配置'); reload.id = 'config-reload';
    reload.onclick=()=>action(null,()=>this.load(true));$('config-reset').after(reload);
    this.problem=el('div','settings-problem');this.problem.hidden=true;
    this.problem.setAttribute('role','alert');$('config-dirty').after(this.problem);
    this.content=$('config-defaults').closest('.page-card').parentElement;
    const sections=el('nav','settings-nav');sections.setAttribute('aria-label','设置分区');
    for(const [target,name] of [['config-defaults','常用选项'],['prompt-fields','阶段提示词'],['template-fields','段落模板'],['config-preview','配置预览']]){
      const jump=el('button','text-button',name);jump.type='button';
      jump.onclick=()=>{
        if(target==='config-preview')$(target).closest('details').open=true;
        $(target).closest('.page-card').scrollIntoView({block:'start'});
      };
      sections.append(jump);
    }
    this.content.prepend(sections);
    this.institution=el('details','page-card institution-settings');
    this.institution.id='institution-settings';
    this.institution.innerHTML=`
      <summary>学校与机构登录</summary>
      <form class="institution-form">
        <label>学校或机构名称<input name="school" maxlength="200"></label>
        <label>Shibboleth 机构标识（可选）<input name="entity" maxlength="2048" type="url" placeholder="https://sso.example.edu/idp/shibboleth"></label>
        <p class="help">使用机构直达登录时，填写图书馆提供的 entityID。校园网访问或在出版平台手动选择学校时可留空。</p>
        <div class="inline-actions">
          <button type="submit" class="button secondary">保存机构设置</button>
          <button type="button" class="text-button">重新读取</button>
        </div>
        <p class="help" role="status"></p>
      </form>`;
    this.institution.ontoggle=()=>{
      if(this.institution.open&&!this.institutionRevision)this.institutionRequest(false);
    };
    this.institution.querySelector('button[type=button]').onclick=()=>this.institutionRequest(false);
    this.institution.querySelector('form').onsubmit=e=>{
      e.preventDefault();
      this.institutionRequest(true);
    };
    $('settings-status').closest('.page-card').after(this.institution);
    this.setBusy(false);
  }
  showInstitution(){
    this.institution.open=true;
    this.institution.scrollIntoView({block:'center'});
  }
  async institutionRequest(save){
    if(this.loadingInstitution || (save&&!this.institutionRevision))return;
    this.loadingInstitution=true;
    const form=this.institution.querySelector('form');
    const message=form.querySelector('[role=status]');
    message.textContent=save?'正在保存…':'正在读取…';
    const {school,entity}=form.elements;
    for(const field of form.elements)field.disabled=true;
    try{
      const options=save?{method:'PUT',body:{
        name:school.value,entity_id:entity.value,expected_revision:this.institutionRevision
      }}:{};
      const profile=await readerAPI('/institution',options);
      this.institutionRevision=profile.revision;
      school.value=profile.name;
      entity.value=profile.entity_id;
      message.textContent=save?'机构设置已保存，下次打开登录入口时生效。':'';
    }catch(error){
      message.textContent=error.message;
    }finally{
      for(const field of form.elements)field.disabled=false;
      form.querySelector('button[type=submit]').disabled=!this.institutionRevision;
      this.loadingInstitution=false;
    }
  }
  setBusy(busy){
    this.busy=busy;
    for(const id of ['config-import','config-reset','config-export','config-save','template-add'])$(id).disabled=busy||!this.profile;
    $('config-reload').disabled=busy;
    this.content.inert=busy;
  }
  forgetDraft(){try{sessionStorage.removeItem(settingsDraft);}catch{}}
  async editOperation(work){
    if(this.busy)return;
    this.setBusy(true);this.problem.hidden=true;
    try{return await work();}
    catch(error){
      this.problem.hidden=false;this.problem.textContent=settingsError(error);
      notice(this.problem.textContent,true);
    }finally{this.setBusy(false);}
  }
  async load(discard=false){
    if(this.loading)return this.loading;
    if(discard&&this.dirty&&!confirm('重新读取将放弃本页未保存的修改，继续吗？'))return;
    this.loading=this.editOperation(async()=>{
      if(!this.profile)$('prompt-fields').replaceChildren(loading('读取可编辑配置…'));
      let value;
      try{value=await readerAPI('/config',{signal:AbortSignal.timeout(15000)});}
      catch(e){
        if(!this.profile)$('prompt-fields').replaceChildren(el('p','help','未能载入配置，请点击“重新读取已保存配置”。'));
        throw e;
      }
      this.accept(value);
      if(discard){this.forgetDraft();return;}
      let draft;
      try{draft=JSON.parse(sessionStorage.getItem(settingsDraft));}catch{return;}
      if(!draft?.profile)return;
      if(draft.revision===value.revision&&draft.hash===value.hash){
        this.useDraft(draft.profile);$('config-dirty').textContent='已恢复当前标签页的编辑。保存新版本后生效。';
      }else{
        const exportDraft=el('button','text-button','导出之前的草稿');
        exportDraft.onclick=()=>downloadJSON(draft.profile,'reader-profile-draft.json');
        this.problem.hidden=false;this.problem.replaceChildren(el('p','','已有更新的配置，已载入保存版本。'),exportDraft);
      }
    });
    try{return await this.loading;}finally{this.loading=null;}
  }
  accept(envelope) {
    this.envelope = envelope; this.profile = structuredClone(envelope.profile); this.dirty = false;
    if(envelope.extensions)this.extensions=structuredClone(envelope.extensions);
    const extended=this.extended=this.addExtensions();
    $('config-version').textContent = '版本 ' + envelope.revision + ' · ' + (envelope.hash || '').slice(0,8); $('config-dirty').textContent = '已保存。后续任务使用此版本。';
    this.renderDefaults(); this.renderPrompts(); this.renderTemplates(); this.preview(); this.onDefaults?.(this.profile.defaults);
    if(extended)$('config-dirty').textContent='已载入原配置及查新默认项；保存时合并为新版本，旧快照保持有效。';
  }
  addExtensions(){if(!this.extensions?.novelty)return false;if(this.profile.novelty){let changed=false;for(const key of ['gap','clarify','assessment','assessment_select'])if(!this.profile.novelty[key]&&this.extensions.novelty[key]){this.profile.novelty[key]=this.extensions.novelty[key];changed=true;}return changed;}this.profile.novelty=structuredClone(this.extensions.novelty);this.profile.planning||=structuredClone(this.extensions.planning);this.profile.schema_version='reader-profile-1.2';return true;}
  changed() {
    this.dirty=true;
    const {revision,hash}=this.envelope;
    try{
      sessionStorage.setItem(settingsDraft,JSON.stringify({revision,hash,profile:this.profile}));
      $('config-dirty').textContent='修改已暂存于当前标签页。保存新版本后生效。';
    }catch{$('config-dirty').textContent='未能暂存修改，请及时保存或导出。';}
    this.preview();
  }
  useDraft(profile){
    this.profile=structuredClone(profile);
    this.addExtensions();this.renderDefaults();this.renderPrompts();this.renderTemplates();this.changed();
  }
  preview() { $('config-preview').textContent = JSON.stringify(this.profile, null, 2); }
  async save() {
    if (!this.profile) return;
    for(const input of this.content.querySelectorAll('input[type=number]')){
      if(!input.validity.valid){
        const group=input.closest('details');if(group)group.open=true;
        input.scrollIntoView({block:'center'});
        throw Error((input.labels[0]?.textContent||'数值')+'须填写 '+input.min+'–'+input.max+' 范围内的整数。');
      }
    }
    const {min_chars,max_chars}=this.profile.defaults;
    if(max_chars<min_chars)throw Error('最多字数不能小于最少字数。');
    const result = await readerAPI('/config', {method:'PUT',body:{profile:this.profile,expected_revision:this.envelope.revision}});
    this.accept(result);this.forgetDraft();notice('配置版本 ' + result.revision + ' 已保存，后续任务将使用新要求。'); return result;
  }
  async importFile(file) {
    if (!file) return; if (file.size > 2 * 1024 * 1024) throw new Error('配置文件过大。请选择 2 MB 以内的 JSON 文件。');
    let value;
    try{value=JSON.parse((await file.text()).replace(/^\uFEFF/,''));}
    catch{throw Error('文件不是有效的 JSON 配置，请检查文件内容。');}
    const profile=value?.profile||value;
    if(!profile||typeof profile!=='object')throw Error('未找到有效配置。');
    if (!['reader-profile-1.0','reader-profile-1.1','reader-profile-1.2','reader-profile-1.3'].includes(profile.schema_version) || !profile.reading || !profile.review || !Array.isArray(profile.templates) || !profile.defaults) throw new Error('配置格式不正确。请使用本阅读器导出的配置。');
    const verified=await readerAPI('/config/validate',{method:'POST',body:{profile,expected_revision:this.envelope.revision}});
    if(!verified.profile)throw Error('服务没有返回已校验的配置。');
    if(this.dirty&&!confirm('导入将替换当前未保存的编辑，继续吗？'))return;
    this.useDraft(verified.profile);notice('配置已导入编辑区，检查后保存即可生效。');
  }
  renderDefaults() {
    const root = $('config-defaults'); root.replaceChildren();
    Object.keys(defaultsLabels).filter(key=>key in this.profile.defaults).forEach(key=>{
      const value=this.profile.defaults[key];
      const field = el('div'), label = el('label', '', defaultsLabels[key] || key); const inputID = 'default-' + key; label.htmlFor = inputID; let input;
      if (['language','reasoning_effort','screen_reasoning_effort'].includes(key)) {
        input = el('select'); const options = key === 'language' ? [['zh','中文'],['en','English']] : [['low','较低'],['medium','中等'],['high','高'],['xhigh','更高'],['max','最高']];
        options.forEach(([code,name]) => { const option = el('option', '', name); option.value = code; input.append(option); }); input.value = value;
      } else if (typeof value === 'boolean') {
        input = el('select'); [['false','关闭 · 先查看候选'],['true','开启 · 自动下载并处理']].forEach(([code,name]) => { const option = el('option', '', name); option.value = code; input.append(option); }); input.value = String(value);
      } else { input = el('input'); input.value = value; input.type = typeof value === 'number' ? 'number' : 'text'; if (input.type === 'number') { input.min = key === 'max_replenish_rounds' ? '0' : '1'; input.step = '1'; } }
      input.id = inputID;
      if(input.type==='number'){input.required=true;input.max=maxima[key];}
      if(key.endsWith('model')){input.required=true;input.maxLength=120;input.placeholder='输入当前账号可用的模型标识';}
      input.oninput = input.onchange = () => { this.profile.defaults[key] = typeof value === 'boolean' ? input.value === 'true' : typeof value === 'number' ? input.value===''?'':Number(input.value) : input.value; this.changed(); };
      field.append(label,input); root.append(field);
    });
  }
  renderPrompts() {
    const root = $('prompt-fields'); root.replaceChildren();
    [['reading','文献阅读'],['planning','历史流程 · 目录规划与章节筛选'],['review','历史流程 · 文献综述'],['novelty','命题查新与完善建议']].filter(([key])=>this.profile[key]).forEach(([section,heading]) => {
      const group = el('details', 'prompt-group'); group.open = section === 'reading'; group.append(el('summary', '', heading));
      Object.entries(this.profile[section]).forEach(([stage,value]) => {
        if(stage==='options'){
          const labels={local_limit:'查新首批召回篇数',batch_size:'每批比对篇数',candidate_limit:'每轮候选池上限',max_seeds:'每轮引用种子上限',max_downloads:'每轮新文献上限',max_rounds:'自动补检轮数'};
          const maxima={local_limit:100,batch_size:5,candidate_limit:20,max_seeds:3,max_downloads:10,max_rounds:2};
          Object.entries(value).forEach(([key,number])=>{const field=el('div','prompt-field'),label=el('label','',labels[key]),input=el('input');input.type='number';input.min=key==='max_rounds'?0:1;input.max=maxima[key];input.value=number;input.id='novelty-default-'+key;label.htmlFor=input.id;input.onchange=()=>{this.profile.novelty.options[key]=Number(input.value);this.changed();};field.append(label,input);group.append(field);});return;
        }
        const novelNames={assessment_select:'最接近研究的选择',assessment:'证据综合与查新结论',clarify:'指标与条件澄清',gap:'资料缺口生成',decompose:'命题拆解',compare:'异同比对',advice:'不足与验证建议',candidate_screen:'查新候选初筛'};
        const field = el('div', 'prompt-field'), label = el('label', '', (section==='novelty'?novelNames[stage]:null)||stageNames[stage] || stage), textarea = el('textarea'); textarea.rows = stage === 'common' ? 5 : 7;
        textarea.value = value; textarea.id = 'prompt-' + section + '-' + stage; label.htmlFor = textarea.id;
        textarea.oninput = () => { this.profile[section][stage] = textarea.value; this.changed(); };
        const preview = el('details'), summary = el('summary', 'help', '预览此阶段的有效提示词'), content = el('pre', 'code-preview');
        const update = () => { content.textContent = stage === 'common' ? this.profile[section].common : this.profile[section].common + '\n\n' + this.profile[section][stage]; };
        preview.append(summary,content); preview.addEventListener('toggle', update); field.append(label,textarea,preview); group.append(field);
      }); root.append(group);
    });
  }
  renderTemplates() {
    const root = $('template-fields'); root.replaceChildren();
    this.profile.templates.forEach((template,index) => {
      const section = el('article', 'template-editor'), heading = el('div', 'section-heading'); heading.append(el('h3', '', template.name || template.id));
      const remove = el('button', 'text-button', '删除'); remove.disabled = this.profile.templates.length <= 1; remove.onclick = () => { this.profile.templates.splice(index,1); this.renderTemplates(); this.changed(); }; heading.append(remove); section.append(heading);
      [['name','模板名称',false],['description','段落要求 / 固定句式',true]].forEach(([key,caption,multiline]) => {
        const input = el(multiline ? 'textarea' : 'input'); input.value = template[key] || ''; input.id = 'template-' + index + '-' + key; if (multiline) input.rows = 3;
        const label = el('label', '', caption); label.htmlFor = input.id;
        input.oninput = () => { template[key] = input.value; this.changed(); if (key === 'name') heading.querySelector('h3').textContent = input.value; }; section.append(label,input);
      });
      section.append(el('label', '', '段落功能 · 勾选使用'));
      const functions = el('div', 'template-functions');
      Object.entries(functionNames).forEach(([code,name]) => {
        const label = el('label', 'checkbox-label'), check = el('input'); check.type = 'checkbox'; check.checked = list(template.functions).includes(code);
        check.onchange = () => {
          if (check.checked) template.functions.push(code); else { template.functions = template.functions.filter(value => value !== code); template.required_functions = template.required_functions.filter(value => value !== code); }
          this.renderTemplates(); this.changed();
        }; label.append(check,el('span','',name)); functions.append(label);
      }); section.append(functions,el('label','', '功能顺序 · 使用箭头调整'));
      const order = el('div', 'template-order'); list(template.functions).forEach((code,position) => {
        const chip = el('span','',functionNames[code] || code);
        [['←',-1],['→',1]].forEach(([symbol,direction]) => {
          const move = el('button','',symbol); move.disabled = position + direction < 0 || position + direction >= template.functions.length; move.setAttribute('aria-label','向' + (direction < 0 ? '前' : '后') + '移动' + functionNames[code]);
          move.onclick = () => { const next = position + direction; [template.functions[position],template.functions[next]] = [template.functions[next],template.functions[position]]; this.renderTemplates(); this.changed(); }; chip.append(move);
        }); order.append(chip);
      }); section.append(order,el('label','', '必需功能 · 每段必须包含'));
      const required = el('div', 'template-functions'); list(template.functions).forEach(code => { const label = el('label','checkbox-label'), check = el('input'); check.type = 'checkbox'; check.checked = list(template.required_functions).includes(code);
        check.onchange = () => { template.required_functions = check.checked ? [...template.required_functions,code] : template.required_functions.filter(value => value !== code); this.changed(); }; label.append(check,el('span','',functionNames[code] || code)); required.append(label); }); section.append(required); root.append(section);
    });
  }
  async refreshStatus() {
    if(this.checking)return this.checking;
    this.checking=readerAPI('/status',{signal:AbortSignal.timeout(18000)});
    try{
      const status=await this.checking;
      this.renderStatus(status);this.onStatus?.(status);return status;
    }catch(e){
      $('settings-status').replaceChildren(el('p','settings-problem','状态读取失败，请检查本机服务后重试。'));
      const badge=$('service-status');badge.classList.remove('ready');badge.classList.add('attention');
      badge.querySelector('span').textContent='连接异常';badge.title='状态暂时不可用，点击检查连接';
      throw e;
    }finally{this.checking=null;}
  }
  renderStatus(status) {
    this.status = status; const root = $('settings-status'); root.replaceChildren();
    const codex = status.codex || {}, translation = status.translation || {}, index = status.index || {};
    const rows = [
      ['Codex',codex.ready ? '已登录 · 可执行任务' : codex.installed ? '等待登录' : 'CLI 未安装',
       codex.ready ? '' : !codex.installed ? '请让本机 Agent 安装 Codex CLI，重启文献库后登录。' :
       codex.error?.startsWith('CODEX_STATUS_FAILED') ? '检测失败，请检查 Codex 命令后刷新连接状态。' : '点击下方登录，完成浏览器授权后刷新状态。'],
      ['离线翻译（可选）',translation.ready ? '英中双向模型已就绪' : translation.available===false ? '组件未安装' : '待安装模型',
       translation.available===false ? '需要划词翻译时，请让 Agent 在安装目录运行 setup-reader.ps1，再刷新状态。' : list(translation.missing_pairs).join('、') || translation.error],
      ['文献索引',(index.papers ?? index.paper_count ?? 0) + ' 篇 · ' + (index.chunks ?? index.chunk_count ?? 0) + ' 个片段' + (index.refreshing?' · 更新中':''), index.error],
    ];
    rows.forEach(([name,state,detail]) => { const row = el('div'); row.append(el('strong','',name + ' · ' + state)); if (detail) row.append(el('small','',detail)); root.append(row); });
    $('translation-install').textContent = translation.ready ? '检查 / 补装离线模型' : '安装英中离线翻译模型';
    $('translation-install').hidden = translation.available===false;
    $('codex-login').disabled = !codex.installed; $('codex-login').textContent = codex.ready ? '重新登录 Codex ↗' : '登录 Codex ↗';
  }
}
