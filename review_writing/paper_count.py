"""Count actual cited paper identities, never bibliography size or reading versions."""


def paper_count_check(sentences, evidence, contract, corpus=None):
    records = {r['id']: r for r in evidence}
    identities = {r['reading_id']: r['paper_id'] for r in (corpus or {}).get('readings', [])}
    papers = set()
    for sentence in sentences:
        for eid in sentence.get('evidence_ids', []):
            record = records.get(eid)
            if record and record.get('source_type') != 'reference':
                papers.add(identities.get(record['reading_id'], record['paper_id']))
    minimum = contract.get('min_papers', 0)
    return {'minimum': minimum, 'cited': len(papers), 'gap': max(0, minimum-len(papers)),
            'met': len(papers) >= minimum}


def require_paper_count(sentences, evidence, contract, corpus=None, stage='PLAN'):
    check = paper_count_check(sentences, evidence, contract, corpus)
    if not check['met']:
        raise ValueError(f"{stage}_PAPER_COUNT_BELOW_MINIMUM: 至少须实际引用 {check['minimum']} 篇不同论文，"
                         f"当前 {check['cited']} 篇，还差 {check['gap']} 篇；不能用文献列表或重复引用凑数。")
    return check
