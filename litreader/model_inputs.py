"""Bound model context without altering frozen evidence or its source quotations."""
import copy
import json


def encoded_size(value):
    return len(json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8"))


def partition_model_inputs(bundle):
    """Transport projection only: every scoped quotation and condition remains whole."""
    result = copy.deepcopy(bundle)
    data = result['inputs']
    data.pop('profile', None)
    fields=('reading_id','paper_id','title','doi','year')
    # Bibliographic attribution must remain available to audits/addenda. Keep
    # legacy full-plan packing unchanged so old plan checkpoints remain stable.
    if bundle.get('stage') in {'audit','repair'} or bundle.get('plan_amendment_part') or data.get('quality_policy'):fields+=('authors',)
    data['corpus']['readings'] = [{k:r[k] for k in fields if k in r}
                                  for r in data['corpus']['readings']]
    data['evidence'] = {'records': [{k:r[k] for k in ('id','reading_id','paper_id','node_id','card_id',
        'source_exact_span','node_char_span','page','source_type','origin','conditions') if k in r}
        for r in data['evidence']['records']]}
    if result.get('profile_snapshot'):
        snapshot = result['profile_snapshot']
        result['profile_snapshot'] = {k:snapshot[k] for k in ('hash','revision') if k in snapshot}
    result['model_input_selection'] = {'policy':'partition_complete_quotes_and_conditions_v1',
        'supplied_evidence_count':len(data['evidence']['records']),
        'reading_count':len(data['corpus']['readings']),
        'partition':result['review_partition']}
    return result


def review_model_inputs(bundle, budget=240_000):
    if bundle.get('review_partition'):
        return partition_model_inputs(bundle)
    if bundle.get("stage") not in {"plan", "draft", "audit", "repair"} or encoded_size(bundle) <= budget:
        return bundle
    projected = copy.deepcopy(bundle)
    inputs = projected.get("inputs", {})
    inputs.pop("profile", None)  # Stage instructions and profile_snapshot are already frozen above.
    # Identity/version checks use the full frozen bundle at submit time. Do not
    # repeat abstracts, local paths, metrics and six long hashes per paper in
    # the model context. Titles here are navigation, never source evidence.
    corpus = inputs.get("corpus") or {}
    if projected["stage"] == "plan" and corpus.get("readings") and not inputs.get("research_context"):
        from .relevance import audit_corpus
        audit = audit_corpus((inputs.get("contract") or {}).get("question", ""), corpus,
                             (inputs.get("evidence") or {}).get("records", []))
        if audit["counts"].get("retrieved", 0) != audit["total"]:
            projected["material_relevance"] = audit
            projected["instructions"] += ("\nMaterial relevance is a preliminary scope screen, not scientific proof. "
                "Do not use generic fracture, composite or machine-learning papers as direct evidence of mechanical "
                "metamaterial performance merely because they mention stress or energy. Inspect the exact quotations; "
                "background methods must remain background and uncertainty must remain explicit. Phase-field is a "
                "method, not an exclusion keyword: retain studies that actually address the required architecture and properties.")
    if "readings" in corpus:
        corpus["readings"] = [{key: reading[key] for key in
                              ("reading_id", "paper_id", "title", "authors", "year", "doi") if key in reading}
                             for reading in corpus["readings"]]
    evidence = inputs.get("evidence") or {}
    original = evidence.get("records", [])
    frozen_count = len(original)
    scoped = {eid for section in (inputs.get("research_context") or {}).get("sections", []) for eid in section.get("evidence_ids", [])}
    if projected["stage"] == "plan" and scoped:
        original = [record for record in original if record["id"] in scoped]
        evidence["records"] = original
    evidence.pop("queries", None)  # Retrieval logs are provenance, not additional source evidence.
    if projected["stage"] != "plan":
        required = {eid for item in (inputs.get("draft") or {}).get("sentences", []) for eid in item.get("evidence_ids", [])}
        required.update(eid for claim in (inputs.get("plan") or {}).get("claims", []) for eid in claim.get("evidence_ids", []))
        required.update(projected.get("scope", {}).get("allowed_evidence_ids", []))
        if required:
            evidence["records"] = [record for record in original if record["id"] in required]
    elif encoded_size(projected) > budget:
        grouped = {}
        for record in original:
            grouped.setdefault(record["reading_id"], []).append(record)
        chosen, seen = [], set()
        # Repairs must see all evidence they already cited. A smaller context
        # must not strand an otherwise valid claim from the rejected proposal.
        previous = (projected.get("validation_feedback") or {}).get("previous_result") or {}
        claims = previous.get("claims") if isinstance(previous, dict) else None
        required = scoped | {eid for claim in (claims if isinstance(claims, list) else []) if isinstance(claim, dict)
                    for eid in (claim.get("evidence_ids") if isinstance(claim.get("evidence_ids"), list) else [])
                    if isinstance(eid, str)}
        for record in original:
            if record["id"] in required:
                chosen.append(record)
                seen.add(record["id"])
        # Keep a whole excerpt from every represented reading before adding more.
        for records in grouped.values():
            if any(record["id"] in seen for record in records):
                continue
            # Prefer the saved search order and a substantive original passage
            # to a short figure label or isolated numerical annotation.
            candidates = [record for record in records[:4] if 200 <= len(record["source_exact_span"]) <= 2000]
            first = candidates[0] if candidates else min(records[:4], key=lambda record: len(record["source_exact_span"]))
            chosen.append(first)
            seen.add(first["id"])
        evidence["records"] = chosen
        size = encoded_size(projected)
        for position in range(max((len(records) for records in grouped.values()), default=0)):
            for records in grouped.values():
                if position >= len(records):
                    continue
                record = records[position]
                cost = encoded_size(record) + 1
                if record["id"] not in seen and size + cost <= budget - 4000:
                    chosen.append(record)
                    seen.add(record["id"])
                    size += cost
    selected = evidence.get("records", original)
    projected["model_input_selection"] = {"frozen_evidence_count": frozen_count, "supplied_evidence_count": len(selected),
                                         "reading_count": len({r["reading_id"] for r in selected}),
                                         "context_budget_bytes": budget,
                                         "policy": "whole_source_excerpts; retain_original_ids_and_conditions"}
    projected["instructions"] += ("\nModel-input selection is supplied explicitly. Use only the exact evidence records included here. "
                                   "The application retains the complete frozen evidence. Missing evidence remains a gap; "
                                   "never infer facts from omitted excerpts or paper metadata.")
    return projected
