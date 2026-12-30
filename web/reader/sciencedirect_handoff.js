import {api,readerAPI} from './api.js';
import {el, action, notice} from './ui.js';

const gates=new Set(['publisher_verification_required','sciencedirect_robot_check','publisher_verification_waiting_user']);
export const isScienceDirectGate=row=>!!row?.regular_url&&row.status==='waiting_user'&&gates.has(row.error);

function button(label, work, style='button secondary'){
  const b=el('button',style,label);b.type='button';
  b.onclick=()=>action(b,work);
  return b;
}

export class ScienceDirectHandoff {
  constructor(workspace, connection, live){
    this.workspace=workspace;
    this.banner=el('section','page-card sd-verification');
    this.banner.hidden=true;
    this.banner.setAttribute('aria-labelledby','sd-verification-title');
    live.before(this.banner);
    const settings=el('div','sd-settings');
    this.toggle=el('input');this.toggle.type='checkbox';this.toggle.id='sd-regular-browser';
    const label=el('label','checkbox-label');
    label.append(this.toggle,el('span','','ScienceDirect 使用日常浏览器'));
    this.help=el('p','help');
    this.toggle.onchange=()=>action(null,()=>this.changeMode(this.toggle.checked));
    settings.append(label,this.help);
    connection.append(settings);
  }

  updateSettings(){
    const w=this.workspace,state=w.browserState;
    if(this.changing)return;
    const active=w.session?.sciencedirect_manual??state?.options?.sciencedirect_manual;
    this.toggle.disabled=active==null;
    this.toggle.checked=active!==false;
    this.help.textContent=active===false?
      'ScienceDirect 可使用已连接的专用窗口。如遇人机验证循环，勾选此项。':
      '先查找公开全文。需要订阅时，点击论文旁的按钮手动下载。程序不会连接日常浏览器。';
  }

  async changeMode(manual, resume=null){
    const w=this.workspace;
    if(this.changing||w.controlling||w.accessBusy||w.selecting) {
      this.updateSettings();
      return;
    }
    this.changing=true;this.toggle.disabled=true;
    try{
      const current=w.session;
      if(resume&&current?.id!==resume.id)throw Error('请重新核对当前扩充任务。');
      const result=await api('/browser/sciencedirect-mode',{method:'POST',body:{mode:manual?'manual':'connected'}});
      if(w.browserState?.options)w.browserState.options.sciencedirect_manual=result.manual;
      if(w.session)w.session.sciencedirect_manual=result.manual;
      if(resume){
        await w.control('resume',resume,true);
        notice('已切换到日常浏览器模式。本机将先查询公开全文，找不到时可手动导入。');
      }else{
        if(current&&w.session?.id===current.id)await w.load(current.id,false);
        notice(manual?'已保存。ScienceDirect 将使用日常浏览器。':'已保存。ScienceDirect 可使用已连接的专用窗口。');
      }
    }finally{this.changing=false;this.updateSettings();}
  }

  async upload(session,row,file){
    if(!file)return;
    if(file.size>100*1024*1024)throw Error('请选择不超过 100 MB 的 PDF。');
    const w=this.workspace;
    if(w.session?.id!==session.id||w.session.revision!==session.revision)throw Error('任务已更新，请重新核对所选论文。');
    const form=new FormData();
    form.append('expected_revision',String(session.revision));form.append('paper_id',row.paper_id);
    form.append('file',file,'selected.pdf');
    const result=await w.accessPanel.apply('manual-pdf',form,session.id);
    if(result){
      if(w.resultFilter.value!=='all'){
        w.resultFilter.value='all';
        w.renderResults(result,true);
      }
      notice(result.phase==='waiting_user'?'PDF 已核验入库。点击“继续原任务”即可从断点继续。':'PDF 已核验入库，可在文献处理中选择解读。');
    }
  }

  choosePdf(bar,session,row){
    const canUpload=['paused','partial','waiting_user','round_review'].includes(session.phase)&&session.remaining>0;
    if(canUpload){
      const input=el('input');input.type='file';input.accept='application/pdf,.pdf';input.hidden=true;
      input.setAttribute('aria-label','选择本篇 PDF '+row.title);
      const choose=el('button','button secondary','导入本篇 PDF');choose.type='button';
      choose.onclick=()=>input.click();
      input.onchange=()=>{
        const file=input.files?.[0];input.value='';
        if(file)action(choose,()=>this.upload(session,row,file));
      };
      bar.append(input,choose);
    }
    return canUpload;
  }

  actions(host,session,row){
    const bar=el('div','inline-actions sd-actions');
    const choices=this.workspace.browserState?.options?.browsers||[];
    const installed=choices.filter(b=>b.available&&['edge','chrome'].includes(b.id));
    for(const browser of installed.length?installed:[{id:'default'}]){
      const label={edge:'用日常 Edge 打开',chrome:'用日常 Chrome 打开',default:'用默认浏览器打开'}[browser.id];
      bar.append(button(label,async()=>{
        if(this.workspace.session?.id!==session.id||this.workspace.session.revision!==session.revision)
          throw Error('任务已更新，请重新核对所选论文。');
        const body={paper_id:row.paper_id,browser:browser.id};
        if(row.regular_url)await api('/browser/open-regular',{method:'POST',body});
        else await readerAPI('/expansions/'+encodeURIComponent(session.id)+'/open-publication',{
          method:'POST',body:{...body,expected_revision:session.revision}});
        notice('请在日常浏览器中下载有权使用的 PDF，保存后回到这条记录导入。');
      }));
    }
    const canUpload=this.choosePdf(bar,session,row);
    bar.append(button('复制论文链接',async()=>{
      if(!navigator.clipboard?.writeText)throw Error('当前浏览器不支持复制，请复制此论文的 DOI。');
      await navigator.clipboard.writeText(row.regular_url||'https://doi.org/'+encodeURIComponent(row.doi).replace(/%2F/ig,'/'));
      notice('已复制论文链接，请粘贴到平常使用的浏览器。');
    },'text-button'));
    host.append(bar);
    if(!canUpload&&session.remaining>0&&['downloading','discovering','screening'].includes(session.phase)){
      host.append(el('p','help','请先暂停任务或等待本轮结束，再导入本篇 PDF。'));
    }
  }

  render(s){
    const row=s?.phase==='waiting_user'&&s.results?.find(isScienceDirectGate);
    const key=JSON.stringify([s?.id,s?.revision,row?.paper_id,s?.phase,s?.sciencedirect_manual,
      row?.diagnostics?.verification,this.workspace.browserState?.options?.selected]);
    if(this.bannerKey===key)return;
    this.bannerKey=key;this.banner.hidden=!row;this.banner.replaceChildren();
    if(!row)return;
    const title=el('h2','','ScienceDirect 需要人机验证，已暂停下载');title.id='sd-verification-title';
    const detail=el('p','','如果同一页重复验证，请关闭那个验证标签。用日常浏览器打开论文，下载后选择“导入本篇 PDF”。');
    this.banner.append(title,detail,el('strong','',row.title));
    this.actions(this.banner,s,row);
    const footer=el('div','sd-continue');
    footer.append(button(s.sciencedirect_manual?'继续查找公开全文':'切到日常模式并继续',
      ()=>s.sciencedirect_manual?this.workspace.control('resume',s,true):this.changeMode(true,s),'button primary'),
      el('span','help','此设置只影响本机的 ScienceDirect。任务会继续查找公开全文，其他平台不受影响。'));
    this.banner.append(footer);
  }
}
