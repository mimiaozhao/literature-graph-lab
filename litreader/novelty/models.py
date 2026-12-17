"""Novelty proposals retain the user's words and immutable evidence identities."""
from typing import Literal
from pydantic import Field
from review_writing.schemas import StrictModel, NonEmpty
from review_writing.store import digest

Coverage = Literal['covered','partial','background','different','insufficient','irrelevant']
Direction = Literal['supports','refutes','mixed','untested']


class Aspect(StrictModel):
    id: NonEmpty
    title: NonEmpty
    kind: Literal['object','structure','method','mechanism','performance','condition','joint']
    description: NonEmpty
    source_quote: str
    conditions: list[NonEmpty] = Field(default_factory=list)
    unspecified_conditions: list[NonEmpty] = Field(default_factory=list)
    components: list[NonEmpty] = Field(default_factory=list)
    queries_zh: list[NonEmpty] = Field(default_factory=list, max_length=2)
    queries_en: list[NonEmpty] = Field(default_factory=list, max_length=2)
    searchable: bool = True


class Decomposition(StrictModel):
    aspects: list[Aspect] = Field(min_length=1, max_length=16)


class Comparison(StrictModel):
    aspect_id: NonEmpty
    reading_id: NonEmpty
    coverage: Coverage
    direction: Direction
    similarities: NonEmpty
    differences: NonEmpty
    conditions_comparable: bool
    joint_support: bool = False
    supports: NonEmpty
    cannot_support: NonEmpty
    evidence_ids: list[NonEmpty] = Field(default_factory=list)
    gap_reason: Literal['none','input_missing','evidence_missing','conditions_mismatch'] = 'evidence_missing'


class Comparisons(StrictModel):
    comparisons: list[Comparison]


class AdviceItem(StrictModel):
    aspect_id: NonEmpty
    issue: NonEmpty
    basis: Literal['evidence','input_missing','evidence_gap']
    evidence_ids: list[NonEmpty] = Field(default_factory=list)
    suggestion: NonEmpty
    verification: NonEmpty
    text: NonEmpty


class Advice(StrictModel):
    items: list[AdviceItem]


class SearchNeed(StrictModel):
    schema_version: Literal['novelty-search-1'] = 'novelty-search-1'
    request_id: NonEmpty
    session_id: NonEmpty
    revision: int
    aspect_id: NonEmpty
    gap: NonEmpty
    queries_zh: list[str]
    queries_en: list[str]
    scope_in: list[str]
    scope_out: list[str]
    year_from: int | None
    year_to: int | None
    seed_paper_ids: list[str]
    source_priority: list[str] = Field(default_factory=lambda:['local','citation','topic'])
    budget_id: NonEmpty
    round: int


MODELS = {'novelty_decompose': Decomposition, 'novelty_compare': Comparisons, 'novelty_advice': Advice}


def aspect_hash(session, aspect):
    by_id={a['id']:a for a in (session.get('decomposition') or {}).get('aspects',[])}
    def dependencies(a):return [ [by_id[key],dependencies(by_id[key])] for key in a['components'] ]
    return digest([aspect,dependencies(aspect),session['scope_in'],session['scope_out'],session['year_from'],session['year_to'],
                   session['novelty']['profile_snapshot']['hash']])


def decomposition(value, proposition, confirmed_aspects=()):
    value = Decomposition.model_validate(value).model_dump()
    ids = [a['id'] for a in value['aspects']]
    if len(set(ids)) != len(ids):
        raise ValueError('DUPLICATE_ASPECT_ID')
    for a in value['aspects']:
        if a['source_quote'] and a['source_quote'] not in proposition:
            raise ValueError('PROPOSITION_QUOTE_MISMATCH: ' + a['id'])
        if a['searchable'] and (not a['source_quote'] or not (a['queries_zh'] or a['queries_en'])):
            raise ValueError('SEARCHABLE_ASPECT_NEEDS_QUOTE_AND_QUERY: ' + a['id'])
        if any(not q.strip() for q in a['queries_zh']+a['queries_en']):raise ValueError('EMPTY_NOVELTY_QUERY')
        if not a['source_quote'] and a['id'] not in confirmed_aspects and (not a['unspecified_conditions'] or a['conditions']):
            raise ValueError('UNSPECIFIED_ASPECT_CANNOT_INVENT_CONDITIONS')
        if not set(a['components']) <= set(ids)-{a['id']}:
            raise ValueError('UNKNOWN_JOINT_COMPONENT')
        if a['kind']=='joint' and len(set(a['components']))<2:
            raise ValueError('JOINT_ASPECT_NEEDS_COMPONENTS')
        if a['kind']!='joint' and a['components']:
            raise ValueError('ONLY_JOINT_ASPECT_HAS_COMPONENTS')
    visiting,done=set(),set()
    by_id={a['id']:a for a in value['aspects']}
    def visit(key):
        if key in visiting: raise ValueError('CYCLIC_ASPECT_DEPENDENCY')
        if key in done:return
        visiting.add(key)
        for child in by_id[key]['components']:visit(child)
        visiting.remove(key);done.add(key)
    for key in ids:visit(key)
    return value


def validate_result(stage, value, inputs):
    if stage=='novelty_decompose':return decomposition(value,inputs['proposition'])
    value=MODELS[stage].model_validate(value).model_dump()
    aspects={a['id']:a for a in inputs['aspects']}
    evidence={e['id']:e for e in inputs.get('evidence',[])}
    if stage=='novelty_compare':
        expected={(p['reading_id'],aid) for p in inputs['papers'] for aid in p['aspect_ids']}
        actual=[(c['reading_id'],c['aspect_id']) for c in value['comparisons']]
        if len(actual)!=len(set(actual)) or set(actual)!=expected:raise ValueError('COMPARISON_COVERAGE_MISMATCH')
        for c in value['comparisons']:
            if c['gap_reason']=='input_missing' and not missing_conditions(aspects,aspects[c['aspect_id']]):
                raise ValueError('COMPARISON_INPUT_GAP_MISMATCH')
            invalid=[eid for eid in c['evidence_ids'] if eid not in evidence
                     or evidence[eid]['reading_id']!=c['reading_id'] or evidence[eid].get('source_type')=='reference']
            if invalid:
                details=', '.join(f"{eid} (owner={evidence.get(eid,{}).get('reading_id','unknown')})" for eid in invalid)
                raise ValueError(f"COMPARISON_EVIDENCE_MISMATCH: {c['reading_id']}/{c['aspect_id']}: {details}; "
                                 'reassess against this paper\'s supplied evidence only')
            if c['coverage'] not in {'insufficient','irrelevant'} and not c['evidence_ids']:
                raise ValueError('COMPARISON_EVIDENCE_REQUIRED')
            if c['direction']!='untested' and not c['evidence_ids']:raise ValueError('DIRECTION_EVIDENCE_REQUIRED')
            if c['coverage']=='covered' and not c['conditions_comparable']:raise ValueError('COVERED_REQUIRES_COMPARABLE_CONDITIONS')
            if aspects[c['aspect_id']]['kind']=='joint' and c['coverage']=='covered' and not c['joint_support']:
                raise ValueError('JOINT_EVIDENCE_REQUIRED: one study must support the combined conditions')
            if c['coverage']=='covered':c['gap_reason']='none'
    else:
        ids=[a['aspect_id'] for a in value['items']]
        if len(ids)!=len(set(ids)) or set(ids)!=set(aspects):raise ValueError('ADVICE_ASPECT_COVERAGE_MISMATCH')
        for item in value['items']:
            allowed={eid for c in inputs['comparisons'] if c['aspect_id']==item['aspect_id'] for eid in c['evidence_ids']}
            if not set(item['evidence_ids']) <= allowed:raise ValueError('ADVICE_EVIDENCE_MISMATCH')
            if item['basis']=='evidence' and not item['evidence_ids']:raise ValueError('ADVICE_EVIDENCE_REQUIRED')
            if item['basis']=='input_missing' and not missing_conditions(aspects,aspects[item['aspect_id']]):
                raise ValueError('ADVICE_INPUT_GAP_MISMATCH')
        order={aid:i for i,aid in enumerate(aspects)}
        value['items'].sort(key=lambda item:order[item['aspect_id']])
    return value


def missing_conditions(aspects,aspect):
    values=list(aspect['unspecified_conditions'])
    for aid in aspect['components']:
        if aid in aspects:values.extend(missing_conditions(aspects,aspects[aid]))
    return list(dict.fromkeys(values))


def coverage(session, comparisons):
    rows=[]
    aspects={a['id']:a for a in (session.get('decomposition') or {}).get('aspects',[])}
    for a in (session.get('decomposition') or {}).get('aspects',[]):
        matched=[c for c in comparisons if c['aspect_id']==a['id'] and not c.get('excluded')]
        complete=[c for c in matched if c['coverage']=='covered' and c['evidence_ids'] and c['conditions_comparable']
                  and (a['kind']!='joint' or c['joint_support'])]
        state='covered' if complete else 'partial' if any(c['evidence_ids'] and c['coverage']!='irrelevant' for c in matched) else 'missing'
        rows.append({'aspect_id':a['id'],'status':state,'input_missing':missing_conditions(aspects,a),
                     'searchable':a['searchable'],'reading_ids':sorted({c['reading_id'] for c in complete})})
    sets=[set(r['reading_ids']) for r in rows if r['searchable']]
    shared=sorted(set.intersection(*sets)) if sets else []
    return {'aspects':rows,'single_study_reading_ids':shared,'distributed_only':bool(sets and all(sets) and not shared),
            'scope_note':'结论仅针对本次已核对的文献与原文；未检出不表示无人研究。'}


def actionable_gaps(session,comparisons):
    result=[]
    for gap in coverage(session,comparisons)['aspects']:
        if not gap['searchable'] or gap['status']=='covered':continue
        rows=[c for c in comparisons if c['aspect_id']==gap['aspect_id'] and not c.get('excluded') and c['coverage']!='irrelevant']
        if rows and all(c.get('gap_reason')=='input_missing' for c in rows):continue
        result.append(gap)
    return result
