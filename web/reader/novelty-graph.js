// Cytoscape is bundled with the existing citation graph; no external resources.
export class NoveltyGraph {
  constructor(container,onSelect){this.container=container;this.onSelect=onSelect;this.positions=new Map();this.collapsed=new Set();}
  render(data,{coverage='',direction='',showExcluded=false}={}){
    this.data=data;
    const first=this.session!==data.session_id;
    if(first){this.positions.clear();this.collapsed.clear();this.session=data.session_id;}
    const visible=data.edges.filter(e=>e.kind==='decomposes'||(!this.collapsed.has(e.source)&&
      (showExcluded||!e.excluded)&&(!coverage||e.coverage===coverage)&&(!direction||e.direction===direction)&&
      (showExcluded||coverage==='irrelevant'||e.coverage!=='irrelevant')));
    const linked=new Set(visible.flatMap(e=>[e.source,e.target]));
    const nodes=data.nodes.filter(n=>n.kind!=='paper'||linked.has(n.id));
    this.visible={nodes,edges:visible};
    if(!window.cytoscape){this.container.textContent='关系图暂不可用，请从文献列表选择要核对的证据。';return;}
    const aspects=nodes.filter(n=>n.kind==='aspect'),papers=nodes.filter(n=>n.kind==='paper');
    if(this.cy&&!first){this.cy.nodes().forEach(n=>this.positions.set(n.id(),{...n.position()}));}
    const point=(i,n,r)=>({x:Math.cos(2*Math.PI*i/Math.max(n,1)-Math.PI/2)*r,y:Math.sin(2*Math.PI*i/Math.max(n,1)-Math.PI/2)*r});
    const elements=nodes.map(n=>({data:{...n,fullLabel:n.label,caption:n.label.length>66?n.label.slice(0,66)+'…':n.label,label:n.label.length>32?n.label.slice(0,32)+'…':n.label},
      position:this.positions.get(n.id)||(n.kind==='proposition'?{x:0,y:0}:n.kind==='aspect'?point(aspects.indexOf(n),aspects.length,210):point(papers.indexOf(n),papers.length,460)),
      classes:n.kind+(n.verified?' verified':' pending')+(n.excluded?' excluded':'')}));
    visible.forEach(e=>elements.push({data:e,classes:e.kind+(e.kind==='candidate'||e.verified===false?' pending':'')+(e.excluded?' excluded':'')}));
    if(!this.cy){
      this.cy=window.cytoscape({container:this.container,elements:[],layout:{name:'preset'},minZoom:.12,maxZoom:4,wheelSensitivity:.2,
        style:[{selector:'node',style:{'label':'data(label)','font-size':18,'text-wrap':'wrap','text-overflow-wrap':'anywhere','text-max-width':130,'text-valign':'bottom','text-margin-y':8,'background-color':'#8eb1bb','width':44,'height':44}},
        {selector:'.proposition',style:{'shape':'round-rectangle','width':260,'height':118,'label':'data(caption)','text-max-width':232,'text-valign':'center','text-margin-y':0,'font-size':16,'background-color':'#236859','color':'#fff','font-weight':'bold'}},
        {selector:'.paper',style:{'font-size':14,'text-max-width':120}},
        {selector:'.aspect',style:{'shape':'diamond','width':56,'height':56,'background-color':'#b8a177'}},
        {selector:'edge',style:{'width':1.5,'curve-style':'bezier','line-color':'#b9c8c2','target-arrow-color':'#b9c8c2','target-arrow-shape':'triangle','label':'','font-size':14,'text-wrap':'wrap','text-overflow-wrap':'anywhere','text-max-width':220,'text-background-color':'#fff','text-background-opacity':.95,'text-rotation':'none'}},
        {selector:'edge[coverage="covered"]',style:{'line-color':'#28785b','target-arrow-color':'#28785b'}},
        {selector:'edge[coverage="different"],edge[direction="refutes"]',style:{'line-color':'#b65748','target-arrow-color':'#b65748'}},
        {selector:'edge[coverage="partial"],edge[coverage="insufficient"]',style:{'line-color':'#b28b3e','line-style':'dashed'}},
        {selector:'.pending',style:{'opacity':.65,'border-style':'dashed','border-width':2,'line-style':'dashed'}},
        {selector:'.excluded',style:{'opacity':.3}}, {selector:'.dimmed',style:{'opacity':.15}},
        {selector:'node:selected',style:{'border-color':'#17382f','border-width':3}},
        {selector:'edge:selected',style:{'line-color':'#17382f','width':3,'label':'data(label)'}}]});
      this.cy.on('tap','node,edge',event=>{const target=event.target;this.cy.elements().removeClass('dimmed');
        if(target.isNode())this.cy.elements().difference(target.closedNeighborhood()).addClass('dimmed');this.onSelect(target.data());});
      this.cy.on('tap',event=>{if(event.target===this.cy)this.cy.elements().removeClass('dimmed');});
    }
    const firstPapers=!this.hadPapers&&papers.length;
    this.hadPapers=!!papers.length;
    this.cy.json({elements});this.cy.getElementById('proposition').position({x:0,y:0}).lock();
    this.cy.resize();if(first||firstPapers)this.fit();
  }
  fit(){if(!this.cy)return;this.cy.resize();const p=this.cy.nodes().map(n=>n.position()),x=Math.max(100,...p.map(v=>Math.abs(v.x)))+110,y=Math.max(100,...p.map(v=>Math.abs(v.y)))+90;this.cy.zoom(Math.min(this.container.clientWidth/(2*x),this.container.clientHeight/(2*y),1.2));this.cy.pan({x:this.container.clientWidth/2,y:this.container.clientHeight/2});}
  collapse(id){this.collapsed.has(id)?this.collapsed.delete(id):this.collapsed.add(id);}
  png(){return this.cy?.png({full:true,bg:'#ffffff',scale:2});}
}
