"""Evidence-bound conclusions, independent of retrieval and reading processing."""
from copy import deepcopy
from typing import Literal
import uuid

from pydantic import Field
from review_writing.schemas import StrictModel, NonEmpty
from review_writing.store import digest
from .configuration import snapshot
from .retrieval import load_source


class ClosestWork(StrictModel):
    reading_id: NonEmpty
    established: NonEmpty = Field(max_length=300)
    overlap: NonEmpty = Field(max_length=250)
    difference: NonEmpty = Field(max_length=300)
    implication: NonEmpty = Field(max_length=250)
    comparison_ids: list[NonEmpty] = Field(min_length=1,max_length=8)
    evidence_ids: list[NonEmpty] = Field(min_length=1,max_length=8)


class Finding(StrictModel):
    kind: Literal['established_overlap','candidate_difference','evidence_gap','input_limit']
    statement: NonEmpty = Field(max_length=400)
    comparison_ids: list[NonEmpty] = Field(max_length=8)
    evidence_ids: list[NonEmpty] = Field(max_length=8)


class NextStep(StrictModel):
    action: NonEmpty = Field(max_length=250)
    purpose: NonEmpty = Field(max_length=250)
    criterion: NonEmpty = Field(max_length=300)


class ConditionReview(StrictModel):
    aspect_id: NonEmpty
    status: Literal['specified','open_scope','deferred','conflict','missing']
    interpretation: NonEmpty = Field(max_length=300)
    decision_ids: list[NonEmpty] = Field(max_length=12)


class Assessment(StrictModel):
    verdict: Literal['substantial_overlap','possible_distinction','insufficient_basis']
    summary: NonEmpty = Field(max_length=700)
    proposed_claim: NonEmpty = Field(max_length=350)
    limits: NonEmpty = Field(max_length=400)
    closest_work: list[ClosestWork] = Field(max_length=5)
    findings: list[Finding] = Field(min_length=1,max_length=6)
    next_steps: list[NextStep] = Field(min_length=1,max_length=3)
    conditions: list[ConditionReview] = Field(max_length=16)

class SelectedPaper(StrictModel):
    reading_id: NonEmpty
    reason: NonEmpty = Field(max_length=200)


class Selection(StrictModel):
    papers: list[SelectedPaper] = Field(max_length=5)


def selection_inputs(flow,s):
    rows=[r for r in flow.effective(s) if not r.get('excluded')]
    papers=[];keys=[]
    for rid in dict.fromkeys(r['reading_id'] for r in rows):
        source=load_source(flow.service,s['sources'][rid]);keys.append(source['id'])
        papers.append({'reading_id':rid,'title':source['snapshot']['title'],'comparisons':[
            {k:r[k] for k in ('aspect_id','coverage','direction','supports','cannot_support','joint_support')}
            for r in rows if r['reading_id']==rid]})
    return {'proposition':s['proposition'],'aspects':s['decomposition']['aspects'],'papers':papers,'source_keys':keys,
            'user_decisions':s.get('clarification_decisions',{})}


def validate_selection(value,inputs):
    value=Selection.model_validate(value).model_dump()
    eligible={p['reading_id'] for p in inputs['papers'] if any(r['coverage']!='irrelevant' for r in p['comparisons'])}
    selected=[p['reading_id'] for p in value['papers']]
    if len(selected)!=len(set(selected)) or not set(selected)<=eligible or len(selected)<min(3,len(eligible)):
        raise ValueError('ASSESSMENT_SELECTION_MISMATCH')
    return value


def inputs_for(flow,s,selected=None):
    rows=[r for r in flow.effective(s) if not r.get('excluded') and (selected is None or r['reading_id'] in selected)]
    records={};papers=[];source_keys=[]
    aspects={a['id']:a for a in s['decomposition']['aspects']}
    # Keep all comparisons; sample complete cited passages evenly across aspects.
    # No paper is dropped solely by a mechanical-metamaterial keyword list.
    for rid in dict.fromkeys(r['reading_id'] for r in rows):
        source=load_source(flow.service,s['sources'][rid]);source_keys.append(source['id'])
        cited=[r for r in rows if r['reading_id']==rid]
        cited.sort(key=lambda r:({'joint':0,'performance':1,'mechanism':2,'structure':3}.get(aspects[r['aspect_id']]['kind'],4),r['aspect_id']))
        available={e['id']:e for e in source['records'] if e.get('source_type')!='reference'}
        ids=[];characters=0
        for offset in range(8):
            for row in cited:
                allowed=[eid for eid in row['evidence_ids'] if eid in available]
                if offset<len(allowed) and allowed[offset] not in ids:
                    eid=allowed[offset];size=len(available[eid]['source_exact_span'])
                    if characters+size<=8000:ids.append(eid);characters+=size
                if len(ids)>=12:break
            if len(ids)>=12:break
        records.update({eid:{k:available[eid].get(k) for k in
                            ('id','reading_id','page','node_id','source_exact_span','source_type')} for eid in ids})
        meta=source['snapshot']['metadata']
        papers.append({'reading_id':rid,'title':source['snapshot']['title'],'year':meta.get('year'),'doi':meta.get('doi'),
                       'evidence_ids':ids,'total_saved_passages':len(available)})
    projected=[{k:r.get(k) for k in ('id','reading_id','aspect_id','coverage','direction','similarities','differences',
                                    'supports','cannot_support','conditions_comparable','joint_support','gap_reason')}|
               {'evidence_ids':[eid for eid in r['evidence_ids'] if eid in records]} for r in rows]
    return {'proposition':s['proposition'],'scope_in':s['scope_in'],'scope_out':s['scope_out'],
            'aspects':s['decomposition']['aspects'],'papers':papers,'comparisons':projected,
            'evidence':list(records.values()),'source_keys':source_keys,
            'user_decisions':s.get('clarification_decisions',{}),
            'condition_history':[{k:r.get(k) for k in ('id','summaries')} for r in (s.get('clarification') or {}).get('rounds',[])],
            'scope_note':'Only the supplied saved passages are checked here; missing evidence is not proof that an entire paper or field lacks a result.'}


def validate(value,inputs):
    value=Assessment.model_validate(value).model_dump()
    evidence={e['id']:e for e in inputs['evidence']};rows={r['id']:r for r in inputs['comparisons']}
    papers={p['reading_id'] for p in inputs['papers']}
    def binding(row,reading_id=None):
        if not set(row['comparison_ids'])<=rows.keys():raise ValueError('ASSESSMENT_UNKNOWN_COMPARISON')
        bound=[rows[cid] for cid in row['comparison_ids']]
        if reading_id and any(r['reading_id']!=reading_id for r in bound):raise ValueError('ASSESSMENT_CROSS_PAPER_COMPARISON')
        allowed={eid for r in bound for eid in r['evidence_ids']}
        if not set(row['evidence_ids'])<=allowed or not set(row['evidence_ids'])<=evidence.keys():
            raise ValueError('ASSESSMENT_EVIDENCE_MISMATCH')
        if reading_id and any(evidence[eid]['reading_id']!=reading_id for eid in row['evidence_ids']):
            raise ValueError('ASSESSMENT_CROSS_PAPER_EVIDENCE')
    seen=set()
    for work in value['closest_work']:
        if work['reading_id'] not in papers or work['reading_id'] in seen:raise ValueError('ASSESSMENT_UNKNOWN_OR_DUPLICATE_PAPER')
        seen.add(work['reading_id']);binding(work,work['reading_id'])
    eligible={r['reading_id'] for r in rows.values() if r['evidence_ids'] and r['coverage']!='irrelevant'}
    if len(seen)<min(3,len(eligible)):raise ValueError('ASSESSMENT_CLOSEST_PAPERS_REQUIRED')
    for finding in value['findings']:
        binding(finding)
        if finding['kind'] in {'established_overlap','candidate_difference'} and not finding['evidence_ids']:
            raise ValueError('ASSESSMENT_FINDING_NEEDS_EVIDENCE')
    if value['verdict']!='insufficient_basis' and not seen:raise ValueError('ASSESSMENT_VERDICT_NEEDS_EVIDENCE')
    aspects={a['id']:a for a in inputs['aspects']};decisions=inputs.get('user_decisions',{})
    def inherited(aid):
        return {aid}|{key for child in aspects[aid].get('components',[]) for key in inherited(child)}
    for condition in value['conditions']:
        if condition['aspect_id'] not in aspects or not set(condition['decision_ids'])<=decisions.keys():
            raise ValueError('ASSESSMENT_CONDITION_BINDING')
        if any(decisions[key]['aspect_id'] not in inherited(condition['aspect_id']) for key in condition['decision_ids']):
            raise ValueError('ASSESSMENT_CONDITION_ASPECT_MISMATCH')
        if condition['status'] in {'specified','open_scope'} and not any(decisions[key].get('value') for key in condition['decision_ids']):
            raise ValueError('ASSESSMENT_CONDITION_DEFINITION_REQUIRED')
    return value


def begin(flow,sid,expected_revision=None,*,frozen=None):
    with flow.service.lock:
        s=flow.get(sid)
        if expected_revision is not None and s['revision']!=expected_revision:raise ValueError('STALE_NOVELTY_REVISION')
        if s['phase']=='assessing':return flow.public(s)
        retry=s['phase']=='waiting_user' and s.get('resume_phase')=='assessing'
        if s['phase'] not in {'completed','completed_with_gaps'} and not retry:raise ValueError('FINISH_CURRENT_ANALYSIS_FIRST')
        request={'id':'assessment_'+uuid.uuid4().hex[:20],'profile_snapshot':frozen or snapshot(flow.service.profiles),
                 'comparison_hash':digest(s['comparisons']),'return_phase':s['assessment_request']['return_phase'] if retry else s['phase']}
        flow.save(sid,s['revision'],assessment_request=request,phase='assessing',execution_status='queued',task_id=None,error=None,resume_phase=None)
    flow.service.scheduler.wake()
    return flow.public(flow.get(sid))


def step(flow,s):
    request=s['assessment_request']
    if 'selection' not in request:
        inputs=selection_inputs(flow,s)
        result=flow.generate(s,'novelty_assessment_select',inputs)
        if result is not None:
            flow.save(s['id'],s['revision'],assessment_request={**request,'selection':result,
                'selection_source_keys':inputs['source_keys'],'compared_paper_count':len(inputs['papers'])})
        return
    selected={p['reading_id'] for p in request['selection']['papers']}
    inputs=inputs_for(flow,s,selected)
    inputs['source_keys']=request['selection_source_keys']
    inputs['compared_paper_count']=request['compared_paper_count']
    inputs['selection_reasons']=request['selection']['papers']
    result=flow.generate(s,'novelty_assessment',inputs)
    if result is None:return
    result={**result,'revision':s['revision'],'compared_paper_count':inputs['compared_paper_count'],'papers':inputs['papers'],'evidence_locations':[
        {k:e[k] for k in ('id','reading_id','page','node_id')} for e in inputs['evidence']],
        'comparison_hash':digest(s['comparisons']),'profile_hash':s['assessment_request']['profile_snapshot']['hash']}
    flow.save(s['id'],s['revision'],assessment=result,
              assessment_history=s.get('assessment_history',[])+([deepcopy(s['assessment'])] if s.get('assessment') else []),
              phase=s['assessment_request']['return_phase'],execution_status='completed',error=None)


def markdown(a,base_url=''):
    from urllib.parse import quote
    labels={'substantial_overlap':'已有明显重合','possible_distinction':'存在待验证差异','insufficient_basis':'当前证据不足以判断'}
    papers={p['reading_id']:p for p in a['papers']}
    locations={e['id']:e for e in a['evidence_locations']}
    def citations(ids):
        return '；'.join(f"[{papers[locations[e]['reading_id']]['title']} · PDF p.{locations[e]['page']}]"
                         f"({base_url}/reader/?reading={quote(locations[e]['reading_id'],safe='')}&pdf_page={locations[e]['page']})"
                         for e in ids)
    out=['## 查新结论','',labels[a['verdict']]+'：'+a['summary'],'','适合使用的研究表述：'+a['proposed_claim'],'',
         '判断范围：'+a['limits'],'','### 最接近的已有工作','']
    for p in a['closest_work']:
        out.extend(['#### '+papers[p['reading_id']]['title'],'','已实现：'+p['established'],'重合：'+p['overlap'],
                    '差异：'+p['difference'],'对本命题的影响：'+p['implication'],citations(p['evidence_ids']),''])
    out.extend(['### 已有重合与候选差异',''])
    for f in a['findings']:out.extend(['- '+f['statement']+' '+citations(f['evidence_ids'])])
    out.extend(['','### 下一步验证',''])
    for n in a['next_steps']:out.extend(['- '+n['action'],'  目的：'+n['purpose'],'  判据：'+n['criterion']])
    return out+['']
