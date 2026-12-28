"""Native text, footers, drawings and per-page links for a verified manuscript."""
from io import BytesIO
import struct
from xml.sax.saxutils import escape,quoteattr
import zipfile
from ..proposal_documents import basic_template,W
from .publication import pieces,caption,citation_title

REL="http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PIC="http://schemas.openxmlformats.org/drawingml/2006/picture"
WP="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
A="http://schemas.openxmlformats.org/drawingml/2006/main"


def run(text,*,color='1C2E36',size=23,bold=False,superior=False,heading=False):
    if not text:return ''
    font='微软雅黑' if heading else '宋体'
    style=(f'<w:rFonts w:ascii="Cambria" w:hAnsi="Cambria" w:eastAsia="{font}"/>'+
           ('<w:b/>' if bold else '')+f'<w:color w:val="{color}"/><w:sz w:val="{size}"/>'+
           ('<w:vertAlign w:val="superscript"/>' if superior else ''))
    return f'<w:r><w:rPr>{style}</w:rPr><w:t xml:space="preserve">{escape(str(text))}</w:t></w:r>'


def para(content,*,style='Normal',keep=False,lines=False,center=False,before=0,after=110,spacing=350,indent=0,hanging=0):
    p=(f'<w:pStyle w:val="{style}"/>'+('<w:keepNext/>' if keep else '')+
       ('<w:keepLines/>' if lines else '')+'<w:widowControl/><w:kinsoku/><w:wordWrap w:val="0"/><w:overflowPunct/>'+
       f'<w:spacing w:before="{before}" w:after="{after}" w:line="{spacing}" w:lineRule="auto"/>'+
       (f'<w:ind w:left="{hanging}" w:hanging="{hanging}"/>' if hanging else
        f'<w:ind w:firstLine="{indent}"/>' if indent else '')+('<w:jc w:val="center"/>' if center else ''))
    return f'<w:p><w:pPr>{p}</w:pPr>{content}</w:p>'


def picture(idx,rid,cx,cy,label):
    desc=quoteattr(label)
    return (f'<w:r><w:drawing><wp:inline distT="0" distB="0" distL="0" distR="0"><wp:extent cx="{cx}" cy="{cy}"/>'
            f'<wp:docPr id="{idx}" name="Figure {idx}" descr={desc}/><wp:cNvGraphicFramePr>'
            '<a:graphicFrameLocks noChangeAspect="1"/></wp:cNvGraphicFramePr>'
            f'<a:graphic><a:graphicData uri="{PIC}"><pic:pic><pic:nvPicPr><pic:cNvPr id="{idx}" name="Figure {idx}"/>'
            f'<pic:cNvPicPr/></pic:nvPicPr><pic:blipFill><a:blip r:embed="{rid}"/>'
            '<a:stretch><a:fillRect/></a:stretch></pic:blipFill><pic:spPr><a:xfrm>'
            f'<a:off x="0" y="0"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm><a:prstGeom prst="rect">'
            '<a:avLst/></a:prstGeom></pic:spPr></pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing></w:r>')


def render(title,article,figures,base):
    from .render import image_bytes
    body=[];rels={};images={}
    en=article['language']=='en'
    refs=article['references']
    def relationship(kind,target):
        return rels.setdefault((kind,target),'src'+str(len(rels)+1))
    def link(label,url,superior=False,size=19):
        rid=relationship('hyperlink',url)
        return f'<w:hyperlink r:id="{rid}" w:history="1">'+run(label,size=size,color='146574',superior=superior)+'</w:hyperlink>'
    def heading(text):
        return para(run(text,bold=True,heading=True,color='123F50',size=27),style='Heading1',
                    keep=True,lines=True,before=200,after=110,spacing=305)
    body.append(para(run(title,heading=True,bold=True,size=34 if len(title)<=27 else 31,color='133646'),
                     style='Title',keep=True,lines=True,center=True,after=210,spacing=310))
    if article.get('status_note'):body.append(para(run(article['status_note'],color='994120',size=20)))
    nfig=0
    for idx,sec in enumerate(article['sections']):
        body.append(heading(sec['title']))
        for p in sec['paragraphs']:
            spans=[]
            for text,targets,ending,pending in pieces(p,refs):
                spans.append(run(text))
                for index,(n,url) in enumerate(targets):
                    # Keep the delimiters in the same native run as a number.
                    label=('[' if index==0 else '')+str(n)+(']' if index==len(targets)-1 else ',')
                    spans.append(link(label,url,True))
                if pending:spans.append(run(' [unverified]' if en else '〔待核〕',color='994120',size=19))
                spans.append(run(ending))
            body.append(para(''.join(spans),indent=0 if en else 460))
        for f in (x for x in figures if x['chapter']==idx):
            nfig+=1
            label,source=caption(f,article,base,nfig)
            blob=image_bytes(f)
            if not blob.startswith(b'\x89PNG\r\n\x1a\n'):raise ValueError('插图格式有误')
            w,h=struct.unpack('>II',blob[16:24])
            scale=min(5150000/w,3500000/h,12500)
            name=f'media/fig{nfig}.png'
            images['word/'+name]=blob
            drawing=picture(nfig,relationship('image',name),int(w*scale),int(h*scale),label)
            body.append(para(drawing,keep=True,lines=True,center=True,before=80,after=55,spacing=240))
            body.append(para(run(label+'   ',size=19,color='364C55')+link(source,base+f['url']),
                             lines=True,center=True,after=160,spacing=280))
    body.append(heading(article['headings']['references']))
    for r in refs.values():
        label=run(f"[{r['number']}]  ",color='146574',size=20,bold=True)
        label+=run(citation_title(r),size=20)
        label+=run('   pp. ' if en else '　原文页 ',size=18,color='536A73')
        label+=run(', ',size=18,color='146574').join(link(str(v['page']),v['url'],size=18) for v in r['pages'])
        body.append(para(label,lines=True,keep=r['number']==1 and len(refs)>1,hanging=460,spacing=270,after=70))
    footid=relationship('footer','footer1.xml')
    footer=(f'<w:ftr xmlns:w="{W}">'+para('<w:fldSimple w:instr="PAGE">'+run('1',size=18,color='49616D')+
            '</w:fldSimple>',center=True,spacing=240,after=0)+'</w:ftr>')
    doc=(f'<w:document xmlns:w="{W}" xmlns:r="{REL}" xmlns:wp="{WP}" xmlns:a="{A}" xmlns:pic="{PIC}"><w:body>'
         +''.join(body)+f'<w:sectPr><w:footerReference w:type="default" r:id="{footid}"/>'
         '<w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1240" w:bottom="1250" w:left="1360" '
         'w:right="1360" w:header="640" w:footer="630" w:gutter="0"/></w:sectPr></w:body></w:document>')
    relationships=''.join(f'<Relationship Id="{rid}" Type="{REL}/{kind}" Target={quoteattr(target)}'+
                          (' TargetMode="External"' if kind=='hyperlink' else '')+'/>' for (kind,target),rid in rels.items())
    types=(('<Default Extension="png" ContentType="image/png"/>' if images else '')+
           '<Override PartName="/word/footer1.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.footer+xml"/>')
    out=BytesIO()
    with zipfile.ZipFile(BytesIO(basic_template(title))) as src,zipfile.ZipFile(out,'w',zipfile.ZIP_DEFLATED) as dest:
        for k in src.namelist():
            data=src.read(k)
            if k=='word/document.xml':data=doc.encode()
            if k=='[Content_Types].xml':data=data.replace(b'</Types>',(types+'</Types>').encode())
            if k=='word/_rels/document.xml.rels':data=data.replace(b'</Relationships>',(relationships+'</Relationships>').encode())
            dest.writestr(k,data)
        dest.writestr('word/footer1.xml',footer.encode())
        for name,data in images.items():dest.writestr(name,data)
    return out.getvalue()
