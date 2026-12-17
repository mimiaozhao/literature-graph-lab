"""Shared evidence eligibility for coverage generation and final validation.

This is a structural constraint; it never decides scientific support for a need.
The model must still read the evidence, retain limitations and justify its verdict.
"""

SCREEN_TRANSPORT_VERSION = 'section-evidence-policy-20261024-v3'
COVERAGE_SCOPE_VERSION = 'selected-readings-20261025-v1'


def coverage_evidence_policy(need, decisions):
    """Original IDs and numeric wire refs obey exactly the same status rules."""
    contextual, supported = set(), set()
    for decision in decisions:
        if decision['classification'] not in {'direct', 'background'} or need['id'] not in decision['need_ids']:
            continue
        contextual.update(decision['evidence_ids'])
        if decision['classification'] == 'direct' or need.get('kind', 'general') in {'background', 'method', 'general'}:
            supported.update(decision['evidence_ids'])
    return {'supported': sorted(supported), 'contextual': sorted(contextual),
            'minimum_papers': max(need.get('min_papers', 1), 2 if need.get('kind') == 'comparison' else 1)}
