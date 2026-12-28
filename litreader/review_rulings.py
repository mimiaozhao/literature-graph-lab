"""Evidence checks for review styles that cannot be settled by a yes/no vote.

All evidence locations come from the current, citation-bound text. Conditions
are reusable across papers. An adjudication is never an editing permission.
"""
from __future__ import annotations

import json
import re
from .review_style import location

RULES = {
 'cases': ('工况与结果归属', 'organization',
    '找出每项结果各自对应的对象或工况。同一研究可以比较不同的算例。'
    '若这些结果归属明确，选择 separate。若同一指标的基准或归属混用，选择 mixed。',
    {'separate':'各组结果可以分别对应到具体对象或工况',
     'mixed':'有一组结果缺少对应的对象、工况或比较基准'}),
 'extension': ('新增约束', 'organization',
    '读两处引文之间的原句。首项施加了什么条件，后一项在同一问题上还要满足什么额外条件？'
    '只有可以分别指出原有条件和增加的条件才选 added。只有话题相似或各说各的，选 separate_topics。',
    {'added':'后一研究在原有要求上增加了可定位的条件',
     'separate_topics':'只有共同话题，未交代新增的条件或限制'}),
 'transfer': ('方法沿用与变化', 'organization',
    '后一项工作沿用了什么，改变了什么？若两者均有明确指代，选 inherited。'
    '若只说类似、进一步研究或作了推广，却无法分清到底沿用了哪些量，选 vague。',
    {'inherited':'交代了沿用的输入、参数或方法，也说明了改变的对象',
     'vague':'承接语未指明确切沿用的量或方法'}),
 'notation': ('公式与符号定义', 'diction',
    '只核对符号与物理量的数量、顺序及指向。数学推导不在本次判断范围。'
    '有清楚的一一对应且语句通顺选 mapped。符号重复、所指不明或数量不同选 mismatch。',
    {'mapped':'符号和定义可按原文顺序一一对应',
     'mismatch':'符号与定义的数目或所指不一致'}),
 'cost': ('单次耗时与累计开销', 'diction',
    '检查一次调用的时间、样本等前期费用、使用次数与总计算费用的关系。'
    '估算对象、费用项目与比较范围可辨时选 scoped。把单项收益外推到全部开销，或对象不明时选 conflated。',
    {'scoped':'估算对象、费用项目和比较范围可区分',
     'conflated':'不同计算阶段的开销混用或估算的适用范围不清'}),
}
ACCEPT={'cases':'separate','extension':'added','transfer':'inherited','notation':'mapped','cost':'scoped'}
NOTE='不能从给出的内容判定。'
CHECK=('依据 sentences 和相邻上下文完成每个 question 中的具体核查。target 是需要重点核对的原句。'
       '只检查所问事实。不能补写关系，不做全面润色，不猜测原文之外的事实。'
       '只在能由原文支持时选择对应答案，缺少定位依据时选择 unsure。')
CASE=re.compile(r'试件|样品|试样|构件|工况|算例|试验组|对照组|载荷|模型|结构|支架|梁|板|方案|组别|试验中|实验中')
RESULT=re.compile(r'\d+[.．]\d+|\d+\s*[%％]|高于|低于|超过|超出|增加|降低|减小|小于|大于|分别为|满足约束|达到')
ADDED=re.compile(r'(?:此外|还|另|同时|另外|则还)(?:应当|应|须|需|需要|必须|要|受|取决于|考虑|增加|要求|受到)')
EXPLICIT=re.compile(r'(?:沿用|保留|继承|仍采用|继续采用|仍以|沿袭|采用相同的).{0,22}(?:输入|参数|条件|变量|模型|方法|框架|算法|方案|数据|指标)')
CHANGE=re.compile(r'扩展|延伸|推广|改为|改用|转向|迁移|改进|拓展|应用到|用于|替换|从.{1,20}到')
VAGUE=re.compile(r'类似的?(?:条件|方法|模型|流程|思路|做法|输入|策略)|类似地|类似工作|进一步研究了|作了类似')
COST=re.compile(r'时间|耗时|成本|开销|费用|代价')
AMOUNT=re.compile(r'(?:约|仅|近|超过|不到)?\s*\d+(?:\.\d+)?\s*(?:轮|次|步)')
ESTIMATE=re.compile(r'估算|估计|按.{1,14}算例|据.{1,12}测算|测得|计算表明')
UPFRONT=re.compile(r'准备|样本|预计算|初始|前期|建库|数据生成|建模|标定|网格生成|训练数据')
RECOVER=re.compile(r'抵偿|补偿|收回|弥补|抵消|相当|持平|抵销|抵扣')
SYMBOL=r'(?:[A-Za-zα-ωΑ-Ω][A-Za-z0-9₀-₉ₐ-ₜ_′*]*)(?:[（(][^（）()，。]{1,22}[）)])?'
PAIR=re.compile(rf'(?P<a>{SYMBOL})\s*(?:与|和|及|、)\s*(?P<b>{SYMBOL})\s*分别(?:表示|指|代表|为)\s*(?P<x>[^，,。；;：:、与和及]{{1,26}})(?:与|和|及|、)(?P<y>[^，,。；;：:、与和及]{{1,26}})(?=[，,。；;：:])')
FORMULA=re.compile(r'(?:式|公式)\s*[（(]\s*[\dA-Za-z.\-]+\s*[）)]')
METHOD_CASE=re.compile(r'^(?:对(?:于)?|针对)([^，,。；;]{2,24})[，,].*(?:求导|求得|计算|插值|求解|估计|测量|拟合|提取)')
INPUT_LIST=re.compile(r'(?:以|将|把)([^，,。；;]{2,55}?)(?:为|作为)输入')
NUMBERED_INPUTS=re.compile(r'(?:上述|上述的|这|前述|全部)?\s*(\d+|[二两三四五六七八九])\s*(?:项|类|个)(?:的)?输入')
GENERIC=re.compile(r'本文|上述|研究|影响|可以|进行|结果|试验|实验|采用|主要|方法|给出|分析|确定|设计|材料|结构|比较|这些|模型|工作|作者|考虑|针对|进一步|相同|数据|变化|应用|情况下')


def shared_term(left,right):
    """A trigger for an extra check, not sufficient evidence of a relation."""
    def terms(text):
        values=set()
        for part in re.findall(r'[\u3400-\u9fff]{3,}|[A-Za-z]{3,}',text):
            if part.isascii():
                if part.isupper():values.add(part)
                continue
            for width in range(3,min(7,len(part))+1):
                for i in range(len(part)-width+1):
                    token=part[i:i+width]
                    if not GENERIC.search(token):values.add(token)
        return values
    return max(terms(left)&terms(right),key=lambda k:(len(k),k),default='')


def candidates(case,primary):
    """Return immutable sentence indices, without exposing any prior judgment."""
    lines=list(case['sentences'].values())
    if case.get('organization_task')=='attribution':
        examples=[j for j,s in enumerate(lines) if CASE.search(s) or METHOD_CASE.search(s.strip())]
        findings=[j for j,s in enumerate(lines) if RESULT.search(s)]
        if (len(examples)>1 and findings and any(re.search(r'算例|工况|另[以选取用在]|另对',t) for t in lines)) or (
                primary=='unsure' or primary.startswith('case_s')):
            targets=set(examples+findings)
            # If the first reader cannot assign a result, include all possible
            # antecedents, not just the lines matched by the noun heuristic.
            if primary.startswith('case_s'):targets=set(range(len(lines)))
            yield 'cases',sorted(targets) or list(range(len(lines)))
    for j,s in enumerate(lines):
        if '分别' in s and FORMULA.search(s) and re.search(r'表示|代表|分别为|分别指',s):
            yield 'notation',[j]
        if (COST.search(s) and AMOUNT.search(s) and RECOVER.search(s)
                and ESTIMATE.search(''.join(lines[max(0,j-1):j+1]))):
            yield 'cost',list(range(max(0,j-1),j+1))
    if case['source_count']<2:return
    from .review_diagnostics import boundaries
    windows=boundaries(case)
    # One pair cannot certify the coverage of a paragraph citing three or
    # more works. For such passages retain the separate transition checks.
    if len(windows)!=1 or not windows[0] or case['source_count']!=2:return
    a,b,c=windows[0]
    for v in range(b,c):
        if ADDED.search(lines[v]):
            for u in range(a,b):
                if shared_term(lines[u],lines[v]):
                    yield 'extension',[u,v]
                    return
        if CHANGE.search(lines[v]) and (EXPLICIT.search(lines[v]) or VAGUE.search(lines[v])):
            for u in reversed(range(a,b)):
                if re.search(r'为输入|输入|参数|方法|模型|算法|变量|条件|采用',lines[u]):
                    yield 'transfer',[u,v]
                    return


def plan(packet,style):
    from .language_audit import SYSTEM
    checks=[];messages=[];queue=[]
    def flush():
        if not queue:return
        props={x['id']:{'type':'string','enum':list(x['options'])} for x in queue}
        data={'genre':'review','instructions':CHECK,'cases':queue}
        schema={'type':'object','properties':props,'required':list(props),'additionalProperties':False}
        messages.append({'messages':[{'role':'system','content':SYSTEM},
                        {'role':'user','content':json.dumps(data,ensure_ascii=False)}],
                         'response_schema':schema,'evidence_check':True})
        queue.clear()
    for b in packet['batches']:
        if not b.get('paragraph_review'):continue
        for case in json.loads(b['messages'][1]['content'])['cases']:
            primary=style['decisions'][case['id']+'_organization']
            for kind,ids in candidates(case,primary):
                key=f'V{len(checks)+1:04d}'
                name,axis,question,options=RULES[kind]
                checks.append(dict(id=key,segment=case['id'],kind=kind,axis=axis,indices=ids))
                queue.append(dict(id=key,question=question,options={**options,'unsure':NOTE},
                        sentences=case['sentences'],previous=case['previous'],following=case['following'],
                        citations=case.get('citations',[]),equation_after=case.get('equation_after',False),
                        target=[f's{i+1}' for i in ids]))
                if len(queue)>=5:flush()
    flush()
    return checks,messages


def named_inputs(first):
    incoming=INPUT_LIST.search(first)
    if not incoming:return []
    # Only count simple lists, never split a parenthesized expression,
    # technical formula, or the interior of a compound such as 饱和度.
    text=incoming[1]
    if re.search(r'[()（）\[\]{}]',text) or '、' not in text:return []
    names=text.split('、')
    names[-1:]=re.split('以及|与|(?<!饱)和',names[-1],maxsplit=1)
    return [x.strip() for x in names] if all(x.strip() for x in names) else []


def transfer_gap(first,last):
    """A list of named inputs needs a concrete back-reference, not an inferred mapping."""
    names=named_inputs(first)
    if len(names)<2:return ''
    count=NUMBERED_INPUTS.search(last)
    if count:
        value=count[1]
        number=int(value) if value.isdigit() else '一二三四五六七八九'.index(value.replace('两','二'))+1
        if number!=len(names) and not re.search('其中|选取|部分|两者之一|舍去|保留其中',last):
            return '后句提及的输入项数与前句列出的项数不同，需说明选取了哪些量。'
    if VAGUE.search(last) and not count and not EXPLICIT.search(last) and not any(k in last for k in names):
        return '前句列出了输入量，后句只说类似，未指明沿用了哪些量。建议补足输入量与新输出之间的联系。'
    return ''


def transition_witness(kind,anchors,decision,details,indices):
    """Confirm the specific claim, not a paragraph-level majority.

    Only a single, marked transition can reach this function. A verifier
    may quote an adjacent result in lieu of the premise of that same study.
    A spurious gap on a different statement must not be silently cleared.
    """
    if len(details)!=1:return False
    row=details[0]
    why=row['decision'].split('_s')[0]
    other=row['anchors']
    if len(other)!=2 or anchors[-1]!=other[-1]:return False
    direct=decision=='link'+''.join(f'_s{i+1}' for i in indices)
    if why in ('extension','contrast','basis','test','joint'):
        if anchors==other or (direct and row['status']=='supported'):return True
        # The textual check must independently identify a common noun phrase
        # and an additional condition. Both readings target the same new one.
        return (kind=='extension' and why=='extension'
                and anchors[0]['end']<=other[0]['start']<anchors[-1]['start']
                and bool(RESULT.search(other[0]['quote'])))
    if kind!='transfer' or not direct:return False
    left,right=(a['quote'] for a in anchors)
    # A bare "same topic" judgment can be refuted by a specific, counted
    # transfer of variables between two predictions of the same quantity.
    # This is *not* a general override for gaps, undeclared inputs, new
    # quantities or a change of output with no stated relation.
    if why=='topic' and other==anchors:
        outputs=[re.split(r'预测|计算|估计|求取|测定|求解',s)[-1] for s in (left,right)]
        return bool(all(o!=s for o,s in zip(outputs,(left,right)))
                    and shared_term(*outputs) and named_inputs(left)
                    and NUMBERED_INPUTS.search(right) and not transfer_gap(left,right)
                    and EXPLICIT.search(right) and re.search(r'扩展|推广|迁移|拓展',right))
    if why!='shift':return False
    # A comparison of the previous study's numeric output to the new
    # study's input is at the wrong level. Require an enumerated input
    # list, an explicit matching count, and a new output in the right claim.
    return bool(other[0]!=anchors[0] and RESULT.search(other[0]['quote'])
                and not INPUT_LIST.search(other[0]['quote'])
                and named_inputs(left) and NUMBERED_INPUTS.search(right)
                and not transfer_gap(left,right) and CHANGE.search(right))


def check_form(kind,sentences,case):
    """Require structural support even when the model recommends retention."""
    first,last=sentences[0],sentences[-1]
    if kind=='notation':
        pair=PAIR.search(last)
        following=case.get('equation_after') or case['following'].lstrip().startswith(('式中','其中，'))
        if (pair and following and pair['a']!=pair['b'] and pair['x'].strip()!=pair['y'].strip()
                and pair['x'].strip() and pair['y'].strip()):
            return '、'.join(f'{pair[s]} 对应{pair[v]}' for s,v in (('a','x'),('b','y')))+'，后接公式或符号说明。'
    elif kind=='cost':
        if UPFRONT.search(''.join(sentences)) and ESTIMATE.search(''.join(sentences)) and RECOVER.search(last) and AMOUNT.search(last):
            return '句中有估算依据、次数和此前投入，所比较的是累计节省量与前期成本。'
    elif kind=='cases':
        objects=[s for s in sentences if CASE.search(s)]
        results=[s for s in sentences if RESULT.search(s)]
        if len(objects)>=2 and results and all(CASE.search(s) or '分别' in s for s in results):
            return '同一项研究，结果旁有具体研究对象或逐项对应的数量。'
        methods={m[1]for line in sentences if (m:=METHOD_CASE.search(line.strip()))}
        if len(methods)>1 and not results:
            return '不同的计算方法之前分别写明了所适用的研究对象。'
    elif kind=='extension':
        token=shared_term(first,last)
        if token and ADDED.search(last):
            return '两处引文都涉及“'+token+'”，后句进一步给出新增要求。'
    elif kind=='transfer':
        if (EXPLICIT.search(last) and CHANGE.search(last) and not transfer_gap(first,last) and
                re.search(r'这[一二三四五六七八九两\d]|上述|前述|相同|沿用|继承|保留',last)):
            return '两组引文之间明示沿用的条件与改变的对象。'
    return ''


def _same_issue(flag,kind,axis,position,anchors):
    if flag.get('hard') or flag.get('origin') not in ('paragraph_review','diagnostic'):return False
    if flag['rule']!='style_'+axis:return False
    if len(flag['spans'])!=1:return False
    here=flag['spans'][0]
    if (here['section'],here['paragraph'])!=position:return False
    if axis=='diction':return here==anchors[-1]
    if kind=='cases' and flag['decision'].startswith('case_'):return here in anchors
    return True


# A direct comparison may skip a middle sentence that explicitly states
# how the two factors interact. Resolve only the narrow "same topic only"
# objection, never a contradictory measurement or an unconnected third work.
FACTOR_LINK=re.compile(
    r'^(?:其中[，,]|此外[，,])?(?P<x>[\u3400-\u9fff]{2,9}?)(?:与|和|及)'
    r'(?P<y>[\u3400-\u9fff]{2,9}?)的(?P<interaction>先后次序|先后顺序|相对大小|时间差|'
    r'相互作用|耦合|协同作用|相对位置|相位差|组合|比例|顺序|间距|夹角)'
    r'(?:还|也|将|会|可|可能|直接|共同){0,3}(?:影响|决定|制约|改变)(?P<metric>[\u3400-\u9fff]{2,20})[。.]$')


def factor_link(case):
    """Exhibit A and outcome, A/B -> outcome, then A and B in a second work."""
    from .review_diagnostics import boundaries
    cuts=boundaries(case)
    if case['source_count']!=2 or len(cuts)!=1 or not cuts[0]:return None
    _,boundary,end=cuts[0]
    sentences=list(case['sentences'].values())
    for pivot,line in enumerate(sentences):
        match=FACTOR_LINK.fullmatch(line.strip())
        if not match:continue
        x,y=match['x'],match['y']
        if x in y or y in x or any(GENERIC.search(term) for term in (x,y)):continue
        # The third text must contain both factors, not just one word in
        # common. A generic outcome such as "results" is not evidence.
        metric=match['metric'].split('的')[0]
        if GENERIC.search(metric) or metric in ('性能','性质','参数','指标','效率','结论','精度'):continue
        for left in range(min(pivot,boundary)):
            first=sentences[left]
            if x not in first or y in first:continue
            common=next((metric[:w] for w in range(len(metric),1,-1) if metric[:w] in first),'')
            if not common or common in (x,y) or common in ('不同','变化','上述','相关','研究','工作','材料'):continue
            for right in range(max(pivot+1,boundary),end):
                last=sentences[right]
                if x not in last or y not in last or not RESULT.search(first+last):continue
                if re.search(r'无关|未研究|不涉及|不考虑|没有涉及|不能比较',last):continue
                return [left,pivot,right],x,y,common
    return None


def _check_intervening(style,flags,index,texts,blocks,outcomes):
    for row in style['diagnostics']['rows']:
        if (row['status']!='disputed' or row['axis']!='organization' or
                not row['primary'].startswith('link_s') or not row['decision'].startswith('topic_s')
                or len(row['evidence'])!=1):continue
        seg=index[row['segment']];at=seg['section'],seg['paragraph'];p=texts[at]
        if seg['spans'][0][0]!=0 or seg['spans'][-1][1]!=len(p.text):continue
        evidence=factor_link(blocks[seg['id']])
        if not evidence:continue
        ids,x,y,term=evidence
        # Counterevidence must address precisely the comparison that was
        # disputed. Reject a valid bridge in an unrelated part of the text.
        if any(int(i)-1 not in ids for v in (row['primary'],row['decision']) for i in v.split('_s')[1:]):continue
        issue=next((f for f in flags if f.get('origin')=='diagnostic' and f.get('diagnostic')==row),None)
        if not issue or issue.get('ruling'):continue
        if any(f['rule']=='catalogue' and f.get('decision')=='compare' and
               any((a['section'],a['paragraph'])==at for a in f['spans']) for f in flags):continue
        anchors=[location(p,*seg['spans'][i]) for i in ids]
        proof=dict(id='bridge_'+seg['id'],axis='organization',kind='mechanism',name='中间句的机理联系',
                   segment=seg['id'],section=at[0],paragraph=at[1],indices=ids,
                   prior=row['primary'],decision='explicit_relation',local_check=True,
                   outcome='retain',original=[issue['id']],anchors=anchors,
                   reason=f'第 {ids[1]+1} 句说明“{x}”与“{y}”如何影响“{term}”。前文含“{x}”及该指标，后文同时涉及两个因素。')
        issue.update(ruling=proof,hold=False,review_only=True)
        outcomes.append(proof)


def apply(checks,votes,packet,paragraphs,flags,style,allow):
    """Resolve only the actual question. Raw decisions/anchors remain in the report."""
    from .language_audit import pending
    index={s['id']:s for s in packet['style']['segments']}
    texts={(p.section,p.number):p for p in paragraphs}
    blocks={row['id']:row for b in packet['batches'] if b.get('paragraph_review')
            for row in json.loads(b['messages'][1]['content'])['cases']}
    outcomes=[];settled=set()
    unset={(pos['section'],pos['paragraph']) for pos in style['diagnostics']['rows'] if pos['status']=='uncertain'}
    for req in checks:
        seg=index[req['segment']]
        at=seg['section'],seg['paragraph']
        p=texts[at];kind=req['kind'];name,axis,question,options=RULES[kind]
        case=blocks[seg['id']]
        anchors=[location(p,*seg['spans'][i]) for i in req['indices']]
        span=anchors[-1]
        vote=votes[req['id']]
        reason=options.get(vote,NOTE)
        decision=style['decisions'][seg['id']+'_'+axis]
        details=[d for d in style['diagnostics']['rows'] if d['axis']==axis and d['segment']==seg['id']
                 and (axis=='organization' or d['anchors']==[span])]
        support=check_form(kind,[a['quote'] for a in anchors],case)
        full=seg['spans'][0][0]==0 and seg['spans'][-1][1]==len(p.text)
        matching=[f for f in flags if _same_issue(f,kind,axis,at,anchors)]
        contrary=any(d['status'] in ('confirmed','uncertain') for d in details)
        other=any(not f.get('origin') and f.get('decision') in ('wordy','compare') and
                  f['rule'] in ('catalogue','calque') and
                  any(at==(a['section'],a['paragraph']) and (axis=='organization' or
                      span['start']<=a['start']<span['end']) for a in f['spans']) for f in flags)
        if axis=='organization' and kind!='cases':
            # A fresh anchored judgment must support this particular pair.
            # A separate negative judgment about another pair is not waived.
            backed=transition_witness(kind,anchors,decision,details,req['indices'])
        elif kind=='cases':
            assigned=any(METHOD_CASE.search(a['quote'].strip())for a in anchors
                         if a['quote']==case['sentences'].get(decision.removeprefix('case_')))
            backed=case['source_count']==1 and (not decision.startswith('case_') or assigned)
        else:
            backed=any(r['decision']=='natural' for r in details) or (not details and decision=='clear')
        positive=vote==ACCEPT[kind]
        local_gap=transfer_gap(anchors[0]['quote'],span['quote']) if kind=='transfer' else ''
        if local_gap:
            outcome='revise'
            reason=local_gap
        elif positive and support and backed and not contrary and not other and full:
            outcome='retain'
            reason=support
            if kind=='transfer' and named_inputs(anchors[0]['quote']) and NUMBERED_INPUTS.search(span['quote']):
                reason='后句回指的输入项数与“'+INPUT_LIST.search(anchors[0]['quote'])[1]+'”一致，并写出了扩展后的对象。'
            if decision=='unsure':
                settled.add((seg['id'],axis))
        elif vote!='unsure' and not positive:
            outcome='revise'
        else:
            # A missing proof cannot waive an alert. Specify the missing check.
            outcome='inspect'
            reason='尚不能凭所选句位确定。'+question.split('。')[0]+'。'
        if outcome=='revise' and decision=='unsure':
            settled.add((seg['id'],axis))
        entry=dict(**req,section=at[0],paragraph=at[1],name=name,decision=vote,outcome=outcome,
                   reason=reason,anchors=anchors,prior=decision,local_check=bool(local_gap),
                   original=[f['id'] for f in matching])
        outcomes.append(entry)
        if outcome=='inspect':
            unset.add(at)
            for f in matching:f.update(hold=True,review_only=True,disputed=True)
            continue
        for f in matching:
            f.update(ruling=entry,review_only=True,hold=False)
        if outcome=='revise' and not matching and span['quote'].strip() not in allow:
            # This is local editorial advice, never permission to auto-edit.
            flags.append(dict(id=req['id'],origin='ruling',rule='style_'+axis,hard=False,decision=vote,
                              label=name,reason=reason,ruling=entry,spans=anchors,review_only=True))
    _check_intervening(style,flags,index,texts,blocks,outcomes)
    raw=style['uncertain_positions']
    unresolved={(s['section'],s['paragraph']) for s in index.values() for axis in style['dimensions']
                if style['decisions'][s['id']+'_'+axis]=='unsure' and (s['id'],axis) not in settled}
    positions=sorted(unresolved | unset)
    style['rulings']={'rows':outcomes,'checked':len(outcomes),'model_checks':len(checks),'original_uncertain':raw,
                      'applied':sum((bool(row['original']) or row['prior']=='unsure' or row['outcome']=='revise')
                                    and row['outcome']!='inspect' for row in outcomes)}
    style.update(uncertain=len(positions),uncertain_positions=[list(x) for x in positions])
    style['disputed']=sum(bool(f.get('disputed')) for f in pending(flags) if not f.get('ruling'))

