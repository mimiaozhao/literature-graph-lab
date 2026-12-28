"""Per-sentence binding review after prose edits; factual assertions must resolve to real excerpts."""
from copy import deepcopy
from typing import Literal
import re
from pydantic import Field
from review_writing.schemas import StrictModel,NonEmpty
from review_writing.store import digest
from ..evidence_sources import unique
from ..writing_guard import check_change

PROMPT=('独立审阅中文或英文综述。每个句子必须且只能判定一次，保持给定 id。逐项检查实际原文是否支持该句中'
        '的每个限定语。数值及其实验条件必须在你实际选择的 refs 的原文 text 中出现，不能用其他段落或标题补充。'
        '比较方法、实验和计算的区别，核对各自'
        '的数值、单位、比较基准、工况、因果及适用范围。仅从同一段所给的原文选择实际起作用的 refs。'
        '支持实验陈述选 fact。明确由实验证据推断、归纳、方法建议或局限判断，且推理成立，选 inference 并给出前提原文。'
        '没有足够依据或仅能支持部分断言时选 insufficient，指出具体哪一处证据不足。不得用不相关的引文凑数。'
        '涉及多项研究时保留各项必要支持。reason 用简短中文给出核对要点，不重写正文。')
REPAIR=('仅处理列出的原文支持不足的句子。对照给出的原文澄清或缩小不成立的论断。每句返回 id、text 和 refs，'
        '同一段仅使用本段提供的引用编号。数字、单位必须保持不变，不得增加事实。严禁添加手写引用。'
        '优先在原研究对象和工况内给出可验证的限定结论。不可据单项研究推断整个领域存在空白。'
        '对研究建议明确用建议语气并指出实际比较条件。不要提所给材料、现有引文、摘录、写作过程或检索结果。'
        '如缺乏有效原文，请原样返回并留待作者核对。')


class Assessment(StrictModel):
    id:NonEmpty
    verdict:Literal['fact','inference','insufficient']
    refs:list[NonEmpty]
    reason:NonEmpty


class Report(StrictModel):
    judgments:list[Assessment]


class Adjustment(StrictModel):
    id:NonEmpty
    text:NonEmpty
    refs:list[NonEmpty]


class Repairs(StrictModel):
    judgments:list[Adjustment]


def contract(schema,passages,repair):
    """One required response per sentence; a paragraph has a single reusable selector domain."""
    template=schema['$defs']['Adjustment' if repair else 'Assessment']
    definitions={}; fields={}
    for i,p in enumerate(passages):
        row=deepcopy(template)
        row['properties'].pop('id');row['required'].remove('id')
        allowed=unique(ref for e in p['sources'] for ref in e['refs'])
        if not allowed:raise ValueError('逐句核验缺少段落原文')
        row['properties']['refs']['items']['enum']=allowed
        definitions[f'Paragraph{i}']=row
        for st in p['statements']:
            if st['id'] in fields:raise ValueError('同批句子编号重复')
            fields[st['id']]={'$ref':f'#/$defs/Paragraph{i}'}
    return {'type':'object','additionalProperties':False,'properties':fields,'required':list(fields),'$defs':definitions}


def sentences(text):
    # Preserve whitespace so that joining all units reproduces the exact paragraph.
    offsets=[0]
    for m in re.finditer(r'[。！？!?]+[”’）)]*|\.(?=\s+[A-Z]|\s*$)',text):
        if text[offsets[-1]:m.end()].strip():offsets.append(m.end())
    if offsets[-1]!=len(text):
        if not text[offsets[-1]:].strip():offsets[-1]=len(text)
        else:offsets.append(len(text))
    return [text[a:b] for a,b in zip(offsets,offsets[1:]) if text[a:b].strip()]


def high_risk(text):
    return bool(re.search(r'\d|提高|降低|导致|决定|强于|低于|高于|表明|优于|因果|机制|引起|首次|解决|显著|增长|减少|'
                          r'\b(?:greater|lower|higher|cause[sd]?|improv\w+|superior|effect|significant)\b',text,re.I))


def packets(flow,s,only=None,paragraphs=None):
    from .flow import groups, windows, size
    pool=flow.data(s['pool'])
    source={k:(p['meta']['title'],v) for p in pool.values() for k,v in p['records'].items()}
    groupset=[]
    for i,key in enumerate(s['drafts']):
        for j,p in enumerate(flow.data(key)['paragraphs']):
            if paragraphs is not None and f'S{i+1}_{j+1}' not in paragraphs:continue
            statements=[]
            for k,t in enumerate(sentences(p['text'])):
                label=f'S{i+1}_{j+1}_{k+1}'
                if only is not None and label not in only:continue
                st={'id':label,'text':t,'high_risk':high_risk(t)}
                if only:st['recheck_reason']=only[label]
                statements.append(st)
            if not statements:continue
            originals=[]
            for eid in p['refs']:
                title,e=source[eid]
                originals+=windows({'refs':[eid],'title':title,'text':e['source_exact_span'],
                                'page':e['page'],'origin':e.get('origin')},42000)
            # Split very large supporting sets for a second pass over all originals.
            if not originals:raise ValueError('逐句核查没有本段原文')
            for offset in range(0,len(statements),34):
                subset=statements[offset:offset+34]
                header={'section':i,'paragraph':j,'context':p['text'],'statements':subset}
                # Unusually long prose can omit the redundant context. Keep each
                # complete target sentence and every character of every excerpt.
                if size(header)>50000:header.pop('context')
                pieces=[batch[b:b+380] for batch in groups(originals,47000) for b in range(0,len(batch),380)]
                for m,piece in enumerate(pieces):
                    groupset.append({**header,'sources':piece,'piece':m,'pieces':len(pieces)})
    # Each chunk contains full original records, not truncated quotations.
    for group in groups(groupset,110000):
        batch=[];n=0;identifiers=set()
        for item in group:
            ids={v['id'] for v in item['statements']}
            if batch and (len(identifiers|ids)>34 or n+len(item['sources'])>400 or identifiers&ids):
                yield batch
                batch=[];n=0;identifiers=set()
            n+=len(item['sources']);batch.append(item);identifiers.update(ids)
        if batch:yield batch


def check(result,inputs,repair):
    targets={x['id']:(p,x) for p in inputs['passages'] for x in p['statements']}
    answers=result['judgments']
    if sorted(v['id'] for v in answers)!=sorted(targets):raise ValueError('每个指定句子必须核对一次并原样返回句子编号')
    for a in answers:
        p,orig=targets[a['id']]
        ids={ref for e in p['sources'] for ref in e['refs']}
        if not set(a['refs'])<=ids:raise ValueError('引文不属于当前段落 '+a['id'])
        if not repair and a['verdict']!='insufficient' and not a['refs']:raise ValueError('判断缺少实际原文 '+a['id'])
        a['refs']=unique(a['refs'])
        if repair:
            try:check_change(orig['text'],a['text'],strict=False)
            except ValueError:
                a['text']=orig['text'];a['refs']=[]
    return result


def begin(flow,s,candidate=None):
    prior={};pending=None
    work={'results':[],'repairs':0,'mode':'check','originals':s['drafts']}
    changes={}
    if candidate is not None:
        work['candidate']={'drafts':candidate,'pool':s['pool']}
        changed={tuple(it['before']['pos'][:2]) for it in (s['edit'].get('items') or [s['edit']])}
        pending=set()
        old=[flow.data(k) for k in s['drafts']]
        s={**s,**work['candidate']}
        for i,key in enumerate(s['drafts']):
            for j,p in enumerate(flow.data(key)['paragraphs']):
                if ((i,j) in changed or i>=len(old) or j>=len(old[i]['paragraphs']) or
                        p!=old[i]['paragraphs'][j] or not p.get('statements')):
                    pending.add(f'S{i+1}_{j+1}')
                    continue
                for st in p['statements']:
                    prior[st['id']]=[{k:st[k] for k in ('id','verdict','reason','refs')}]
        work['pending']=sorted(pending)
    else:changes.update(previous_bindings=s['drafts'],claim_report=None)
    work.update(prior=prior,chunks=[flow.artifact(batch) for batch in packets(flow,s,paragraphs=pending)])
    return flow.commit(s,phase='claim_check',claim_work=work,**changes,execution_status='queued')


def advance(flow,s):
    work=s['claim_work']
    if work.get('candidate'):s={**s,**work['candidate'],'manual_check':True}
    idx=len(work['results'])
    if idx<len(work['chunks']):
        stage='dr_clarify' if work['mode']=='repair' else 'dr_claims'
        value=flow.generate(s,stage,{'question':s['question'],'passages':flow.data(work['chunks'][idx]),
                                    'language':s.get('language','zh'),'round':work['repairs']})
        work['results'].append(flow.artifact(value['judgments']))
        return flow.commit(s,claim_work=work,execution_status='queued')
    items={}
    for key in work['results']:
        for item in flow.data(key):items.setdefault(item['id'],[]).append(item)
    chapters=[flow.data(k) for k in s['drafts']]
    if work['mode']=='repair':
        changes=[]
        for i,c in enumerate(chapters):
            for j,p in enumerate(c['paragraphs']):
                parts=sentences(p['text'])
                for k,text in enumerate(parts):
                    label=f'S{i+1}_{j+1}_{k+1}'
                    if label not in items:continue
                    candidate=items[label][0]
                    if len(items[label])!=1 or not candidate['refs'] or candidate['text'].strip()==text.strip():continue
                    new=text[:len(text)-len(text.lstrip())]+candidate['text'].strip()
                    parts[k]=new
                    changes.append({'id':label,'before':text,'after':new,'refs':candidate['refs']})
                p['text']=''.join(parts)
        versions=[flow.artifact(c) for c in chapters]
        # Unchanged paragraphs keep their previous decisions. New wording must be
        # judged from originals again, never from a repair's claimed references.
        pending={c['id'] for c in changes}
        if pending:
            state={**s,'drafts':versions}
            material=packets(flow,state,paragraphs={k.rsplit('_',1)[0] for k in pending})
            untouched={k:v for k,v in work['baseline'].items()
                       if not any(k.rsplit('_',1)[0]==x.rsplit('_',1)[0] for x in pending)}
            work.update(mode='check',chunks=[flow.artifact(g) for g in material],results=[],
                        prior=untouched,changes=work.get('changes',[])+changes)
            return flow.commit(s,drafts=versions,claim_work=work,execution_status='queued')
        items=work['baseline']
    if work.get('prior'):items.update(work['prior'])
    unresolved={};suspect={}
    from ..quantities import missing as missing_values
    records={k:v for paper in flow.data(s['pool']).values() for k,v in paper['records'].items()}
    for key,vals in items.items():
        i,j,k=(int(v)-1 for v in key[1:].split('_'))
        content=sentences(chapters[i]['paragraphs'][j]['text'])[k]
        approved=unique(r for v in vals if v['verdict']!='insufficient' for r in v['refs'])
        if approved:
            absent=missing_values(content,(records[r]['source_exact_span'] for r in approved))
            if absent:
                suspect[key]=approved
                vals=[{'id':key,'verdict':'insufficient','refs':[],
                       'reason':'已选原文中没有定位到数值或单位 '+'、'.join(absent)+'，请核对实验条件与出处。'}]
                items[key]=vals
        if not any(v['verdict']!='insufficient' for v in vals):
            unresolved[key]=' '.join(v['reason'] for v in vals)
    if unresolved and not work.get('searched'):
        from .relocate import find
        work['searched']=True
        to_locate={k:v for k,v in unresolved.items() if not work.get('candidate') or k.rsplit('_',1)[0] in work['pending']}
        located=find(flow,s,chapters,to_locate,suspect) if to_locate else None
        if located:
            additions=located.pop('additions')
            targets={v['id'] for v in additions}
            affected={k.rsplit('_',1)[0] for k in targets}
            chunks=packets(flow,{**s,**located},paragraphs=affected)
            work.update(mode='check',chunks=[flow.artifact(g) for g in chunks],results=[],additions=work.get('additions',[])+additions,
                        prior={k:v for k,v in items.items() if k.rsplit('_',1)[0] not in affected})
            if work.get('candidate'):
                work['candidate']=located
                return flow.commit(s,claim_work=work,execution_status='queued')
            return flow.commit(s,claim_work=work,**located,execution_status='queued')
    if suspect and not work.get('condition_check'):
        # The main result may be in the discussion while a cited testing condition
        # is in Methods. Ask for a single complete binding without authoring prose.
        retry={}
        for key,approved in suspect.items():
            i,j,k=(int(v)-1 for v in key[1:].split('_'))
            p=chapters[i]['paragraphs'][j]
            text=sentences(p['text'])[k]
            if missing_values(text,(records[r]['source_exact_span'] for r in p['refs'])):continue
            retry[key]=(unresolved[key]+' 实验条件与结果可能位于同篇论文的不同页。逐一比对数值、单位和实验对象，'
                        '同时选择记录实验条件与记录结果的原文。仅当整句均成立才可通过。')
        if retry:
            work.update(mode='check',condition_check=True,results=[],
                        chunks=[flow.artifact(g) for g in packets(flow,s,only=retry)],
                        prior={k:v for k,v in items.items() if k not in retry})
            return flow.commit(s,claim_work=work,execution_status='queued')
    if work.get('candidate'):
        failures=[k+' '+reason for k,reason in unresolved.items() if k.rsplit('_',1)[0] in work['pending']]
        if failures:
            edit=s['edit']
            rejected=[{'pos':e['before']['pos'],'row_hash':e['before']['hash'],'text':e['after'],'refs':e['refs']}
                      for e in (edit.get('items') or [edit])]
            return flow.commit(s,phase=edit['return_phase'],execution_status=edit['return_status'],edit=None,claim_work=None,
                    last_edit_error='改动中的以下判断缺少原文支持，已保留原稿。'+' '.join(failures),
                    last_rejected_edit=rejected[0] if len(rejected)==1 else {'items':rejected})
    if unresolved and not work['repairs'] and not s.get('manual_check'):
        work.update(mode='repair',chunks=[flow.artifact(g) for g in packets(flow,s,unresolved)],
                    baseline=items,results=[],repairs=1)
        return flow.commit(s,claim_work=work,execution_status='queued')
    checked=[]
    for i,c in enumerate(chapters):
        for j,p in enumerate(c['paragraphs']):
            outcomes=[]
            for k,text in enumerate(sentences(p['text'])):
                key=f'S{i+1}_{j+1}_{k+1}'
                vals=items.get(key)
                if not vals:raise ValueError('CLAIM_MISSING: '+key)
                valid=[v for v in vals if v['verdict']!='insufficient']
                row={'id':key,'text':text,'high_risk':high_risk(text),'verdict':(valid or vals)[0]['verdict'],
                     'reason':' '.join(v['reason'] for v in (valid or vals)),
                     'refs':unique(e for v in valid for e in v['refs'])}
                outcomes.append(row)
            p['statements']=outcomes
            checked.extend(outcomes)
            if all(x['refs'] for x in outcomes):
                p['refs']=unique(e for x in outcomes for e in x['refs'])
    drafts=[flow.artifact(c) for c in chapters]
    result={'checked':len(checked),'high_risk':sum(r['high_risk'] for r in checked),
            'unresolved':unresolved,'changes':work.get('changes',[]),'body_hash':digest(drafts),
            'additions':work.get('additions',[]),'numeric_gate':1}
    if work.get('candidate'):
        from litgraph.store import now
        for key in ('additions','changes'):
            result[key]=[row for row in s['claim_report'].get(key,[]) if row['id'].rsplit('_',1)[0] not in work['pending']]+result[key]
        log=[*s.get('edit_log',[]),{**s['edit'],'verdict':{'supported':True,'checked':work['pending']},'updated_at':now()}]
        return flow.commit(s,phase='coherence',coherence_cursor=0,global_revised=True,global_problems=[],
                           manual_check=True,edit=None,last_rejected_edit=None,last_edit_error=None,edit_log=log,
                           pool=s['pool'],claim_work=None,drafts=drafts,claim_report=result,language_audit=None,
                           execution_status='queued')
    if work.get('changes') and not s.get('manual_check'):
        return flow.commit(s,phase='coherence',claim_work=None,drafts=drafts,claim_report=result,verified_coherence=True,
                           global_problems=[],global_revised=True,coherence_cursor=0,execution_status='queued')
    return flow.commit(s,phase='claim_language',claim_work=None,drafts=drafts,claim_report=result,execution_status='queued')
