import {el} from './ui.js';
import {browserControls, browserPicker} from './expansion_browser.js';

// A fresh, explicit check for each user-started online search. Opening or
// refreshing this dialog never requests a browser connection or starts a job.
export class BrowserStartPrompt {
  constructor({refresh,connect,disconnect,choose}) {
    this.refreshState=refresh;this.connectState=connect;this.epoch=0;
    this.dialog=el('dialog','browser-start-prompt');this.dialog.setAttribute('aria-labelledby','browser-start-title');
    const heading=el('h2','','开始前，请手动检查浏览器连接');heading.id='browser-start-title';
    const help=el('p');
    this.help=help;this.heading=heading;this.initialHeading=heading.textContent;
    this.picker=browserPicker(choose);
    this.message=el('p','help');this.message.setAttribute('role','status');this.message.setAttribute('aria-live','polite');
    const actions=el('div','inline-actions');
    this.connectButton=el('button','button secondary','连接浏览器');
    this.disconnectButton=el('button','button secondary','断开连接');
    this.disconnectButton.onclick=()=>this.run(disconnect);
    this.refreshButton=el('button','button secondary','刷新连接状态');
    this.cancelButton=el('button','button secondary','暂不开始');
    this.startButton=el('button','button primary','已检查，开始检索');
    for(const b of [this.connectButton,this.disconnectButton,this.refreshButton,this.cancelButton,this.startButton])b.type='button';
    this.connectButton.onclick=()=>this.run(this.connectState);
    this.refreshButton.onclick=()=>this.run(this.refreshState);
    this.startButton.onclick=()=>this.proceed();this.cancelButton.onclick=()=>this.finish(false);
    this.dialog.oncancel=event=>{event.preventDefault();this.finish(false);};
    this.dialog.onclose=()=>{if(this.resolve)this.finish(false);};
    actions.append(this.connectButton,this.disconnectButton,this.refreshButton,this.cancelButton,this.startButton);
    this.dialog.append(heading,help,this.picker.label,this.message,actions);document.body.append(this.dialog);
  }
  get open(){return !!this.resolve;}
  ask(label='已检查，开始检索',{requireConnection=false}={}) {
    if(this.open)return this.pending;
    this.requireConnection=requireConnection;
    this.epoch++;this.state=null;this.error='';this.startLabel=label;this.startButton.textContent=label;
    this.pending=new Promise(resolve=>{this.resolve=resolve;});this.paint();this.dialog.showModal();
    this.run(this.refreshState);return this.pending;
  }
  update(state){if(this.open){this.state=state;this.error='';this.paint();}}
  canProceed(state) {
    if(state?.status==='connected')return true;
    if(this.requireConnection||state?.status==='connecting'||state?.status==='unknown')return false;
    return state?.scihub_fallback===true||state?.can_search_without_browser===true;
  }
  paint(){
    const status=this.state?.status;
    const {message,name,active,unavailable}=browserControls(this.state||{});
    const fallback=!this.requireConnection&&this.state?.scihub_fallback===true;
    const optional=!this.requireConnection&&this.state?.can_search_without_browser===true;
    this.heading.textContent=this.requireConnection?'连接机构登录浏览器':fallback||optional?'确认下载路径':this.initialHeading;
    this.help.textContent=this.requireConnection?'打开机构登录页需要已连接的浏览器。':
      fallback?'先复核本机已有文件，学校通道未取得有效 PDF 时尝试 Sci-Hub。优先发送 DOI，缺少时用题名在 Crossref 匹配。按设置检查开放全文。':
      optional?'可以先检索并尝试公开全文。需要学校订阅时，请连接浏览器。':'开始前请确认浏览器已连接。';
    if(!this.requireConnection&&this.state?.options?.sciencedirect_manual){
      this.help.textContent='ScienceDirect 会先查找公开副本，订阅全文可在日常浏览器中打开，无需连接专用窗口。其他平台可按需连接。';
    }
    this.message.textContent=this.error||(this.state?message:'正在检查浏览器…');
    this.picker.render(this.state,!!this.busy);
    this.startButton.textContent=(fallback||optional)&&status!=='connected'?'暂不连接，继续使用可用来源':this.startLabel;
    this.startButton.disabled=!!this.busy||!!this.error||!this.canProceed(this.state);
    this.connectButton.textContent='手动连接 '+name;
    this.connectButton.hidden=active;
    this.connectButton.disabled=!!this.busy||unavailable||!this.state;
    this.disconnectButton.hidden=!active;
    this.disconnectButton.disabled=!!this.busy||!!this.state?.busy;
    this.refreshButton.disabled=!!this.busy;
  }
  async run(work){
    if(this.busy||!this.open)return null;
    const epoch=this.epoch;this.busy=true;this.error='';this.paint();
    try{const state=await work();if(epoch!==this.epoch)return null;this.state=state;return state;}
    catch(error){if(epoch===this.epoch){this.state=null;this.error='连接状态检查失败：'+error.message;}return null;}
    finally{if(epoch===this.epoch){this.busy=false;this.paint();}}
  }
  async proceed(){
    if(this.busy||this.error||!this.canProceed(this.state))return;
    // Recheck at submission time, so a stale connected indicator cannot start
    // a task after the browser has disconnected.
    const before=this.state,epoch=this.epoch,state=await this.run(this.refreshState);
    if(epoch!==this.epoch||!this.open||!this.canProceed(state))return;
    const connectionChanged=(before.status==='connected')!==(state.status==='connected');
    if(connectionChanged||before.browser!==state.browser||!!before.scihub_fallback!==!!state.scihub_fallback){
      this.message.textContent='连接或下载来源已变化，请核对后再次确认。';
      return;
    }
    this.finish(true);
  }
  finish(accepted){
    const resolve=this.resolve;this.resolve=null;this.epoch++;this.busy=false;
    if(this.dialog.open)this.dialog.close();if(resolve)resolve(accepted);
  }
}
