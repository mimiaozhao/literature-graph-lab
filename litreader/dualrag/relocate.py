"""Locate a missing numeric condition in the very same cited reading, at most once.

Retrieval only supplies candidates. A number on another page is not in itself
evidence for a particular assertion. Only the subsequent source audit can bind it.
"""
from collections import defaultdict
from ..quantities import quantities

VERSION=('paper_id','reading_id','reading_paper_id','pdf_sha256','source_version_id',
         'source_map_sha256','knowledge_sha256')
def find(flow,s,chapters,unresolved,suspect=None):
    from .claim_audit import sentences
    pool=flow.data(s['pool'])
    by_id={eid:(paper,r) for paper in pool.values() for eid,r in paper['records'].items()}
    missing=defaultdict(dict)
    for label in unresolved:
        i,j,k=(int(v)-1 for v in label[1:].split('_'))
        para=chapters[i]['paragraphs'][j]
        targets=quantities(sentences(para['text'])[k])
        if not targets:continue
        cited=[by_id[e] for e in ((suspect or {}).get(label) or para['refs'])]
        # Look per paper. The same value in a different experiment is irrelevant.
        for paper,r in cited:
            rid=r.get('reading_id')
            if not rid or r.get('source_kind')=='pdf' or rid.startswith('pdf:'):continue
            absent=targets-set().union(*(quantities(v['source_exact_span'],source=True) for _,v in cited if v.get('reading_id')==rid))
            if absent:missing[rid][label]=(absent,paper,r,i,j)
    additions=[]
    for rid,requests in missing.items():
        gateway=flow.service.lab.review.gateway
        corpus=gateway.snapshot([rid])
        frozen=corpus['readings'][0]
        for _,_,orig,_,_ in requests.values():
            if any(not orig.get(k) or orig[k]!=frozen.get(k) for k in VERSION):
                raise ValueError('READING_VERSION_CHANGED: '+rid)
        nodes=flow.service.source_map(rid)['nodes']
        selected=defaultdict(list)
        for label,(need,_,_,_,_) in requests.items():
            ranked=[]
            para=chapters[requests[label][3]]['paragraphs'][requests[label][4]]
            sentence=sentences(para['text'])[int(label.split('_')[-1])-1]
            other=quantities(sentence)-need
            for node in nodes:
                if (node.get('node_type') not in ('paragraph','table','caption','figure_caption') or
                        not node.get('source_locations') or any(str(t).strip().lower() in
                        ('references','bibliography','参考文献') for t in node.get('section_path',()))):continue
                content=node.get('content') or ''
                found=quantities(content,source=True)
                hits=found&need
                if hits:
                    cues={'积分':'integrat','改进':'improv','改善':'improv','传感器':'sensor','降幅':'decreas',
                          '压缩':'compress','密度':'density','加载':'load','恢复':'recover','测量':'measur'}
                    relevance=sum(k in sentence and v in content.lower() for k,v in cues.items())
                    ranked.append((-len(hits),-len(other&found),-relevance,node['node_id']))
            for *_,node_id in sorted(ranked)[:10]:selected[node_id].append(label)
        if not selected:continue
        ids=list(selected)
        payload=gateway.collect(corpus,[{'reading_id':rid,'node_ids':ids[i:i+200]} for i in range(0,len(ids),200)])
        rows=[r for r in payload['records'] if r['source_type']!='reference' and r['node_id'] in selected]
        if not rows:continue
        flow.service.evidence_trace.sources.verify(rows)
        for r in rows:
            if any(frozen.get(k)!=r.get(k) for k in VERSION):raise ValueError('RELOCATED_SOURCE_CHANGED: '+rid)
            for label in selected[r['node_id']]:
                need,paper,orig,i,j=requests[label]
                if not quantities(r['source_exact_span'],source=True)&need:continue
                eid=r['id']
                paragraph=chapters[i]['paragraphs'][j]
                if eid in paragraph['refs']:continue
                existing=paper['records'].get(eid)
                if existing and any(existing.get(k)!=r.get(k) for k in (*VERSION,'node_id','source_exact_span','page','node_char_span')):
                    raise ValueError('RELOCATED_EVIDENCE_COLLISION')
                paper['records'].setdefault(eid,{**r,'origin':'same_reading','conditions':[]})
                paragraph['refs'].append(eid)
                additions.append({'id':label,'reading_id':rid,'page':r['page'],'ref':eid})
    if not additions:return None
    return {'pool':flow.artifact(pool),'drafts':[flow.artifact(c) for c in chapters],'additions':additions}
