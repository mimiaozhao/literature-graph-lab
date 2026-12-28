"""A bounded second look at compound conclusions, not permission to delete a clause."""
from __future__ import annotations

import json
import re

from review_writing.store import digest
from .review_style import sentence_spans, location

CUE=re.compile(r'比较|可比|相同|差异|偏差|误差|说明|揭示|表明|判断|重要|提醒|不能直接|不能据此|不宜|未必')
OPTIONS={
    'keep_result':'后半句给出了数据、结果或物理解释，保留。',
    'keep_limit':'后半句补充了成立条件、比较口径或不可外推的范围，保留。',
    'dependent':'前后分句在语法或论证上相互依赖，不宜分拆。',
    'repeat':'保留必要前提，后半句只是改述前文已经说清的内容，可考虑压缩。',
    'generic':'保留必要前提，后半句为无实质内容的泛化评价，可考虑压缩。',
    'unsure':'缺少上下文，保留原文供作者判断。'
}
CHECK=(
    "仅评估末句的后半部分。context 是段中前文，left 是末句前半部分，right 是待判断的尾部。"
    "先分别确认 left 和 right 各自新增了什么。left 中有重要的比较基准，不代表 right 也增加了信息。"
    "如果 right 只换个说法重复前文已给的差异或评价，选 repeat 或 generic。"
    "若它把数值解释成具体物理现象，给出新的结果、机理或可比性限制，应予保留。"
    "如果只留下 left 会成为未完成的让步、条件、列举或动作，选 dependent。"
    "只返回逐项选项，不能改动稿件。"
)


def _split(text):
    """Use the last top-level punctuation, never a comma inside a formula or quotation."""
    stack=[];cuts=[]
    pairs={'（':'）','(':')','[':']','【':'】','“':'”','‘':'’','《':'》','{':'}'}
    for i,ch in enumerate(text):
        if ch in pairs:stack.append(pairs[ch])
        elif stack and ch==stack[-1]:stack.pop()
        elif not stack and ch in '，；':cuts.append(i+1)
    if stack or not cuts:return None
    at=cuts[-1]
    return at if len(text[:at].strip())>=6 and len(text[at:].strip())>=8 else None


def plan(packet,paragraphs,flags):
    from .language_audit import SYSTEM
    prompted={(v['section'],v['paragraph']) for f in flags if f['rule'] in ('coda','style_ending')
              for v in f['spans']}
    segments=[];cases=[];batches=[]
    def flush():
        if not cases:return
        props={c['id']:{'type':'string','enum':list(OPTIONS)} for c in cases}
        schema={'type':'object','properties':props,'required':list(props),'additionalProperties':False}
        criteria={'genre':'review','instructions':CHECK,'choices':OPTIONS,'cases':cases}
        batches.append({'response_schema':schema,'messages':[{'role':'system','content':SYSTEM},
                      {'role':'user','content':json.dumps(criteria,ensure_ascii=False)}]})
        cases.clear()
    for p in paragraphs:
        spans=list(sentence_spans(p.text))
        if len(spans)<2:continue
        a,b=spans[-1];last=p.text[a:b]
        if (p.section,p.number) not in prompted and not CUE.search(last):continue
        at=_split(last)
        if not at or len(last)>1200:continue
        tid=f'T{len(segments)+1:04d}'
        cases.append(dict(id=tid,context=p.text[max(0,a-450):a],left=last[:at],right=last[at:]))
        segments.append(dict(id=tid,span=location(p,a,b),split=at))
        if len(cases)==8:flush()
    flush()
    return {'revision':digest([packet['revision'],segments,batches]),'batches':batches,'segments':segments}


def attach(packet,answers,flags,style,allow=()):
    from .language_audit import checked_votes,pending
    votes=checked_votes(packet,{'revision':packet['revision'],'decisions':answers})
    flagged=set();diagnostics=[]
    for seg in packet['segments']:
        span=seg['span'];key=(span['section'],span['paragraph'])
        choice=votes[seg['id']]
        details={'decision':choice,'reason':OPTIONS[choice],**seg}
        diagnostics.append(details)
        related=[f for f in flags if f['rule'] in ('coda','style_ending') and f['spans'][0]==span
                 and f.get('decision') in ('wordy','empty')]
        # Never let a single binary 'empty' vote trigger an automatic edit
        # where one clause might carry a result or essential condition.
        for issue in related:
            issue['review_only']=True
            issue['clause']=details
            if choice not in ('repeat','generic'):issue['disputed']=True
        # Preserve the qualifier even if a separate wording vote would have
        # triggered an automatic rewrite of this very sentence.
        for f in flags:
            if f.get('origin')=='paragraph_review' and f.get('spans')==[span]:
                f['review_only']=True
        if choice not in ('repeat','generic') or span['quote'].strip() in allow:continue
        if related:continue
        # Isolated suffix votes can mistake a predicate for dispensable
        # commentary. Surface them separately and never edit on this basis.
        details['author_only']=True
        flagged.add(key)
    style['clause_review']={'revision':packet['revision'],'checked':len(diagnostics),'rows':diagnostics,
                            'additional':len(flagged)}
    style['disputed']=sum(bool(f.get('disputed')) for f in pending(flags))
