"""Render all formats from one checked chapter/citation model."""
import base64
import hashlib
import html
import io
import json
import re
import struct
import subprocess
import sys
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape,quoteattr

from ..evidence_sources import source_url,file_version
from ..proposal_documents import basic_template,W
from .vendor.tasks.common.helpers import classify_paper
from . import publication

BASE="http://127.0.0.1:8766"
REL="http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def author(meta,language="zh"):
    authors=meta.get("authors") or []
    if isinstance(authors,str):authors=[authors]
    names=[a if isinstance(a,str) else a.get("name") or a.get("display_name","") for a in authors if isinstance(a,(str,dict))]
    names=[name.strip() for name in names if isinstance(name,str) and name.strip()]
    suffix=" et al." if language=="en" else " 等"
    return (names[0]+(suffix if len(names)>1 else "")) if names else (meta.get("title") or ("Unknown author" if language=="en" else "作者未登记"))


def assemble(s,chapters,pool,base=BASE,levels=None):
    numbered=publication.validate(s,chapters)
    language=s.get("language","zh")
    english=language=="en"
    headings={"references":"References" if english else "参考文献",
              "gaps":"Evidence limitations: " if english else "证据边界："}
    all_records={eid:e for p in pool.values() for eid,e in p["records"].items()}
    publication.verify_quantities(s,chapters,all_records)
    meta={pid:p["meta"] for pid,p in pool.items()}
    owners={eid:pid for pid,p in pool.items() for eid in p["records"]}
    refs={};records={};sections=[];md=["# "+s["question"],""]
    for c in chapters:
        pars=[]
        md.extend(["## "+c["title"],""])
        for para in c["paragraphs"]:
            links=[];seen={}
            for eid in publication.bound_refs(para,numbered):
                r=all_records[eid];pid=owners[eid];records[eid]=r
                url=base+source_url(r)
                paper=meta[pid]
                refs.setdefault(pid,{"title":paper.get("title") or pid,"author":author(paper,language),
                    "year":paper.get("year") or ("n.d." if english else "年份未登记"),"url":url,"doi":paper.get("doi")})
                # Page 1 in two editions of the same paper must keep both original links.
                if (pid,url) not in seen:
                    seen[pid,url]={"paper":pid,"page":r["page"],"url":url,"refs":[]}
                    links.append(seen[pid,url])
                seen[pid,url]["refs"].append(eid)
            ordered=list(dict.fromkeys(l["paper"] for l in links))
            links.sort(key=lambda l:(ordered.index(l["paper"]),l["page"]))
            if numbered:publication.index(links,refs)
            last=None
            for l in links:
                pid=l["paper"]
                if english:
                    l["separator"]="" if last is None else (", " if pid==last else "; ")
                    l["label"]=(f"{refs[pid]['author']} ({refs[pid]['year']}), " if last!=pid else "")+f"p. {l['page']}"
                else:
                    l["separator"]="" if last is None else ("、" if pid==last else "；")
                    l["label"]=(f"{refs[pid]['author']}（{refs[pid]['year']}），" if last!=pid else "")+f"第 {l['page']} 页"
                last=pid
            pars.append({"text":para["text"],"links":links,**({"statements":para["statements"]} if para.get("statements") else {})})
            md.extend([para["text"]+" "+"".join(l["separator"]+"["+l["label"].replace("]","］")+"]("+l["url"]+")" for l in links),""])
        sections.append({"title":c["title"],"paragraphs":pars,"gaps":c["gaps"]})
        if c["gaps"] and not numbered:md.extend([headings["gaps"]+(" " if english else "；").join(c["gaps"]),""])
    for pid,ref in refs.items():
        p=pool[pid]
        role=classify_paper({"title":meta[pid].get("title",""),"abstract":meta[pid].get("abstract") or "",
                             "chunks":[r["source_exact_span"] for r in p["records"].values()]})
        ref["category"]={"理论":"理论研究","实验":"实验研究"}.get(role,"应用与交叉研究")
        if p["key"] in (levels or {}).get("application",[]):ref["category"]="应用与交叉研究"
        if p["key"] in (levels or {}).get("adjacent",[]):ref["category"]="相邻主题"
        if english:
            ref["category"]={"理论研究":"Theory","实验研究":"Experiments","应用与交叉研究":"Applications and interdisciplinary research",
                             "相邻主题":"Related topics"}[ref["category"]]
    if numbered:
        for number,r in enumerate(refs.values(),1):r['number']=number
    else:
        refs=dict(sorted(refs.items(),key=lambda item:(item[1]["category"],str(item[1]["year"]),item[1]["title"])))
    md.extend(["## "+headings["references"],""])
    for ref in refs.values():
        md.append("- ["+bib(ref,language).replace("]","］")+"]("+ref["url"]+")")
    return {"sections":sections,"references":refs,"markdown":"\n".join(md),"language":language,"headings":headings,"numbered":numbered},records


def bib(r,language="zh"):
    en=language=="en"
    name="" if r["author"]==r["title"] else r["author"]
    prefix=(f"{name} ({r['year']}). " if en else f"{name}（{r['year']}）。")
    return prefix.strip() + (" " if en else "") + r["title"] + ("." if en else "。") + (" DOI "+r["doi"] if r["doi"] else "")


def choose_figures(flow,s,chapters,records,pool):
    candidates={}
    for idx,c in enumerate(chapters):
        for p in c["paragraphs"]:
            for eid in publication.bound_refs(p,bool(s.get('claim_report'))):
                r=records[eid]
                for num in re.findall(r"(?:\bfig(?:ure)?\.?\s*|图\s*)(\d+)",r["source_exact_span"],re.I):
                    candidates.setdefault(r["paper_id"],[]).append((idx,r,num))
    if not candidates:return [],["实际引用片段中没有可对应的图号"]
    work=flow.service.root/".state/reader/dualrag_figures"/s["id"]/str(s["revision"])
    work.mkdir(parents=True,exist_ok=True)
    refs=[]
    for pid,items in candidates.items():
        r=items[0][1]
        if r.get("file_id"):_,path=file_version(flow.service.lab,r["file_id"],r["pdf_sha256"])
        else:path=Path(flow.service.lab.reading.get(r["reading_id"])["package_path"])/"source/original.pdf"
        refs.append({"doc_id":pid,"label":pool[pid]["meta"]["title"],"path":str(path)})
    inp=work/"refs.json";inp.write_text(json.dumps(refs,ensure_ascii=False),encoding="utf-8")
    try:
        result=subprocess.run([sys.executable,"-X","utf8",str(Path(__file__).parent/"vendor/review_extract_figures.py"),
                               "--refs",str(inp),"--out",str(work),"--max-per-doc","12"],capture_output=True,timeout=360)
        if result.returncode:return [],["已引用 PDF 图例提取失败，详见任务的引用记录"]
        manifest=json.loads((work/"figures_manifest.json").read_text(encoding="utf-8"))
    except (OSError,ValueError,subprocess.TimeoutExpired) as exc:return [],[str(exc)]
    figures=[];seen=set()
    for image in manifest["entries"]:
        if image["confidence"]!="high" or image["region_approx"]:continue
        for idx,r,num in candidates.get(image["doc_id"],[]):
            if idx in seen or str(image["fig_num"])!=num or image["page"]!=r["page"]:continue
            path=(work/image["file"]).resolve()
            if not path.is_relative_to(work.resolve()) or not path.is_file():continue
            figures.append({"chapter":idx,"caption":image["caption"],"label":image["fig_label"],"paper":image["label"],
                            "url":source_url(r),"path":str(path),"sha256":hashlib.sha256(path.read_bytes()).hexdigest()})
            seen.add(idx);break
    return figures,manifest["failures"] or ([] if figures else ["没有满足图号、原页和图像区域核对条件的插图"])


def image_bytes(f):
    blob=Path(f["path"]).read_bytes()
    if hashlib.sha256(blob).hexdigest()!=f["sha256"]:raise ValueError("插图版本已变化")
    return blob


def word(title,article,figures,base):
    if article.get('numbered'):
        from .publication_word import render
        return render(title,article,figures,base)
    body=[];rels=[];images={}
    def run(t):
        return '<w:r><w:t xml:space="preserve">'+escape(t)+'</w:t></w:r>'
    def relationship(kind,target,external=False):
        rid="dr"+str(len(rels)+1)
        rels.append('<Relationship Id="'+rid+'" Type="'+REL+'/'+kind+'" Target='+quoteattr(target)+(' TargetMode="External"' if external else '')+'/>')
        return rid
    def hyperlink(label,url):
        return '<w:hyperlink r:id="'+relationship("hyperlink",url,True)+'"><w:r><w:rPr><w:color w:val="24526D"/><w:sz w:val="20"/><w:u w:val="single"/></w:rPr><w:t xml:space="preserve">'+escape(label)+'</w:t></w:r></w:hyperlink>'
    def para(content,style=None):
        body.append('<w:p>'+('<w:pPr><w:pStyle w:val="'+style+'"/></w:pPr>' if style else '')+content+'</w:p>')
    para(run(title),"Title")
    if article.get("status_note"):para(run(article["status_note"]))
    for idx,sec in enumerate(article["sections"]):
        para(run(sec["title"]),"Heading1")
        for p in sec["paragraphs"]:para(run(p["text"]+" ")+"".join(run(l["separator"])+hyperlink(l["label"],l["url"]) for l in p["links"]))
        if sec["gaps"]:para(run(article["headings"]["gaps"]+(" " if article["language"]=="en" else "；").join(sec["gaps"])))
        for f in (v for v in figures if v["chapter"]==idx):
            blob=image_bytes(f);w,h=struct.unpack(">II",blob[16:24]);scale=min(5200000/w,4800000/h)
            cx,cy=int(w*scale),int(h*scale)
            name=f"media/fig{idx+1}.png";images["word/"+name]=blob
            rid=relationship("image",name)
            para(f'<w:r><w:drawing><wp:inline><wp:extent cx="{cx}" cy="{cy}"/><wp:docPr id="{idx+1}" name="Figure {idx+1}"/><a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture"><pic:pic><pic:nvPicPr><pic:cNvPr id="0" name="Figure"/><pic:cNvPicPr/></pic:nvPicPr><pic:blipFill><a:blip r:embed="{rid}"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill><pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr></pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing></w:r>')
            para(run(f["caption"]+" ")+hyperlink(f["paper"],base+f["url"]))
    para(run(article["headings"]["references"]),"Heading1")
    category=None
    for r in article["references"].values():
        if r["category"]!=category:
            category=r["category"];para(run(category))
        para(hyperlink(bib(r,article["language"]),r["url"]))
    document=(f'<w:document xmlns:w="{W}" xmlns:r="{REL}" xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture"><w:body>'
              +''.join(body)+'<w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1440" w:bottom="1440" w:left="1440" w:right="1440"/></w:sectPr></w:body></w:document>')
    out=io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(basic_template(title))) as src,zipfile.ZipFile(out,"w",zipfile.ZIP_DEFLATED) as dst:
        for item in src.infolist():
            data=src.read(item)
            if item.filename=="word/document.xml":data=document.encode()
            if item.filename=="word/_rels/document.xml.rels":data=data.replace(b"</Relationships>",("".join(rels)+"</Relationships>").encode())
            if item.filename=="[Content_Types].xml" and images:data=data.replace(b"</Types>",b'<Default Extension="png" ContentType="image/png"/></Types>')
            dst.writestr(item,data)
        for name,data in images.items():dst.writestr(name,data)
    return out.getvalue()


def require_exportable(s,allow_draft):
    if not allow_draft and s["execution_status"]!="completed":
        raise ValueError("仅可导出已审核完成的综述。")
    if s["phase"]!="delivered":raise ValueError("正文尚未完成")


def export_files(flow,s,allow_draft):
    """Materialize the SDK export from the same frozen revision used by the download routes."""
    from tempfile import TemporaryDirectory
    from review_writing.store import digest
    require_exportable(s,allow_draft)
    root=flow.service.root
    runtime=root/".state/server.json"
    port=flow.service.lab.config.get("port",8765)
    if runtime.is_file():
        port=int(json.loads(runtime.read_text(encoding="utf-8-sig"))["port"])
    base=f"http://127.0.0.1:{port}"
    directory=root/"review_runs"/s["id"]/"exports"
    directory.mkdir(parents=True,exist_ok=True)
    destination=directory/digest([s,base])[:24]
    formats=("docx","md","html","json")
    with TemporaryDirectory(dir=directory) as tmp:
        staged=Path(tmp)/"files"
        staged.mkdir()
        for fmt,blob in export_formats(flow,s,formats,base,allow_draft=allow_draft).items():
            (staged/("review."+fmt)).write_bytes(blob)
        try:
            staged.rename(destination)
        except FileExistsError:
            if not all((destination/("review."+fmt)).is_file() for fmt in formats):
                raise
    return {"project_id":s["id"],"revision":s["revision"],"status":s["execution_status"],
            "paths":{fmt:str(destination/("review."+fmt)) for fmt in formats}}


def export(flow,s,fmt,base,*,allow_draft=True):
    return export_formats(flow,s,(fmt,),base,allow_draft=allow_draft)[fmt]


def export_formats(flow,s,formats,base,*,allow_draft=True):
    """A single revision and source verification per request, never cached across requests."""
    from ..writing_guard import blockers
    formats=tuple(dict.fromkeys(formats))
    if not formats or any(fmt not in ('docx','html','md','json') for fmt in formats):raise ValueError('不支持的导出格式')
    require_exportable(s,allow_draft)
    pool=flow.data(s["pool"])
    chapters=[flow.data(k) for k in s["drafts"]]
    problems=blockers(chapters)
    report=s.get('language_audit') or {}
    if report.get('style') and report.get('drafts_digest'):
        from ..manuscript import report_state
        review_status=report_state(flow,s)
        if not review_status['complete']:
            if not allow_draft:raise ValueError('当前文字与逐段审查版本不同，请先重新审查当前稿')
            s={**s,'execution_status':'draft','warnings':[*s.get('warnings',[]),'当前文字尚未完成逐段文风审查'],
               'language_audit':None}
        s={**s,'review_status':review_status}
    if problems:
        if not allow_draft:raise ValueError("正文有残句、内部编号或不完整标点，须核对后才能正式导出")
        s={**s,"execution_status":"draft","warnings":[*s.get("warnings",[]),f"{len(problems)} 处正文完整性问题待核对"]}
    article,records=assemble(s,chapters,pool,base,flow.data(s["analysis"])["levels"])
    flow.service.evidence_trace.sources.verify(list(records.values()))
    figures=s.get("figures",[])
    english=article["language"]=="en"
    note=(("Review draft · " if english else "审阅草稿 · ")+"；".join(s["warnings"])) if s["execution_status"]=="draft" else ""
    article["status_note"]=note
    return {fmt:render_format(flow,s,fmt,base,article,records,figures,problems) for fmt in formats}


def render_format(flow,s,fmt,base,article,records,figures,problems):
    english=article["language"]=="en"
    note=article["status_note"]
    if fmt=="docx":return word(s["question"],article,figures,base)
    if fmt=="json":return json.dumps({"engine":"DualRAG 1.11.7","question":s["question"],"chapters":article["sections"],
            "counts":s["counts"],"evidence":records,"warnings":s["warnings"],"diagnostics":flow.data(s["diagnostics"]),
            "language_audit":s.get("language_audit"),"review_status":s.get("review_status"),
            "integrity":problems,"chapter_plans":s.get("chapter_plans",{}),
            "claim_report":s.get('claim_report'),
            "coverage":s.get("coverage"),"allocations":s.get("allocations"),"assignments":s.get("assignments"),
            "references":article["references"],"discovery":flow.data(s["analysis"])},ensure_ascii=False,indent=2).encode()
    def link(label,url):return '<a href="'+html.escape(url,quote=True)+'">'+html.escape(label)+'</a>'
    h=['<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>'+html.escape(s['question'])+'</title><style>body{max-width:48em;margin:3em auto;line-height:1.85;padding:0 1em;color:#1f303a;overflow-wrap:anywhere;font-family:Georgia,"Songti SC",SimSun,serif}h1,h2{font-family:system-ui,sans-serif;line-height:1.44;color:#133b4c}h2{margin-top:1.8em;font-size:1.25rem}a{color:#166579;text-underline-offset:3px;text-decoration:none}a:hover{text-decoration:underline}sup{font-size:.76em;line-height:0}figure,figcaption{text-align:center;margin:1.3em 0;font-size:.9em;break-inside:avoid}img{max-width:100%;max-height:30em}.ref{font-size:.92em;line-height:1.5}small{color:#445862}</style><h1>'+html.escape(s["question"])+'</h1>']
    md=["# "+s["question"],""]
    if note:
        h.append("<p>"+html.escape(note)+"</p>");md.extend([note,""])
    fig_number=0
    for idx,sec in enumerate(article["sections"]):
        h.append("<h2>"+html.escape(sec["title"])+"</h2>");md+=["## "+sec["title"],""]
        for p in sec["paragraphs"]:
            if article['numbered']:
                flag=' [unverified]' if english else '〔待核〕'
                h.append('<p>'+publication.sentence_text(p,article['references'],html.escape,link,flag,'<sup>[',']</sup>')+'</p>')
                md.extend([publication.sentence_text(p,article['references'],str,
                       lambda n,u:'['+n+']('+u+')',flag,r'\[',r'\]'),''])
                continue
            h.append("<p>"+html.escape(p["text"])+" "+"".join(l["separator"]+link(l["label"],l["url"]) for l in p["links"])+"</p>")
            md += [p["text"]+" "+"".join(l["separator"]+"["+l["label"].replace("]","］")+"]("+l["url"]+")" for l in p["links"]),""]
        if sec["gaps"] and not article['numbered']:
            note=article["headings"]["gaps"]+(" " if english else "；").join(sec["gaps"]);h.append("<p>"+html.escape(note)+"</p>");md += [note,""]
        for f in (v for v in figures if v["chapter"]==idx):
            img="data:image/png;base64,"+base64.b64encode(image_bytes(f)).decode()
            fig_number+=1
            label,source=publication.caption(f,article,base,fig_number)
            h.append('<figure><img alt="'+html.escape(label,quote=True)+'" src="'+img+'"><figcaption>'+html.escape(label)+" "+link(source,base+f["url"])+'</figcaption></figure>')
            md+=["!["+label+"]("+img+")",label+" ["+source.replace(']',r'\]')+"]("+base+f["url"]+")",""]
    heading=article["headings"]["references"]
    h.append("<h2>"+heading+"</h2>");md+=["## "+heading,""]
    category=None
    for r in article["references"].values():
        if article['numbered']:
            label=f"[{r['number']}] "+publication.citation_title(r)
            prefix=' Pages ' if english else '　原文页 '
            h.append('<p class="ref">'+html.escape(label)+'<small>'+prefix+
                     ', '.join(link(str(page['page']),page['url']) for page in r['pages'])+'</small></p>')
            md.extend([label+prefix+', '.join(f"[{page['page']}]({page['url']})" for page in r['pages']),''])
            continue
        if category!=r["category"]:
            category=r["category"];md+=["","### "+category,""];h.append("<h3>"+html.escape(category)+"</h3>")
        label=bib(r,article["language"])
        h.append("<p>"+link(label,r["url"])+"</p>");md.append("- ["+label.replace("]","］")+"]("+r["url"]+")")
    return ("\n".join(h if fmt=="html" else md)+"\n").encode()
