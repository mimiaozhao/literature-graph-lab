import {$,el,list,id,action,notice,enc,evidenceButton,title} from './ui.js';
import {readerAPI} from './api.js';
import {numbered,renderOutline} from './outline.js';

const lines=value=>value.split('\n').map(x=>x.trim()).filter(Boolean);
const labels={local_search:'本地检索',collecting:'读取已有证据',screening:'语义核对',coverage_check:'核对已选文献的证据覆盖',ready:'已完成',discovery_graph:'扩展参考与被引文献',discovery_topic:'联网检索',candidate_screening:'候选初筛',downloading:'下载与处理',waiting_user:'需要继续'};
const verdicts={direct:'直接证据',background:'背景／方法',needs_review:'待核查',excluded:'不适用'};

export class ResearchPanel {
  constructor(workspace){this.w=workspace;this.materials=new Map();this.sectionDetails=new Map();this.editorKey=null;}
  async call(path,body={},method='POST'){
    const session=await readerAPI('/reviews/'+enc(this.w.session.id)+path,{method,body});
    this.w.setSession(session);this.w.render();return session;
  }
  render(){
    const session=this.w.session,r=session.research;
    this.w.renderFlow();
    this.w.renderProgress();
    $('review-start').hidden=true;$('review-include').hidden=true;$('review-replenish').hidden=true;$('review-refresh-corpus').hidden=true;
    $('review-candidates').closest('[data-review-panel]').hidden=true;
    const minimum=r.target_papers??session.target_papers, selectedCount=r.selected_reading_count??new Set(list(r.sections).flatMap(s=>list(s.selected))).size;
    const gap=Math.max(0,minimum-selectedCount);
    $('review-warnings').replaceChildren();$('review-corpus-count').textContent=`已选 ${selectedCount} / 最低 ${minimum} 篇（跨章节去重）${r.source_reading_ids ? ` · 限定 ${r.source_reading_ids.length} 篇，自动补检已关闭` : ''}`;
    const root=$('review-outline');root.replaceChildren();
    $('review-stage').textContent=r.confirmed_hash?'已确认目录':r.outline?'待确认目录':r.phase==='outline_generating'?'目录生成中':'目录尚未完成';
    if(r.outline){
      numbered(r.outline.nodes).forEach(n=>{const node=el('section','outline-section');node.dataset.level=n.level;
        node.append(el('h3','outline-heading',n.label+'　'+n.title),el('p','outline-summary',n.summary),el('p','help','本节问题：'+n.question));
        n.needs.forEach(need=>node.append(el('p','help','需要证据：'+need.description+' · 至少 '+need.min_papers+' 篇')));root.append(node);});
      root.append(this.editor(session));
      if(r.phase==='outline_review'){
        const confirm=el('button','button primary','确认目录并开始按章节检索');confirm.disabled=!!this.w.parametersDirty;confirm.onclick=()=>action(confirm,()=>this.call('/research-outline/confirm',{expected_revision:r.revision,outline_hash:r.outline_hash}));root.append(confirm);
      }
    }else root.append(el('p','help','正在根据主题规划目录与证据需求；确认前不会检索或下载文献。'));
    const corpus=$('review-corpus');corpus.replaceChildren();
    corpus.append(el('p',gap?'warning-box':'help',gap?`至少纳入并实际引用 ${minimum} 篇不同论文；目前还差 ${gap} 篇，未达标不能生成综述。`:`已选文献满足最低 ${minimum} 篇；论证计划和正文还会核对实际引用篇数。`));
    corpus.append(el('p','help',session.source_policy==='local_only'?'本次固定使用现有本地文献与原文文件，不联网补检或下载。':`自动补检按全篇共享预算：每轮最多 ${r.max_downloads} 篇，最多 ${r.max_rounds} 轮。已安排 ${Object.keys(r.download_ledger||{}).length} 篇新增文献；已有阅读包直接复用。`));
    if(r.round>=r.max_rounds&&r.target_gap>0)corpus.append(el('p','warning-box',r.source_reading_ids ? `当前仅核对指定的 ${r.source_reading_ids.length} 篇文献；缺口保留，不自动扩大范围。` : `已达到自动补检上限，当前入选篇数距离目标仍差 ${r.target_gap} 篇。缺口保留，可继续补检或调整需求。`));
    if(!r.sections.length)corpus.append(el('p','help','先确认目录，再按具体章节检索文献。'));
    const nodes=new Map(list(r.outline?.nodes).map(n=>[n.id,n]));
    list(r.coverage_tree).filter(n=>n.level===1).forEach(n=>corpus.append(el('p','help',n.title+`：${n.papers} 篇不同文献，${n.supported}/${n.needs} 项需求已有支持（汇总下级）`)));
    r.sections.forEach(section=>{
      const card=el('section','review-plan');card.append(el('h3','',nodes.get(section.node_id)?.title||section.node_id),
        el('p','help',(labels[section.status]||section.status)+` · 读取证据 ${section.collect_cursor||0}/${section.candidate_count||0} 篇 · 语义筛选 ${section.screened_count||0}/${section.screen_total||section.candidate_count||0} 篇 · 已选 ${section.selected.length} 篇`));
      list(section.coverage).forEach(c=>card.append(el('p',c.status==='supported'?'help':'warning-box',({supported:'已有支持',partial:'部分支持',missing:'缺少证据'}[c.status])+'：'+c.reason)));
      if(section.error)card.append(el('p','warning-box',section.error));
      const warnings=list(section.download_warnings);
      if(warnings.length){
        const covered=section.status==='ready'&&list(section.coverage).length&&section.coverage.every(c=>c.status==='supported');
        const box=covered?el('details'):el('div');
        if(covered)box.append(el('summary','help',`补检下载记录（${warnings.length} 项；本节已选文献证据齐备）`));
        [...new Set(warnings.map(w=>w.reason))].forEach(reason=>box.append(el('p',covered?'help':'warning-box','已保留原补检任务：'+reason)));
        card.append(box);
      }
      const cacheKey=session.id+':'+section.id;
      let entry=this.sectionDetails.get(cacheKey);
      if(!entry){const details=el('details'),content=el('div');details.append(el('summary','','查看文献、原文依据与搜索记录'),content);
        entry={details,content,sessionID:session.id,dirty:false,serial:0};this.sectionDetails.set(cacheKey,entry);
        details.ontoggle=()=>{if(details.open)this.refreshMaterials(entry);};}
      entry.section=section;entry.revision=r.revision;
      card.append(entry.details);
      if(entry.details.open)this.refreshMaterials(entry);
      if(['ready','waiting_user'].includes(section.status)){const retry=el('button','text-button','重新检索本节');retry.onclick=()=>action(retry,()=>this.call('/section-search',{node_ids:[section.node_id]}));card.append(retry);}
      corpus.append(card);
    });
    const controls=el('div','inline-actions');
    if(['searching','supplementing','binding','outline_generating'].includes(r.phase)){
      const pause=el('button','button secondary','暂停任务');pause.onclick=()=>action(pause,()=>this.call('/research/pause'));controls.append(pause);
      const cancel=el('button','button secondary','取消任务');cancel.onclick=()=>action(cancel,()=>this.call('/research/cancel'));controls.append(cancel);
    }
    if(['evidence_review','waiting_user'].includes(r.phase)&&r.confirmed_hash&&!r.source_reading_ids){
      const more=el('button','button secondary','再补检一轮');more.onclick=()=>action(more,()=>this.call('/section-search',{extra_rounds:1}));controls.append(more);
    }
    if(r.phase==='waiting_user'&&!gap&&r.sections.some(s=>s.selected.length)){
      const available=el('button','button secondary','保留缺口，用已有证据核对论证计划');available.onclick=()=>action(available,()=>this.call('/evidence-plan'));controls.append(available);
    }
    corpus.append(controls);
    if(r.phase==='evidence_review'&&session.artifacts?.artifacts?.plan){
      const plan=el('details');plan.open=true;plan.append(el('summary','','核对目录与实际引文依据'));renderOutline(plan,session.artifacts.artifacts.plan,ids=>this.w.showPlanEvidence(ids));corpus.append(plan);
      const artifacts=session.artifacts.artifacts,records=new Map(list(artifacts.evidence?.records).map(e=>[e.id,e]));
      const cited=new Set(list(artifacts.plan.paragraphs).flatMap(p=>list(p.sentences)).flatMap(s=>list(s.evidence_ids)).map(e=>records.get(e)).filter(e=>e&&e.source_type!=='reference').map(e=>e.paper_id));
      corpus.append(el('p',cited.size<minimum?'warning-box':'help',`论证计划实际引用 ${cited.size} / 最低 ${minimum} 篇不同论文。`));
      const write=el('button','button primary','确认选文与证据并生成综述');write.disabled=gap>0||cited.size<minimum;write.onclick=()=>action(write,()=>this.call('/write',{plan_hash:session.artifacts.hashes.plan}));corpus.append(write);
    }
    if(r.phase==='writing'){this.w.renderArtifacts();$('review-outline').append(this.editor(session));}
    else{$('review-artifacts').replaceChildren(el('p','help','核对各节材料与论证计划后生成正文。'));}
  }
  editor(session){
    const key=session.id+':'+session.research.revision;
    if(this.editorKey===key)return this.editorNode;
    this.editorKey=key;
    let nodes=structuredClone(session.research.outline.nodes);
    const root=el('details','research-outline-editor');root.append(el('summary','','编辑目录、证据需求与检索表达'));
    root.append(el('p','help','保存后需要确认新目录。仅变化的章节及其下级重新筛选；单纯排序继续复用已有结果。'));
    const fields=el('div');root.append(fields);
    const draw=()=>{fields.replaceChildren();numbered(nodes).forEach((node,index)=>{
      const row=el('section','outline-edit-row');row.dataset.researchNode=node.id;row.append(el('strong','',node.label));
      const field=(label,key,multi=false)=>{const box=el('div'),input=el(multi?'textarea':'input');input.value=nodes[index][key];input.setAttribute('aria-label',label+' '+node.id);if(multi)input.rows=3;input.oninput=()=>nodes[index][key]=input.value;box.append(el('label','',label),input);row.append(box);};
      const level=el('select');[1,2,3,4].forEach(n=>{const o=el('option','',n+' 级标题');o.value=n;level.append(o);});level.value=node.level;level.onchange=()=>nodes[index].level=Number(level.value);row.append(el('label','','标题级别'),level);
      field('标题','title');field('讨论内容','summary',true);field('要回答的问题','question',true);
      ['queries_zh','queries_en'].forEach(k=>{const input=el('textarea');input.rows=2;input.value=node[k].join('\n');input.oninput=()=>nodes[index][k]=lines(input.value);row.append(el('label','',k==='queries_zh'?'中文检索表达（每行一个）':'英文检索表达（每行一个）'),input);});
      node.needs.forEach((need,ni)=>{const needbox=el('div','research-need'),text=el('textarea');text.rows=2;text.value=need.description;text.oninput=()=>nodes[index].needs[ni].description=text.value;
        const kind=el('select');Object.entries({general:'一般证据',background:'研究背景',method:'建模方法',mechanism:'机制',performance:'性能',comparison:'比较',limitation:'局限'}).forEach(([v,t])=>{const o=el('option','',t);o.value=v;kind.append(o);});kind.value=need.kind;kind.onchange=()=>nodes[index].needs[ni].kind=kind.value;
        const count=el('input');count.type='number';count.min=1;count.max=10;count.value=need.min_papers;count.onchange=()=>nodes[index].needs[ni].min_papers=Number(count.value);
        const remove=el('button','text-button','删除需求');remove.type='button';remove.onclick=()=>{nodes[index].needs.splice(ni,1);draw();};needbox.append(el('label','','证据需求'),text,kind,el('label','','最低论文数'),count,remove);row.append(needbox);});
      const buttons=el('div','inline-actions');const button=(label,fn,disabled=false)=>{const b=el('button','text-button',label);b.type='button';b.disabled=disabled;b.onclick=fn;buttons.append(b);};
      button('增加需求',()=>{nodes[index].needs.push({id:id('need'),description:'请填写所需证据',kind:'general',min_papers:1});draw();});
      button('增加下级',()=>{nodes.splice(index+1,0,{id:id('node'),level:node.level+1,title:'新节',summary:'请填写本节内容',question:'请填写研究问题',needs:[{id:id('need'),description:'请填写所需证据',kind:'general',min_papers:1}],queries_zh:[session.topic],queries_en:[]});draw();},node.level===4);
      button('上移',()=>{[nodes[index-1],nodes[index]]=[nodes[index],nodes[index-1]];draw();},index===0);button('下移',()=>{[nodes[index+1],nodes[index]]=[nodes[index],nodes[index+1]];draw();},index===nodes.length-1);
      button('删除标题',()=>{nodes.splice(index,1);draw();},nodes.length===1);row.append(buttons);fields.append(row);
    });};draw();
    const save=el('button','button secondary','保存目录与需求');save.onclick=()=>action(save,()=>this.call('/research-outline',{outline:{nodes},expected_revision:session.research.revision},'PUT'));root.append(save);
    this.editorNode=root;return root;
  }
  async refreshMaterials(entry,force=false){
    const s=entry.section,key=JSON.stringify([entry.revision,s.updated_at,s.status,s.decisions_count,s.selected]);
    if(entry.loading||entry.dirty||(!force&&entry.loadedKey===key))return;
    entry.loading=true;const serial=++entry.serial,revision=entry.revision;
    if(!entry.loadedKey)entry.content.replaceChildren(el('p','help','读取本节材料…'));
    try{
      const data=await readerAPI('/reviews/'+enc(entry.sessionID)+'/sections/'+enc(s.node_id)+'/materials');
      if(this.w.session?.id!==entry.sessionID||this.w.session.research.revision!==revision||serial!==entry.serial||entry.dirty)return;
      entry.loadedKey=key;entry.content.replaceChildren();this.renderMaterials(entry.content,data.section,data,entry);
    }catch(error){
      if(this.w.session?.id!==entry.sessionID||serial!==entry.serial)return;
      entry.content.replaceChildren(el('p','warning-box','本节材料未能加载：'+error.message));
      const retry=el('button','button secondary','重新加载本节材料');retry.onclick=()=>this.refreshMaterials(entry,true);entry.content.append(retry);
    }finally{entry.loading=false;}
  }
  renderMaterials(root,section,data,entry){
    root.append(el('p','help','以下为模型依据本节需求作出的语义判断，不等于人工确认；可核对原文并修改选文。'));
    const papers=new Map(data.papers.map(p=>[p.reading_id,p.paper])),selected=new Set(list(section.selected));
    if(!list(section.decisions).length){root.append(el('p','help',['ready','waiting_user'].includes(section.status)?'本节暂无已核对的候选文献，请查看检索记录或继续检索。':'本节仍在检索和核对证据，完成后会自动显示候选及选中状态。'));}
    if(data.evidence_table?.length){const details=el('details','');details.append(el('summary','','章节证据表 · 按年份'));for(const r of data.evidence_table){const article=el('article','evidence-entry');article.append(el('strong','',(r.year||'年份未登记')+' · '+r.title),el('p','',r.result),el('p','help',[...(r.methods||[]),...r.conditions,r.limit].filter(Boolean).join('；')),el('small','','PDF '+r.pages.join('、')+' 页'));details.append(article);}root.append(details);}
    data.section.decisions.forEach(d=>{const box=el('article','candidate-option'),label=el('label','check-row'),check=el('input');check.type='checkbox';check.checked=selected.has(d.reading_id);check.disabled=!d.evidence_ids.length||!['ready','waiting_user'].includes(section.status);
      check.onchange=()=>{entry.dirty=true;check.checked?selected.add(d.reading_id):selected.delete(d.reading_id);};label.append(check,el('strong','',title(papers.get(d.reading_id))));box.append(label,
        el('p','help',(verdicts[d.classification]||d.classification)+'：'+d.reason),el('p','','支持：'+d.supports),el('p','help','不能支持：'+d.cannot_support));
      box.append(evidenceButton(d.reading_id,()=>this.w.reading.evidenceDialog(data.evidence.filter(e=>d.evidence_ids.includes(e.id)),'章节相关性原文依据'),'核对原文'));root.append(box);});
    if(list(section.decisions).length){const save=el('button','button secondary','保存本节选文');save.disabled=!['ready','waiting_user'].includes(section.status);
      save.onclick=()=>action(save,async()=>{const session=await readerAPI('/reviews/'+enc(entry.sessionID)+'/sections/'+enc(section.node_id)+'/materials',{method:'PUT',body:{reading_ids:[...selected],expected_revision:entry.revision,expected_updated_at:section.updated_at}});entry.dirty=false;entry.loadedKey=null;this.w.setSession(session);this.w.render();notice('本节选文已保存，其余章节继续检索。达到最低篇数后才能生成综述。');});root.append(save);}
    if(list(section.decisions).length){const reload=el('button','text-button','放弃未保存勾选并刷新本节');reload.onclick=()=>{entry.dirty=false;this.refreshMaterials(entry,true);};root.append(reload);}
    data.section.candidate_history.forEach(round=>{const details=el('details');details.append(el('summary','','第 '+round.round+' 轮联网候选 · '+round.source));round.candidates.forEach(p=>{const verdict=round.decisions.find(d=>d.paper_id===p.paper_id);details.append(el('h4','',p.translated_title||p.title),el('p','help',p.title),el('p','',p.translated_abstract||p.abstract||'摘要缺失，待核查'),el('p','help',(verdicts[verdict?.classification]||'待核查')+'：'+(verdict?.reason||'')));if(p.abstract){const original=el('details');original.append(el('summary','','原文摘要与初筛依据'),el('p','',p.abstract),el('p','help',list(verdict?.metadata_quotes).join('\n')));details.append(original);}});root.append(details);});
    const logs=el('details');logs.append(el('summary','','检索记录与来源'));data.section.source_log.forEach(log=>logs.append(el('p','help',({local:'本地库',graph:'参考／被引扩展',topic:'联网主题搜索'}[log.kind]||log.kind)+' · '+(log.query||list(log.queries).join('；')||log.seed||'')+' · '+(log.status||'已检查'))));root.append(logs);
  }
}
