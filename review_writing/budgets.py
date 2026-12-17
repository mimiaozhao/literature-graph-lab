"""Check discussion allocations against the sentence budgets and fixed citations."""
from fractions import Fraction


def role_ranges(plan, evidence):
    records = {row['id']: row for row in evidence}
    bounds = {}
    for paragraph in plan['paragraphs']:
        for sentence in paragraph['sentences']:
            sources = {records[eid]['reading_id'] for eid in sentence['evidence_ids']}
            for rid in sources:
                interval = bounds.setdefault((paragraph['id'], rid), [Fraction(0), Fraction(0)])
                interval[0] += Fraction(sentence['min_chars'], len(sources))
                interval[1] += Fraction(sentence['max_chars'], len(sources))
    return bounds


def validate_role_budgets(plan, evidence):
    bounds = role_ranges(plan, evidence)
    for role in plan['paper_roles']:
        if role['inclusion'] != 'included':
            continue
        low, high = bounds.get((role['paragraph_id'], role['reading_id']), (0, 0))
        if high < role['min_chars'] or low > role['max_chars']:
            raise ValueError(f"PLAN_ROLE_BUDGET_IMPOSSIBLE: {role['paragraph_id']}.{role['reading_id']}: "
                             f"sentence bindings imply {float(low):g}–{float(high):g}, role allows {role['min_chars']}–{role['max_chars']}")
def compression_caps(plan, draft, maximum):
    """Allocate the whole-body ceiling once, before repair is split into paragraphs."""
    units={s["id"]:s for p in plan["paragraphs"] for s in p["sentences"]}
    floors={}
    spans={}
    for sentence in draft["sentences"]:
        sid=sentence["id"]
        unit=units[sid]
        floor=max(1,unit.get("min_chars",0))
        current=len("".join(sentence["text"].split()))
        floors[sid]=floor
        spans[sid]=max(0,min(current,unit["max_chars"])-floor)
    remaining=maximum-sum(floors.values())
    span=sum(spans.values())
    if remaining<0 or span<=remaining:return {}
    caps={sid:floors[sid]+remaining*weight//span for sid,weight in spans.items()}
    # Integer residuals go to the largest fractional allocations.
    ordered=sorted(spans,key=lambda sid:-(remaining*spans[sid]%span))
    for sid in ordered[:maximum-sum(caps.values())]:caps[sid]+=1
    return caps

