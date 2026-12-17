"""Prepare source-complete local section proposals using the original executor."""
from copy import deepcopy

from .model_inputs import partition_model_inputs,encoded_size


LAYOUT_VERSION='complete-inherited-fact-anchors-v2'


def proposal_parts(bundle,*,complete_inherited_sources=True):
    from .review_partition import plan_parts,BUDGET
    data=bundle['inputs'];base=data['base_plan'];draft={s['id']:s for s in data['base_draft']['sentences']}
    # The old whole manuscript never rides along in every model part.
    slim=deepcopy(bundle)
    for key in ('base_plan','base_draft','repair_proposal_request','local_source_rechecks'):slim['inputs'].pop(key,None)
    slim.pop('blocking_findings',None);slim.pop('required_judgments',None)
    pieces=plan_parts(slim,budget=300000);nodes={n['id']:n for n in base['outline']};paragraphs={p['id']:p for p in base['paragraphs']}
    records={e['id']:e for e in data['evidence']['records']};assigned=set();assigned_claims=set();by_claim={c['id']:c for c in base['claims']}
    for index,part in enumerate(pieces):
        sid=part['review_partition']['section_id'];rids={r['reading_id'] for r in part['inputs']['corpus']['readings']}
        old_units=[s for pid in nodes[sid]['paragraph_ids'] for s in paragraphs[pid]['sentences']]
        visible=[s for s in old_units if any(records[eid]['reading_id'] in rids for eid in s['evidence_ids'])]
        owned=[s for s in visible if s['id'] not in assigned];assigned.update(s['id'] for s in owned)
        cids={cid for s in visible for cid in s['claim_ids']}
        pending=list(cids)
        while pending:
            for cid in by_claim[pending.pop()]['premise_claim_ids']:
                if cid not in cids:cids.add(cid);pending.append(cid)
        claims=[c for c in base['claims'] if c['id'] in cids]
        allowed={e['id'] for e in part['inputs']['evidence']['records']}
        owned_claims=[c['id'] for c in claims if c['id'] not in assigned_claims and set(c['evidence_ids'])&allowed];assigned_claims.update(owned_claims)
        if complete_inherited_sources:
            # A legacy claim can bind facts from several papers. Its required
            # fields must not become impossible to retain after source packing.
            needed={eid for c in claims if c['id'] in owned_claims for f in c['numerical_facts'] for eid in f['evidence_ids']}-allowed
            if needed:
                extra=[deepcopy(e) for e in data['evidence']['records'] if e['id'] in needed]
                part['inputs']['evidence']['records'].extend(extra)
                existing={r['reading_id'] for r in part['inputs']['corpus']['readings']};extra_rids={e['reading_id'] for e in extra}-existing
                part['inputs']['corpus']['readings'].extend(deepcopy(r) for r in data['corpus']['readings'] if r['reading_id'] in extra_rids)
                section=part['inputs']['research_context']['sections'][0]
                section['evidence_ids']=list(dict.fromkeys(section['evidence_ids']+sorted(needed)))
                section['selected_reading_ids']=list(dict.fromkeys(section['selected_reading_ids']+[r['reading_id'] for r in data['corpus']['readings'] if r['reading_id'] in extra_rids]))
        part['inputs']['repair_proposal_context']={
            'original_units':[{**deepcopy(s),'text':draft[s['id']]['text']} for s in visible],
            'required_source_unit_ids':[s['id'] for s in owned],'original_claims':deepcopy(claims),
            'required_source_claim_ids':owned_claims,
            'prior_issues':[deepcopy(x) for x in data['repair_proposal_request']['issue_snapshot'].get('sentences',[])
                            if x['sentence_id'] in {s['id'] for s in visible}]}
        if data.get('local_source_rechecks'):
            from review_writing.local_sources import attach_images
            part['inputs']['local_source_rechecks']=data['local_source_rechecks']
            part=attach_images(part)
            pieces[index]=part
            part['instructions']+='\nPage images are attached in page_images order, with immutable image_id, reading_id and PDF page. For a corrupt text-extraction glyph, a new visual_reported fact may transcribe the actual printed value/unit only after inspecting its supplied page. Select visual_source.image_id and explain the reading. Keep the original raw-text fact unchanged; do not pretend a visual transcription is a literal text quote. A separate source audit must explicitly match every visual fact against the image.'
        # Paragraph targets replace per-unit floors and equal citation shares.
        part['instructions']+='\nQUALITY REPAIR OVERRIDE: All sentence min_chars are 0. Distribute the local contract range across paragraph target_min_chars/target_max_chars; do not fill individual sentences. No required qualify tail. Every required_source_unit_id must be mapped to new source_unit_ids or explicitly moved as a verification_process/redundancy record. Every required_source_claim_id must map through source_claim_ids, preserving exact original numerical facts, condition key/value pairs and limitations somewhere in the mapped claims. Do not manufacture source support. Other original units are context only: do not use their IDs in source_unit_ids or removed_units in this part. Their scientific claims can still be inherited explicitly through source_claim_ids, with only the supplied sources. Old text is context, never independent evidence.'
        if encoded_size(partition_model_inputs(part))>BUDGET:
            raise ValueError('REPAIR_PROPOSAL_PART_TOO_LARGE: complete local evidence and lineage exceed the part budget')
    required_units={s['id'] for p in base['paragraphs'] for s in p['sentences']}
    if assigned!=required_units:raise ValueError('REPAIR_PROPOSAL_SOURCE_UNIT_COVERAGE')
    referenced={cid for p in base['paragraphs'] for s in p['sentences'] for cid in s['claim_ids']};pending=list(referenced)
    while pending:
        for cid in by_claim[pending.pop()]['premise_claim_ids']:
            if cid not in referenced:referenced.add(cid);pending.append(cid)
    protected={c['id'] for c in base['claims'] if c['id'] in referenced and (c['conditions'] or c['numerical_facts'] or c['limitations'] or c['risk_flags'])}
    if not protected<=assigned_claims:raise ValueError('REPAIR_PROPOSAL_CROSS_PART_CLAIM_CONTEXT_REQUIRED')
    return pieces


def migrate_pending_layout(state,bundle,parts,path):
    """Upgrade only pending input packs; completed input hashes never change."""
    from review_writing.store import digest
    from .review_partition import _write
    def hashes(values):return [digest({k:v for k,v in part.items() if k!='revision'}) for part in values]
    legacy=hashes(proposal_parts(bundle,complete_inherited_sources=False));current=hashes(parts)
    if state['part_input_hashes']!=legacy or len(legacy)!=len(current):return False
    changed=[i for i,(old,new) in enumerate(zip(legacy,current)) if old!=new]
    if any(state['parts'][i]['status']=='completed' for i in changed):return False
    archive=path.parent/('layout-before-'+LAYOUT_VERSION+'.json')
    if archive.exists():return False
    _write(archive,state)
    state.setdefault('input_layout_history',[]).append({'version':LAYOUT_VERSION,'changed_pending_parts':changed,
        'previous_manifest':str(archive),'reason':'Supply existing frozen anchors required by inherited numerical facts; no sources or scientific fields changed'})
    state['part_input_hashes']=current
    _write(path,state);return True
