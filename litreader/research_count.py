"""The review's requested paper count is a minimum, after canonical deduplication."""


def selected_paper_ids(flow, sections, identity_cache=None):
    identity_cache = {} if identity_cache is None else identity_cache
    result = set()
    for section in sections:
        verified = {d['reading_id'] for d in section.get('decisions', []) if d.get('evidence_ids')}
        matches = {m['reading_id']: m.get('paper_id') for m in section.get('matches', [])}
        for rid in set(section.get('selected', [])) & verified:
            pid = matches.get(rid) or flow.service.lab.reading.get(rid)['paper_id']
            if pid not in identity_cache:
                identity_cache[pid] = flow.service.lab.canonical_paper_id(pid)
            result.add(identity_cache[pid])
    return result


def minimum_check(flow, session, sections=None, identity_cache=None):
    count = len(selected_paper_ids(flow, sections if sections is not None else flow.sections(session), identity_cache))
    minimum = session['target_papers']
    return {'minimum': minimum, 'selected': count, 'gap': max(0, minimum-count), 'met': count >= minimum}


def require_minimum(flow, session):
    check = minimum_check(flow, session)
    if not check['met']:
        raise ValueError(f"REVIEW_PAPER_COUNT_BELOW_MINIMUM: 至少须纳入并实际引用 {check['minimum']} 篇不同论文，"
                         f"当前已选 {check['selected']} 篇，还差 {check['gap']} 篇。请继续检索并核对证据。")
    return check
