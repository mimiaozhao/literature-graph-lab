"""Report all mechanical plan binding gaps without changing a model proposal."""
from __future__ import annotations

from copy import deepcopy


def plan_feedback(result, evidence_records=None):
    """Derive expected bindings solely from this proposal's existing IDs.

    No evidence, claims or citation-intent values are selected or invented here.
    This is feedback for another model proposal; the standard validator remains
    authoritative, including checks against the actual frozen evidence corpus.
    """
    feedback = {"diagnostic_only": True, "claims": [], "relations": [], "sentences": [], "paper_roles": [], "errors": []}
    errors = feedback["errors"]

    def error(code, target, **details):
        errors.append({"code": code, "target": target, **details})

    def ids(value, target, field):
        if not isinstance(value, list) or any(not isinstance(item, str) or not item for item in value):
            error("INVALID_ID_LIST", target, field=field)
            return []
        if len(set(value)) != len(value):
            error("DUPLICATE_ID", target, field=field)
        return list(dict.fromkeys(value))

    def index(values, field):
        if not isinstance(values, list):
            error("INVALID_PLAN_FIELD", field, expected="list")
            return {}
        found, duplicates = {}, set()
        for value in values:
            if not isinstance(value, dict) or not isinstance(value.get("id"), str) or not value["id"]:
                error("INVALID_ID", field)
                continue
            key = value["id"]
            if key in found:
                duplicates.add(key)
                error("DUPLICATE_ID", key, field=field)
            found[key] = value
        # Ambiguous IDs cannot supply trustworthy expected bindings.
        return {key: value for key, value in found.items() if key not in duplicates}

    if not isinstance(result, dict):
        error("INVALID_PLAN", "plan", expected="object")
        return feedback
    claims = index(result.get("claims", []), "claims")
    relations = index(result.get("relations", []), "relations")
    evidence = None if evidence_records is None else index(
        evidence_records.get("records", []) if isinstance(evidence_records, dict) else evidence_records, "evidence_records")
    claim_evidence = {cid: set(ids(value.get("evidence_ids", []), cid, "evidence_ids")) for cid, value in claims.items()}
    if evidence is not None:
        for cid, values in claim_evidence.items():
            unknown = sorted(values - evidence.keys())
            if unknown:
                error("UNKNOWN_EVIDENCE_ID", cid, ids=unknown)
    for cid, claim in claims.items():
        premises = ids(claim.get("premise_claim_ids", []), cid, "premise_claim_ids")
        unknown = sorted(set(premises) - claims.keys())
        if unknown:
            error("UNKNOWN_CLAIM_ID", cid, field="premise_claim_ids", ids=unknown)
        expected = set().union(*(claim_evidence[pid] for pid in premises if pid in claims))
        missing = sorted(expected - claim_evidence[cid])
        if missing:
            error("PREMISE_EVIDENCE_MISSING", cid, evidence_ids=missing)
        if claim.get("kind") in {"system_synthesis", "system_inference"} and not premises:
            error("PREMISES_REQUIRED", cid)
        if premises or claim.get("kind") in {"system_synthesis", "system_inference"}:
            feedback["claims"].append({"id": cid, "premise_claim_ids": premises,
                                       "required_premise_evidence_ids": sorted(expected), "unknown_claim_ids": unknown})

    for rid, relation in relations.items():
        endpoints = [relation.get("source_claim_id"), relation.get("target_claim_id")]
        unknown = [cid for cid in endpoints if not isinstance(cid, str) or cid not in claims]
        if unknown:
            error("UNKNOWN_CLAIM_ID", rid, field="relation_endpoints", ids=unknown)
        required = {cid: sorted(claim_evidence[cid]) for cid in endpoints if isinstance(cid, str) and cid in claims}
        allowed = set().union(*(set(values) for values in required.values()))
        actual = set(ids(relation.get("evidence_ids", []), rid, "evidence_ids"))
        missing_endpoints = [cid for cid, values in required.items() if not actual.intersection(values)]
        outside = sorted(actual - allowed)
        if missing_endpoints:
            error("RELATION_EVIDENCE_MISSING", rid, claim_ids=missing_endpoints)
        if outside:
            error("RELATION_EVIDENCE_OUTSIDE_ENDPOINTS", rid, evidence_ids=outside)
        feedback["relations"].append({"id": rid, "endpoint_claim_ids": endpoints,
                                      "allowed_evidence_ids": sorted(allowed),
                                      "evidence_required_from_each_endpoint": required,
                                      "missing_endpoint_claim_ids": missing_endpoints, "unknown_claim_ids": unknown})

    paragraphs = index(result.get("paragraphs", []), "paragraphs")
    seen_sentences = set()
    role_requirements = {}
    for pid, paragraph in paragraphs.items():
        for sid, sentence in index(paragraph.get("sentences", []), pid + ".sentences").items():
            if sid in seen_sentences:
                error("DUPLICATE_ID", sid, field="sentences_across_paragraphs")
            seen_sentences.add(sid)
            selected = ids(sentence.get("claim_ids", []), sid, "claim_ids")
            unknown = sorted(set(selected) - claims.keys())
            if unknown:
                error("UNKNOWN_CLAIM_ID", sid, field="claim_ids", ids=unknown)
            expected = set().union(*(claim_evidence[cid] for cid in selected if cid in claims))
            actual = set(ids(sentence.get("evidence_ids", []), sid, "evidence_ids"))
            if actual != expected:
                error("SENTENCE_CLAIM_EVIDENCE_MISMATCH", sid, missing=sorted(expected - actual), extra=sorted(actual - expected))
            intents = sentence.get("citation_intents", {})
            if not isinstance(intents, dict):
                error("INVALID_CITATION_INTENTS", sid)
                intents = {}
            if set(intents) != expected:
                error("CITATION_INTENT_MISMATCH", sid, missing=sorted(expected - intents.keys()), extra=sorted(intents.keys() - expected))
            rids = ids(sentence.get("relation_ids", []), sid, "relation_ids")
            unknown_relations = sorted(set(rids) - relations.keys())
            if unknown_relations:
                error("UNKNOWN_RELATION_ID", sid, ids=unknown_relations)
            relation_endpoints = set()
            for rid in rids:
                relation = relations.get(rid, {})
                for key in ("source_claim_id", "target_claim_id"):
                    value = relation.get(key)
                    if isinstance(value, str):
                        relation_endpoints.add(value)
            missing_endpoints = sorted(relation_endpoints - set(selected))
            if missing_endpoints:
                error("SENTENCE_RELATION_MISMATCH", sid, missing_claim_ids=missing_endpoints)
            required = sentence.get("required_conditions", {})
            if not isinstance(required, dict):
                error("SENTENCE_CONDITION_INVALID", sid)
                required = {}
            nested = any(cid in required for cid in selected)
            conditions = {}
            for cid in selected:
                if cid not in claims:
                    continue
                expected_conditions = claims[cid].get("conditions", {})
                if not isinstance(expected_conditions, dict):
                    error("CLAIM_CONDITION_INVALID", cid)
                    continue
                conditions[cid] = deepcopy(expected_conditions)
                supplied = required.get(cid, {}) if nested else required
                if not isinstance(supplied, dict):
                    error("SENTENCE_CONDITION_INVALID", sid, claim_id=cid)
                else:
                    missing_keys = [key for key, value in expected_conditions.items() if key not in supplied or supplied[key] != value]
                    if missing_keys:
                        error("SENTENCE_CONDITION_MISSING", sid, claim_id=cid, keys=missing_keys)
            feedback["sentences"].append({"paragraph_id": pid, "id": sid, "claim_ids": selected,
                                          "expected_evidence_ids": sorted(expected),
                                          "required_citation_intent_keys": sorted(expected),
                                          "required_conditions_exact_copy": conditions,
                                          "required_relation_endpoint_claim_ids": sorted(relation_endpoints),
                                          "missing_relation_endpoint_claim_ids": missing_endpoints,
                                          "unknown_claim_ids": unknown, "unknown_relation_ids": unknown_relations})
            if evidence is not None:
                for eid in expected:
                    reading_id = evidence.get(eid, {}).get("reading_id")
                    if isinstance(reading_id, str) and reading_id:
                        role_requirements.setdefault((pid, reading_id), set()).add(eid)
                    elif eid not in evidence:
                        error("UNKNOWN_EVIDENCE_ID", sid, ids=[eid])
                    else:
                        error("EVIDENCE_READING_ID_MISSING", eid)
    if evidence is not None:
        roles, duplicates = {}, set()
        values = result.get("paper_roles", [])
        if not isinstance(values, list):
            error("INVALID_PLAN_FIELD", "paper_roles", expected="list")
            values = []
        for role in values:
            if not isinstance(role, dict) or any(not isinstance(role.get(key), str) for key in ("paragraph_id", "reading_id")):
                error("INVALID_PAPER_ROLE_ID", "paper_roles")
                continue
            key = (role["paragraph_id"], role["reading_id"])
            if key in roles:
                duplicates.add(key)
                error("DUPLICATE_PAPER_ROLE", key[0], reading_id=key[1])
            roles[key] = role
        for (pid, reading_id), required in sorted(role_requirements.items()):
            role = roles.get((pid, reading_id)) if (pid, reading_id) not in duplicates else None
            actual = set(ids(role.get("evidence_ids", []), pid + ":" + reading_id, "evidence_ids")) if role else set()
            missing = sorted(required - actual)
            if missing or role is None or role.get("inclusion", "included") != "included":
                error("SENTENCE_ROLE_MISSING", pid, reading_id=reading_id, missing_evidence_ids=missing)
            feedback["paper_roles"].append({"paragraph_id": pid, "reading_id": reading_id,
                                           "required_evidence_ids": sorted(required), "missing_evidence_ids": missing,
                                           "matching_role_present": role is not None})
    return feedback
