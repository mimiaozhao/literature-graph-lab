"""Argument planning for the approved outline. Data here never replaces source evidence."""
from __future__ import annotations
import math
from collections import Counter
from typing import Literal
from pydantic import Field
from review_writing.schemas import StrictModel,NonEmpty
from litreading.rag_engine import search_terms
from .retrieval import rank

STRUCTURES={'auto':'依证据选择组织方式','mechanism':'按物理机制组织','timeline':'按研究演进组织',
            'route':'对照不同技术路线','problem':'围绕可检验的问题组织'}
PLAN_PROMPT=('将本章核心论点拆成可验证的子问题。按每个问题归纳已有解释、实际支持的原文编号和反例编号、'
             '可比条件、局限与可成立的结论。反例只用于条件可比的相反证据。缺口须具体说明还需怎样的对照或数据。'
             '优先综合多篇独立论文。不得将背景或作者展望视作验证结果。只使用本批提供的 refs。')


class Line(StrictModel):
    question:NonEmpty
    explanation:NonEmpty
    support:list[str]
    counter:list[str]
    conditions:NonEmpty
    conclusion:NonEmpty
    gap:str
    status:Literal['supported','partial','disputed','missing']


class Plan(StrictModel):
    lines:list[Line]=Field(min_length=1,max_length=5)


def allocate(total,weights):
    if total<len(weights):raise ValueError('篇幅不足以覆盖全部章节')
    units=total-len(weights)
    exact=[units*w/sum(weights) for w in weights]
    counts=[1+math.floor(v) for v in exact]
    for i in sorted(range(len(weights)),key=lambda i:-(exact[i]%1))[:total-sum(counts)]:counts[i]+=1
    return counts


def distribution(total,weights,locks):
    fixed={i:n for i,n in enumerate(locks) if n is not None}
    remaining=total-sum(fixed.values())
    open_indices=[i for i in range(len(weights)) if i not in fixed]
    if any(type(n)!=int or n<1 for n in fixed.values()) or remaining<len(open_indices) or (not open_indices and remaining):
        raise ValueError('各章锁定的篇幅与全文上限不一致')
    if open_indices:fixed.update(zip(open_indices,allocate(remaining,[weights[i] for i in open_indices])))
    return [fixed[i] for i in range(len(weights))]


def assignments(s,outline,pool,analysis):
    sections=outline['chapters']
    assigned=[list(dict.fromkeys(c['papers'])) for c in sections]
    already={key for row in assigned for key in row}
    fields=[(i,c['title']+' '+c['claim']) for i,c in enumerate(sections)]
    for p in pool.values():
        if p['key'] in already:continue
        text=' '.join([p['meta']['title'],*[str(l['title']) for l in p['layers'][:5]],
                       *[e['source_exact_span'] for e in list(p['records'].values())[:3]]])
        scores=rank(text,fields)
        chosen=scores[0] if scores else min(range(len(assigned)),key=lambda i:len(assigned[i]))
        assigned[chosen].append(p['key'])
    return assigned


def allocations(s,outline,pool,analysis,assigned,locks=None):
    size=len(assigned)
    if locks is None:locks=[None]*size
    if len(locks)!=size:raise ValueError('篇幅设置与章节数量不符')
    counts={p['key']:len(p['records']) for p in pool.values()}
    core=set(analysis.get('levels',{}).get('core',[]))
    disputed=Counter(k for c in analysis.get('reviewed_comparisons',[]) if c['status'] in {'conflict','different_conditions'}
                     for k in c['pair'].split(' / '))
    metrics=[]
    for i,keys in enumerate(assigned):
        ch=outline['chapters'][i]
        overlap=set(search_terms(s['question'])).intersection(search_terms(ch['claim']+' '+ch['title']))
        importance=1+len(overlap)+len(core.intersection(keys))
        density=1+math.sqrt(sum(counts[k] for k in keys))
        debate=1+math.sqrt(sum(disputed[k] for k in keys))
        metrics.append([importance,density,debate])
    maxima=list(map(max,zip(*metrics)))
    weights=[sum(x*w/m for x,w,m in zip(vals,(.40,.35,.25),maxima)) for vals in metrics]
    high=distribution(s['max_chars'],weights,locks)
    low=[min(m,h) for m,h in zip(allocate(s['min_chars'],weights),high)]
    left=s['min_chars']-sum(low)
    for i in sorted(range(size),key=lambda i:high[i]-low[i],reverse=True):
        extra=min(left,high[i]-low[i]);low[i]+=extra;left-=extra
    return [{'minimum':lo,'maximum':hi,'sources':len(keys),'disputed':sum(disputed[k] for k in keys),
             'locked':locks[i] is not None,'target':min(len(keys),math.ceil(s['minimum']*weights[i]/sum(weights)))}
            for i,(lo,hi,keys) in enumerate(zip(low,high,assigned))]


def allowance(s,upper=True,index=None):
    index=s['chapter'] if index is None else index
    if s.get('allocations'):return s['allocations'][index]['maximum' if upper else 'minimum']
    total=s['max_chars' if upper else 'min_chars']
    return total//len(s['assignments'])+int(index<total%len(s['assignments']))


def outline_guide(s):
    n=s['minimum']
    low=2 if n<15 else 4
    high=min(8,max(low,math.ceil(s['max_chars']/1100)))
    return (f"{STRUCTURES[s['options']['structure']]}。正文目标实引至少 {n} 篇。建议 {low} 至 {high} 章，"
            "各章问题尽量互补，按证据的主要贡献分配文献，每篇优先只给最适合的一章。"
            "合理覆盖有实质证据的不同研究路径。不要用结论、展望等空章占用篇幅。各章 gap 可为空。")


def validate_plan(value,rows):
    ids={e for row in rows for e in row["refs"]}
    for line in value['lines']:
        support=set(line['support']);counter=set(line['counter'])
        if not (support|counter)<=ids or support&counter:
            raise ValueError(f"论证问题“{line['question'][:100]}”有超范围或重复的正反证据。support 与 counter 不可重合。"
                             "同一研究内的不同边界写在 conditions，缺少独立反例时 counter 为空并标为 partial。")
        if line['status']=='missing':
            if support or counter or not line['gap'].strip():raise ValueError('缺失项标明缺口，不附虚构证据')
        elif not support:raise ValueError('论证表结论需要原文依据')
        if line['status']=='disputed' and not counter:raise ValueError('争议项须同时提供反例')
    return value


def plan_chapter(flow,s):
    """Retrieve by the chapter question over the frozen body, never introduce new papers silently."""
    c=s['outline']['chapters'][s['chapter']]
    rows=flow.data(s['pieces'][0]) if s['pieces'] else []
    order=rank(c['title']+' '+c['claim'],[(i,r['text']) for i,r in enumerate(rows)])
    seen=set(order)
    ordered=[rows[i] for i in order]+[r for i,r in enumerate(rows) if i not in seen]
    if ordered:
        result=flow.generate(s,'dr_plan',{**flow.context(s),'materials':ordered})
    else:result={'lines':[]}
    result.update(source_count=s['chapter_source_count'],evidence_count=len({x for r in rows for x in r['refs']}),
                  query=c['title']+' '+c['claim'])
    flow.commit(s,chapter_plans={**s.get('chapter_plans',{}),str(s['chapter']):result},phase='write')
