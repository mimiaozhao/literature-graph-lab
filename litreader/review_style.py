"""Closed-choice paragraph review of Chinese academic prose.

The checker sees the paragraph even when no pattern matched. It selects
pre-addressed sentences or a whole paragraph, never generates report prose.
The writing engine independently validates any edit and its original sources.
"""
from __future__ import annotations

import json
import re
from collections import Counter
from review_writing.store import digest

VERSION = 5
AXES = {
    "organization": ("论述组织", "逐篇列举而缺少联系", "指出这些工作在研究对象、假设、方法或结论上的实际联系。缺少共同基准时分述，不能补造比较。"),
    "voice": ("叙述语气", "讲课或对读者发指令", "直接写受力条件、观测结果和成立范围，去掉对读者或设计者的指令。"),
    "ending": ("段尾信息", "重复概括或空泛收束", "核对末句是否增加了机制、数据或适用边界。重复前文的提醒可并入相应分析。"),
    "diction": ("中文表达", "翻译腔或搭配生硬", "写明谁在什么条件下发生了什么变化，少用多层名词套叠，使用中文专业文献通行的搭配。"),
}
GOAL = (
    "按中文学术期刊综述的标准逐段校读。只判 sentences，前后文仅供理解。"
    "每项独立检查，找到一种问题后继续检查其余各项。同一句可有不同问题。"
    "科学含义正确也可能有语病，不能因有数字、有文献依据就放行措辞。\n"
    "organization（段落组织）。按 organization_task 选择检查内容。"
    "attribution 表示已知只引一项研究，此时不检查多篇文献是否罗列。只核对不同对象或工况与各自结果的对应关系。"
    "若多组数据归属不明，选 case_sN 定位到混用的句子。不同算例的对象和指标分别明确时选 clear。"
    "同一研究可以报告多个算例，不能因为有多个对象或单位就判为混用。"
    "relation 表示检查多项研究之间的实质联系。先确定各研究分别解决什么问题，再看段中是否阐明其联系。"
    "若只能说都属于某大类，或连续从一个目标、对象、尺度跳到另一个而读者必须自己补出联系，选 list。"
    "不能只凭转折词、共同术语或相邻年份判定已有实质比较。沿革明确、有共同参照或主动说明不可比原因的并列保留。"
    "有不同引文落点时，选 link_sN_sM，从两侧各选一句，按原文顺序选两处。仅当选项允许且一句已给出联系时才选 link_sN。"
    "citations 标明引文落在哪几句后面。逐组核对引文之间的关系，不能用同一条引文前的两个算例充当跨文献联系。"
    "段首给出问题，后文补充约束、比较两种假设或用试验检验计算时，联系可以分布在前后句。"
    "承接另一句的主语或条件时，应结合指代辨认。不要要求过渡句独自重述两项研究。"
    "同一论断由多篇文献共同支持时，可选陈述该论断的句子。不同工况下各自的数据可以是例证，无须强行横比。"
    "只有共同主题、转折词、年份或一组数值不能证明有联系。若有一项研究未接入论述，仍选 list。"
    "观察范围内不能判定时选 unsure，尤其不要把长段的一部分当作全部研究。"
    "若只讨论一篇论文的多个步骤、多个算例或摘要概述本文范围，不按逐篇罗列处理。\n"
    "voice（叙述语气）。标出把结果改写成给读者布置的检查步骤、课堂问答或口头引导的句子。"
    "明确的模型适用条件、方法自身的必要步骤、术语定义不属于对读者发号施令。\n"
    "ending（收尾）。尝试删去末句。若只重复前文含义、换个说法强调重要、泛泛要求谨慎、转而评价写作本身，选 empty。"
    "相邻句表达相同限制、末句只是再说一遍有偏差或有意义，仍属于重复，不因前文有数值而放行。"
    "给出新机理、数据、适用范围、不可比的具体理由或可检验推论的末句须保留。不因其位于段尾而报错。\n"
    "diction（逐句读通）。对每句先找主语、谓语和宾语，检查动作是否适合这个对象。再看比较双方是否同类、"
    "倍数和归一化的对象是否明确、连续条件是否重复限定、是否用多个嵌套从句代替了简单的中文陈述。"
    "留意不自然的直译、长定语套叠和同句中含混的先后或因果关系。能更简短不等于搭配错误。"
    "equation_after 为真表示本段紧接独立公式。定义符号、说明积分范围或引出公式是正常功能。"
    "只有数量、指代或语法确有问题才标。估算句应核对估算者、参照量和工况，不能仅因存在近似量判为生硬。"
    "有明确参照量的实测值、数字和必要的专业术语不因字数或生僻而判错。\n"
    "每个 answers 键只选对应的一个允许值。clear 表示此问题未出现，unsure 为语境不足。"
    "voice、diction 选明确有问题的句子编号，如 s2。两句各有问题可选 s2+s4。"
    "禁止改稿、补充事实、输出理由、分数或推测作者身份。"
)
CHINESE = re.compile(r'[\u3400-\u9fff]')
STOP = re.compile(r'[。！？!?]+[”’」』）)]*|\.(?=\s+[A-Z]|\s*$)')
_AUTHOR = re.compile(
    r"^(?:(?:在\s*)?(?:19|20)\d{2}\s*年(?:发表的研究中)?[，,]\s*)?"
    r"(?:[A-ZÀ-Þ][\w’'‐–-]*(?:\s+[A-ZÀ-Þ][\w’'‐–-]*){0,2}|[\u3400-\u9fff]{2,4})\s*等(?:人)?"
    r"(?=在|研究|从|对|用|提出|给出|建立|以|结合|采用|讨论|比较|分析|测量|验证|通过|将|把|考察|开展|设计|发现|利用|进一步|的|指出|构建|则|同时)")
_TEACH = re.compile(
    r"(?:(?:设计者|读者|我们)(?:还|就|先|可以|也|应当|需要|应该|必须|要|得|才能|不妨|不难|须){1,3}"
    r"|(?:这(?:个|一)?(?:差别|差异|结果|现象|例子|算例))?(?:提示|提醒|告诉)(?:设计者|读者|我们)"
    r"|(?:选择|使用|选用)(?:这些|某种)?(?:算法|方法)前[，,]应先|更可靠的做法是"
    r"|(?:由此|这样)(?:就)?可以区分|(?:打个比方|举个例子|不妨先|先来看看|换个角度看|试想一下|想象一下)"
    r"|(?:问题就变成了|我们先来|下面我们|接下来我们|这就引出了|在这里我们|先看一个例子))")
_CODA = re.compile(
    r"^(?:只有把.{1,32}(?:说清|讲清|弄清)|(?:归根结底|总的来看|显而易见|毫无疑问|从这个意义上说)[，,]"
    r"|(?:评价|比较|选择)这些.{1,15}[，,]关键在于|(?:这也|这就)?(?:再次|充分|进一步)?(?:说明|表明|凸显)(?:了)?"
    r".{1,32}(?:的重要性|不可忽视|至关重要)|(?:这|上述|这些|该).{1,18}(?:提供了|为).{1,32}(?:借鉴|启示|参考|支撑|基础)"
    r"|(?:今后|未来|后续)(?:仍|还)?(?:需|应|有待)(?:要)?进一步(?:研究|探索|发展|完善)[。！]?$)")
_DENSE = re.compile(
    r"(?:进行(?:了|着)?(?:进一步的)?(?:研究的开展|分析的研究|实验的验证|设计的优化|预测的实现|优化的求解)"
    r"|(?:在|从)(?:这一|这一个|这样一个|某种)(?:层面|维度|角度|意义)上(?:来看|而言|来说)"
    r"|对于[^，。！？]{2,26}而言[，,](?:其|该)[^，。！？]{0,10}的(?:进行|实现)"
    r"|(?:以|通过)[^，。！？]{2,24}的方式(?:来|去)实现|实现了对[^，。！？]{2,28}的(?:有效|进一步|显著)?(?:提升|改善|优化|表征|预测|调控)"
    r"|(?:围绕|针对)[^，。！？]{2,16}(?:这一|这样一个)(?:问题|目标|需求|难题)(?:开展|进行))")
_COMPARE = re.compile(r"相较|与.{1,16}相比|区别在|不同之处|差异(?:在于|源于|来自)|两者|二者|相比之下|前者|后者|相同(?:载荷|条件|约束)|同一(?:工况|载荷|模型|基准)|分别为|则(?:将|用|考虑|通过)|在此基础上|相反|然而|相比|高于|低于|不同的是")

# Candidate patterns are deliberately independent of topic, author, dates
# and results. They nominate a sentence for a vote, never force a rewrite.
_TUTORIAL = re.compile(
    r"^(?:如果|假如|若是|当).{3,38}?[，,](?:(?:我们|读者|设计者)?(?:就要|就得|还得|别忘了|不妨|建议先)|"
    r"(?:最直接|最简单|更好|更直观)的(?:办法|检查|做法|方式))"
    r"|^对(?:于)?(?:前|后|第[一二三四])(?:一|二)?种(?:方法|做法|思路|情况)[，,](?:还要|应|要|不妨|建议)"
    r"|^对(?:于)?(?:这|那)(?:类|些|样的|种)(?:结果|情况|问题|方法)[，,]先.{2,32}?[，,]再"
    r"|^(?:直接|简单)?(?:照抄|照搬|照用).{1,18}?(?:不妥|不稳妥|不可靠|不合适)"
    r"|^(?:只要|仅靠|只看|仅看).{2,24}?(?:就会漏掉|很容易忽略|还不知道)")
_CLUMSY = re.compile(
    r"^(?:这样|如此|这么)(?:处理|考虑|做|安排|理解)(?:是有|有|具有).{0,12}(?:原因|理由|道理|必要性)[。！]$"
    r"|(?:说明|回答|解释|阐明).{1,18}(?:怎么|如何|怎样).{1,16}(?:哪里|什么位置|多少|哪一种|怎样)"
    r"|(?:将|把).{2,30}(?:分给|交给|交由).{0,16}(?:问题|目标|指标|准则)[，。]"
    r"|(?:路径|过程|历史|误差|机制|条件)(?:也|还|就)?(?:会|将|可以)?(?:进入|走进|跑进)(?:算法|方法|流程)[。！]$"
    r"|(?:只|仅)(?:评价|比较|采用|考虑).{2,22}(?:与|和)(?:累计|累加|积分|求和).{1,24}[，,]"
    r"|(?:百分比|增幅|降幅|比值)的(?:分母|分子)(?:也|都|还)?(?:包含|涵盖)"
    r"|(?:耗费|耗用|消耗).{3,18}(?:时间|代价|费用)的\s*[\d.]+.{0,16}倍"
    r"|(?:高于|低于|少于|大于|小于)对.{2,26}(?:进行|实施).{2,18}(?:所得|得到|产生)的"
    r"|(?:偏离|远离|超出).{1,15}的(?:迭代|计算|求解)(?:可能|有时|往往|会|常常){0,2}(?:停留|卡|停)在")
_HOLLOW = re.compile(
    r"^(?:因此|可见|由此可见|总之|综上)[，,].{1,45}(?:同样|也很|尤为|都很|十分|至关)重要[。！]$"
    r"|(?:差值|差距|区别|不同).{0,10}(?:揭示|体现|说明|反映).{0,26}(?:差异|偏差|差别|区别)[。！]$")
# Stacking chronology and two causal links can make their scope ambiguous.
# Only nominate the sentence: even this pattern can be scientifically necessary.
SEQUENCE = re.compile(
    r'先.{1,45}?[，,].{1,38}?(?:时才|后才|随后|继而).{0,12}?'
    r'(?:因|由于|受).{1,26}?(?:而|导致|使).{1,26}?[，,].{0,18}?(?:因而|因此|从而|故|由此)')
_CONDITION = re.compile(
    r"^(?:在|对|对于|当|针对|在给定|若|考虑)([^，,。！？]{4,36})[，,]"
    r"(?:在|对|当|若|考虑|给定|相同)([^，,。！？]{4,36})(?:条件下|情况下|时|下|内)[，,]")
_CONTRAST = re.compile(r"相比|相较|反之|分别|不同|另一|而|相反|对照|相对于|但|前者|后者|并非|不再|除外|变化")
_SURVEY = re.compile(r'(?:本(?:文|综述)|文章|本节).{0,60}?(?:评述|回顾|梳理|综述|概述|总结|整理)')
_MORE = re.compile(r'另(?:有|外)?(?:一?[项组篇个]|的)?(?:学者|团队|文献|研究|论文|工作|作者)|其他(?:团队|研究|文献|工作)|'
                   r'两(?:篇|项|组)(?:文献|工作|研究|论文|学者)|不同(?:团队|作者|学者|研究者)|'
                   r'有(?:工作|研究|学者).{0,30}(?:也有|另有)|多(?:项研究|篇文献)')
_NAMED = re.compile(r'(?:[A-ZÀ-Þ][\w’\x27‐–-]*\s*(?:等|et al\.|和\s*[A-ZÀ-Þ][\w’\x27‐–-]*)|'
                    r'[\u3400-\u9fff]{1,4}等(?:人|(?=研究|采用|用|基于|给出|利用|比较|测得|发现|提出|分析|认为|观察|指出|报告)))')
_RECAP = re.compile(r'^(?:只|仅|单)(?:从|看|凭|观察|见|知道|依据|考虑).{1,40}[，,](?:仍|还|也)?'
                    r'(?:难以|不易|不能|无法)(?:判断|得知|说明|确定|知道|衡量|看出|估计)')
_BASIS = re.compile(r'(?:百分(?:数|比)|相对变化|增幅|降幅|增长率|降低率|变化率|比值).{0,22}'
                    r'(?:分母|分子|归一化基准|基准值|比较基准)')


def may_list(text,source_count):
    """A single known source does not establish a list of papers. Reviews
    can still discuss several studies through a single cited survey."""
    if source_count>1:return True
    if not source_count and not _SURVEY.search(text):return True  # Unknown in unannotated plain text.
    return bool(_MORE.search(text) or len(set(_NAMED.findall(text)))>=2)


def echoes_prior(sentence,previous):
    if not previous or not _RECAP.search(sentence):return False
    # Only ask about a possible restatement when the preceding sentence
    # already discusses the quantity or limitation in question.
    terms=('范围','偏差','误差','幅度','关系','基准','变化量','大小','程度','差异','高低','优劣','边界','影响')
    return any(t in previous and t in sentence for t in terms)


def diagnostic_prompt(rule,sentence):
    if rule=='calque' and _BASIS.search(sentence):
        return ('区分归一化一个物理量时所用的除数与计算相对变化率时使用的比较基准。'
                '原句是否把两者的计算层级混为一谈，或两种分母的指代含混？'
                '仅核对表述，有明确公式或明确指代时保留，不推断数值错误。')
    if rule=='coda':
        return ('只比末句和前面已有的信息。末句若只是重述两数有差别、再次提醒要检查偏差或笼统强调重要，选 wordy。'
                '提供新的机理、明确的限制条件、测量对象或推论时才选 precise。上下文不足选 unsure。')
    if rule=='catalogue':
        return ('判断段落是否把多个研究结果放在一起却未建立联系。分别找各研究的对象、指标和条件。'
                '若只是用过渡词切换到另一项研究，或研究之间的关系需要读者自行推测，选 compare。'
                '有实质承接、共同支撑同一命题或明确解释为何不能比较的并列选 distinct。')
    return None


def repeated_condition(text):
    """Adjacent modifiers can repeat a constraint. Repeated technical terms
    in two independent clauses, especially comparisons, are not this case.
    """
    m=_CONDITION.match(text)
    if not m or _CONTRAST.search(m[0]):return False
    a,b=m.groups()
    # Require a common multi-character suffix, not merely '条件/情况'.
    a=re.sub(r'(?:条件下|情况下|时|下|内)$','',a)
    b=re.sub(r'(?:条件|情况)$','',b)
    return (len(a)>=4 and len(b)>=4 and a[-4:]==b[-4:]
            and CHINESE.search(a[-4:]) is not None and a[-4:] not in {'相同条件','给定条件','边界条件'})


def sentence_spans(text):
    begin=0
    for end in [m.end() for m in STOP.finditer(text)]+[len(text)]:
        if text[begin:end].strip():
            yield begin,end
        begin=end


def location(p,a,b):
    return dict(section=p.section,paragraph=p.number,start=a,end=b,quote=p.text[a:b])


def text_digest(paragraphs):
    return digest([(p.section,p.number,p.text,p.binding,p.citation_ends,p.sources,p.equation_after) for p in paragraphs])


def lexical_hints(paragraphs,allow):
    """Deterministic hints. They are never evidence of authorship or grounds to delete an observation."""
    recent=[]
    for p in paragraphs:
        if not CHINESE.search(p.text):
            recent=[]
            continue
        sentences=list(sentence_spans(p.text))
        if not sentences:continue
        names=[]
        for i,(a,b) in enumerate(sentences):
            label=p.text[a:b].strip()
            if _AUTHOR.match(label):names.append(location(p,a,b))
            for key,patterns in (('instructional',(_TEACH,_TUTORIAL)),('calque',(_DENSE,_CLUMSY)),('coda',(_CODA,_HOLLOW))):
                if key=='coda' and i+1<len(sentences):continue
                hit=next((m for rule in patterns if (m:=rule.search(label))),None)
                if key=='instructional' and re.search(r'(?:读者|设计者)可以[^，。]{1,10}的(?:变量|参数|自由度|几何|设计|范围)',label):
                    continue
                recap=key=='coda' and i>0 and echoes_prior(label,p.text[slice(*sentences[i-1])])
                if label not in allow and ((hit and hit[0] not in allow) or recap or (key=='calque' and repeated_condition(label))):
                    yield dict(rule=key,spans=[location(p,a,b)])
        if len(names)>=2 and not _COMPARE.search(p.text):
            if not all(v['quote'].strip() in allow for v in names):
                yield dict(rule='catalogue',spans=names[:4])
        elif len(set(p.sources))>=3 and len(sentences)>=4 and p.text.strip() not in allow:
            # Several studies may be paraphrased without explicit author
            # names. A comparison applying to one pair might not cover all.
            yield dict(rule='catalogue',spans=[location(p,0,len(p.text))])
        if not _AUTHOR.match(p.text.strip()) or _COMPARE.search(p.text):
            recent=[]
        else:
            if recent and recent[-1]['section']!=p.section:recent=[]
            recent.append(location(p,*sentences[0]))
            if len(recent)==3:
                if not all(v['quote'].strip() in allow for v in recent):
                    yield dict(rule='catalogue',spans=list(recent))
                recent=[]


def slices(p):
    """Keep every character of long prose inside a bounded review request."""
    pieces=[];size=0
    for a,b in sentence_spans(p.text):
        for start in range(a,b,1400):
            end=min(start+1400,b)
            if pieces and (len(pieces)>=8 or size+end-start>1500):
                yield pieces
                pieces=[];size=0
            pieces.append((start,end));size+=end-start
    if pieces:yield pieces


def choices(axis,n,last,source_count=0,allow_list=True,citations=()):
    ids=['clear','unsure']
    if axis=='organization':
        if source_count>1:
            cuts={int(c[1:]) for c in citations[:-1]}
            return ['unsure','list',*(f'link_s{i+1}' for i in range(n) if not cuts),
                    *(f'link_s{i+1}_s{j+1}' for i in range(n) for j in range(i+1,n)
                      if not cuts or any(i+1<=c<j+1 for c in cuts))]
        if allow_list:ids.append('list')
        elif source_count==1:ids.extend(f'case_s{i+1}' for i in range(n))
    elif axis=='ending':
        if last:ids.append('empty')
    else:
        ids.extend('s'+str(i+1) for i in range(n))
        ids.extend(f's{i+1}+s{j+1}' for i in range(n) for j in range(i+1,n))
    return ids


def make_review(paragraphs,system,style=''):
    """Bounded questions are separate from the pattern-matching queue."""
    chunks=[];blocks=[];covered=set()
    def flush():
        if not blocks:return
        props={}
        for b in blocks:
            for key,ids in b['answers'].items():
                props[key]={'type':'string','enum':ids}
        schema={'type':'object','properties':props,'required':list(props),'additionalProperties':False}
        contexts={'genre':'review','cases':list(blocks),'instructions':GOAL,'author_style':style}
        chunks.append({'messages':[{'role':'system','content':system},{'role':'user','content':json.dumps(contexts,ensure_ascii=False)}],
                       'response_schema':schema,'paragraph_review':True})
        blocks.clear()

    index=[];prior=None
    for idx,p in enumerate(paragraphs):
        if not CHINESE.search(p.text):
            prior=None;continue
        groups=list(slices(p))
        for seg,spans in enumerate(groups):
            tag=f'P{len(index)+1:04d}'
            key=(p.section,p.number);covered.add(key)
            index.append({'id':tag,'section':p.section,'paragraph':p.number,'spans':spans})
            context=prior.text[-140:] if prior and prior.section==p.section else ''
            nxt=paragraphs[idx+1] if idx+1<len(paragraphs) else None
            following=nxt.text[:110] if nxt and nxt.section==p.section else ''
            count=len(set(p.sources))
            multiple=may_list(p.text,count)
            citations=[f's{i+1}' for i,(a,b) in enumerate(spans) if any(a<at<=b for at in p.citation_ends)]
            answers={tag+'_'+axis:choices(axis,len(spans),seg==len(groups)-1,count,multiple,citations) for axis in AXES}
            # Keep constrained output comfortably inside the provider's enum budget.
            used=sum(len(v) for block in blocks for v in block['answers'].values())
            if used+sum(map(len,answers.values()))>440:flush()
            blocks.append(dict(id=tag,section=p.section,paragraph=p.number,source_count=count,
                          organization_task='attribution' if count==1 and not multiple else 'relation',
                          equation_after=p.equation_after and seg==len(groups)-1,
                          citations=citations,
                          previous=context if not seg else p.text[max(0,spans[0][0]-140):spans[0][0]],
                          following=following if seg==len(groups)-1 else p.text[spans[-1][1]:spans[-1][1]+110],
                          sentences={f's{i+1}':p.text[start:end] for i,(start,end) in enumerate(spans)},
                          answers=answers))
            # Local identity for detecting changes of opinion, not for reusing
            # any reply. Renumbering a paragraph is not a change of content.
            index[-1]['context_key']=digest([p.text,p.binding,p.sources,p.citation_ends,p.equation_after,spans,
                                              blocks[-1]['previous'],blocks[-1]['following']])
            if len(blocks)>=6:flush()
        prior=p
    flush()
    return {'version':VERSION,'paragraphs':len(covered),'segments':index,
            'text_digest':text_digest(paragraphs)},chunks


def assess(packet,votes,paragraphs,allow=()):
    """Reconstruct trusted locations and labels. Never render free-form reviewer responses."""
    info=packet.get('style')
    if not info or not info.get('segments'):return None
    if info['text_digest']!=text_digest(paragraphs):
        raise ValueError('LANGUAGE_REVISION_CHANGED')
    by_pos={(p.section,p.number):p for p in paragraphs}
    checked=set();uncertain=set();issues=[];tally=Counter()
    for seg in info['segments']:
        key=seg['section'],seg['paragraph'];p=by_pos[key]
        checked.add(key)
        for axis,(name,label,reason) in AXES.items():
            ident=seg['id']+'_'+axis
            decision=votes[ident]
            if decision=='clear' or (axis=='organization' and decision.startswith('link_s')):continue
            if decision=='unsure':
                uncertain.add(key)
                continue
            attribution=axis=='organization' and decision.startswith('case_s')
            if attribution:
                label='同一项研究中，不同工况或数值的归属需核对'
                reason='指明各结果分别对应的试样、载荷或比较基准。'
            picks=decision.removeprefix('case_').split('+')
            for pick in picks:
                a,b=seg['spans'][0][0],seg['spans'][-1][-1]
                if pick=='empty':a,b=seg['spans'][-1]
                elif pick!='list':a,b=seg['spans'][int(pick[1:])-1]
                if p.text[a:b].strip() in allow:continue
                tally[axis]+=1
                issues.append({'id':ident if len(picks)==1 else ident+'_'+pick,'rule':'style_'+axis,
                               'label':label,'hard':False,'spans':[location(p,a,b)],'decision':pick,
                               'reason':reason,'paragraph_edit':axis=='organization' and not attribution,
                               'review_only':attribution,'origin':'paragraph_review'})
    if len(checked)!=info['paragraphs']:raise ValueError('LANGUAGE_COVERAGE_INCOMPLETE')
    return dict(version=info['version'],paragraphs=info['paragraphs'],checked=len(checked),segments=len(info['segments']),
                text_digest=info['text_digest'],dimensions=list(AXES),issues=issues,counts=dict(tally),
                uncertain=len(uncertain),uncertain_positions=[list(v) for v in sorted(uncertain)],
                decisions={key:value for key,value in votes.items() if key.startswith('P')})
