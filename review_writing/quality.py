"""Versioned review quality contract. Models judge content; code checks provenance."""
from collections import Counter
from copy import deepcopy
from typing import Literal

from pydantic import Field, StrictBool, StrictInt
from .schemas import (StrictModel, NonEmpty, NumericalFact, Claim, SentencePlan,
                      Paragraph, ArgumentPlan, SentenceAudit, Audit)
from .store import digest, now

VERSION = 'review-quality-1'
IssueKind = Literal['structure', 'local_evidence_gap', 'numerical_binding', 'semantic_contradiction',
                    'overgeneralization', 'citation_attribution', 'redundancy', 'process_note', 'human_judgment']


class QuantityContext(StrictModel):
    quantity_name: NonEmpty
    subject: NonEmpty
    conditions: NonEmpty
    form: Literal['scalar', 'interval', 'discrete', 'ratio', 'dimensions']
    approximate: StrictBool
    values: list[NonEmpty] = Field(min_length=1)
    reference: str = ''


class VisualQuantitySource(StrictModel):
    image_id: NonEmpty
    reason: NonEmpty


class QualityFact(NumericalFact):
    kind: Literal['reported','derived','visual_reported'] = 'reported'
    quantity: QuantityContext | None = None
    visual_source: VisualQuantitySource | None = None


class QualityClaim(Claim):
    source_claim_ids: list[NonEmpty] = Field(default_factory=list)
    numerical_facts: list[QualityFact] = Field(default_factory=list)


class QualitySentence(SentencePlan):
    source_unit_ids: list[NonEmpty] = Field(default_factory=list)
    reuse_source_text: StrictBool = False


class QualityParagraph(Paragraph):
    target_min_chars: StrictInt = Field(default=0, ge=0)
    target_max_chars: StrictInt = Field(default=3000, ge=1)
    sentences: list[QualitySentence] = Field(min_length=1)


class UnitDisposition(StrictModel):
    source_unit_ids: list[NonEmpty] = Field(min_length=1)
    kind: Literal['verification_process', 'redundancy']
    reason: NonEmpty
    retained_in_unit_ids: list[NonEmpty] = Field(default_factory=list)


class QualityPlan(ArgumentPlan):
    quality_contract_version: Literal[VERSION] = VERSION
    claims: list[QualityClaim] = Field(min_length=1)
    paragraphs: list[QualityParagraph] = Field(min_length=1)
    removed_units: list[UnitDisposition] = Field(default_factory=list)


class ContentAssessment(StrictModel):
    substantive: StrictBool
    process_note: StrictBool
    repetitive: StrictBool
    answers_question: StrictBool
    reason: NonEmpty


class PaperContribution(StrictModel):
    reading_id: NonEmpty
    used_in_prose: StrictBool
    reason: NonEmpty


class IssueDetail(StrictModel):
    category: IssueKind
    reason: NonEmpty
    action: Literal['format_repair', 'local_recheck', 'plan_proposal', 'prose_repair', 'human_judgment']
    local_reading_id: str = ''
    local_pages: list[StrictInt] = Field(default_factory=list)
    local_terms: list[NonEmpty] = Field(default_factory=list)


class QualitySentenceAudit(SentenceAudit):
    content_assessment: ContentAssessment
    paper_contributions: list[PaperContribution]
    issue_details: list[IssueDetail]
    visual_checks: list['VisualQuantityCheck'] = Field(default_factory=list)


class VisualQuantityCheck(StrictModel):
    fact_id: NonEmpty
    verdict: Literal['matched','unreadable','conflict']
    reason: NonEmpty


QualitySentenceAudit.model_rebuild()


class ConsistencyFinding(StrictModel):
    sentence_ids: list[NonEmpty] = Field(min_length=1)
    category: Literal['semantic_contradiction', 'overgeneralization', 'citation_attribution', 'redundancy']
    reason: NonEmpty


class QualityAudit(Audit):
    quality_contract_version: Literal[VERSION] = VERSION
    sentences: list[QualitySentenceAudit] = Field(min_length=1)
    consistency_checked: StrictBool
    global_findings: list[ConsistencyFinding]
    prior_resolutions: list['PriorResolution'] = Field(default_factory=list)


class PriorResolution(StrictModel):
    source_unit_id: NonEmpty
    status: Literal['resolved','pending','not_applicable']
    current_sentence_ids: list[NonEmpty]
    fact_ids: list[NonEmpty]
    category: IssueKind
    reason: NonEmpty


QualityAudit.model_rebuild()


def enabled(value):
    return isinstance(value, dict) and value.get('quality_contract_version') == VERSION


def policy():
    return {'quality_contract_version': VERSION, 'source_policy': 'local_only',
            'max_no_progress_attempts': 2, 'unit_minimum_chars': 0,
            'count_scope': 'substantive_body_only', 'browser_access': False, 'network_sources': False}


def plan_schema():
    import json
    schema=QualityPlan.model_json_schema()
    aliases={'QualityClaim':'Claim','QualityFact':'NumericalFact','QualitySentence':'SentencePlan','QualityParagraph':'Paragraph'}
    schema['$defs']={aliases.get(k,k):v for k,v in schema['$defs'].items()}
    encoded=json.dumps(schema)
    for old,new in aliases.items():encoded=encoded.replace('#/$defs/'+old+'"','#/$defs/'+new+'"')
    return json.loads(encoded)


def require_local(project, operation):
    if project.get('source_policy') == 'local_only' and operation not in {'read', 'trace', 'render', 'index', 'model'}:
        raise ValueError('LOCAL_ONLY_SOURCE_POLICY: ' + operation)


def validate_quality_audit(value, draft, plan, evidence, *, require_consistency=True, baseline=None):
    value = QualityAudit.model_validate(value).model_dump(mode='json')
    from .validation import validate_evidence
    evidence=validate_evidence(evidence)
    records = {e['id']: e for e in evidence}
    sentences = {s['id']: s for s in draft['sentences']}
    claims={c['id']:c for c in plan['claims']}
    if require_consistency and not value['consistency_checked']:
        raise ValueError('GLOBAL_CONSISTENCY_REQUIRED')
    for finding in value['sentences']:
        sentence = sentences[finding['sentence_id']]
        expected = {records[e]['reading_id'] for e in sentence['evidence_ids']}
        contributions = finding['paper_contributions']
        if len(contributions) != len(expected) or {x['reading_id'] for x in contributions} != expected:
            raise ValueError('PAPER_CONTRIBUTION_COVERAGE: ' + sentence['id'])
        for use in contributions:
            if use['used_in_prose'] and not any(records[eid]['reading_id']==use['reading_id'] and records[eid]['source_type']!='reference' for eid in sentence['evidence_ids']):
                raise ValueError('REFERENCE_ONLY_CONTRIBUTION: '+sentence['id'])
        content = finding['content_assessment']
        for issue in finding['issue_details']:
            if issue['action']=='local_recheck':
                if issue['local_reading_id'] not in expected or not (issue['local_pages'] or issue['local_terms']):
                    raise ValueError('LOCAL_RECHECK_TARGET_REQUIRED: '+sentence['id'])
                if any(p<1 for p in issue['local_pages']) or any(len(t)>120 for t in issue['local_terms']):raise ValueError('LOCAL_RECHECK_TARGET_INVALID')
            elif issue['local_reading_id'] or issue['local_pages'] or issue['local_terms']:raise ValueError('LOCAL_RECHECK_ACTION_MISMATCH')
        expected_visual={f['id'] for cid in sentence['claim_ids'] for f in claims[cid]['numerical_facts'] if f['kind']=='visual_reported'}
        actual_visual=finding['visual_checks']
        if len(actual_visual)!=len(expected_visual) or {x['fact_id'] for x in actual_visual}!=expected_visual:
            raise ValueError('VISUAL_QUANTITY_AUDIT_COVERAGE: '+sentence['id'])
        if any(x['verdict']!='matched' for x in actual_visual):
            if finding['verdict']=='supported' or not any(x['action']=='local_recheck' for x in finding['issue_details']):
                raise ValueError('UNRESOLVED_VISUAL_QUANTITY: '+sentence['id'])
        has_content_issue = not content['substantive'] or content['process_note'] or content['repetitive'] or not content['answers_question']
        if (has_content_issue or finding['issues']) and not finding['issue_details']:
            raise ValueError('ACTIONABLE_QUALITY_FINDING_REQUIRED: ' + sentence['id'])
        if any(not x['used_in_prose'] for x in contributions) and not any(x['category']=='citation_attribution' for x in finding['issue_details']):
            raise ValueError('UNUSED_CITATION_FINDING_REQUIRED: '+sentence['id'])
        if finding['verdict']=='unsupported' and not any(x['action']!='human_judgment' for x in finding['issue_details']):
            raise ValueError('UNSUPPORTED_REQUIRES_REPAIR: '+sentence['id'])
    for finding in value['global_findings']:
        if not set(finding['sentence_ids']) <= set(sentences):
            raise ValueError('GLOBAL_FINDING_OUTSIDE_DRAFT')
    if baseline:
        from .prior_findings import validate_resolutions
        validate_resolutions(value,draft,plan,baseline)
    return value


def validate_visual_sources(plan,report,corpus,evidence):
    from pathlib import Path
    import hashlib
    assets={x['image_id']:x for x in report.get('images',[])}
    readings={r['reading_id']:r for r in corpus['readings']};records={r['id']:r for r in evidence}
    checked=set()
    for claim in plan['claims']:
        for fact in claim['numerical_facts']:
            if fact['kind']!='visual_reported':continue
            asset=assets.get(fact['visual_source']['image_id'])
            if not asset:raise ValueError('VISUAL_QUANTITY_SOURCE_NOT_SUPPLIED')
            frozen=readings.get(asset['reading_id'])
            if not frozen or asset['pdf_sha256']!=frozen['pdf_sha256'] or asset['source_map_sha256']!=frozen['source_map_sha256']:
                raise ValueError('VISUAL_QUANTITY_VERSION_MISMATCH')
            if not any(records[eid]['reading_id']==asset['reading_id'] for eid in fact['evidence_ids']):
                raise ValueError('VISUAL_QUANTITY_OUTSIDE_BOUND_READING')
            if asset['image_id'] not in checked:
                path=Path(asset['path'])
                if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest()!=asset['sha256']:raise ValueError('VISUAL_QUANTITY_ASSET_CHANGED')
                checked.add(asset['image_id'])


def assessment_reports(audit, draft, evidence, contract, corpus, canonicalize=None):
    """Count only model-assessed substantive prose and its actual paper uses."""
    from .validation import validate_evidence
    records = {e['id']: e for e in validate_evidence(evidence)}
    canonicalize=canonicalize or (lambda value:value)
    readings = {r['reading_id']: canonicalize(r['paper_id']) for r in corpus['readings']}
    by_id = {a['sentence_id']: a for a in audit['sentences']}
    rows, chars, papers = [], 0, set()
    for sentence in draft['sentences']:
        a = by_id[sentence['id']];c = a['content_assessment']
        substantive = c['substantive'] and not c['process_note'] and not c['repetitive']
        if substantive:
            chars += len(''.join(sentence['text'].split()))
        for use in a['paper_contributions']:
            accepted = substantive and use['used_in_prose'] and any(records[e]['reading_id']==use['reading_id'] and records[e]['source_type']!='reference' for e in sentence['evidence_ids'])
            if accepted:papers.add(readings[use['reading_id']])
            rows.append({**deepcopy(use), 'paper_id': readings[use['reading_id']], 'sentence_id': sentence['id'],
                         'counted': accepted, 'evidence_ids': [eid for eid in sentence['evidence_ids']
                                                if records[eid]['reading_id'] == use['reading_id']]})
    return {'quality_contract_version': VERSION, 'substantive_chars': chars,
            'minimum_chars': contract['target_min_chars'], 'maximum_chars': contract['target_max_chars'],
            'actual_papers': len(papers), 'minimum_papers': contract.get('min_papers', 0),
            'length_met': contract['target_min_chars'] <= chars <= contract['target_max_chars'],
            'paper_count_met': len(papers) >= contract.get('min_papers', 0),
            'assessment_counts': dict(Counter('process_note' if a['content_assessment']['process_note'] else
                 'redundant' if a['content_assessment']['repetitive'] else 'substantive' if a['content_assessment']['substantive']
                 else 'insufficient' for a in audit['sentences']))}, {'quality_contract_version': VERSION, 'contributions': rows}


def issue_ledger(previous, audit, draft, plan, evidence_hash):
    """Retain issue identity across wording edits; record, never erase, resolutions."""
    previous = previous or {'issues': []};old = {r['id']: r for r in previous['issues']}
    sentences = {s['id']: s for s in draft['sentences']};planned = {s['id']: s for p in plan['paragraphs'] for s in p['sentences']}
    current = {}
    for finding in audit['sentences']:
        sid = finding['sentence_id'];details = list(finding['issue_details'])
        flags = set(finding['risk_flags'])
        if flags & {'unstructured_quantity', 'numerical_fact_mismatch'}:
            details.append({'category': 'numerical_binding', 'action': 'plan_proposal', 'reason': '; '.join(finding['issues'])})
        if finding['verdict'] != 'supported' and not details:
            details.append({'category': 'human_judgment', 'action': 'human_judgment', 'reason': finding['reason']})
        for detail in details:
            key = 'issue_' + digest([sid, planned[sid]['claim_ids'], detail['category'], detail['action']])[:24]
            row = current.setdefault(key, {'id': key, 'sentence_id': sid, **detail, 'status': 'open',
                         'evidence_hash': evidence_hash, 'text_hash': digest(sentences[sid]['text']), 'observed_at': now()})
            prior = old.get(key, {})
            row['no_progress_attempts'] = prior.get('no_progress_attempts', 0) + int(prior.get('status') == 'open')
            if prior.get('evidence_hash') and prior['evidence_hash'] != evidence_hash:
                row['no_progress_attempts'] = 0
            row['history'] = prior.get('history', []) + ([{k:prior.get(k) for k in ('status','reason','text_hash','observed_at')}] if prior else [])
            if row['no_progress_attempts'] >= 2:row['next_action'] = 'diagnose_no_progress'
            else:row['next_action'] = detail['action']
    for finding in audit['global_findings']:
        key='issue_'+digest(['global',finding['sentence_ids'],finding['category']])[:24]
        prior=old.get(key,{})
        current[key]={'id':key,**deepcopy(finding),'status':'open','action':'prose_repair','next_action':'prose_repair',
                      'no_progress_attempts':prior.get('no_progress_attempts',0)+int(prior.get('status')=='open'),
                      'evidence_hash':evidence_hash,'observed_at':now()}
        if current[key]['no_progress_attempts']>=2:current[key]['next_action']='diagnose_no_progress'
    for resolution in audit.get('prior_resolutions',[]):
        pending=resolution['status']=='pending'
        action={'local_evidence_gap':'local_recheck','numerical_binding':'plan_proposal','human_judgment':'human_judgment'}.get(resolution['category'],'prose_repair')
        for sid in resolution['current_sentence_ids'] or [None]:
            key='baseline_'+digest([resolution['source_unit_id'],sid])[:24];prior=old.get(key,{})
            current[key]={'id':key,**deepcopy(resolution),'status':'open' if pending else 'resolved',
              'sentence_id':sid,'category':resolution['category'],'action':action,'next_action':action,
              'no_progress_attempts':prior.get('no_progress_attempts',0)+int(prior.get('status')=='open' and pending),
              'evidence_hash':evidence_hash,'observed_at':now()}
            if pending and not sid:current[key]['next_action']=current[key]['action']='plan_proposal'
            if current[key]['no_progress_attempts']>=2:current[key]['next_action']='diagnose_no_progress'
    for key,row in old.items():
        if key not in current:current[key]={**deepcopy(row),'status':'resolved','resolved_at':now(),
                                             'resolution':'Absent from the latest full validated model/rule audit'}
    return {'quality_contract_version': VERSION, 'issues': list(current.values()), 'updated_at': now()}
