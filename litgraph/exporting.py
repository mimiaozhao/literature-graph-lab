"""Portable, provenance-preserving graph exports."""
from __future__ import annotations

import csv
import hashlib
import html
import io
import json
import math
import re
import tempfile
import unicodedata
import zipfile
from pathlib import Path
from typing import Any

import networkx as nx

_SCHEMA = "litgraph-export-v1"


def _safe_json(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _safe_json(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_safe_json(item) for item in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, Path):
        return str(value)
    return value


def _json(value: Any, *, pretty: bool = False) -> str:
    return json.dumps(_safe_json(value), ensure_ascii=False, allow_nan=False, indent=2 if pretty else None)


def _stem(graph: dict) -> str:
    value = str(graph.get("id") or graph.get("seed_id") or "graph")
    clean = re.sub(r"[^A-Za-z0-9_.-]+", "-", value).strip(".-")[:80]
    return "litgraph-" + (clean or hashlib.sha256(value.encode("utf-8")).hexdigest()[:12])


def _atomic_bytes(path: Path, content: bytes) -> Path:
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(prefix=".litgraph-", dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(content)
        temporary.replace(path)
    finally:
        if temporary and temporary.exists():
            temporary.unlink()
    return path


def _csv_value(value: Any) -> Any:
    if value is None:
        return ""
    if isinstance(value, (dict, list, tuple, set)):
        value = _json(value)
    if isinstance(value, str) and (value.startswith(("\t", "\r", "\n")) or value.lstrip().startswith(("=", "+", "-", "@"))):
        return "'" + value
    return value


def _csv_bytes(rows: list[dict], fields: list[str]) -> bytes:
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=fields, extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow({key: _csv_value(row.get(key)) for key in fields})
    return stream.getvalue().encode("utf-8-sig")


def _csv_zip(graph: dict, trace: dict | None) -> bytes:
    stream = io.BytesIO()
    nodes = [{
        **paper,
        **{key: paper.get("graph_metrics", {}).get(key) for key in
           ("local_citations", "pagerank", "total_citations", "fwci", "metric_source", "fwci_source", "relevance")},
    } for paper in graph.get("nodes", [])]
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("nodes.csv", _csv_bytes(nodes, [
            "id", "doi", "title", "authors", "year", "abstract", "type", "local_citations",
            "pagerank", "total_citations", "fwci", "metric_source", "fwci_source", "relevance",
            "ids", "metrics", "urls", "sources",
        ]))
        archive.writestr("edges.csv", _csv_bytes(graph.get("edges", []), [
            "source", "target", "kind", "method", "weight", "shared_count", "provider", "fetched_at", "evidence",
        ]))
        archive.writestr("coverage.csv", _csv_bytes(graph.get("coverage", []), [
            "paper_id", "direction", "provider", "complete", "cursor", "warnings",
        ]))
        archive.writestr("metadata.json", _json({
            "schema": _SCHEMA, **{key: value for key, value in graph.items() if key not in {"nodes", "edges"}},
            "csv_note": "UTF-8 BOM. Empty numeric cells mean unknown. Dangerous spreadsheet text is prefixed with an apostrophe.",
        }, pretty=True).encode("utf-8"))
        if trace is not None:
            archive.writestr("trace.json", _json(trace, pretty=True).encode("utf-8"))
    return stream.getvalue()


def _graphml_bytes(graph: dict, trace: dict | None) -> bytes:
    model = nx.MultiDiGraph()
    for key, value in graph.items():
        if key not in {"nodes", "edges"} and value is not None:
            model.graph[str(key)] = _graphml_value(value)
    model.graph["export_schema"] = _SCHEMA
    model.graph["citation_direction"] = "citing_to_cited"
    if trace is not None:
        model.graph["trace_json"] = _json(trace)
    node_ids = set()
    for paper in graph.get("nodes", []):
        paper_id = str(paper["id"])
        node_ids.add(paper_id)
        attributes = {str(key): _graphml_value(value) for key, value in paper.items() if key != "id" and value is not None}
        model.add_node(paper_id, **attributes)
    for index, edge in enumerate(graph.get("edges", [])):
        source, target = str(edge.get("source", "")), str(edge.get("target", ""))
        if source not in node_ids or target not in node_ids:
            continue
        attributes = {
            str(key): _graphml_value(value) for key, value in edge.items()
            if key not in {"source", "target", "id"} and value is not None
        }
        attributes["directed_relation"] = edge.get("kind", "citation") == "citation"
        model.add_edge(source, target, key="edge-%d" % index, **attributes)
    stream = io.BytesIO()
    nx.write_graphml(model, stream, encoding="utf-8", infer_numeric_types=True)
    return stream.getvalue()


def _graphml_value(value: Any) -> Any:
    if isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float) and math.isfinite(value):
        return value
    return _json(value)


def _bibtex_escape(value: Any) -> str:
    replacements = {
        "\\": r"\textbackslash{}", "{": r"\{", "}": r"\}", "&": r"\&", "%": r"\%",
        "$": r"\$", "#": r"\#", "_": r"\_", "~": r"\textasciitilde{}", "^": r"\textasciicircum{}",
    }
    return "".join(replacements.get(character, character) for character in str(value).replace("\r", " ").replace("\n", " "))


def _bibtex(graph: dict) -> str:
    entries = []
    for paper in graph.get("nodes", []):
        stable_id = str(paper.get("doi") or paper.get("id") or paper.get("title"))
        author = (paper.get("authors") or ["paper"])[0]
        if not isinstance(author, str):
            author = str(author)
        surname = author.split()[-1] if author.split() else "paper"
        surname = re.sub(r"[^a-zA-Z0-9]", "", unicodedata.normalize("NFKD", surname)) or "paper"
        key = surname[:24] + str(paper.get("year") or "nd") + hashlib.sha256(stable_id.encode("utf-8")).hexdigest()[:8]
        paper_type = str(paper.get("type") or "").lower()
        entry_type = "inproceedings" if "conference" in paper_type else "book" if paper_type == "book" else "article"
        if paper_type in {"preprint", "dataset", "other"}:
            entry_type = "misc"
        values = {"title": paper.get("title") or "", "author": " and ".join(paper.get("authors") or []),
                  "year": paper.get("year"), "doi": paper.get("doi")}
        landing = (paper.get("urls") or {}).get("landing")
        if landing:
            values["url"] = landing
        venue = paper.get("journal") or paper.get("venue")
        if venue:
            values["booktitle" if entry_type == "inproceedings" else "journal"] = venue
        fields = [f"  {name} = {{{_bibtex_escape(value)}}}" for name, value in values.items() if value not in (None, "")]
        entries.append("@" + entry_type + "{" + key + ",\n" + ",\n".join(fields) + "\n}")
    return "\n\n".join(entries) + ("\n" if entries else "")


def _script_json(value: Any) -> str:
    # JSON occurs inside a raw HTML script element: escape parser delimiters as
    # well as the Unicode separators, then parse it as data, never as JavaScript.
    return (_json(value).replace("&", r"\u0026").replace("<", r"\u003c")
            .replace(">", r"\u003e").replace("\u2028", r"\u2028").replace("\u2029", r"\u2029"))


def _offline_html(graph: dict, trace: dict | None) -> str:
    vendor_path = Path(__file__).resolve().parents[1] / "web" / "vendor" / "cytoscape.min.js"
    if not vendor_path.is_file():
        raise FileNotFoundError("Offline graph export requires web/vendor/cytoscape.min.js")
    vendor = vendor_path.read_text(encoding="utf-8").replace("</script", r"<\/script")
    title = str(graph.get("title") or "文献关系与溯源")
    payload = {"schema": _SCHEMA, "graph": graph, "trace": trace}
    substitutions = {
        "PAGE_TITLE": html.escape(title),
        "GRAPH_PAYLOAD": _script_json(payload),
        "CYTOSCAPE_VENDOR": vendor,
    }
    # One pass prevents user metadata that resembles a template token from
    # undergoing a second, unintended substitution.
    return re.sub(r"__(PAGE_TITLE|GRAPH_PAYLOAD|CYTOSCAPE_VENDOR)__",
                  lambda match: substitutions[match.group(1)], _HTML)


_HTML = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>__PAGE_TITLE__</title>
<style>
:root{font-family:Inter,"Segoe UI","Microsoft YaHei",sans-serif;color:#182536;background:#f4f7fb;line-height:1.5}
*{box-sizing:border-box}body{margin:0}header{padding:22px 28px 14px;background:#fff;border-bottom:1px solid #dce3ee}
header h1{font-size:22px;margin:0 0 5px;overflow-wrap:anywhere}header p{margin:0;font-size:13px;color:#5f6d81}
.controls{padding:13px 28px;display:flex;gap:12px;align-items:end;flex-wrap:wrap;border-bottom:1px solid #dce3ee;background:#fff}
label{font-size:12px;color:#506178;display:flex;flex-direction:column;gap:4px}input,select,button{font:inherit;border:1px solid #ccd5e3;border-radius:7px;padding:7px 9px;background:#fff;color:#20324b}
input[type=number]{width:90px}input[type=search]{width:190px}button{cursor:pointer}button:hover{background:#eef3fb}button:focus,input:focus,select:focus{outline:2px solid #4687d8}
.check{flex-direction:row;align-items:center;margin-bottom:7px}.layout{display:grid;grid-template-columns:minmax(0,1fr) 340px;height:calc(100vh - 184px);min-height:500px}
.canvas-wrap{position:relative;min-height:460px}#graph{height:100%;width:100%;background:radial-gradient(#dce4ed .7px,transparent .7px);background-size:18px 18px}
.legend{position:absolute;bottom:14px;left:16px;background:rgba(255,255,255,.94);border:1px solid #dce3ee;border-radius:8px;padding:9px 12px;font-size:12px;color:#51647a;max-width:90%}
aside{overflow:auto;background:#fff;border-left:1px solid #dce3ee;padding:21px}aside h2{font-size:18px;line-height:1.55;margin:0 0 14px;overflow-wrap:anywhere}
.small{font-size:12px;color:#697a8e}.kv{display:grid;grid-template-columns:100px 1fr;gap:6px 10px;font-size:13px;margin:14px 0}.kv dt{color:#728098}.kv dd{margin:0;overflow-wrap:anywhere}
#abstract{font-size:13px;white-space:pre-wrap;overflow-wrap:anywhere}#links a{display:inline-block;color:#246cbd;margin:5px 12px 6px 0;font-size:13px}
.notice{font-size:12px;color:#765b25;background:#fff7e4;border-radius:7px;padding:10px;margin-top:18px}.trace{border-top:1px solid #e5eaf1;margin-top:22px;padding-top:14px}.trace button{display:block;text-align:left;width:100%;margin:7px 0;font-size:12px}
#status{margin-top:8px;font-size:12px;color:#6b7d92}#error{color:#a12424;padding:20px;display:none}
@media(max-width:850px){header,.controls{padding-left:16px;padding-right:16px}.layout{grid-template-columns:1fr;height:auto}.canvas-wrap{height:65vh}aside{border-left:0;border-top:1px solid #dce3ee;max-height:65vh}}
</style></head><body>
<header><h1>__PAGE_TITLE__</h1><p>可离线打开 · 引用箭头指向被引用文献 · 点击节点查看来源与影响指标</p><div id="status"></div></header>
<div class="controls">
<label>影响指标<select id="metric"><option value="total_citations">总被引（标注来源）</option><option value="local_citations">图内被引</option><option value="pagerank">局部 PageRank</option><option value="fwci">FWCI</option><option value="relevance">主题相关性</option></select></label>
<label>关系<select id="relations"><option value="citation">直接引用</option><option value="all">引用与相似关系</option></select></label>
<label>起始年份<input id="yearMin" type="number" aria-label="起始年份"></label><label>结束年份<input id="yearMax" type="number" aria-label="结束年份"></label>
<label class="check"><input id="unknownYear" type="checkbox" checked>包含未知年份</label>
<label>定位论文<input id="search" type="search" placeholder="题名 / DOI / 作者"></label>
<button id="fit">适应视图</button><button id="zoomIn" aria-label="放大">＋</button><button id="zoomOut" aria-label="缩小">－</button>
<button id="layout">重新布局</button><button id="reset">重置筛选</button>
</div>
<div id="error"></div>
<div class="layout"><div class="canvas-wrap"><div id="graph"></div>
<div class="legend">金色：种子论文　蓝色：论文　紫色：综述<br>实线箭头：直接引用　虚线：相似关系（非直接引用）<br>大小：所选指标的对数缩放；空值按最小节点显示</div></div>
<aside><h2 id="paperTitle">选择一篇论文</h2><div class="small" id="authors"></div><dl class="kv" id="details"></dl><div id="links"></div><p id="abstract"></p>
<div class="notice">引用量不等于研究质量。图谱仅覆盖已获取数据；未知数值显示为“—”。局部中心性会随扩展范围变化。</div>
<div class="trace" id="tracePanel"></div></aside></div>
<script id="graph-data" type="application/json">__GRAPH_PAYLOAD__</script>
<script>__CYTOSCAPE_VENDOR__</script>
<script>
(function(){
"use strict";
const payload=JSON.parse(document.getElementById("graph-data").textContent), graph=payload.graph;
const papers=new Map((graph.nodes||[]).map(p=>[String(p.id),p]));
const seed=String(graph.seed_id||""), metric=document.getElementById("metric");
const byId=id=>document.getElementById(id), finite=v=>typeof v==="number"&&Number.isFinite(v);
const number=v=>finite(v)?(Number.isInteger(v)?v.toLocaleString():v.toLocaleString(undefined,{maximumFractionDigits:4})):"—";
const elements=[];
papers.forEach((p,id)=>elements.push({data:{id:id,label:p.title||id,seed:id===seed,review:/review|survey|综述|meta.?analysis/i.test(p.type||""),size:20}}));
(graph.edges||[]).forEach((e,i)=>{
 const source=String(e.source),target=String(e.target);
 if(papers.has(source)&&papers.has(target))elements.push({data:{id:"edge-"+i,source:source,target:target,kind:e.kind||"citation",method:e.method||"",weight:e.weight,provider:e.provider||""}});
});
if(typeof cytoscape==="undefined"){byId("error").style.display="block";byId("error").textContent="离线图形组件未能加载。";return;}
const cy=cytoscape({container:byId("graph"),elements:elements,minZoom:.06,maxZoom:5,wheelSensitivity:.25,
 style:[
 {selector:"node",style:{"width":"data(size)","height":"data(size)","background-color":"#4d88bd","border-width":1.5,"border-color":"#fff","label":"data(label)","font-size":9,"color":"#344b68","text-valign":"bottom","text-margin-y":5,"text-max-width":"110px","text-wrap":"ellipsis","text-background-color":"#f4f7fb","text-background-opacity":.75}},
 {selector:"node[?review]",style:{"background-color":"#9b78bc"}},
 {selector:"node[?seed]",style:{"background-color":"#d9a539","border-color":"#a77218","border-width":3}},
 {selector:"edge",style:{"width":1.1,"line-color":"#91a7be","target-arrow-color":"#8198b2","target-arrow-shape":"triangle","curve-style":"bezier","opacity":.7,"arrow-scale":.75}},
 {selector:'edge[kind="similarity"]',style:{"line-style":"dashed","line-color":"#c4b6d0","target-arrow-shape":"none","opacity":.5}},
 {selector:".hidden",style:{"display":"none"}},
 {selector:".dimmed",style:{"opacity":.12}},
 {selector:"node:selected",style:{"border-width":4,"border-color":"#133b65","text-background-opacity":1}},
 {selector:"edge:selected",style:{"line-color":"#174c85","target-arrow-color":"#174c85","width":3}}
 ],layout:{name:"preset"}});
const years=Array.from(papers.values()).map(p=>Number(p.year)).filter(y=>Number.isInteger(y)&&y>0);
if(years.length){byId("yearMin").value=Math.min.apply(null,years);byId("yearMax").value=Math.max.apply(null,years);}
function show(p){
 byId("paperTitle").textContent=p.title||p.id;
 byId("authors").textContent=(p.authors||[]).join(" · ");
 const m=p.graph_metrics||{}, details=byId("details");details.replaceChildren();
 const values=[["年份",p.year==null?"—":String(p.year)],["文献类型",p.type||"—"],["DOI",p.doi||"—"],["总被引",number(m.total_citations)],["计数来源",m.metric_source||"—"],["图内被引",number(m.local_citations)],["局部 PageRank",number(m.pagerank)],["FWCI",number(m.fwci)],["FWCI 来源",m.fwci_source||"—"],["主题相关性",number(m.relevance)]];
 Object.entries(p.metrics||{}).forEach(([provider,value])=>{
  if(value&&value.fetched_at)values.push([provider+" 查询时间",String(value.fetched_at)]);
 });
 values.forEach(([key,value])=>{const dt=document.createElement("dt"),dd=document.createElement("dd");dt.textContent=key;dd.textContent=value;details.append(dt,dd);});
 byId("abstract").textContent=p.abstract||"此记录未提供摘要。";
 byId("links").replaceChildren();
 [["出版页面",(p.urls||{}).landing],["PDF 来源",(p.urls||{}).pdf],["DOI 链接",p.doi?"https://doi.org/"+p.doi:null]].forEach(([label,url])=>{
  if(!url)return;try{const checked=new URL(url);if(!["http:","https:"].includes(checked.protocol))return;
  const anchor=document.createElement("a");anchor.textContent=label;anchor.href=checked.href;anchor.target="_blank";anchor.rel="noopener noreferrer";byId("links").append(anchor);}catch(_error){}
 });
}
function update(){
 const key=metric.value;
 const values=Array.from(papers.values()).map(p=>(p.graph_metrics||{})[key]).filter(v=>finite(v)&&v>=0);
 const max=values.length?Math.max.apply(null,values):0;
 const min=byId("yearMin").value===""?-Infinity:Number(byId("yearMin").value),maxYear=byId("yearMax").value===""?Infinity:Number(byId("yearMax").value);
 const needle=byId("search").value.trim().toLocaleLowerCase();
 cy.batch(()=>{
  cy.nodes().forEach(node=>{
   const p=papers.get(node.id()),v=(p.graph_metrics||{})[key],y=Number(p.year),known=p.year!=null&&Number.isInteger(y)&&y>0;
   node.data("size",finite(v)&&v>=0&&max>0?17+37*Math.log1p(v)/Math.log1p(max):17);
   const hidden=known?(y<min||y>maxYear):!byId("unknownYear").checked;node.toggleClass("hidden",hidden);
   const match=!needle||[p.title,p.doi,(p.authors||[]).join(" ")].join(" ").toLocaleLowerCase().includes(needle);
   node.toggleClass("dimmed",!match);
  });
  cy.edges().forEach(edge=>{edge.toggleClass("hidden",edge.source().hasClass("hidden")||edge.target().hasClass("hidden")||(byId("relations").value==="citation"&&edge.data("kind")!=="citation"));});
 });
 const partial=(graph.coverage||[]).filter(c=>c.complete!==true).length;
 byId("status").textContent=cy.nodes(":visible").length+" / "+papers.size+" 篇论文 · "+cy.edges(":visible").length+" 条可见关系 · "+(partial?partial+" 条抓取记录未完成":"请结合来源覆盖记录核查完整性");
}
function layout(){cy.elements(":visible").layout({name:"cose",animate:false,randomize:true,nodeRepulsion:5000,idealEdgeLength:95,padding:35,numIter:700}).run();}
cy.on("tap","node",event=>show(papers.get(event.target.id())));
cy.on("tap","edge",event=>{
 const edge=event.target, original=(graph.edges||[])[Number(edge.id().replace("edge-",""))];
 byId("paperTitle").textContent=edge.data("kind")==="citation"?"引用关系":"相似关系（非直接引用）";
 byId("authors").textContent=(papers.get(edge.data("source")).title||edge.data("source"))+" → "+(papers.get(edge.data("target")).title||edge.data("target"));
 byId("details").replaceChildren();byId("links").replaceChildren();
 byId("abstract").textContent=JSON.stringify(original,null,2);
});
["metric","relations","unknownYear"].forEach(id=>byId(id).addEventListener("change",update));
["yearMin","yearMax","search"].forEach(id=>byId(id).addEventListener("input",update));
byId("fit").onclick=()=>cy.fit(cy.elements(":visible"),35);
byId("zoomIn").onclick=()=>cy.zoom({level:Math.min(cy.maxZoom(),cy.zoom()*1.25),renderedPosition:{x:cy.width()/2,y:cy.height()/2}});
byId("zoomOut").onclick=()=>cy.zoom({level:Math.max(cy.minZoom(),cy.zoom()/1.25),renderedPosition:{x:cy.width()/2,y:cy.height()/2}});
byId("layout").onclick=layout;
byId("reset").onclick=()=>{byId("search").value="";byId("unknownYear").checked=true;byId("relations").value="citation";if(years.length){byId("yearMin").value=Math.min.apply(null,years);byId("yearMax").value=Math.max.apply(null,years);}update();cy.fit(cy.elements(":visible"),35);};
const panel=byId("tracePanel");
if(payload.trace){
 const heading=document.createElement("strong");heading.textContent="溯源候选 · 待原文核实";panel.append(heading);
 const summary=document.createElement("p");summary.className="small";summary.textContent=payload.trace.summary||"";panel.append(summary);
 (payload.trace.candidates||[]).forEach(candidate=>{
  const button=document.createElement("button");button.textContent=candidate.rank+". "+(candidate.title||candidate.id);
  button.onclick=()=>{
   const node=cy.getElementById(String(candidate.id));if(!node.length)return;
   byId("reset").click();cy.nodes().unselect();node.select();show(papers.get(String(candidate.id)));
   cy.animate({center:{eles:node},zoom:Math.max(1,cy.zoom())},{duration:250});
   const note=document.createElement("p");note.className="notice";note.textContent=(candidate.review_notes||[]).join(" ")+" 路径："+(candidate.path||[]).map(id=>(papers.get(String(id))||{}).title||id).join(" → ");byId("abstract").append(note);
  };panel.append(button);
 });
}else{panel.textContent="本导出未包含溯源候选。";}
update();layout();if(papers.has(seed))show(papers.get(seed));
})();
</script></body></html>
"""


def export_graph(graph: dict, format: str, out_dir: Path, trace: dict | None = None) -> Path:
    """Export one graph; CSV is a ZIP, HTML includes its visualization runtime.

    JSON and evidence exports preserve null values. GraphML omits unknown scalar
    attributes and stores nested metadata as JSON. Export writes are atomic.
    """
    export_format = format.lower().lstrip(".")
    aliases = {"bib": "bibtex", "zip": "csv", "evidence-json": "evidence"}
    export_format = aliases.get(export_format, export_format)
    extensions = {"json": ".json", "graphml": ".graphml", "csv": ".zip", "bibtex": ".bib", "html": ".html", "evidence": "-evidence.json"}
    if export_format not in extensions:
        raise ValueError("Unsupported export format: " + format)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    output = out_dir / (_stem(graph) + extensions[export_format])
    if export_format == "json":
        data = dict(graph)
        if trace is not None:
            data["trace"] = trace
        content = _json(data, pretty=True).encode("utf-8")
    elif export_format == "evidence":
        content = _json({
            "schema": _SCHEMA, "graph_id": graph.get("id"), "seed_id": graph.get("seed_id"),
            "title": graph.get("title"), "topic": graph.get("topic"), "trace": trace,
            "coverage": graph.get("coverage", []),
            "citation_edges": [e for e in graph.get("edges", []) if e.get("kind", "citation") == "citation"],
            "papers": [{key: paper.get(key) for key in ("id", "doi", "title", "year", "metrics", "graph_metrics", "sources", "urls")}
                       for paper in graph.get("nodes", [])],
            "limitations": (trace or {}).get("limitations", []),
        }, pretty=True).encode("utf-8")
    elif export_format == "csv":
        content = _csv_zip(graph, trace)
    elif export_format == "graphml":
        content = _graphml_bytes(graph, trace)
    elif export_format == "bibtex":
        content = _bibtex(graph).encode("utf-8")
    else:
        content = _offline_html(graph, trace).encode("utf-8")
    return _atomic_bytes(output, content)
