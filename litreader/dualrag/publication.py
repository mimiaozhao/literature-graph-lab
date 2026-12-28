"""Identical, sentence-bound numeric citations in Word, Markdown and HTML."""
import re
from review_writing.store import digest
from ..evidence_sources import unique


def validate(s,chapters):
    report=s.get('claim_report')
    if not report:return False
    if report.get('body_hash')!=digest(s['drafts']) or [digest(c) for c in chapters]!=s['drafts']:
        raise ValueError('正文在逐句核对后已变化，请重新核对')
    count=0;unresolved=set();labels=set()
    for i,ch in enumerate(chapters,1):
        for j,p in enumerate(ch['paragraphs'],1):
            stmts=p.get('statements') or []
            if not stmts or ''.join(u['text'] for u in stmts)!=p['text']:
                raise ValueError('逐句核对未覆盖完整段落')
            used=[]
            for k,st in enumerate(stmts,1):
                label=f'S{i}_{j}_{k}'
                if st['id']!=label or label in labels:raise ValueError('句子位置不匹配')
                labels.add(label)
                if st['verdict']=='insufficient':
                    unresolved.add(label)
                    if st['refs']:raise ValueError('待核实论断不得计入实引')
                elif st['verdict'] not in ('fact','inference') or not st['refs']:
                    raise ValueError('核验缺少原文依据')
                used+=st['refs']
            if not set(used)<=set(p['refs']):raise ValueError('句子引用不在本段原文范围内')
            count+=len(stmts)
    if count!=report['checked'] or unresolved!=set(report['unresolved']):
        raise ValueError('逐句核对数量或待核对明细已变化')
    if unresolved and s.get('execution_status')=='completed':
        raise ValueError('尚有待核实论断，仅可保存草稿')
    return True


def verify_quantities(s,chapters,records):
    if not (s.get('claim_report') or {}).get('numeric_gate'):return
    from ..quantities import missing
    for chapter in chapters:
        for p in chapter['paragraphs']:
            for st in p['statements']:
                if st['verdict']=='insufficient':continue
                missing_values=missing(st['text'],(records[e]['source_exact_span'] for e in st['refs']))
                if missing_values:raise ValueError('原文数字核对失败 '+st['id']+' '+'、'.join(missing_values))


def bound_refs(p,numbered):
    if not numbered:return p['refs']
    return unique(eid for st in p['statements'] for eid in st['refs'])


def index(links,refs):
    for link in links:
        ref=refs[link['paper']]
        pages=ref.setdefault('pages',[])
        if not any(v['url']==link['url'] for v in pages):
            pages.append({'page':link['page'],'url':link['url']})
            pages.sort(key=lambda v:v['page'])


def pieces(p,refs):
    """Yield body, compact numbered links, punctuation, and unresolved flag per sentence."""
    links={eid:link for link in p['links'] for eid in link['refs']}
    for stmt in p['statements']:
        seen=set();targets=[]
        for eid in stmt['refs']:
            link=links[eid]
            number=refs[link['paper']]['number']
            if number not in seen:
                seen.add(number)
                targets.append((number,link['url']))
        t=stmt['text']
        tail=re.search(r'[。！？.!?]+[”’）)]*\s*$',t)
        end=tail.start() if tail else len(t)
        yield t[:end],sorted(targets),t[end:],stmt['verdict']=='insufficient'


def sentence_text(p,refs,plain,link,flag,start='[',end=']'):
    parts=[]
    for text,targets,punct,pending in pieces(p,refs):
        parts.append(plain(text))
        if targets:parts.append(start+','.join(link(str(n),url) for n,url in targets)+end)
        if pending:parts.append(plain(flag))
        parts.append(plain(punct))
    return ''.join(parts)


def citation_title(r):
    by=r['author'] if r['author']!=r['title'] else ''
    title=r['title'].strip().rstrip('。.')
    return (by+' ' if by else '')+f"({r['year']}). "+title+'.'+(' DOI '+r['doi'] if r.get('doi') else '')


def caption(figure,article,base,number):
    """Use a complete figure title. Captions scraped from PDF can end mid-panel."""
    en=article['language']=='en'
    url=base+figure['url']
    paper=next((r for r in article['references'].values() if any(p['url']==url for p in r.get('pages',[]))),None)
    if not article.get('numbered'):return figure['caption'],figure['paper']
    if not paper:raise ValueError('插图与逐句引用的原文页不匹配')
    origin=figure['label']
    page=url.rsplit('#page=',1)[-1]
    raw=' '.join(figure['caption'].split())
    raw=re.sub(r'^(?:fig(?:ure)?\.?|图)\s*\d+[A-Za-z]?\s*[.|:：—-]?\s*','',raw,flags=re.I)
    first=re.split(r':\s+(?=\(?[aA]\))|(?<=\.)\s+(?=\(?[A-Za-z])|。\s*',raw,maxsplit=1)[0]
    if (not first or len(first)>145 or first.count('(')!=first.count(')') or
            not re.search(r'[。.?!]$',first) and len(first)==len(raw) or
            re.search(r'(?:\band|\bwith|\bof|\bfor|[=,;])\s*$',first,re.I)):
        first=''
    label=('Figure ' if en else '图 ')+str(number)
    if first:label+='  '+first.strip().rstrip('.')+('.' if en else '')
    source=(f"[{paper['number']}], {origin}, p. {page}" if en else
            f"文献 [{paper['number']}] 原图 {origin}，第 {page} 页")
    return label,source
