"""Generate prose only; restore immutable sentence bindings from the approved plan."""
from copy import deepcopy
import re
import unicodedata
from review_writing.validation import count_chars


def sentences(bundle):
    planned = [s for p in bundle['inputs']['plan']['paragraphs'] for s in p['sentences']]
    allowed = bundle.get('scope', {}).get('allowed_sentence_ids')
    if allowed is not None:
        planned = [s for s in planned if s['id'] in allowed]
        if [s['id'] for s in planned] != allowed:
            raise ValueError('DRAFT_SCOPE_MISMATCH')
    if not planned:
        raise ValueError('DRAFT_PLAN_REQUIRED')
    return planned


def draft_edits(bundle):
    """A length-only retry can extend short statements without rewriting them."""
    feedback = bundle.get('validation_feedback', {})
    previous = feedback.get('previous_result', {}).get('sentences', [])
    if not str(feedback.get('error', '')).startswith('DRAFT_CHAR_BUDGET:') or not isinstance(previous, list):
        return {}
    rows = {s.get('id'): s for s in previous if isinstance(s, dict)}
    planned = sentences(bundle)
    if set(rows) != {s['id'] for s in planned}:
        return {}
    edits = {}
    for s in planned:
        row = rows[s['id']];text = row.get('text')
        if not isinstance(text, str) or any(unicodedata.category(c) == 'Cf' for c in text):
            return {}
        if any(row.get(k) != s[k] for k in ('claim_ids','evidence_ids','citation_intents')):
            return {}
        size = count_chars(text)
        if size > s['max_chars']:
            return {}
        edits[s['id']] = {'mode': 'append' if size < s['min_chars'] else 'retain', 'base_text': text,
                         'min_additional_chars': max(0,s['min_chars']-size), 'max_additional_chars': s['max_chars']-size}
    return edits if any(e['mode']=='append' for e in edits.values()) else {}


def draft_wire_schema(bundle):
    properties = {}
    edits = draft_edits(bundle)
    for sentence in sentences(bundle):
        edit = edits.get(sentence['id'])
        if edit and edit['mode']=='retain':
            continue
        lower,upper=sentence['min_chars'],sentence['max_chars']
        # The exact NON-whitespace floor belongs to validate_draft. Forcing a
        # long lexical minimum in constrained decoding can invite filler when
        # the model tries to close a completed thought. Bound raw transport size
        # instead; every substantive minimum/maximum is still checked afterward.
        properties[sentence['id']] = {'type': 'string', 'minLength': 1, 'maxLength': 2*upper+64,
            'description': f"Write {lower}–{upper} non-whitespace characters; aim around {(lower+upper)//2}, not exactly the minimum. Retain the planned conditions; do not pad or invent facts. Whitespace never counts toward the application minimum."}
        if bundle['inputs']['plan'].get('quality_contract_version')=='review-quality-1':
            properties[sentence['id']]['description']='No per-unit minimum. The maximum is a safety bound, not a target. Write only meaningful supported content; use the paragraph target to organize the whole discussion. Never append generic qualifications or process notes to fill space.'
        cap=bundle.get("compression_caps",{}).get(sentence["id"])
        if cap is not None:
            properties[sentence["id"]].update(maxLength=2*cap+16,description=f"Shorten this existing sentence to at most {cap} non-whitespace characters. Preserve its scientific qualifications and original citations.")
        if edit:
            lower,upper=edit['min_additional_chars'],edit['max_additional_chars']
            properties[sentence['id']]['maxLength']=2*upper+64
            properties[sentence['id']]['description'] = f"Append only {lower}–{upper} additional non-whitespace characters of supported prose; aim around {(lower+upper)//2}. Use a complete meaningful clause within this range, not padding or a fragment. Do not repeat the existing base_text."
    return {'type': 'object', 'properties': {'sentences': {'type': 'object', 'properties': properties,
        'required': list(properties), 'additionalProperties': False}}, 'required': ['sentences'], 'additionalProperties': False}


def decode_draft(value, bundle):
    planned = sentences(bundle)
    edits = draft_edits(bundle)
    keys = {sid for sid,e in edits.items() if e['mode']=='append'} if edits else {s['id'] for s in planned}
    texts = value.get('sentences') if isinstance(value, dict) else None
    if not isinstance(texts, dict) or set(texts) != keys:
        raise ValueError('DRAFT_TRANSPORT_ID_MISMATCH')
    if any(not isinstance(text, str) for text in texts.values()):
        raise ValueError('DRAFT_TRANSPORT_TEXT_REQUIRED')
    if any(unicodedata.category(c) == 'Cf' for text in texts.values() for c in text):
        raise ValueError('INVISIBLE_PROSE_CHARACTERS')
    bounds=draft_wire_schema(bundle)['properties']['sentences']['properties']
    for sid,text in texts.items():
        cap=bundle.get("compression_caps",{}).get(sid)
        if cap is not None and len("".join(text.split()))>cap:
            raise ValueError(f"LENGTH_REPAIR_ABOVE_CAP: {sid} 有 {len(''.join(text.split()))} 个非空白字符，上限 {cap}")
        if len(text)>bounds[sid]['maxLength'] or re.search(r'\s{33,}',text):
            raise ValueError('DEGENERATE_PROSE_OUTPUT: '+sid+': excessive raw length or whitespace; regenerate supported prose without padding')
    if edits:
        texts = {sid: e['base_text'] + (' ' + texts[sid] if e['mode']=='append' else '') for sid,e in edits.items()}
    return {'sentences': [{**{key: deepcopy(s[key]) for key in ('id', 'claim_ids', 'evidence_ids', 'citation_intents')},
                           'text': texts[s['id']]} for s in planned]}


def length_repair_is_improving(bundle,result,error):
    """Permit bounded extra repair only for strictly shrinking, append-only gaps."""
    if bundle.get('stage') not in {'draft','repair'} or not str(error).startswith('DRAFT_CHAR_BUDGET:'):
        return False
    before=draft_edits(bundle)
    if not before:return False
    after_bundle={**bundle,'validation_feedback':{'error':str(error),'previous_result':result}}
    after=draft_edits(after_bundle)
    if not after or set(before)!=set(after):return False
    for sid,old in before.items():
        new=after[sid]['base_text'];base=old['base_text']
        if new!=base and not new.startswith(base+' '):return False
        if old['mode']=='retain' and new!=base:return False
    old_gap=sum(x['min_additional_chars'] for x in before.values())
    new_gap=sum(x['min_additional_chars'] for x in after.values())
    return 0<new_gap<old_gap


def draft_feedback(result, bundle):
    """Give measured lengths for repair without modifying or filling prose."""
    rows = result.get('sentences', []) if isinstance(result, dict) else []
    actual = {s.get('id'): s for s in rows if isinstance(s, dict)} if isinstance(rows, list) else {}
    counts = {key: count_chars(row['text']) for key, row in actual.items() if isinstance(row.get('text'), str)}
    measured = [{'id': s['id'], 'actual_chars': counts.get(s['id'], 0), 'min_chars': s['min_chars'],
                 'max_chars': s['max_chars'], 'characters_to_add': max(0, s['min_chars']-counts.get(s['id'], 0)),
                 'characters_to_remove': max(0, counts.get(s['id'], 0)-s['max_chars'])} for s in sentences(bundle)]
    records = {e['id']: e for e in bundle['inputs'].get('evidence', {}).get('records', [])}
    allocations = []
    for paragraph in bundle['inputs']['plan']['paragraphs']:
        used = {}
        for sentence in paragraph['sentences']:
            sources = {records[eid]['reading_id'] for eid in sentence['evidence_ids'] if eid in records}
            for rid in sources:
                used[rid] = used.get(rid, 0) + counts.get(sentence['id'], 0) / len(sources)
        for role in bundle['inputs']['plan'].get('paper_roles', []):
            if role['paragraph_id'] == paragraph['id'] and role['inclusion'] == 'included':
                allocations.append({'paragraph_id': paragraph['id'], 'reading_id': role['reading_id'],
                                    'actual_chars': used.get(role['reading_id'], 0), 'min_chars': role['min_chars'], 'max_chars': role['max_chars']})
    return {'diagnostic_only': True, 'counting': 'len of text after removing all whitespace; Chinese punctuation and Latin characters count individually',
            'sentences': measured, 'paper_roles': allocations,
            'instruction': 'Meet sentence AND paper-role ranges. Multi-source sentences split their character count equally between distinct papers. Expand only supported conditions and limitations; never pad with spaces, invisible characters or unsupported facts.'}
