import {$,el,remember,recalled} from './ui.js';
const clamp=(v,a,b)=>Math.min(b,Math.max(a,v));
const editable=target=>target?.closest?.('input,textarea,select,button,[contenteditable=true],dialog');
export const minZoom=.22,maxZoom=6;
const dist=t=>Math.hypot(t[0].clientX-t[1].clientX,t[0].clientY-t[1].clientY);
const middle=t=>[(t[0].clientX+t[1].clientX)/2,(t[0].clientY+t[1].clientY)/2];

export function installMotion(pdf){
  const host=$('pdf-container'),bar=$('pdf-toolbar'),pane=$('view-reading');
  const enabled=()=>!pane.hidden&&pdf.readingID&&pdf.viewer?.pagesCount;
  const tool=el('div','motion-tools');
  tool.setAttribute('role','group');tool.setAttribute('aria-label','原文操作');
  function icon(id,label,path,key){
    const b=el('button','icon-button motion-toggle');
    b.id=id;b.type='button';b.title=label+' ('+key+')';
    b.setAttribute('aria-label',label);b.setAttribute('aria-keyshortcuts',key);
    const ns='http://www.w3.org/2000/svg',svg=document.createElementNS(ns,'svg'),shape=document.createElementNS(ns,'path');
    svg.setAttribute('viewBox','0 0 24 24');svg.setAttribute('aria-hidden','true');shape.setAttribute('d',path);
    svg.append(shape);b.append(svg);tool.append(b);return b;
  }
  const controls={
    select:icon('motion-select','选择文字','M6 4h4q2 0 2 3v10q0 3-2 3H6M18 4h-4q-2 0-2 3m0 10q0 3 2 3h4M8 12h8','S'),
    hand:icon('motion-hand','拖动页面','M8 11V5a1.5 1.5 0 0 1 3 0v5-7a1.5 1.5 0 0 1 3 0v7-5a1.5 1.5 0 0 1 3 0v6-3a1.5 1.5 0 0 1 3 0v7a7 7 0 0 1-7 7h-1c-3 0-5-2-6-4l-3-6q-1-3 2-2l3 4z','H'),
    area:icon('motion-area','框选放大','M3 8V3h5m8 0h5v5M3 16v5h5m8 0h5v-5M8 12h8m-4-4v8','Z')
  };
  bar.insertBefore(tool,$('pdf-toc-toggle'));
  let mode=recalled('pdf-hand-v1',false)?'hand':'select',space=false,drag=null,pinch=null,zoomFrame=0,factor=1,origin=null;
  const rectangle=el('div','motion-rectangle');rectangle.hidden=true;pane.append(rectangle);
  const paint=()=>{
    host.dataset.mode=space?'hand':mode;
    host.classList.toggle('panning',!!drag&&drag.mode==='hand');
    for(const [key,b] of Object.entries(controls))b.setAttribute('aria-pressed',String(key===host.dataset.mode));
  };
  function setMode(value){
    mode=value;space=false;
    if(value!=='area')remember('pdf-hand-v1',value==='hand');
    paint();pdf.dismiss?.();
  }
  for(const [value,b] of Object.entries(controls))b.onclick=()=>{setMode(mode===value?'select':value);host.focus({preventScroll:true});};
  function point(x,y){
    const pages=pdf.viewer;
    let view;
    const node=document.elementFromPoint(x,y)?.closest('.page');
    if(node&&host.contains(node))view=pages.getPageView(Number(node.dataset.pageNumber)-1);
    view??=pages.getPageView(pages.currentPageNumber-1);
    const bounds=view?.div.getBoundingClientRect();
    if(!bounds?.width||!bounds.height)return null;
    return {div:view.div,dx:(x-bounds.left)/bounds.width,dy:(y-bounds.top)/bounds.height};
  }
  function place(hit,x,y){
    if(!hit?.div.isConnected)return;
    const b=hit.div.getBoundingClientRect();
    host.scrollBy({left:b.left+hit.dx*b.width-x,top:b.top+hit.dy*b.height-y,behavior:'instant'});
  }
  function center(){
    const b=host.getBoundingClientRect();
    return [b.left+host.clientWidth/2,b.top+host.clientHeight/2];
  }
  function scale(by,at=center(),destination=at){
    if(!enabled()||!Number.isFinite(by))return;
    pdf.dismiss?.();
    const v=pdf.viewer,current=v.currentScale,target=clamp(current*by,minZoom,maxZoom);
    const hit=point(...at);
    if(Math.abs(target-current)>.001)v.updateScale({scaleFactor:target/current,origin:at,drawingDelay:125});
    place(hit,...destination);pdf.drawHighlight();pdf.persist();
  }
  function queue(by,at){
    factor*=by;origin=at;
    if(!zoomFrame)zoomFrame=requestAnimationFrame(()=>{
      const amount=factor;factor=1;zoomFrame=0;scale(amount,origin);
    });
  }
  function finish(event,abort=false){
    if(!drag||event&&event.pointerId!==drag.id)return;
    const d=drag;drag=null;
    if(host.hasPointerCapture(d.id))host.releasePointerCapture(d.id);
    rectangle.hidden=true;
    if(!abort&&d.mode==='area'&&event){
      const dx=event.clientX-d.x,dy=event.clientY-d.y;
      scale(Math.min(Math.abs(dx)>8&&Math.abs(dy)>8?Math.min(host.clientWidth/Math.abs(dx),host.clientHeight/Math.abs(dy))*.93:1.6,8),
            [d.x+dx/2,d.y+dy/2],center());
      mode=recalled('pdf-hand-v1',false)?'hand':'select';
    }
    paint();
  }
  function reset(){
    finish(null,true);pinch=null;space=false;
    if(mode==='area')mode=recalled('pdf-hand-v1',false)?'hand':'select';
    cancelAnimationFrame(zoomFrame);zoomFrame=0;factor=1;
    paint();pdf.dismiss?.();
  }
  host.addEventListener('wheel',e=>{
    if(!enabled()||!(e.ctrlKey||e.metaKey))return;
    e.preventDefault();
    const dy=e.deltaY*(e.deltaMode===1?16:e.deltaMode===2?host.clientHeight:1);
    queue(Math.exp(-clamp(dy*(Math.abs(dy)<30?.008:.002),-.45,.45)),[e.clientX,e.clientY]);
  },{passive:false});
  host.addEventListener('pointerdown',e=>{
    if(!enabled()||drag||pinch||!e.isPrimary||(e.pointerType==='touch'&&mode!=='area')||e.button!==0&&e.button!==1)return;
    const box=host.getBoundingClientRect();
    if(e.clientX>=box.left+host.clientWidth||e.clientY>=box.top+host.clientHeight)return;
    const what=e.button===1||space?'hand':mode;
    if(what==='select')return;
    e.preventDefault();e.stopPropagation();pdf.dismiss?.();host.focus({preventScroll:true});
    drag={mode:what,x:e.clientX,y:e.clientY,left:host.scrollLeft,top:host.scrollTop,id:e.pointerId};
    host.setPointerCapture(e.pointerId);paint();
  },true);
  host.addEventListener('pointermove',e=>{
    if(drag?.id!==e.pointerId)return;
    if(drag.mode==='hand'){
      host.scrollTo({left:drag.left+drag.x-e.clientX,top:drag.top+drag.y-e.clientY,behavior:'instant'});
    }else{
      rectangle.hidden=false;
      Object.assign(rectangle.style,{left:Math.min(drag.x,e.clientX)+'px',top:Math.min(drag.y,e.clientY)+'px',
        width:Math.abs(drag.x-e.clientX)+'px',height:Math.abs(drag.y-e.clientY)+'px'});
    }
  });
  host.addEventListener('pointerup',e=>finish(e));
  host.addEventListener('lostpointercapture',e=>finish(e,true));
  host.addEventListener('pointercancel',e=>finish(e,true));
  host.addEventListener('touchstart',e=>{
    if(e.touches.length!==2||!enabled())return;
    if(drag)finish(null,true);
    if(e.cancelable)e.preventDefault();
    pinch={distance:dist(e.touches),center:middle(e.touches)};pdf.dismiss?.();
  },{passive:false});
  host.addEventListener('touchmove',e=>{
    if(!pinch||e.touches.length!==2)return;
    if(e.cancelable)e.preventDefault();
    const d=dist(e.touches),p=middle(e.touches);
    if(pinch.distance>1&&d>1)scale(d/pinch.distance,pinch.center,p);
    pinch={distance:d,center:p};
  },{passive:false});
  for(const name of ['touchend','touchcancel'])host.addEventListener(name,()=>{pinch=null;});
  window.addEventListener('keydown',e=>{
    if(!enabled()||editable(e.target)||document.querySelector('dialog[open]')||e.altKey||e.isComposing)return;
    const k=e.key.toLowerCase();
    if(e.ctrlKey||e.metaKey){
      if(k==='f'){$('pdf-find-input').focus();$('pdf-find-input').select();}
      else if(k==='+'||k==='=')queue(1.18,center());
      else if(k==='-')queue(1/1.18,center());
      else if(k==='0')pdf.viewer.currentScaleValue='page-width';
      else return;
    }else if(k===' '){space=true;paint();}
    else if(k==='escape'){reset();return;}
    else if(['s','h','z'].includes(k))setMode(({s:'select',h:'hand',z:'area'})[k]);
    else return;
    e.preventDefault();
  });
  window.addEventListener('keyup',e=>{if(e.code==='Space'||e.key===' '){space=false;paint();}});
  window.addEventListener('blur',reset);
  host.addEventListener('scroll',()=>pdf.dismiss?.(),{passive:true});
  paint();return {scale,reset,selecting:()=>!drag&&!pinch&&!space&&mode==='select'};
}
