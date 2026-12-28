"""Shared, versioned language review and local, reversible editing for both writers."""
from __future__ import annotations
from copy import deepcopy
import json
import re
from typing import Literal

from jsonschema import Draft202012Validator
from pydantic import BaseModel, ConfigDict, Field, field_validator
from litgraph.store import dumps, now
from review_writing.store import digest
from .language_audit import Paragraph, SYSTEM, UNCLEAR, prepare, evaluate, pending, vote_inputs, statement_citations
from .writing_guard import check_change, integrity, require_complete

KINDS={'review':'dualrag_review','proposal':'reader_grant_proposals'}
ACTIONS={'process','vague','mechanical','restated','unclear','wordy','avoid'}
STAGES={
    'language_vote':SYSTEM,
    'language_edit':('只修改目标文字中的指定问题。逐句模式或申报书只改一句，禁止拆句。保持信息完整，保留数值、'
        '顺序、单位、所有缩写和专业术语、否定关系及因果、证据范围。句末用标点。不得添加引用、结果或新概念。'
        '以研究对象作主语，保留摘要、讨论部分、转述、模拟与实测等来源限定。摘录没提到的内容不能扩大为整篇研究均未提到。'
        '如需改变原意或无法安全处理，原样返回。只返回 text。'),
    'language_verify':('独立对照修改前后的科学含义和所引原文，逐项核查数值、量纲、否定、前提、适用范围、因果及文献与团队材料角色。'
        '只有结论含义不变、引用支持且无新问题时选 accept。有事实变化选 drift，依据不充分选 unsure。只选 verdict。'),
}
STYLES={
    'review':'采用中文学术综述体。用研究问题组织段落，比较理论假设、求解方法与验证结果。具体的误差或适用条件可以直接收尾。避免教材口吻、逐篇报账、泛化的提醒和翻译腔。',
    'science':'围绕科学问题和可证伪的假设展开，说明现有方法受限的物理原因。准确区分计划和已证实的结论。',
    'engineering':'明确工程场景、工况、指标基准、测量方法与验收条件。区分目标值、试验值和预测值。',
    'general':'优先遵循本次指南和模板，写清每项任务、实现手段与验证办法。',
    'english':'Use precise academic English. Distinguish observations, assumptions and plans; avoid unsupported superlatives.'
}


class Rules(BaseModel):
    model_config=ConfigDict(extra='forbid')
    strictness:Literal['light','standard','strict']='standard'
    mode:Literal['auto','suggest','report']='auto'
    allow:list[str]=Field(default_factory=list,max_length=300)
    restricted:list[str]=Field(default_factory=list,max_length=200)
    terms:list[str]=Field(default_factory=lambda:['屈服应力','屈服强度','比吸能','平台应力','相对密度'],max_length=500)
    styles:dict[str,str]=Field(default_factory=lambda:dict(STYLES))
    external:bool=True
    @field_validator('allow','restricted','terms')
    @classmethod
    def clean(cls,values):
        if any(not t.strip() or len(t)>100 or '\n' in t for t in values):raise ValueError('词条须在 1 到 100 字以内')
        return list(dict.fromkeys(t.strip() for t in values))
    @field_validator('styles')
    @classmethod
    def styles_only(cls,value):
        if set(value)-STYLES.keys() or any(len(t)>1800 for t in value.values()):raise ValueError('文体规范无效或过长')
        return {**STYLES,**value}


def policy(service):
    try:return service.lab.store.get('reader_language_rules','current')
    except KeyError:return {'id':'current','revision':0,'rules':Rules().model_dump()}


def save_policy(service, revision, rules):
    data=Rules.model_validate(rules).model_dump()
    with service.lock,service.lab.store.tx() as db:
        db.execute('BEGIN IMMEDIATE')
        row=db.execute("SELECT data FROM records WHERE kind='reader_language_rules' AND id='current'").fetchone()
        if (json.loads(row[0])['revision'] if row else 0)!=revision:
            raise ValueError('语言规则已被其他窗口修改，请保留草稿并重新加载')
        value={'id':'current','revision':revision+1,'rules':data,'updated_at':now()}
        db.execute("INSERT OR REPLACE INTO records VALUES('reader_language_rules','current',?)",(dumps(value),))
    return value


def genre(s):
    if s.get('language')=='en':return 'english'
    if isinstance(s.get('drafts'),list):return 'review'
    return s.get('grant_type','science')


def instructions(profile,flow,s):
    prefs=policy(flow.service)
    profile['language_policy']=prefs
    prompts=profile['writing_prompts']
    prompts.update(STAGES)
    if genre(s)=='review':
        advice=('\n按中文期刊综述组织论证。标题概括研究对象和限定条件，不用问句、小讲堂式标题。'
                '先找各文献共同回答的问题，再决定哪些材料放在同一段。研究之间没有依据可作比较时，明确各自边界，不能硬凑对比。'
                '沿革保留有根据的关键年份，用方法的变化解释前后联系。不要每段都以“某年某某等”起句。'
                '论文作出的判断、数据直接显示的差异与综述作者的推论须能分辨。禁止把论文结论改成“读者、设计者应当怎样做”的教程。'
                '避免结尾堆砌“这提示我们”“由此可见”“只有这样才能”。写完有信息的最后一句就停。'
                '把连串抽象名词改为常见的中文动宾搭配，术语用法前后一致。')
        if re.search('力学|超材料|拓扑优化|承载|本构|应变|弹塑性',s.get('question','')):
            advice+=('采用中文力学期刊习惯。按物理量、模型假设和边界条件分述，区分单胞等效量与构件响应、'
                     '数值预测与试验测量。只在原文允许的精度和比较基准内解释差异。')
        for key in ('dr_outline','dr_plan','dr_coherence','dr_write'):
            if key in prompts and advice not in prompts[key]:prompts[key]+=advice
        prompts['language_edit']+=(' 按前后文修正命中的语病。保留文献归属、实验与计算的区别。'
            '不要在改写时添加读者指令、段尾评价或新的推论。不能保持原意则保留原句。')
    if genre(s)=='review' and 'dr_write' in prompts:
        prompts['dr_write']+=('\n每段回答一个可核验的问题。先说具体对象和判断，再说明依据与限制。'
            '比较算法时说明设计变量、约束和判断优劣的指标。写技术沿革时区分首创、复现和应用，'
            '有直接依据时才交代谁在何年解决了什么问题。资料不足时不可把最早检出年份当作首创。'
            '数值按原文精度和单位给出，表格缺列标题或工况时不要猜测，不补算原文未报告的百分比。'
            '区分没有列出试验与没有进行试验。不要把多项研究的数字连成一个范围。'
            '避免每段都写“另一项研究”“仍需进一步”。写清研究者或研究对象，避免堆砌姓名年份。'
            '保留来源归属与限定语。不写所给材料、当前证据、赋能、范式跃迁、意义重大等过程口吻或套话。'
            '用常见学术中文。同一术语使用一致译名，过长的人名组合用公认外文写法。首次说明缩写。检查重复字、残句和标点。')
    for key in ('dr_outline','dr_write','grant_map','grant_section'):
        if key in prompts:
            prompts[key]+='\n文体规范（仅约束措辞，不改变来源和审核要求）\n'+prefs['rules']['styles'][genre(s)]
    profile['hash']=digest([profile['hash'],prompts,prefs])


def object_schema(props):
    return {'type':'object','properties':props,'required':list(props),'additionalProperties':False}


def schema(stage,data):
    if stage=='language_vote':return data['schema']
    if stage=='language_edit':return object_schema({'text':{'type':'string','minLength':1}})
    return object_schema({'verdict':{'type':'string','enum':['accept','drift','unsure']}})


def validate(t,result):
    if not Draft202012Validator(schema(t['stage'],t['inputs'])).is_valid(result):
        raise ValueError("LANGUAGE_CONTRACT: 含越权字段、漏项或无效选项，请只返回列出的选项")
    return result


def is_review(flow):
    return flow.kind=='dualrag_review'


def sections(flow,s):
    if is_review(flow):return [flow.data(k) for k in s.get('drafts',[])]
    return [s.get('drafts',{}).get(f['key'],{'paragraphs':[]}) for f in s['sections']]


def evidence(flow,s):
    if is_review(flow):
        return {eid:r for p in flow.data(s["pool"]).values() for eid,r in p['records'].items()}
    trace=flow.service.evidence_trace.get(s['trace_id'])
    return trace['evidence']


def units(flow,s):
    docs=sections(flow,s)
    records=evidence(flow,s)
    owners={eid:row['paper_id'] for eid,row in records.items()} if is_review(flow) else {}
    result=[]
    for i,c in enumerate(docs,1):
        for j,p in enumerate(c['paragraphs'],1):
            parts=[p] if isinstance(p,dict) else p
            sources=tuple(sorted({records[eid]['paper_id'] for part in parts for eid in part['refs'] if eid in records}))
            ends=statement_citations(p,owners) if is_review(flow) and isinstance(p,dict) and len(sources)>1 else ()
            formula=is_review(flow) and isinstance(p,dict) and p.get('equation_after') is True
            result.append(Paragraph(i,j,''.join(x['text'] for x in parts),sources,digest(p),ends,formula))
    return result


def inspect(flow,s):
    rules=s['profile_snapshot'].get('language_policy') or policy(flow.service)
    paragraphs=units(flow,s) if s.get('drafts') else []
    packet=prepare(paragraphs,'review' if is_review(flow) else 'proposal',rules['rules'],
                   full_review=is_review(flow) and s.get('language')!='en')
    packet['revision']=digest([packet['revision'],s['id'],rules['revision']])
    return packet


def start(flow,s,after='finish'):
    if not s.get('workflow_version',1)>=2:
        return flow.commit(s,phase=after)
    packet=inspect(flow,s)
    mode=(s.get('recheck_mode') or 'report') if after=='reaudit_done' else (
        'report' if s.get('manual_check') else (s['profile_snapshot'].get('language_policy') or policy(flow.service))['rules']['mode'])
    work={'packet':packet,'answers':[],'after':after,'state':'vote','changes':[],'mode':mode}
    return flow.commit(s,phase='language',language_work=work,execution_status='queued')


def report_state(flow,s,packet=None):
    """Never attach a previous draft's votes to new text, even at the same paragraph number."""
    audit=s.get('language_audit') or {}
    packet=packet or inspect(flow,s)
    current=bool(audit and packet['revision']==audit.get('final_revision')
                 and (not audit.get('drafts_digest') or audit['drafts_digest']==digest(s['drafts'])))
    info=audit.get('style') if current else None
    expected=(packet.get('style') or {}).get('paragraphs',0)
    complete=bool(info and info.get('checked')==expected and expected
                  and info.get('text_digest')==packet['style'].get('text_digest')
                  and (packet['style'].get('version',0)<4 or
                       (info.get('diagnostics') is not None and info.get('clause_review') is not None))
                  and (packet['style'].get('version',0)<5 or info.get('rulings') is not None))
    issues=audit.get('remaining',[]) if current else packet['findings']
    return dict(matched=current,total=expected,reviewed=info['checked'] if complete else 0,
                held=sum(bool(x.get('hold')) for x in issues),
                ruled=info.get('rulings',{}).get('applied',0) if complete else 0,
                complete=complete,pending=len(issues),uncertain=info['uncertain'] if complete else 0,
                mode=audit.get('mode') if current else None,
                status='stale' if audit and not current else 'unreviewed' if not current else
                       'partial' if expected and not complete else 'attention' if issues or (info and info['uncertain']) else 'reviewed')


def location(flow,s,span):
    i,j=span['section']-1,span['paragraph']-1
    chapter=flow.data(s['drafts'][i]) if is_review(flow) else s['drafts'][s['sections'][i]['key']]
    p=chapter['paragraphs'][j]
    if isinstance(p,dict):
        if not p.get('statements'):return (i,j,0),p
        p=p['statements']
    start=0
    for k,st in enumerate(p):
        end=start+len(st['text'])
        if start<=span['start']<end:return (i,j,k),st
        start=end
    raise ValueError('段落位置已失效')


def replace_unit(flow,s,pos,text,refs=None):
    i,j,k=pos
    drafts=deepcopy(s['drafts'])
    if is_review(flow):
        ch=flow.data(drafts[i])
        paragraph=ch['paragraphs'][j]
        if k==-1:
            if refs is None:raise ValueError('整段修订需要明确原文依据')
            paragraph.pop('statements',None)
        target=paragraph['statements'][k] if paragraph.get('statements') else paragraph
    else:
        key=s['sections'][i]['key']
        target=drafts[key]['paragraphs'][j][k]
    target['text']=text
    if refs is not None:target['refs']=list(dict.fromkeys(refs))
    if is_review(flow):
        if paragraph.get('statements'):
            parts=paragraph['statements']
            paragraph['text']=''.join(r['text'] for r in parts)
            require_complete(paragraph['text'])
            if refs is None:
                from .dualrag.claim_audit import high_risk
                target.update(high_risk=high_risk(text),language_verified=True)
            else:
                # A user's source change invalidates the whole paragraph binding.
                # Preserve candidates for any still-unresolved sentences.
                kept=paragraph['refs'] if any(not r['refs'] for r in parts) else []
                paragraph['refs']=list(dict.fromkeys([*kept,*(r for st in parts for r in st['refs'])]))
                paragraph.pop('statements')
        drafts[i]=flow.artifact(ch)
    return drafts


def original_sources(flow,s,refs):
    records=evidence(flow,s)
    cited=[records[e] for e in refs if e in records]
    if cited:flow.service.evidence_trace.sources.verify(cited)
    result=[{'role':'literature','page':r['page'],'text':r['source_exact_span'],'conditions':r.get('conditions',[])} for r in cited]
    if not is_review(flow):
        result.extend({k:m[k] for k in ('role','text','location')} for m in flow.inputs(s)[1]
                      if m['id'] in refs and m['role']!='example')
    if len(result)!=len(set(refs)):raise ValueError('存在未绑定的原始依据')
    return result


def length_ok(flow,s,pos,before,after):
    delta=len(re.sub(r'\s','',after))-len(re.sub(r'\s','',before))
    if is_review(flow):
        from .dualrag.flow import prose_length
        length=sum(prose_length(c['paragraphs']) for c in sections(flow,s))
        return min(length,s['min_chars'])<=length+delta<=max(length,s['max_chars'])
    sec=s['sections'][pos[0]]
    length=sum(len(st['text'].strip()) for p in s['drafts'][sec['key']]['paragraphs'] for st in p)
    total=length+len(after.strip())-len(before.strip())
    return min(length,sec.get('min_chars') or 0)<=total<=max(length,sec.get('max_chars') or total)


def advance(flow,s):
    work=deepcopy(s['language_work'])
    packet=work['packet']
    prefs=s['profile_snapshot'].get('language_policy') or policy(flow.service)
    rules=prefs['rules']
    mode=work.get('mode') or ('report' if s.get('manual_check') or work['after']=='reaudit_done' else rules['mode'])
    def save(**kwargs):
        return flow.commit(s,language_work=work,execution_status='queued',**kwargs)
    if work['state']=='vote':
        n=len(work['answers'])
        if n<len(packet['batches']):
            result=flow.generate(s,'language_vote',vote_inputs(packet,n,genre(s)))
            work['answers'].append(result)
            return save()
        if packet['revision']!=inspect(flow,s)['revision']:raise ValueError('LANGUAGE_REVISION_CHANGED')
        documents=units(flow,s)
        flags,style=evaluate(packet,work['answers'],documents,rules['allow'])
        if style:
            from . import review_diagnostics
            tails=review_diagnostics.plan(packet,documents,flags,style)
            if work.get('followup_revision',tails['revision'])!=tails['revision']:
                raise ValueError('LANGUAGE_REVISION_CHANGED')
            work['followup_revision']=tails['revision']
            work['diagnostic_batches']=tails['diagnostic_batches']
            work['ruling_batches']=tails['ruling_batches']
            extra=work.setdefault('tail_answers',[])
            work['tail_batches']=len(tails['batches'])
            if len(extra)<work['tail_batches']:
                data=vote_inputs(tails,len(extra),genre(s))
                extra.append(flow.generate(s,'language_vote',data))
                return save()
            review_diagnostics.attach(tails,extra,packet,documents,flags,style,rules['allow'])
            previous=(s.get('language_audit') or {}).get('style')
            review_diagnostics.check_stability(packet,documents,flags,style,previous)
        work.update(flags=flags,style=style)
        text_by_position={(p.section,p.number):p.text for p in documents}
        # A paragraph suggestion may need to move an attribution across sentences.
        # Never apply it through the sentence-edit shortcut. Acceptance is a new
        # evidence revision and must run the claim checker on the whole paragraph.
        structural=set()
        held={(v['section'],v['paragraph']) for f in flags if f.get('hold') for v in f['spans']}
        if style and s.get('claim_report') and mode!='report' and not work.get('rescan'):
            for issue in flags:
                if (issue.get('paragraph_edit') and issue.get('decision') in ('list','compare')
                        and not issue.get('hold') and not issue.get('ruling')):
                    structural.update((v['section'],v['paragraph']) for v in issue['spans']
                                      if (v['section'],v['paragraph']) not in held)
        chapters=sections(flow,s) if structural else None
        queue={}
        for f in flags:
            vote=f.get('decision')
            if not vote or mode=='report' or work.get('rescan') or f.get('hold') or f.get('ruling'):continue
            if f.get('paragraph_edit'):
                if vote not in ('list','compare'):continue
                for part in f['spans']:
                    i,j=part['section'],part['paragraph']
                    if (i,j) not in structural:continue
                    p=chapters[i-1]['paragraphs'][j-1]
                    if (not p.get('statements') or not p.get('refs') or len(p['text'])>3000 or
                            any(v.get('verdict')=='insufficient' for v in p['statements'])):continue
                    pos=i-1,j-1,-1
                    row=queue.setdefault(pos,{'pos':list(pos),'before':p['text'],'refs':p['refs'],'kind':'literature',
                                              'sentence':False,'paragraph':True,'issues':[]})
                    if not any(old['id']==f['id'] for old in row['issues']):
                        row['issues'].append({'id':f['id'],'quote':part['quote'],'reason':f['reason']})
                continue
            if vote not in ACTIONS and f.get('origin')!='paragraph_review':continue
            span=f['spans'][-1] if f['rule'] in ('frame','repeat','sentence_echo') else f['spans'][0]
            if (span['section'],span['paragraph']) in structural:continue
            pos,st=location(flow,s,span)
            if is_review(flow) and st.get('verdict')=='insufficient':continue
            if f.get('origin')=='paragraph_review' and span['quote'].strip()!=st['text'].strip():continue
            row=queue.setdefault(pos,{'pos':list(pos),'before':st['text'],'refs':st['refs'],'kind':st.get('kind','literature'),
                                      'sentence':not is_review(flow) or bool(st.get('verdict')),'issues':[]})
            if f.get('disputed') or f.get('review_only'):row['review_only']=True
            if (span['section'],span['paragraph']) in held:row['review_only']=True
            if style and any(v.get('author_only') and v['span']==span
                             for v in style.get('clause_review',{}).get('rows',[])):
                row['review_only']=True
            tail=f.get('clause')
            if tail and tail['decision'] in ('repeat','generic'):
                row['keep_prefix']=tail['span']['quote'][:tail['split']].strip()
            if style:
                passage=text_by_position[span['section'],span['paragraph']]
                row['context']=passage[max(0,span['start']-250):span['end']+220]
            row['issues'].append({'id':f['id'],'quote':span['quote'],'reason':f['reason']})
        work.update(queue=list(queue.values()),state='edit')
        return save()
    if not work['queue']:
        final=inspect(flow,s)
        if work.get('style') and packet['revision']!=final['revision']:
            if work.get('rescan') or not any(c['status']=='applied' for c in work['changes']):
                raise ValueError('LANGUAGE_REVISION_CHANGED')
            # One read-only final pass. No vote made on the previous text may
            # certify edited prose, and a reviewer cannot trigger an edit loop.
            work.pop('followup_revision',None)
            work.update(state='vote',rescan=True,first_revision=packet['revision'],tail_answers=[],tail_batches=0,diagnostic_batches=0,ruling_batches=0,
                        first_findings=work['flags'],packet=final,answers=[])
            return save()
        reviewed=work.get('flags',packet['findings'])
        current=pending(reviewed) if work.get('style') else final['findings']
        report={'revision':work.get('first_revision',packet['revision']),'final_revision':final['revision'],
                'rules_version':prefs['revision'],'mode':mode,'drafts_digest':digest(s['drafts']),
                'findings':work.get('first_findings',reviewed),'final_findings':reviewed,
                'changes':work['changes'],'remaining':current,'checked_at':now(),'style':work.get('style'),
                'rescanned':bool(work.get('rescan'))}
        changes={}
        if is_review(flow) and s.get('claim_report') and work['after']=='finish':
            bound=[st for c in sections(flow,s) for p in c['paragraphs'] for st in p.get('statements',[])]
            if len(bound)!=s['claim_report']['checked']:raise ValueError('CLAIM_BINDING_CHANGED')
            changes['claim_report']={**s['claim_report'],'body_hash':digest(s['drafts']),
                                     'high_risk':sum(st['high_risk'] for st in bound)}
        return flow.commit(s,phase=work['after'],language_audit=report,language_work=None,manual_check=False,execution_status='queued',**changes)
    item=work['queue'][0]
    def done(status,reason='',**kwargs):
        work['changes'].append({**item,'status':status,'reason':reason})
        work['queue'].pop(0);work['state']='edit'
        return save(**kwargs)
    if work['state']=='edit':
        item['attempt']=item.get('attempt',0)+1
        terms=[w for w in rules['terms'] if w in item['before']]
        change=flow.generate(s,'language_edit',{'genre':genre(s),'before':item['before'],'issues':item['issues'],
                            'context_read_only':item.get('context',''),'author_style':rules['styles'].get(genre(s),''),
                            'verbatim_sentence_prefix':item.get('keep_prefix',''),
                            'clause_guidance':'若提供了原句前缀，请原样保留。后半句不能直接删除，整句应保留主谓成分和所有科学限定。' if item.get('keep_prefix') else '',
                            'paragraph_guidance':('仅提议本段修改，保留各文献的原意和归属、技术条件、数字次序。以可证实的共同问题串联不同方法，'
                                                  '没有共同基准时只解释各自的假设，不推断优劣。' if item.get('paragraph') else ''),
                            'keep':terms,'single_sentence':item.get('sentence',False),'retry':item.get('failure',''),'attempt':item['attempt']})
        item['after']=change['text'].strip()
        item['after']=item['before'][:len(item['before'])-len(item['before'].lstrip())]+item['after']
        if item['before']==item['after']:return done('kept','保留原句')
        try:
            if item.get('keep_prefix') and not item['after'].lstrip().startswith(item['keep_prefix']):
                raise ValueError('分句建议须原样保留前半句及其限定条件')
            check_change(item['before'],item['after'],rules['terms'])
            from .language_audit import RULE_PATTERNS,OPTION_RULES
            for pattern in (*RULE_PATTERNS.values(),*OPTION_RULES.values()):
                if len(pattern.findall(item['after']))>len(pattern.findall(item['before'])):
                    raise ValueError('改写引入了新的语言风险，保留必要条件并简化表述')
            if any(item['after'].count(t)>item['before'].count(t) for t in rules['restricted'] if t not in rules['allow']):
                raise ValueError('修改引入了个人规则中限制的表达')
            if item.get('sentence') and is_review(flow):
                from .dualrag.claim_audit import sentences
                if len(sentences(item['after']))!=1:raise ValueError('每次仅修改一个已核验的句子，不能拆分句子')
            if not length_ok(flow,s,item['pos'],item['before'],item['after']):raise ValueError('修改会超出篇幅要求')
        except ValueError as exc:
            item['failure']=str(exc)
            if item['attempt']>=2:return done('kept',str(exc))
            return save()
        work['state']='verify'
        return save()
    sources=original_sources(flow,s,item['refs'])
    if len(dumps(sources).encode())>285000:return done('kept','证据过长，保留原文供人工核对')
    verdict=flow.generate(s,'language_verify',{'before':item['before'],'after':item['after'],'kind':item['kind'],'sources':sources})
    if verdict['verdict']!='accept':return done('kept','语义或依据需核对，保留原文')
    if item.get('paragraph'):return done('suggested','整段建议。采纳后将重新逐句核对原文')
    if item.get('review_only'):return done('suggested','存在分歧或涉及复合句的限定条件，保留原句，等待作者确认')
    if mode=='suggest':return done('suggested','等待作者采纳')
    drafts=replace_unit(flow,s,item['pos'],item['after'])
    return done('applied','程序检查和原文核对均通过',drafts=drafts)
