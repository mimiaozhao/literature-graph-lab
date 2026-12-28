import {readerAPI} from './api.js';
import {el, action, notice, enc, list, recalled, remember} from './ui.js';
import {button,box,post,control,choice,uid,go,coverageSummary,discoveryPanel} from './research_tools.js?v=20261218';

export const goalNames=[['problem','科学问题或工程瓶颈'],['limitation','已有方法的局限'],['hypothesis','假设或技术方案'],
  ['objective','研究目标'],['comparison','对照依据'],['activity','研究内容'],['method','技术路线'],
  ['measure','测量指标'],['validation','验证与反证方法'],['outcome','预期成果']];
const engineeringNames=[['baseline','对标基准'],['target','目标值'],['conditions','试验条件'],
  ['responsibility','责任任务'],['milestone','里程碑'],['acceptance','验收方法']];
export function goalFields(s){
  return s.grant_type==='engineering'?[...goalNames,...engineeringNames]:goalNames;
}
function paragraph(txt,rows=3){
  const t=el('textarea');t.rows=rows;t.value=txt||'';return t;
}
function localForm(key){
  try{return JSON.parse(sessionStorage.getItem(key))||null;}catch{return null;}
}
export function framework(s,confirm){
  const wrap=el('section','ux-stack'),key='grant-framework:'+s.id+':'+s.matrix_hash;
  const draft=localForm(key),matrix=draft?.matrix||structuredClone(s.matrix);
  const resolutions=list(s.guide_conflicts).map((_,i)=>draft?.resolutions?.[i]||'');
  const note=el('p','ux-muted',draft?'已恢复上次修改':'请核对目标、依据和关联栏目。确认后自动逐栏撰写。');
  const save=()=>{try{sessionStorage.setItem(key,JSON.stringify({matrix,resolutions}));note.textContent='本页修改已暂存。';}
    catch{note.textContent='本机暂存失败，请保留本页。';}};
  wrap.append(el('h3','','核对项目论证框架'),note);
  const requirements=box('本次指南和材料要求',true);
  for(const item of list(s.guide_checks).flatMap(b=>b.items)){
    requirements.append(el('p','',item.section+'　'+item.requirement));
  }
  for(const req of list(matrix.requirements))requirements.append(el('p','ux-muted',req));
  for(const [i,c] of list(s.guide_conflicts).entries()){
    const field=paragraph(resolutions[i],2);field.oninput=()=>{resolutions[i]=field.value;save();};
    requirements.append(el('p','ux-error',c),control('处理冲突 '+(i+1),field));
  }
  wrap.append(requirements);
  if(matrix.gaps.length){
    const pending=box('待补材料与未决事项（'+matrix.gaps.length+'）',true);
    for(const gap of matrix.gaps)pending.append(el('p','',gap));wrap.append(pending);
  }
  const sections=s.sections.filter(f=>!/(参考文献|bibliography|references)/i.test(f.title));
  for(const [index,obj] of matrix.objectives.entries()){
    const d=box('目标 '+(index+1)+'　'+obj.objective,index===0);
    const grid=el('div','ux-fields');
    for(const [id,name] of goalFields(s)){
      const t=paragraph(obj[id]);t.oninput=()=>{obj[id]=t.value;save();};
      grid.append(control(name,t));
    }
    const areas=el('div','ux-directions');
    for(const sec of sections){
      const label=el('label','ux-check'),b=el('input');b.type='checkbox';b.checked=obj.sections.includes(sec.key);
      b.onchange=()=>{obj.sections=b.checked?[...obj.sections,sec.key]:obj.sections.filter(x=>x!==sec.key);save();};
      label.append(b,document.createTextNode(sec.title));areas.append(label);
    }
    d.append(grid,el('strong','','修改时联动的栏目'),areas,el('small','ux-muted','已关联原文 '+obj.evidence.length+' 条，可在关联追查中查看。'));
    wrap.append(d);
  }
  const submit=button('确认框架并生成正文',async()=>{
    if(resolutions.some(x=>!x.trim()))throw Error('请先填写冲突处理办法。');
    if(matrix.objectives.some(o=>!o.sections.length||goalFields(s).some(([k])=>!o[k]?.trim())))throw Error('请补全论证内容，每项目标至少关联一栏。');
    if(await confirm({matrix_hash:s.matrix_hash,matrix,resolutions}))sessionStorage.removeItem(key);
  },'button primary');
  wrap.append(submit);return wrap;
}

export function writingPanel(s,grant,refresh,focusPos=null){
  const base=(grant?'/proposals/':'/dual-reviews/')+enc(s.id);
  const root=el('div','ux-stack ux-editor'),alert=el('div','ux-muted','正在载入文稿与审查结果…');
  root.append(alert);
  const change=async payload=>{
    const request={...payload,request_id:uid(),expected_revision:s.revision};
    await post(base+'/revisions',request);
    notice(payload.action==='restore'?'已恢复历史版本。':'已提交核对，原稿保留至核验通过。');
    await refresh();
  };
  async function load(){
    const [report,manuscript]=await Promise.all([readerAPI(base+'/language-audits'),readerAPI(base+'/revisions')]);
    if(!root.isConnected)return;
    if(report.revision!==s.revision||manuscript.revision!==s.revision)throw Error('文稿有更新，请重新打开。');
    const review=report.review_status;
    const history=review?.matched===false?{}:report.report||{},changes=history.changes||[],issues=report.current||[];
    const held=issues.filter(f=>f.hold).length;
    const metrics=el('div','ux-stats'+(held?' ux-review-holds':''));
    const bound=!!manuscript.paragraphs?.length;
    for(const [count,title] of [[manuscript.rows.length,grant||bound?'句子':'段落'],[issues.filter(f=>f.hard).length,'须核对'],
      [issues.filter(f=>!f.hard&&!f.hold).length,'语言提示'],...(held?[[held,'意见待定']]:[]),
      [changes.filter(c=>c.status==='applied').length,'已修订']]){
      const card=el('div');card.append(el('span','ux-muted',title),el('strong','',String(count)));metrics.append(card);
    }
    root.replaceChildren(metrics);
    if(report.last_edit_error)root.append(el('p','ux-error',report.last_edit_error));
    const toolbar=el('div','ux-toolbar');
    toolbar.append(button('重新审查当前稿',()=>change({action:'audit'})));
    if(!grant&&bound)toolbar.append(button('审查并给出修改建议',()=>change({action:'suggest'}),'button secondary'));
    if(s.context_id)toolbar.append(button('查看研究记录',()=>go('contexts',{id:s.context_id})));
    if(manuscript.versions.length){
      const pick=choice('选择历史稿',[['','选择历史稿'],...manuscript.versions.map(v=>[v.id,new Date(v.at).toLocaleString('zh-CN')])]);
      const old=box('修改前的正文'),body=el('div','ux-scroll');
      old.append(body);old.hidden=true;
      pick.onchange=()=>action(pick,async()=>{
        old.hidden=!pick.value;if(!pick.value)return;
        const prev=await readerAPI(base+'/revisions?version_id='+enc(pick.value));
        body.replaceChildren(...prev.rows.map(row=>el('p','',row.text)));
        old.open=true;
      });
      toolbar.append(pick,button('恢复此版本',async()=>{
        if(!pick.value)throw Error('请先选择历史稿。');
        if(confirm('当前稿会保留在历史版本中。恢复所选文稿？'))await change({action:'restore',version_id:pick.value});
      }));root.append(old);
    }
    root.append(toolbar);
    if(!grant&&review?.total){
      const status=el('div','ux-item');
      const lead=review.complete?'逐段审查已覆盖 '+review.reviewed+' / '+review.total+' 段':
        review.status==='stale'?'正文或审查规则已有变化，旧报告已失效':'仅有本机规则检查，尚未完成逐段审查';
      status.append(el('strong','',lead));
      if(review.complete){
        const result=history.style||{},counts=result.combined_counts||result.counts||{};
        if(result.rulings?.checked){
          const rs=list(result.rulings.rows),number=value=>rs.filter(row=>row.outcome===value).length;
          status.append(el('p','ux-muted','专项核查结论　保留 '+number('retain')+' 项，建议修改 '+number('revise')+' 项，需补充依据 '+number('inspect')+' 项。'));
        }
        const firstPass=result.rulings?.checked?box('初审和复核原始记录'):status;
        firstPass.append(el('p','ux-muted',[['组织与比较','organization'],['讲义口吻','voice'],['段尾套话','ending'],['中文搭配','diction']]
          .map(([label,key])=>label+' '+(counts[key]||0)+(result.combined_counts?' 段':' 处')).join('　')));
        if(result.combined_counts){
          const diagnostic=result.diagnostics;
          firstPass.append(el('p','ux-muted',(diagnostic?'初审标出 ':'合并规则复判和逐段判断后，')+result.flagged_paragraphs+' 段'+(diagnostic?'。':'被标记。')+'同一段可涉及多类问题。'));
          if(diagnostic?.checked){
            const c=diagnostic.counts;
            firstPass.append(el('p','ux-muted','文献联系和措辞复核了 '+diagnostic.checked+' 项。两次均提示问题 '+c.confirmed+' 段，意见不一 '+c.disputed+' 段，依据不足 '+c.uncertain+' 段。'));
          }
          if(result.clause_review?.checked)firstPass.append(el('p','ux-muted','另复核了 '+result.clause_review.checked+' 个复合段尾，只核对后半句，保留比较前提。'));
          if(result.disputed)status.append(el('p','ux-muted',diagnostic?'判断不一致或依据不足时保留原句，供作者核对。':'两路判断有分歧的 '+result.disputed+' 处将保留原文，不自动改写。'));
        }
        if(firstPass!==status)status.append(firstPass);
        status.append(el('p','ux-muted',({report:'本次仅审查，未改正文。',suggest:'本次只生成建议，原稿保持不变。',auto:'通过校验的局部修改可自动采用，整段重写仅供确认。'})[review.mode]||''));
        if(review.uncertain)status.append(el('p','ux-muted','判断依据不足的段落　'+list(result.uncertain_positions).map(p=>p.join('.')).join('、')));
        if(history.rescanned)status.append(el('p','ux-muted','已在修改后的文字上重新审查。'));
      }
      root.append(status,el('p','ux-muted','重新审查会把现有正文分批交给已配置的写作模型，只返回选项。选择生成建议时还会复核相应原文。采纳整段修改后逐句重核。'));
    }else if(!history.revision)root.append(el('p','ux-muted','本稿尚未执行受限语言审查。以下是程序扫描结果。'));
    const issuesPanel=box('待核对的位置与原因',issues.length>held),editor=el('div','ux-stack');
    const holdPanel=held?box('意见待定，保留原文（'+held+'）',true):null;
    const lookup=new Map();
    const focus=(pos,quote,whole=false)=>{
      const key=pos[0]+'.'+pos[1];
      const pool=lookup.get(key)?.filter(r=>!!r.row.paragraph===whole)||[];
      const target=pool.find(r=>quote&&r.row.text.includes(quote.trim()))?.d||pool[0]?.d;
      if(target){target.open=true;target.scrollIntoView({block:'center'});}
    };
    const mode=choice('编辑范围',[['sentence','按句编辑'],['paragraph','按段编辑']]),pending=new Map();
    const commitAll=button('一起核对',async()=>{
      if(!pending.size)return;
      if(pending.size>40)throw Error('每次最多一起核对 40 段。');
      const changes=[...pending.values()];
      await change({action:'batch',changes});
      for(const x of changes)sessionStorage.removeItem('writing-edit:'+s.id+':'+x.row_hash);
    },'button primary');
    const countPending=()=>{commitAll.hidden=!pending.size;commitAll.textContent='一起核对 '+pending.size+' 段';};
    countPending();
    if(bound){
      toolbar.append(mode,commitAll);
      mode.onchange=()=>{for(const rows of lookup.values())for(const {row,d} of rows)d.hidden=!!row.paragraph!==(mode.value==='paragraph');};
    }
    if(!grant&&review?.complete){
      const axisNames={organization:'组织与比较',voice:'讲义口吻',ending:'段尾套话',diction:'中文搭配'};
      const openSpan=span=>{
        if(bound){mode.value='paragraph';mode.onchange();}
        focus([span.section-1,span.paragraph-1],span.quote,bound);
      };
      const links=list(history.style?.links),kept=list(history.style?.retained);
      const tails=list(history.style?.clause_review?.rows);
      const checks=list(history.style?.diagnostics?.rows);
      const rulings=list(history.style?.rulings?.rows);
      if(rulings.length){
        const names={retain:'保留',revise:'建议修改',inspect:'需补充依据'};
        const detail=box('专项核查结论与原句（'+rulings.length+'）',rulings.some(r=>r.outcome!=='retain'));
        detail.append(el('p','ux-muted','按各项核查的具体对象给出取舍。原始初审和复核意见保留在下方。核查不替代原文验证，也不会自动改写。'));
        for(const r of [...rulings].sort((a,b)=>Number(a.outcome==='retain')-Number(b.outcome==='retain'))){
          const line=el('div','ux-item');
          line.append(el('strong','',r.section+'.'+r.paragraph+'　'+r.name+'　'+names[r.outcome]),
                      el('p','ux-muted',(r.local_check?'程序核对　':'')+r.reason));
          for(const span of r.anchors)line.append(button(span.quote.trim(),()=>openSpan(span),'text-button'));
          detail.append(line);
        }
        root.append(detail);
      }
      const stability=history.style?.stability;
      if(stability?.compared){
        const changes=list(stability.changes);
        const panel=box('相同原文复查（'+stability.compared+' 处，判定变化 '+changes.length+' 项）',!!changes.length);
        panel.append(el('p','ux-muted','仅比较规则、引文和上下文一致的文字。旧判定只用于提示变化，不作为本次结论。'));
        for(const r of changes){
          const value=x=>x==='clear'?'未标记':x==='list'?'缺少联系':x==='empty'?'段尾重复':'句位 '+x;
          panel.append(button(r.span.section+'.'+r.span.paragraph+'　'+r.stage+'　'+axisNames[r.axis]+'　'+value(r.previous)+' → '+value(r.current),
                              ()=>openSpan(r.span),'text-button'));
        }
        root.append(panel);
      }
      if(checks.length){
        const states={confirmed:'两次均提示问题',disputed:'意见不一',uncertain:'依据不足',supported:'复核后保留'};
        const panel=box('查看文献联系与措辞复核（'+checks.length+'）');
        panel.append(el('p','ux-muted','复核单独阅读原文，按原句定位联系或断点。点击句子可查看所在段落。'));
        for(const row of [...checks].sort((a,b)=>Number(a.status==='supported')-Number(b.status==='supported'))){
          const item=el('div','ux-item');
          item.append(el('strong','',row.section+'.'+row.paragraph+'　'+axisNames[row.axis]+'　'+states[row.status]));
          const first=row.primary==='unsure'?'依据不足':row.primary==='list'?'缺少联系':row.primary.startsWith('link_')?'有承接':row.primary.startsWith('case_')?'工况归属待核对':row.primary==='clear'?'未标记':'建议核对措辞';
          item.append(el('p','ux-muted','逐段初审　'+first));
          const ruled=rulings.find(x=>x.axis===row.axis&&x.segment===row.segment&&x.outcome!=='inspect'&&
                    (row.axis==='organization'||x.anchors.some(t=>row.anchors.some(k=>k.start===t.start&&k.end===t.end))));
          if(ruled)item.append(el('p','ux-muted','专项核查后'+(ruled.outcome==='retain'?'保留':'建议修改')+'　'+ruled.reason));
          for(const step of row.evidence||[row]){
            item.append(el('p','ux-muted','独立复核　'+step.reason));
            for(const span of step.anchors)item.append(button(span.quote.trim(),()=>openSpan(span),'text-button'));
          }
          panel.append(item);
        }
        root.append(panel);
      }
      if(tails.length){
        const extra=tails.filter(t=>t.author_only);
        const read=box('段尾分句复核（'+tails.length+'）'+(extra.length?'　另有 '+extra.length+' 处仅供判断':''));
        read.append(el('p','ux-muted','点击末句查看上下文。单独标出的后半句可能是不可省略的谓语或限定，任何分句意见都不能直接删句。'));
        for(const t of [...extra,...tails.filter(x=>!x.author_only)]){
          const c=el('div','ux-item'),span=t.span;
          c.append(button(span.section+'.'+span.paragraph+'　'+span.quote.trim(),()=>openSpan(span),'text-button'));
          c.append(el('p','ux-muted','后半句　'+span.quote.slice(t.split)),el('p','ux-muted',(t.author_only?'仅供判断，未自动修改。':'')+t.reason));
          read.append(c);
        }
        root.append(read);
      }
      if(links.length){
        const verify=box('查看文献之间的承接句（'+links.length+'）');
        verify.append(el('p','ux-muted','以下是逐段审查选出的联系依据。点击原句，检查它是否真的交代了研究之间的异同。'));
        for(const span of links){
          const support=span.support?.length?span.support:[span];
          verify.append(button(span.section+'.'+span.paragraph+'　'+span.source_count+' 篇　'+support.map(x=>x.quote.trim()).join('　／　'),()=>openSpan(span),'text-button'));
        }
        root.append(verify);
      }
      if(kept.length){
        const inspect=box('规则提示但模型建议保留（'+kept.length+'）');
        inspect.append(el('p','ux-muted','保留意见来自规则复判。若另一项逐段判断有不同意见，下方仍会列出该问题。'));
        for(const row of kept){
          const x=row.span;
          inspect.append(button(x.section+'.'+x.paragraph+'　'+(axisNames[row.axis]||'语言提示')+'　'+x.quote.trim(),()=>openSpan(x),'text-button'));
        }
        root.append(inspect);
      }
    }
    for(const row of [...manuscript.rows,...(manuscript.paragraphs||[])]){
      const d=box((row.pos[0]+1)+'.'+(row.pos[1]+1)+(grant||row.statement?'.'+(row.pos[2]+1):'')+'　'+(row.verdict==='insufficient'?'待核 · ':'')+row.text.slice(0,58)+(row.text.length>58?'…':''));
      const k=row.pos.slice(0,2).join('.');if(!lookup.has(k))lookup.set(k,[]);
      lookup.get(k).push({row,d});d.hidden=!!row.paragraph;
      d.ontoggle=()=>{
        if(!d.open||d.dataset.ready)return;
        d.dataset.ready='1';const storage='writing-edit:'+s.id+':'+row.hash;
        const rejected=manuscript.rejected?.row_hash===row.hash?manuscript.rejected:
          manuscript.rejected?.items?.find(x=>x.row_hash===row.hash);
        const prior=localForm(storage)||rejected,text=paragraph(prior?.text??row.text,6);
        const refs=new Set(prior?.refs||row.refs),status=el('small','ux-muted',row.title);
        const track=()=>{
          if(!row.paragraph)return;
          if(text.value===row.text&&row.refs.length===refs.size&&row.refs.every(id=>refs.has(id)))pending.delete(row.hash);
          else pending.set(row.hash,{pos:row.pos,row_hash:row.hash,text:text.value,refs:[...refs]});
          countPending();
        };
        track();
        const persist=()=>{track();try{sessionStorage.setItem(storage,JSON.stringify({text:text.value,refs:[...refs]}));status.textContent='已暂存当前编辑';}
                           catch{status.textContent='暂存失败，请保留此页';}};
        text.oninput=persist;
        d.append(status,control('修改正文',text));
        const sources=box('调整原文依据（'+refs.size+'）'),search=el('input'),listBox=el('div','ux-scroll');
        search.type='search';search.placeholder='输入论文题名或原文关键词';
        let offset=0,seq=0;
        const load=async more=>{
          const ticket=++seq;const start=more?offset:0;
          const choices=await readerAPI(base+'/revision-sources?'+new URLSearchParams({q:search.value,offset:start}));
          if(ticket!==seq)return;
          if(!more)listBox.replaceChildren();
          for(const v of choices.items){
            const label=el('label','ux-check'),b=el('input');b.type='checkbox';b.checked=refs.has(v.id);
            b.onchange=()=>{b.checked?refs.add(v.id):refs.delete(v.id);persist();refreshRefs();};
            label.append(b,document.createTextNode(v.title+' · '+(v.page||'')+'　'+v.preview));listBox.append(label);
          }
          offset=start+choices.items.length;next.hidden=offset>=choices.total;
        };
        const next=button('下一批原文',()=>load(true),'text-button'),picked=el('div','ux-tags');
        function refreshRefs(){
          sources.querySelector('summary').textContent='调整原文依据（'+refs.size+'）';
          picked.replaceChildren(...[...refs].map(id=>button(id.slice(-8)+' ×',()=>{refs.delete(id);persist();refreshRefs();return load(false);},'ux-chip')));
        }
        sources.append(picked,search,button('查找依据',()=>load(false)),listBox,next);next.hidden=true;
        sources.ontoggle=()=>{if(sources.open&&!listBox.childNodes.length)action(null,()=>load(false));};refreshRefs();
        d.append(sources,button('保存并核对本处',async()=>{
          if(!text.value.trim())throw Error('正文不能为空。');
          await change({action:'edit',text:text.value,refs:[...refs],pos:row.pos,row_hash:row.hash});
          sessionStorage.removeItem(storage);
        },'button primary'));
      };
      editor.append(d);
    }
    if(!issues.length)issuesPanel.append(el('p','ux-muted',review?.complete?'本次没有待处理的语言提示。科研结论仍以原文为准。':'本地规则未命中，不能据此判断全文文风。'));
    for(const issue of issues){
      const card=el('article','ux-item');
      card.append(el('strong',issue.hard?'ux-error':'',issue.hold?'待辨别　'+issue.label:issue.label));
      if(issue.ruling)card.append(el('p','ux-muted','核查后建议修改　'+issue.ruling.reason));
      else if(issue.unstable)card.append(el('p','ux-muted','相同原文的本次判定与上次不同，暂不修改。'));
      else if(issue.hold)card.append(el('p','ux-muted',issue.diagnostic?.status==='uncertain'?'复核依据不足，暂不修改。':'初审和复核意见不一，暂不修改。'));
      else if(issue.disputed)card.append(el('p','ux-muted','各项判断有分歧。原句留给作者确认。'));
      if(issue.diagnostic&&issue.reason!==issue.diagnostic.reason)card.append(el('p','ux-muted','复核　'+issue.diagnostic.reason));
      if(issue.clause){
        const tail=issue.clause;
        card.append(el('p','ux-muted','段尾后半句　'+tail.span.quote.slice(tail.split)),
                    el('p','ux-muted','分句复核　'+tail.reason));
      }
      const previous=issue.reason?issue:list(history.final_findings||history.findings).find(f=>f.rule===issue.rule&&f.spans[0].section===issue.spans[0].section&&f.spans[0].paragraph===issue.spans[0].paragraph&&f.spans[0].start===issue.spans[0].start);
      if(previous?.reason&&previous.reason!==issue.ruling?.reason)card.append(el('p','ux-muted',previous.reason));
      for(const span of issue.spans.slice(0,12)){
        card.append(button(span.section+'.'+span.paragraph+'　'+span.quote.slice(0,90),()=>{
          const whole=!!(bound&&issue.paragraph_edit);
          if(bound){mode.value=whole?'paragraph':'sentence';mode.onchange();}
          focus([span.section-1,span.paragraph-1],span.quote,whole);
        },'text-button'));
      }
      if(!issue.hard&&['voice','claim','abstract','custom'].includes(issue.rule)){
        card.append(button('加入允许表达',async()=>{
          const x=await readerAPI('/language-rules');
          x.rules.allow=[...new Set([...x.rules.allow,issue.spans[0].quote])];
          await readerAPI('/language-rules',{method:'PUT',body:{expected_revision:x.revision,rules:x.rules}});
          notice('已加入个人规则，新审查时生效。');
        },'text-button'));
      }
      (issue.hold?holdPanel:issuesPanel).append(card);
    }
    const diffs=box('修订对照（'+changes.length+'）',changes.length>0);
    for(const c of changes){
      const row=[...manuscript.rows,...(manuscript.paragraphs||[])].find(r=>r.pos.join('.')===c.pos.join('.'));
      const item=el('article','ux-item');
      item.append(el('strong','',({applied:'已采用',suggested:'待采纳',kept:'已保留原文'})[c.status]+' · '+c.reason));
      const diff=el('div','ux-fields');diff.append(el('p','ux-before',c.before),el('p','ux-after',c.after));item.append(diff);
      if(row&&['applied','suggested'].includes(c.status)){
        const undo=c.status==='applied';
        item.append(button(undo?'撤销并复核':'采纳并复核',()=>change({action:undo?'undo':'accept',pos:c.pos,row_hash:row.hash,text:undo?c.before:c.after})));
      }
      diffs.append(item);
    }
    if(!held||issues.length>held)root.append(issuesPanel);
    if(holdPanel)root.append(holdPanel);
    root.append(diffs,el('h3','','局部编辑与引用'),editor);
    if(focusPos){
      const target=lookup.get(focusPos.slice(0,2).join('.'))?.find(v=>v.row.pos[2]===focusPos[2])?.d;
      if(target){target.open=true;target.scrollIntoView({block:'center'});}
    }
  }
  action(null,async()=>{try{await load();}catch(e){alert.textContent=e.message;}});
  return root;
}
