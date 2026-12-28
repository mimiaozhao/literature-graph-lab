"""Independent, bounded checks for Chinese review paragraphs.

The model selects a relation and exact sentence pair or a specific defect
on one sentence. It cannot see the first verdict, suppress a structural
warning or invent an anchor. Keep both passes for the author.
"""
from __future__ import annotations

from collections import defaultdict
import json

from review_writing.store import digest
from . import review_endings
from .review_style import SEQUENCE,location,text_digest

LINK = {
    'extension':'后项解释或补足了前项的具体条件、假设或约束',
    'contrast':'两项对同一问题给出了不同的假设、机制或方法',
    'test':'后项检验、解释或限定前项的预测或适用范围',
    'basis':'两项共用具体的评价基准，或明确说明了结果为何不能横比',
    'joint':'多项工作共同支持文中已明确陈述的判断',
}
GAP = {
    'topic':'只有主题相同，缺少对象、方法或结果之间的实际联系',
    'shift':'研究对象或指标改变，未说明其与上文的关系',
    'partial':'部分工作已有联系，但另一项研究游离于论述之外',
}
DEFECT = {
    'syntax':'主谓或动宾搭配不当，核对动作的实际主体',
    'scope':'条件、修饰范围或代词指向不清',
    'sequence':'先后、因果或比较关系挤在一起，难以分清各自的对象',
    'reference':'比较基准、单位或倍数的指向不明确',
    'repeat':'同句重复限定了同一条件或对象',
    'literal':'存在生硬的直译或多层名词套叠',
}
CLEAR = {'natural':'搭配与指代清楚，必要的技术信息可保留'}
UNCERTAIN = {'unsure':'现有语境不足以定位问题，保留原句请作者判断'}
INSTRUCTIONS = (
    '逐项依据句意选择。sentences 是被审内容，previous 和 following 仅供理解。不得推断引文中没有写出的事实。'
    'organization 项先分别找出各项研究的具体问题，再看文中是否有共同问题、递进约束、'
    '方法差异、条件限制、验证或比较基准。联系可以分布在两句，不必单独成句或相邻。'
    '不同研究的数据可以分别举例，不能仅因指标不同判为罗列。只出现相同术语、并列句式或连接词不算联系。'
    '如果给出 left 和 right，须判明这两组引文之间的联系。只能从两组各选一句。'
    '先找后项究竟接住了前项哪个已写明的条件或问题。若要自己推断两者都属于某个主题，选 topic。'
    '只写作者先后做了什么、增加研究维数、换用另一对象或指标，即便出现转折词也不算 extension。'
    '若称为验证，须有文字说明检验的是前项的哪个具体判断。只比较同一试验的两种结果不算跨文献验证。'
    '若有一项工作仍然游离，选 gap 的具体原因和反映断点的两句。全部有关联时才选 link。'
    '只有同一判断由多项工作共同支持时才选 joint。编号须按段内先后顺序。'
    'diction 项只校读 target 句，核对具体动词、比较对象、修饰关系和事件先后。'
    '主体是抽象过程而动作实际由样品、数值或候选对象完成时选 syntax。把因果和先后连续压入一句、'
    '多个因果短语争用同一主语时选 sequence。判断用语，不要将事实正确等同于表达自然。'
    '专业术语、数据和较长的必要限定本身不是语病。若只有行文偏好不同，选 natural。'
    '证据不足、只见长段的局部或无法定位时可选 unsure。只返回对应字段允许的一个选项，不改写，不输出解释。'
)


def boundaries(case):
    """Citation markers locate transitions. Never infer separate studies from author strings."""
    citations=case.get('citations') or ()
    if len(citations)<2:return [None]
    end=[0]+[int(x[1:]) for x in citations[:-1]]+[len(case['sentences'])]
    return [(a,b,c) for a,b,c in zip(end,end[1:],end[2:])]


def relation_options(n,window=None):
    if window:
        a,b,c=window
        return ['unsure',*(f'{word}_s{i}_s{j}' for i in range(a+1,b+1) for j in range(b+1,c+1)
                           for word in (*GAP,*LINK))]
    labels=['unsure',*(f'joint_s{i}' for i in range(1,n+1))]
    if n==1:labels.append('topic_s1')
    for i in range(1,n):
        for j in range(i+1,n+1):
            labels.extend(f'{word}_s{i}_s{j}' for word in (*LINK,*GAP) if word!='joint')
    return labels


def _origin(f):
    return {'catalogue':'organization','style_organization':'organization',
            'calque':'diction','style_diction':'diction'}.get(f['rule'])


def _candidates(flags):
    result=defaultdict(list)
    for flag in flags:
        axis=_origin(flag)
        if not axis or not (flag.get('origin')=='paragraph_review' or flag.get('decision') in ('wordy','compare')):
            continue
        for span in flag['spans']:
            result[span['section'],span['paragraph'],axis].append((span,flag))
    return result


def batches_for(cases):
    """Pack exact source-only cases without sharing provisional judgments."""
    from .language_audit import SYSTEM
    requests=[];questions=[]
    def flush():
        if not requests:return
        props={q['id']:{'type':'string','enum':q['choices']} for q in requests}
        schema={'type':'object','properties':props,'required':list(props),'additionalProperties':False}
        data={'genre':'review','instructions':INSTRUCTIONS,
              'choices':{'link':LINK,'gap':GAP,'diction':{**DEFECT,**CLEAR},**UNCERTAIN},
              'cases':list(requests)}
        questions.append({'response_schema':schema,'diagnostic':True,'messages':[
            {'role':'system','content':SYSTEM},{'role':'user','content':json.dumps(data,ensure_ascii=False)}]})
        requests.clear()
    for item in cases:
        if len(requests)>=6 or sum(len(b['choices']) for b in requests)+len(item['choices'])>440:
            flush()
        requests.append(item)
    flush()
    return questions


def question(case,qid,axis,selected=None,window=None):
    data={k:case[k] for k in ('sentences','previous','following','source_count')}
    if axis=='organization':
        options=relation_options(len(case['sentences']),window)
        if window:
            a,b,c=window
            data.update(left=[f's{i}' for i in range(a+1,b+1)],right=[f's{i}' for i in range(b+1,c+1)])
    else:
        options=[*DEFECT,*CLEAR,'unsure']
        data['target']=f's{selected+1}'
    return dict(data,id=qid,axis=axis,choices=options)


def plan(packet,paragraphs,flags,style):
    """Only send article text, bounded contexts and fixed options. No prior votes."""
    if style['text_digest']!=text_digest(paragraphs):
        raise ValueError('LANGUAGE_REVISION_CHANGED')
    tail=review_endings.plan(packet,paragraphs,flags)
    requests=[];checks=[]
    text={(p.section,p.number):p for p in paragraphs}
    cues=_candidates(flags)
    segments=packet['style']['segments']
    blocks={row['id']:row for batch in packet['batches'] if batch.get('paragraph_review')
            for row in json.loads(batch['messages'][1]['content'])['cases']}
    def ask(axis,selected=None,window=None):
        qid=f'R{len(checks)+1:04d}'
        requests.append(question(case,qid,axis,selected,window))
        checks.append(dict(id=qid,axis=axis,segment=seg['id'],index=selected))
    for seg in segments:
        case=blocks[seg['id']]
        place=seg['section'],seg['paragraph']
        p=text[place];spans=seg['spans']
        # A reviewer may miss a gap as well as invent one. Re-check both
        # positive and negative calls on multi-source paragraphs.
        org=style['decisions'][seg['id']+'_organization']
        if case.get('organization_task')!='attribution' and (
                case['source_count']>1 or org=='list' or cues.get((*place,'organization'))):
            for window in boundaries(case):ask('organization',window=window)
        seen=set()
        for i,(a,b) in enumerate(spans):
            if SEQUENCE.search(p.text[a:b]):
                seen.add(i)
                ask('diction',i)
        for span,f in cues.get((*place,'diction'),()):
            for i,(a,b) in enumerate(spans):
                if not (a<=span['start'] and span['end']<=b) or i in seen:continue
                if p.text[a:b]!=case['sentences'][f's{i+1}']:raise ValueError('LANGUAGE_REVISION_CHANGED')
                seen.add(i)
                ask('diction',i)
    from . import review_rulings
    questions=batches_for(requests)
    rulings,probes=review_rulings.plan(packet,style)
    batches=questions+probes+tail['batches']
    # The second pass cannot be replayed against a different first decision
    # even if both drafts had the same number of cases.
    revision=digest([packet['revision'],style['decisions'],
                     [(f['id'],f.get('decision')) for f in flags],checks,tail['revision'],questions,rulings,probes])
    return {'revision':revision,'batches':batches,'checks':checks,'diagnostic_batches':len(questions),
            'rulings':rulings,'ruling_batches':len(probes),'tail':tail}


def _protect(issue,detail):
    issue['diagnostic']=detail
    if detail['status'] in ('disputed','uncertain'):
        issue['review_only']=True
        issue['disputed']=True
        issue['hold']=True
    else:
        issue['reason']=detail['reason']


def attach(check,answers,packet,paragraphs,flags,style,allow=()):
    """Never let a disagreement enter the automatic suggestion/edit queue."""
    from .language_audit import checked_votes,pending
    current=plan(packet,paragraphs,flags,style)
    if current['revision']!=check['revision'] or current['checks']!=check['checks']:
        raise ValueError('LANGUAGE_REVISION_CHANGED')
    check=current
    votes=checked_votes(check,{'revision':check['revision'],'decisions':answers})
    review_endings.attach(check['tail'],answers[check['diagnostic_batches']+check['ruling_batches']:],flags,style,allow)
    idx={seg['id']:seg for seg in packet['style']['segments']}
    text={(p.section,p.number):p for p in paragraphs}
    cues=_candidates(flags);details=[]
    groups=defaultdict(list)
    for row in check['checks']:
        groups[row['segment'],row['axis'],row['index']].append(row)
    for group in groups.values():
        row=group[0]
        axis=row['axis'];seg=idx[row['segment']]
        key=seg['section'],seg['paragraph']
        p=text[key];bounds=seg['spans']
        evidence=[]
        for entry in group:
            val=votes[entry['id']]
            why,*places=val.split('_s')
            indices=[int(i)-1 for i in places] if axis=='organization' else [row['index']]
            evidence.append(dict(id=entry['id'],decision=val,reason={**LINK,**GAP,**CLEAR,**DEFECT,**UNCERTAIN}[why],
                                 anchors=[location(p,*bounds[i]) for i in indices]))
        # All transitions must be covered. One gap is sufficient, and a
        # partially assessed paragraph never counts as fully connected.
        chosen=next((v for v in evidence if v['decision'].split('_s')[0] in GAP),
                    next((v for v in evidence if v['decision']=='unsure'),evidence[0]))
        vote=chosen['decision']
        first=style['decisions'][row['segment']+'_'+axis]
        problem=vote.split('_s')[0] in GAP or vote in DEFECT
        a,b=(bounds[0][0],bounds[-1][1]) if axis=='organization' else bounds[row['index']]
        related={f['id']:f for span,f in cues.get((*key,axis),())
                 if a<=span['start'] and span['end']<=b}
        label=chosen['reason']
        if vote=='unsure' or first=='unsure':status='uncertain'
        elif bool(related)!=problem or any(f.get('disputed')for f in related.values()):status='disputed'
        else:status='confirmed' if problem else 'supported'
        # An isolated vote on a segment cannot prove that an entire long
        # paragraph lacks a link. Leave this for a human with the full text.
        if axis=='organization' and (a!=0 or b!=len(p.text)) and (problem or related):status='uncertain'
        item=dict(**chosen,segment=row['segment'],axis=axis,section=key[0],paragraph=key[1],
                  primary=first,evidence=evidence,status=status)
        details.append(item)
        for f in related.values():_protect(f,item)
        if problem and not related and p.text[a:b].strip() not in allow:
            # This is new evidence in the opposite direction. Surface it,
            # without calling it an agreed problem or editing the paragraph.
            issue=dict(id=row['id'],origin='diagnostic',rule='style_'+axis,hard=False,
                       label='文献联系需核对' if axis=='organization' else '具体措辞需核对',
                       spans=[location(p,a,b)],decision=vote,
                       reason=label,paragraph_edit=axis=='organization')
            _protect(issue,item);flags.append(issue)
    marked=defaultdict(set)
    for row in details:
        marked[row['status']].add((row['section'],row['paragraph']))
    # Counts are by position. The primary counts are left intact for comparison.
    style['diagnostics']={'revision':check['revision'],'checked':len(check['checks']),'rows':details,
                          'counts':{k:len(marked[k]) for k in ('confirmed','disputed','uncertain','supported')}}
    positions=sorted({tuple(x) for x in style['uncertain_positions']} | marked['uncertain'])
    style.update(uncertain=len(positions),uncertain_positions=[list(x) for x in positions])
    from . import review_rulings
    review_rulings.apply(check['rulings'],votes,packet,paragraphs,flags,style,allow)


def check_stability(packet,paragraphs,flags,style,previous=None):
    """Compare only fully equivalent, unique units. Never import a prior verdict."""
    from .language_audit import pending
    from collections import Counter
    texts={(p.section,p.number):p for p in paragraphs}
    from . import review_rulings
    rules=digest([packet['style']['policy_key'],INSTRUCTIONS,review_rulings.CHECK,review_rulings.RULES])
    units=packet['style']['segments']
    counts=Counter(seg['context_key']for seg in units)
    prior=(previous or {}).get('stability') or {}
    previous_units=prior.get('units',{}) if prior.get('policy')==rules else {}
    current={};changes=[]
    for seg in units:
        key=seg['context_key']
        if counts[key]!=1:continue
        name=seg['id'];at=seg['section'],seg['paragraph']
        scores={}
        for axis in ('organization','diction','voice','ending'):
            value=style['decisions'][name+'_'+axis]
            scores[axis]='clear' if value.startswith('link_s') else value
        for test in style['diagnostics']['rows']:
            if test['segment']!=name or test['axis']!='organization':continue
            choice=test['decision'].split('_s')[0]
            scores['relation']='clear' if choice in LINK else 'list' if choice in GAP else 'unsure'
        current[key]=scores
        last=previous_units.get(key,{})
        for axis,value in scores.items():
            old=last.get(axis)
            if not old or old==value or 'unsure' in (old,value):continue
            kind='organization' if axis=='relation' else axis
            a,b=seg['spans'][0][0],seg['spans'][-1][1]
            item=dict(axis=kind,stage='复核' if axis=='relation' else '初审',
                      previous=old,current=value,span=location(texts[at],a,b))
            changes.append(item)
            for f in flags:
                if f.get('ruling'):continue
                if f.get('hard') or f['rule'] not in ('style_'+kind,{'organization':'catalogue',
                        'diction':'calque','voice':'instructional','ending':'coda'}[kind]):continue
                if any((s['section'],s['paragraph'])==at and a<=s['start']<b for s in f['spans']):
                    f.update(unstable=True,hold=True,review_only=True,disputed=True)
    style['stability']={'policy':rules,'units':current,'compared':len(current.keys()&previous_units.keys()),
                        'changes':changes}
    style['disputed']=sum(bool(f.get('disputed'))for f in pending(flags) if not f.get('ruling'))

