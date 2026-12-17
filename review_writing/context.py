"""Build paragraph-local generation inputs from the frozen, approved plan."""
from __future__ import annotations

import copy

from .schemas import ArgumentPlan
from .validation import validate_corpus, validate_evidence


def _index(records, key, label):
    result = {}
    for record in records:
        identifier = record[key]
        if identifier in result:
            raise ValueError(f"DUPLICATE_ID: {label}: {identifier}")
        result[identifier] = record
    return result


def paragraph_context(plan, evidence_records, corpus, paragraph_id) -> dict:
    """Return only permitted paragraph inputs; never rank papers by citation count.

    Evidence is keyed by its globally scoped ID, never by a paper-local card ID.
    Claims needed as recursive premises remain available, but only the current
    paragraph's sentence IDs may be drafted. Unrelated relations, context
    summaries, roles, evidence and corpus entries are excluded. This is a pure
    projection; publication and full scientific validation remain in the service.
    """
    from .validation import _model
    plan = _model(ArgumentPlan,plan)
    corpus = validate_corpus(corpus)
    evidence = validate_evidence(evidence_records, corpus)
    paragraphs = _index(plan["paragraphs"], "id", "paragraphs")
    claims = _index(plan["claims"], "id", "claims")
    relations = _index(plan["relations"], "id", "relations")
    records = _index(evidence, "id", "evidence")
    _index([s for p in plan["paragraphs"] for s in p["sentences"]], "id", "sentences")
    if paragraph_id not in paragraphs:
        raise ValueError(f"UNKNOWN_PARAGRAPH: {paragraph_id}")
    paragraph = paragraphs[paragraph_id]
    permitted_claims, visiting = set(), set()

    def include_claim(cid):
        if cid in visiting:
            raise ValueError(f"CYCLIC_DEPENDENCY: paragraph premises: {cid}")
        if cid in permitted_claims:
            return
        if cid not in claims:
            raise ValueError(f"UNKNOWN_REFERENCE: paragraph claim: {cid}")
        visiting.add(cid)
        for premise in claims[cid]["premise_claim_ids"]:
            include_claim(premise)
        visiting.remove(cid)
        permitted_claims.add(cid)

    permitted_evidence, permitted_relations = set(), set()
    for sentence in paragraph["sentences"]:
        for cid in sentence["claim_ids"]:
            include_claim(cid)
        permitted_evidence.update(sentence["evidence_ids"])
        permitted_relations.update(sentence["relation_ids"])
    for cid in permitted_claims:
        permitted_evidence.update(claims[cid]["evidence_ids"])
        for fact in claims[cid]["numerical_facts"]:
            permitted_evidence.update(fact["evidence_ids"])
    for rid in permitted_relations:
        if rid not in relations:
            raise ValueError(f"UNKNOWN_REFERENCE: paragraph relation: {rid}")
        relation = relations[rid]
        if not {relation["source_claim_id"], relation["target_claim_id"]}.issubset(permitted_claims):
            raise ValueError(f"RELATION_OUTSIDE_PARAGRAPH: {rid}")
        permitted_evidence.update(relation["evidence_ids"])
    missing = permitted_evidence - records.keys()
    if missing:
        raise ValueError(f"UNKNOWN_REFERENCE: paragraph evidence: {sorted(missing)}")
    selected_evidence = [record for record in evidence if record["id"] in permitted_evidence]
    permitted_readings = {record["reading_id"] for record in selected_evidence}
    roles = []
    for role in plan["paper_roles"]:
        if role["paragraph_id"] == paragraph_id and role["reading_id"] in permitted_readings:
            # A role may reference extra evidence not used in any current sentence.
            # It must not widen the paragraph's factual permissions implicitly.
            role = {**role, "evidence_ids": [eid for eid in role["evidence_ids"] if eid in permitted_evidence]}
            roles.append(role)
    result = {
        "paragraph_id": paragraph_id,
        "plan": {
            "claims": [claim for claim in plan["claims"] if claim["id"] in permitted_claims],
            "relations": [relation for relation in plan["relations"] if relation["id"] in permitted_relations],
            "paper_roles": roles,
            "paragraphs": [paragraph],
            # Mixed-context summaries are not splittable without a new semantic
            # judgment. Drop the entire summary instead of retaining foreign text.
            "contexts": [context for context in plan["contexts"]
                         if set(context["evidence_ids"]).issubset(permitted_evidence)],
        },
        "evidence": selected_evidence,
        "corpus": {**corpus, "readings": [reading for reading in corpus["readings"]
                                           if reading["reading_id"] in permitted_readings]},
        "allowed_sentence_ids": [sentence["id"] for sentence in paragraph["sentences"]],
        "allowed_claim_ids": [claim["id"] for claim in plan["claims"] if claim["id"] in permitted_claims],
        "allowed_relation_ids": [relation["id"] for relation in plan["relations"] if relation["id"] in permitted_relations],
        "allowed_evidence_ids": [record["id"] for record in selected_evidence],
        "allowed_reading_ids": [reading["reading_id"] for reading in corpus["readings"]
                                if reading["reading_id"] in permitted_readings],
    }
    if plan.get('quality_contract_version')=='review-quality-1':
        result['plan'].update(quality_contract_version='review-quality-1',removed_units=[])
    return copy.deepcopy(result)
