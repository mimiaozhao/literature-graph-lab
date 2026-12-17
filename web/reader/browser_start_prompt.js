import {el} from './ui.js';

// A fresh, explicit check for each user-started online search. Opening or
// refreshing this dialog never requests a browser connection or starts a job.
export class BrowserStartPrompt {
  constructor({refresh,connect}) {
    this.refreshState=refresh;this.connectState=connect;this.epoch=0;
    this.dialog=el('dialog','browser-start-prompt');this.dialog.setAttribute('aria-labelledby','browser-start-title');
    const heading=el('h2','','开始前，请手动检查浏览器连接');heading.id='browser-start-title';
    const help=el('p','','请打开 Edge，并点击“手动连接 Edge”。如出现连接授权提示，请在浏览器中确认。已经连接时可复用当前连接。');
    this.message=el('p','help');this.message.setAttribute('role','status');this.message.setAttribute('aria-live','polite');
    const actions=el('div','inline-actions');
    this.connectButton=el('button','button secondary','手动连接 Edge');
    this.refreshButton=el('button','button secondary','刷新连接状态');
    this.cancelButton=el('button','button secondary','暂不开始');
    this.startButton=el('button','button primary','已检查，开始检索');
    for(const b of [this.connectButton,this.refreshButton,this.cancelButton,this.startButton])b.type='button';
    this.connectButton.onclick=()=>this.run(this.connectState);
    this.refreshButton.onclick=()=>this.run(this.refreshState);
    this.startButton.onclick=()=>this.proceed();this.cancelButton.onclick=()=>this.finish(false);
    this.dialog.oncancel=event=>{event.preventDefault();this.finish(false);};
    this.dialog.onclose=()=>{if(this.resolve)this.finish(false);};
    actions.append(this.connectButton,this.refreshButton,this.cancelButton,this.startButton);
    this.dialog.append(heading,help,this.message,actions);document.body.append(this.dialog);
  }
  get open(){return !!this.resolve;}
  ask(label='已检查，开始检索') {
    if(this.open)return this.pending;
    this.epoch++;this.state=null;this.error='';this.startButton.textContent=label;
    this.pending=new Promise(resolve=>{this.resolve=resolve;});this.paint();this.dialog.showModal();
    this.run(this.refreshState);return this.pending;
  }
  update(state){if(this.open){this.state=state;this.error='';this.paint();}}
  paint(){
    const status=this.state?.status;
    this.message.textContent=this.error||({connected:'浏览器已连接。确认当前连接可用后，再点击下方按钮开始。',
      connecting:'正在等待 Edge 连接授权。请在浏览器中确认，连接完成后再开始检索。',
      disabled:'校园浏览器通道未启用，请先在浏览器连接设置中启用。'}[status]||'尚未确认浏览器连接。请先手动连接，完成后可刷新状态。');
    this.startButton.disabled=!!this.busy||status!=='connected';
    this.connectButton.disabled=!!this.busy||['connected','connecting','disabled'].includes(status);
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
    if(this.busy||this.state?.status!=='connected')return;
    // Recheck at submission time, so a stale connected indicator cannot start
    // a task after the browser has disconnected.
    const epoch=this.epoch,state=await this.run(this.refreshState);
    if(epoch===this.epoch&&this.open&&state?.status==='connected')this.finish(true);
  }
  finish(accepted){
    const resolve=this.resolve;this.resolve=null;this.epoch++;this.busy=false;
    if(this.dialog.open)this.dialog.close();if(resolve)resolve(accepted);
  }
}
