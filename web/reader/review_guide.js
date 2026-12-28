import {el} from './ui.js';
export const MAX_TURNS=19;
const make=(key,focus,choices)=>({key,focus,choices:choices.map(([name,description,value])=>({name,description,value}))});
const topics={
 timeline:make('history','发展脉络从哪里展开？',[
  ['奠基工作','从问题最初怎样提出写起，追踪关键假设的变化。'],
  ['方法转折','选少数技术瓶颈，解释新方法如何改变求解过程。'],
  ['争议与修正','沿着相互矛盾的结论回查条件和后续验证。'],
  ['走向应用','从概念验证写到样品、试验与工程限制。']]),
 mechanism:make('mechanism','从哪个层次解释机制？',[
  ['局部机制','从单元、界面和局部场变化解释现象。'],['整体响应','比较宏观测量与等效模型的预测。'],
  ['跨尺度联系','梳理局部作用如何传到整体，并标出前提。'],['机制竞争','找出主导机制改变的边界条件和反例。']]),
 route:make('contrast','用什么标准比较不同路线？',[
  ['计算与实验精度','优先同基准、同工况的误差和重复性。'],['计算与数据代价','同时看前期数据、训练和每次求解的开销。'],
  ['鲁棒性','跟踪扰动、跨工况和极端情形下的表现。'],['实现门槛','比较实施步骤、软件依赖和可复现程度。']]),
 problem:make('problem','如何收窄要回答的问题？',[
  ['争议结论','先列相反结论，再核对各自的假设和证据。'],['失效边界','确定方法在什么条件下不再可靠。'],
  ['因果解释','分开观测关联、机制解释和干预验证。'],['具体需求','从决策者需要的答案反推评判标准。']]),
 engineering:make('engineering','工程选型先看什么？',[
  ['硬约束','先排除不满足性能、尺寸或材料限制的路线。'],['可制造性','把工艺、缺陷、尺度和实测偏差一起考虑。'],
  ['资源预算','按时间、成本和设备要求分层讨论。'],['验证与风险','用失效场景和验收指标组织证据。']])
};
const common=[
 make('audience','主要写给谁看？',[
 ['领域研究者','突出方法差异、假设与已有争议。'],['刚进入领域的读者','先解释概念和符号，再进入案例。'],
 ['课题评审','强调缺口的证据、可检验问题及验证路径。'],['设计与试验人员','从可操作的选择和试验要求出发。']]),
 make('evidence','希望优先呈现哪类证据？',[
 ['原始方法与推导','回到模型、变量、约束和求解细节。'],['可对照的结果','优先同指标和同边界条件，避免跨论文硬排名。'],
 ['实验或实物','标明哪些结果已有实验验证，哪些仍是模拟。'],['正反例并列','主动找不同结论，解释比较条件和不确定性。'],
 ['均衡取证','每条主线兼顾原理、代表案例和适用边界。']]),
 make('detail','技术细节写到哪一层？',[
 ['抓住直觉','少用公式，说明输入、操作及输出。'],['写清关键公式','仅保留关键定义，交代符号和成立条件。'],
 ['可以复现','按数据、迭代、收敛与验证的次序说明。'],['重在横向比较','统一指标与术语，用短段提炼各方法差别。']]),
 make('ending','收尾时最想带走什么？',[
 ['方法选择依据','说明什么问题适合哪种方法，哪些条件需慎用。'],['仍未解决的问题','把证据没有回答的部分写成可检验问题。'],
 ['实验设计建议','提出可区分不同解释的对照方案。'],['简洁的认识总结','归纳已有共识及其边界，不列泛泛的展望。']])
];
const algorithm=make('algorithm','哪些算法环节最值得展开？',[
 ['逆均匀化与密度法','区分宏观目标、材料插值和求解算法。'],
 ['宏微协同','比较预先建库、并行设计和尺度间的误差传递。'],
 ['非线性与失稳','追踪有限变形、接触与加载路径对目标的影响。'],
 ['学习辅助','区分代理模型、直接生成和物理回算。'],
 ['沿四条线串联','从逆均匀化和密度法写到多尺度、非线性和学习辅助设计。']]);
const validation=make('validation','性能结果如何比较？',[
 ['同工况对照','突出基准试样、方向、加载条件和单位。'],['失效前后','比较峰值、稳定段和失效后的变化。'],
 ['全周期响应','兼顾单次结果、循环衰减和重复性。'],['数值与实测','标出材料模型、缺陷和测量误差的影响。']]);
export function questions(title,thesis,branch=''){
  const text=title+' '+thesis;
  const topo=/拓扑优化|逆均匀化|topolog(?:y|ical) optimi|SIMP|BESO/i.test(text);
  const axis=make('axis','希望用什么主线组织综述？',[
    ['发展脉络',topo?'从逆均匀化和密度法写到多尺度、非线性和学习辅助设计。':'从早期工作追到关键转折，解释前后方法的联系。','timeline'],
    ['方法对比','围绕同一问题，比较几条路线的假设和代价。','route'],
    ['作用机制','解释哪些变量改变了结果，证据支持到哪一步。','mechanism'],
    ['问题与争议','从一个矛盾出发，核对证据，辨认尚未解决的问题。','problem'],
    ['工程选型','按需求、实现难度和验证条件给出判断。','engineering']]);
  const topic=topics[branch]||topics.timeline;
  return [axis,topic,...(topo?[algorithm]:[]),...(branch==='engineering'||/实验|试验|冲击|疲劳/.test(text)?[validation]:[]),...common];
}
export function guidePanel({topic,style,initial,onChange}){
  const root=el('section','guide-panel'),thesis=el('textarea'),head=el('div','guide-top'),area=el('div','guide-content');
  thesis.placeholder='例如，解释设计目标从等效刚度转向全过程力学响应后，优化算法为什么要变。';
  thesis.setAttribute('aria-label','综述主旨');thesis.maxLength=900;thesis.rows=2;
  const start=el('button','button secondary','引导构思'),note=el('small','ux-muted','一次一题，最多 19 次，可提前结束');
  start.type='button';head.append(el('strong','','主旨与写作方向'),note,start);root.append(head,thesis,area);
  const prior=initial.options?.guide||initial.guideDraft||{};
  thesis.value=prior.thesis||'';
  let answers=(prior.answers||[]).slice(0,MAX_TURNS),turns=Math.min(MAX_TURNS,Math.max(answers.length,Number(prior.turns)||0));
  let active=!!initial.guideOpen&&turns<MAX_TURNS&&!!topic.value.trim()&&!!thesis.value.trim();
  const route=()=>style.value==='problem'&&answers[0]?.choice?.startsWith('工程选型')?'engineering':style.value;
  const current=()=>questions(topic.value,thesis.value,route());
  const answer=()=>({thesis:thesis.value.trim(),turns,answers:answers.map(x=>({...x}))});
  const btn=(title,fn,cls='text-button')=>{const b=el('button',cls,title);b.type='button';b.onclick=fn;return b;};
  function draw(){
    area.replaceChildren();start.hidden=active||turns>=MAX_TURNS;
    const qs=current();
    start.textContent=answers.length?(answers.length>=qs.length?'调整选择':'继续构思'):'引导构思';
    if(answers.length){
      const chosen=el('div','guide-choices');
      answers.forEach((item,i)=>{
        const b=btn(item.choice.split('。')[0],()=>{if(turns>=MAX_TURNS)return;answers=answers.slice(0,i);active=true;draw();onChange();},'guide-chip');
        b.title=item.focus+' '+item.choice;b.disabled=turns>=MAX_TURNS;chosen.append(b);
      });
      area.append(chosen);
    }
    if(active&&turns<MAX_TURNS&&answers.length<qs.length){
      const question=qs[answers.length],line=el('div','guide-row');
      const options=el('div','guide-options');
      line.append(el('strong','',question.focus),el('small','ux-muted','第 '+(answers.length+1)+' / '+qs.length+' 题'));
      question.choices.forEach(({name,description,value},index)=>{
        const b=btn('',()=>{
          if(!b.isConnected||!active||turns>=MAX_TURNS||current()[answers.length]?.key!==question.key)return;
          if(question.key==='axis')style.value=value==='engineering'?'problem':value;
          answers.push({key:question.key,focus:question.focus,choice:name+'。'+description});turns++;
          if(answers.length>=current().length||turns>=MAX_TURNS)active=false;
          draw();onChange();
        },'guide-option');
        b.append(el('span','guide-index',String.fromCharCode(65+index)),el('strong','',name),el('small','',description));options.append(b);
      });
      area.append(line,options);
      const foot=el('div','guide-row');
      if(answers.length)foot.append(btn('上一题',()=>{answers.pop();draw();onChange();}));
      foot.append(el('small','ux-muted','已答 '+turns+' 次，最多 19 次'),btn('按现有选择收束',()=>{active=false;draw();onChange();}));
      area.append(foot);
    }else if(answers.length){
      const summary=el('details','guide-summary');
      summary.append(el('summary','',turns>=MAX_TURNS?'已到 19 次上限，查看写作要求':'查看已整理的写作要求'));
      for(const row of answers)summary.append(el('p','',row.focus+' '+row.choice));
      area.append(summary);
    }
  }
  start.onclick=()=>{
    if(!topic.value.trim()){topic.focus();topic.reportValidity();return;}
    if(!thesis.value.trim()){thesis.focus();thesis.setCustomValidity('先用一句话写出你要回答的问题。');thesis.reportValidity();return;}
    if(answers.length>=current().length)answers.pop();
    active=true;draw();onChange();
  };
  function update(){
    thesis.setCustomValidity('');
    const qs=current(),bad=answers.findIndex((item,i)=>item.key!==qs[i]?.key||!qs[i].choices.some(c=>item.choice===c.name+'。'+c.description));
    if(bad>=0)answers=answers.slice(0,bad);
    if(!thesis.value.trim())active=false;
    if(answers.length>=qs.length)active=false;
    draw();
  }
  topic.addEventListener('input',update);thesis.oninput=update;
  style.addEventListener('change',()=>{answers=[];active=false;draw();onChange();});
  draw();
  return {root,active:()=>active,data:answer};
}
