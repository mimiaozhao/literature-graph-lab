"""Recover the exact local anchors selected in the reader, never a user's pasted text."""
from collections import defaultdict
import re,unicodedata
from .evidence_sources import unique


def normalized(value):
    return re.sub(r'\s+','',unicodedata.normalize('NFKC',value or '').replace('\u00ad',''))


def locate(nodes,item):
    """Resolve a PDF selection to consecutive real source nodes within one page."""
    quote=normalized(item.get('quote'))
    page=item.get('page')
    node_id=item.get('node_id')
    by_page=defaultdict(list)
    for node in nodes:
        if node.get('node_type') in ('paper','reference','section','page'):continue
        if any(str(t).casefold().strip() in ('references','bibliography','参考文献') for t in node.get('section_path',[])):continue
        if node_id and node['node_id']!=node_id:continue
        value=normalized(node.get('content'))
        if not value:continue
        for p in unique(x.get('pdf_page') for x in node.get('source_locations',[])):
            if p and (not page or p==page):by_page[p].append((node['node_id'],value))
    if not quote:return unique(key for rows in by_page.values() for key,_ in rows)
    hits=set()
    for rows in by_page.values():
        text=''.join(v for _,v in rows)
        cursor=0
        while True:
            a=text.find(quote,cursor)
            if a<0:break
            end=a+len(quote)
            keys=[];position=0
            for key,value in rows:
                if position<end and position+len(value)>a:keys.append(key)
                position+=len(value)
                if position>=end:break
            hits.add(tuple(keys))
            if len(hits)>1:return []
            cursor=end
    return list(next(iter(hits),()))


def collect(service,rows,items,question):
    """Whole-paper pins collect saved cards. More specific pins stay scoped to their anchors."""
    from review_writing.pdf_sources import for_review
    gateway=service.lab.review.gateway
    known={};gaps=[]
    for row in rows:
        rid=row['reading_id']
        pinned=[i for i in items if i['reading_id']==rid]
        if not pinned:raise ValueError('证据集合范围与本次选文不符')
        snapshot={'readings':[row]}
        nodes=None
        def gap(entry,reason):
            gaps.append({'source':rid,'page':entry.get('page'),'reason':reason})
        for item in pinned:
            if any(item.get(k)!=row.get(k) for k in ('paper_id','pdf_sha256','knowledge_sha256','source_map_sha256')) or (
                    item.get('source_version_id') and row.get('source_version_id')!=item['source_version_id']):
                raise ValueError('证据集合中的原文版本或论文身份已经变化')
            active=any(item.get(k) for k in ('node_id','card_id','quote','page'))
            requests=[];extra=[]
            if not active:
                requests=[{'reading_id':rid,**({'question':question} if row.get('file_id') else {'saved_cards':True})}]
            elif row.get('file_id'):
                if item.get('card_id'):raise ValueError('普通 PDF 无法关联知识卡')
                if item.get('node_id'):
                    requests=[{'reading_id':rid,'node_ids':[item['node_id']]}]
                elif item.get('page'):
                    version={'file_id':row['file_id'],'sha256':row['pdf_sha256']}
                    packet=service.evidence_trace.sources.raw_packet(row['paper_id'],version,[item['page']],item.get('quote') or question)
                    extra=[for_review(row,r) for r in packet['records']]
                    if item.get('quote'):
                        extra.sort(key=lambda r:(r['block'],r['node_char_span'][0]))
                        targets=locate([{'node_id':r['node_id'],'content':r['source_exact_span'],
                                         'source_locations':[{'pdf_page':r['page']}]} for r in extra],item)
                        extra=[r for r in extra if r['node_id'] in targets]
            elif item.get('card_id'):
                requests=[{'reading_id':rid,'card_ids':[item['card_id']]}]
            else:
                if nodes is None:nodes=service.source_map(rid)['nodes']
                selected=locate(nodes,item)
                requests=[{'reading_id':rid,'node_ids':selected[n:n+200]} for n in range(0,len(selected),200)]
            result=gateway.collect(snapshot,requests) if requests else {'records':[],'gaps':[]}
            candidates=[r for r in result['records']+extra if r.get('source_type')!='reference' and r.get('source_exact_span','').strip()]
            for issue in result['gaps']:gap(item,issue.get('reason') or '原文定位失败')
            if active:
                check=[r for r in candidates if (not item.get('node_id') or r.get('node_id')==item['node_id'])
                       and (not item.get('page') or r['page']==item['page'])]
                words=normalized(item.get('quote'))
                if not check or (words and words not in normalized(''.join(r['source_exact_span'] for r in check))):
                    gap(item,'所选内容不能唯一对应到已存原文，请在阅读器重新选择原文或知识卡。')
                    continue
                if not item.get('card_id'):candidates=check
            for r in candidates:known.setdefault(r['id'],r)
    return list(known.values()),gaps
