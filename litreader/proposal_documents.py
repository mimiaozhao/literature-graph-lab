"""Project-owned reference material and in-place WordprocessingML template fields."""
from __future__ import annotations

import hashlib
import io
import re
import zipfile
from pathlib import Path
from xml.dom import minidom

import pymupdf as fitz

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
PLACEHOLDER = re.compile(r"\{\{\s*([^{}\n]{1,100}?)\s*\}\}|【(?:请填写|填写)[：:\s]*([^】]{1,100})】")
HEAD = re.compile(r"^(?:[一二三四五六七八九十]+[、．.]|[（(][一二三四五六七八九十]+[）)]|\d+[.、．]\s*\S)")
SECTIONS = ["立项依据与研究现状","研究目标与关键科学问题","研究内容与创新点","研究方案、技术路线与验证指标","研究基础、工作条件与可行性","年度计划与预期成果","参考文献"]
MAX_FILE = 30*1024*1024


def elements(node,name):
    return list(node.getElementsByTagNameNS(W,name))


def text_of(node):
    return "".join(t.firstChild.data for t in elements(node,"t") if t.firstChild and t.firstChild.nodeType==t.TEXT_NODE)


def word_xml(blob):
    if len(blob)>MAX_FILE:
        raise ValueError("模板过大")
    try:
        with zipfile.ZipFile(io.BytesIO(blob)) as z:
            if sum(i.file_size for i in z.infolist())>120*1024*1024:
                raise ValueError("模板解压后过大")
            xml=z.read("word/document.xml")
    except (zipfile.BadZipFile,KeyError,RuntimeError) as exc:
        raise ValueError("无法读取 Word 正文，请提供标准 DOCX 文件。") from exc
    if b"<!DOCTYPE" in xml.upper() or b"<!ENTITY" in xml.upper():
        raise ValueError("不支持含自定义实体的 Word 文件")
    from xml.parsers.expat import ExpatError
    try:return minidom.parseString(xml)
    except ExpatError as exc:raise ValueError("Word 正文 XML 无法解析") from exc


def template_fields(blob):
    fields=[]
    paragraphs=elements(word_xml(blob),"p")
    for index,p in enumerate(paragraphs):
        text=text_of(p).strip()
        markers=PLACEHOLDER.findall(text)
        if markers:
            for ordinal,match in enumerate(markers):
                fields.append({"key":f"p{index}m{ordinal}","title":next(s for s in match if s),"mode":"placeholder","paragraph":index})
            continue
        style=elements(p,"pStyle")
        style=style[0].getAttributeNS(W,"val") if style else ""
        if text and len(text)<160 and (re.search(r"heading|标题",style,re.I) or elements(p,"outlineLvl") or HEAD.match(text) or text in SECTIONS):
            fields.append({"key":f"p{index}","title":text,"mode":"heading","paragraph":index})
    result = []
    for position, field in enumerate(fields):
        index = field["paragraph"]
        following = fields[position+1] if position+1<len(fields) else None
        boundary = following["paragraph"] if following else len(paragraphs)
        nearby = [text_of(p).strip() for p in paragraphs[index+1:min(index+4,boundary)]]
        hints = [s for s in [field["title"],*nearby] if re.search(r"字数|字以[内上]|不超过|不少于|限.{0,8}字|最多.{0,8}字",s)]
        hint = " ".join(hints)
        if field["mode"]=="heading" and following and following["mode"]=="placeholder" and (
            following["title"] in field["title"] or field["title"] in following["title"]):
            following["instruction"] = hint
            continue
        hint = " ".join(filter(None,[field.get("instruction"),hint]))
        upper = re.search(r"(?:不超过|最多|限)\s*([0-9,，]+)\s*字|([0-9,，]+)\s*字以内",hint)
        lower = re.search(r"(?:不少于|至少)\s*([0-9,，]+)\s*字|([0-9,，]+)\s*字以上",hint)
        def number(match):
            return int(next(v for v in match.groups() if v).replace(",","").replace("，","")) if match else None
        result.append({**field,"instruction":hint,"min_chars":number(lower),"max_chars":number(upper)})
    return result


def paragraph_catalog(blob):
    return [{"key":f"p{i}","title":text_of(p).strip()[:140],"mode":"heading","paragraph":i}
            for i,p in enumerate(elements(word_xml(blob),"p")) if text_of(p).strip()]


def basic_template(topic,sections=None):
    from xml.sax.saxutils import escape
    content = "".join('<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>'+escape(title)+'</w:t></w:r></w:p>'
                      for title in sections or SECTIONS)
    body='<w:p><w:pPr><w:pStyle w:val="Title"/></w:pPr><w:r><w:t>'+escape(topic)+'</w:t></w:r></w:p>'+content
    parts={
        "[Content_Types].xml":'<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/><Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/></Types>',
        "_rels/.rels":'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>',
        "word/_rels/document.xml.rels":'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/></Relationships>',
        "word/document.xml":f'<w:document xmlns:w="{W}"><w:body>{body}<w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1440" w:bottom="1440" w:left="1440" w:right="1440"/></w:sectPr></w:body></w:document>',
        "word/styles.xml":f'<w:styles xmlns:w="{W}"><w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="Calibri" w:eastAsia="宋体"/><w:sz w:val="24"/></w:rPr></w:rPrDefault></w:docDefaults><w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/><w:pPr><w:spacing w:after="120" w:line="360" w:lineRule="auto"/></w:pPr></w:style><w:style w:type="paragraph" w:styleId="Title"><w:name w:val="Title"/><w:basedOn w:val="Normal"/><w:rPr><w:b/><w:sz w:val="36"/></w:rPr></w:style><w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/><w:basedOn w:val="Normal"/><w:pPr><w:keepNext/><w:outlineLvl w:val="0"/></w:pPr><w:rPr><w:b/><w:sz w:val="28"/></w:rPr></w:style></w:styles>'}
    buffer=io.BytesIO()
    with zipfile.ZipFile(buffer,"w",zipfile.ZIP_DEFLATED) as z:
        for name,xml in parts.items():
            item=zipfile.ZipInfo(name,(2000,1,1,0,0,0))
            item.compress_type=zipfile.ZIP_DEFLATED
            z.writestr(item,xml.encode())
    return buffer.getvalue()


def add_lines(doc,run,text):
    for i,line in enumerate(text.splitlines() or [""]):
        if i:run.appendChild(doc.createElementNS(W,"w:br"))
        t=doc.createElementNS(W,"w:t")
        t.setAttribute("xml:space","preserve")
        t.appendChild(doc.createTextNode(line))
        run.appendChild(t)


def substitute(doc,p,span,value):
    """Replace across runs, preserving all text and styling outside the marker."""
    start,end=span
    cursor=0
    for node in elements(p,"t"):
        old=node.firstChild.data if node.firstChild else ""
        lo,hi=cursor,cursor+len(old)
        cursor=hi
        if hi<=start or lo>=end:
            continue
        left=old[:max(0,start-lo)]
        right=old[max(0,end-lo):]
        if node.firstChild:node.firstChild.data=left
        if lo<=start<hi:
            run=node.parentNode
            fragment=doc.createDocumentFragment()
            add_lines(doc,fragment,value)
            if right:add_lines(doc,fragment,right)
            run.insertBefore(fragment,node.nextSibling)
        elif right:
            if node.firstChild:node.firstChild.data=right


def fill_template(blob, sections):
    doc=word_xml(blob)
    paragraphs=elements(doc,"p")
    fields={i["key"]:i for i in paragraph_catalog(blob)+template_fields(blob)}
    by_p={}
    for key,body in sections:
        if key not in fields or not isinstance(body,str):
            raise ValueError("模板栏目已变化："+key)
        by_p.setdefault(fields[key]["paragraph"],[]).append((key,body))
    for idx,entries in by_p.items():
        p=paragraphs[idx]
        markers=list(PLACEHOLDER.finditer(text_of(p)))
        for key,value in sorted(entries,key=lambda item:int(item[0].split("m")[-1]) if "m" in item[0] else -1,reverse=True):
            if "m" in key:
                substitute(doc,p,markers[int(key.split("m")[1])].span(),value)
            else:
                after=p.nextSibling
                sample=after
                while sample and sample.nodeType!=sample.ELEMENT_NODE:sample=sample.nextSibling
                if sample and (sample.localName!="p" or any(re.search("heading|标题",v.getAttributeNS(W,"val"),re.I)
                                                           for v in elements(sample,"pStyle"))):
                    sample=None
                for line in value.splitlines():
                    para=doc.createElementNS(W,"w:p")
                    run=doc.createElementNS(W,"w:r")
                    if sample is not None:
                        properties=next((v for v in sample.childNodes if v.localName=="pPr"),None)
                        if properties:
                            copied=properties.cloneNode(True)
                            for key in ("sectPr","numPr","outlineLvl","pageBreakBefore"):
                                for v in elements(copied,key):v.parentNode.removeChild(v)
                            para.appendChild(copied)
                        formatting=elements(sample,"rPr")
                        if formatting:run.appendChild(formatting[0].cloneNode(True))
                    add_lines(doc,run,line)
                    para.appendChild(run)
                    p.parentNode.insertBefore(para,after)
    out=io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(blob)) as src,zipfile.ZipFile(out,"w") as dst:
        for item in src.infolist():
            dst.writestr(item,doc.toxml(encoding="utf-8") if item.filename=="word/document.xml" else src.read(item))
    return out.getvalue()


def material_segments(name,blob):
    ext=Path(name).suffix.lower()
    if ext==".docx":
        return [(f"段落 {i+1}",text_of(p)) for i,p in enumerate(elements(word_xml(blob),"p")) if text_of(p).strip()]
    if ext==".pdf":
        with fitz.open(stream=blob,filetype="pdf") as doc:
            return [(f"PDF 第 {i+1} 页",p.get_text()) for i,p in enumerate(doc)]
    if ext in {".md",".txt"}:
        return [(f"段落 {i+1}",s) for i,s in enumerate(re.split(r"\n\s*\n",blob.decode("utf-8-sig"))) if s.strip()]
    raise ValueError("支持 PDF、DOCX、UTF-8 TXT 和 Markdown")


def asset_record(name,role,blob):
    if role not in {"guide","template","team","data","requirements","example"} or not 0<len(blob)<=MAX_FILE:
        raise ValueError("INVALID_PROPOSAL_MATERIAL")
    if role=="template" and not name.lower().endswith(".docx"):
        raise ValueError("版式模板须为 DOCX")
    sha=hashlib.sha256(blob).hexdigest()
    segments=material_segments(name,blob)
    if not any(text.strip() for _,text in segments):
        raise ValueError("材料没有可提取的文字，请检查文件内容或补充带文字层的 PDF。")
    return {"name":Path(name).name,"role":role,"sha256":sha,"segments":segments,
            "fields":template_fields(blob) if role=="template" else [],
            "paragraphs":paragraph_catalog(blob) if role=="template" else []}
