"""Fail-closed writing checks. Provenance and structure do not prove entailment."""
from __future__ import annotations

import re
import unicodedata
from typing import Any

from pydantic import BaseModel

from .schemas import ArgumentPlan, Audit, CorpusSnapshot, Draft, EvidenceContext, EvidenceRecord, ResearchContract
from .templates import get_template


IDENTITY_FIELDS = ("reading_id", "paper_id", "reading_paper_id", "pdf_sha256", "source_version_id",
                   "source_map_sha256", "knowledge_sha256")
QUANTITATIVE_CONDITIONS = ("metric", "unit", "population", "measurement_method", "experimental_conditions")
_FORBIDDEN_AUTHORITY = {"human_verified", "human_approved", "approved_by_human", "human_verification"}
_PLACEHOLDERS = {"todo", "tbd", "pending", "placeholder", "待补充", "待生成", "待撰写", "暂无", "...", "…"}
_NUMBER = r"[+\-−]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+\-−]?\d+)?"
_UNITS = ("百分比", "百分点", "毫秒", "微秒", "纳秒", "秒", "分钟", "小时", "千克", "毫克", "微克",
          "千米", "毫米", "厘米", "微米", "纳米", "帕", "伏", "安", "瓦", "焦耳", "倍", "例", "人",
          "GHz", "MHz", "kHz", "Hz", "GPa", "MPa", "kPa", "Pa", "mmHg", "°C", "◦C", "℃", "％", "%",
          "nm", "μm", "µm", "mm", "cm", "km", "m", "ms", "μs", "µs", "ns", "s", "min", "h",
          "kg", "mg", "μg", "µg", "g", "mL", "μL", "µL", "L", "mmol", "μmol", "µmol", "mol",
          "mM", "μM", "µM", "nM", "M", "mV", "V", "mA", "A", "kW", "W", "kJ", "J", "K")
_UNIT_ATOM = "(?:" + "|".join(re.escape(unit) for unit in sorted(_UNITS, key=len, reverse=True)) + ")"
_UNIT_POWER = r"(?:\^?[+\-−]?\d+|[⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻]+)"
# Consume compound units before their prefixes: 0.2 mm s−1 is a speed,
# not a claimed length of 0.2 mm. This recognizes spelling, not conversion.
_UNIT_EXPRESSION = (_UNIT_ATOM + _UNIT_POWER + "?(?:" +
                    r"\s*[/·⋅]\s*" + _UNIT_ATOM + _UNIT_POWER + "?|" +
                    r"\s+" + _UNIT_ATOM + _UNIT_POWER + ")*")
_QUANTITY = re.compile(
    r"(?<![\dA-Za-z_.])(?P<value>" + _NUMBER + r"(?:\s*[–~至±]\s*" + _NUMBER + r")?)\s*(?P<unit>" +
    _UNIT_EXPRESSION + r")(?![A-Za-zμµ/⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻^])"
)


def _bound_material_grade(match, text, claims, evidence=()):
    """Disambiguate approved material identifiers from physical quantities."""
    # A material identifier can be part of a scope/verification condition, not
    # just a field named "material". Only use conditions and original excerpts
    # already bound to these claims; never use the draft as its own authority.
    material = ' '.join([str(value) for claim in claims for value in claim['conditions'].values()]
                        + [item['source_exact_span'] for item in evidence])
    titanium = r'Ti[-‐‑–−]6Al[-‐‑–−]4V'
    if match['unit']=='V' and match['value']=='4' and re.search(titanium,material):
        return any(grade.start()<=match.start() and match.end()<=grade.end()
                   for grade in re.finditer(r'(?<![A-Za-z0-9])'+titanium+r'(?![A-Za-z0-9])',text))
    if match['unit'] != 'L' or not re.fullmatch(r'\d{3,4}', match['value']):return False
    if not re.search(r'(?<!\d)' + re.escape(match['value']) + r'\s*L(?![A-Za-z0-9])', material):
        return False
    before,after = text[max(0,match.start()-30):match.start()],text[match.end():match.end()+30]
    return bool(re.search(r'(?:不锈钢|stainless\s+steel)\s*$',before,re.I)
                or re.match(r'\s*(?:不锈钢|stainless\s+steel)',after,re.I)
                or (not re.search(r'\s',match.group()) and re.match(r'\s*(?:试样|样品|格架|晶格|specimens?\b|samples?\b|lattices?\b)',after,re.I)))


def _bound_symbolic_identifier(match, text, evidence):
    """The crystallographic label 3m is not a measured length of 3 metres."""
    if match.group()!='3m' and not re.fullmatch(r'3\s*(?:和|与|、|,|and)\s*3m',match.group(),re.I):return False
    before=text[max(0,match.start()-40):match.start()]
    if not re.search(r'(?:点群|point\s+groups?)\s*(?:3\s*(?:和|与|、|,|and)\s*)?$',before,re.I):return False
    return any(re.search(r'point\s+groups?\s*\(?\s*(?:3\s*(?:and|,)\s*)?3m(?![A-Za-z0-9])',
                         item['source_exact_span'],re.I) for item in evidence)


def _unit_spelling(value):
    # Canonicalize glyphs only, preserving dimension, sign, case and precision.
    # mm3 / mm³ and mathematical italic s / s are the same printed unit.
    return _quantity_spelling(unicodedata.normalize('NFKC',value)).replace('−','-')


def _quantity_spelling(value):
    compact=re.sub(r'\s','',value).replace('◦C','°C').replace('℃','°C')
    interval=re.fullmatch('('+_NUMBER+r')(?:–|~|～|至|to|-)('+_NUMBER+')',compact)
    # Only range notation changes. Endpoints, order, precision and units do not.
    return interval[1]+'–'+interval[2] if interval else compact


def _reject_authority(value: Any) -> None:
    if isinstance(value, dict):
        for key, child in value.items():
            if str(key).lower() in _FORBIDDEN_AUTHORITY:
                raise ValueError("HUMAN_AUTHORITY_FORBIDDEN: generation cannot make human decisions")
            _reject_authority(child)
    elif isinstance(value, list):
        for child in value:
            _reject_authority(child)


def _model(cls, value):
    if isinstance(value, BaseModel):
        value = value.model_dump(mode="json")
    _reject_authority(value)
    if isinstance(value,dict) and value.get('quality_contract_version')=='review-quality-1':
        from .quality import QualityPlan,QualityAudit
        cls={ArgumentPlan:QualityPlan,Audit:QualityAudit}.get(cls,cls)
    model = cls.model_validate(value)
    return model.model_dump(mode="json")


def _prose(value: str, label: str) -> None:
    if not value.strip() or value.strip().lower() in _PLACEHOLDERS:
        raise ValueError(f"EMPTY_PROSE: {label}")


def _unique(values: list, label: str) -> None:
    if len(set(values)) != len(values):
        raise ValueError(f"DUPLICATE_ID: {label}")


def _index(values: list[dict], label: str, key="id") -> dict[str, dict]:
    _unique([value[key] for value in values], label)
    return {value[key]: value for value in values}


def _links(values: list[str], available, label: str, *, nonempty=False) -> None:
    _unique(values, label)
    if nonempty and not values:
        raise ValueError(f"EVIDENCE_REQUIRED: {label}")
    unknown = set(values) - set(available)
    if unknown:
        raise ValueError(f"UNKNOWN_REFERENCE: {label}: {sorted(unknown)}")


def _budget(value: dict, label: str) -> None:
    if value["min_chars"] > value["max_chars"]:
        raise ValueError(f"CHAR_BUDGET_INVALID: {label}")


def count_chars(text: str) -> int:
    """Count non-whitespace Unicode characters; generated citation markers are disallowed."""
    return len(re.sub(r"\s", "", text))


def validate_contract(contract: dict) -> dict:
    result = _model(ResearchContract, contract)
    _prose(result["question"], "question")
    for key in ("scope_in", "scope_out", "comparison_dimensions"):
        _unique(result[key], key)
        for value in result[key]:
            _prose(value, key)
    return result


def validate_corpus(corpus: dict) -> dict:
    result = _model(CorpusSnapshot, corpus)
    _index(result["readings"], "readings", "reading_id")
    return result


def _records(evidence) -> list:
    if isinstance(evidence, dict):
        if "records" in evidence:
            if set(evidence) - {"records", "queries", "gaps"}:
                raise ValueError("EVIDENCE_INVALID: unsupported envelope fields")
            evidence = evidence["records"]
        else:
            for key, value in evidence.items():
                if not isinstance(value, dict) or value.get("id") != key:
                    raise ValueError("EVIDENCE_INVALID: map key must equal record id")
            evidence = list(evidence.values())
    if not isinstance(evidence, list):
        raise ValueError("EVIDENCE_INVALID: expected records list or id map")
    return evidence


def validate_evidence(evidence, corpus: dict | None = None) -> list[dict]:
    """Validate supplied anchors against a frozen inventory, not against the PDF bytes.

    LibraryGateway verifies exact source text. Index-only rebuilding is permitted:
    an evidence record keeps the actual retrieval fingerprint, while source and
    knowledge hashes must still match the frozen reading snapshot.
    """
    from .schemas import PdfEvidenceRecord
    result = [_model(PdfEvidenceRecord if isinstance(value,dict) and value.get("source_kind")=="pdf" else EvidenceRecord, value)
              for value in _records(evidence)]
    _index(result, "evidence")
    if corpus is not None:
        readings = _index(validate_corpus(corpus)["readings"], "readings", "reading_id")
        for record in result:
            snapshot = readings.get(record["reading_id"])
            if snapshot is None:
                raise ValueError(f"READING_UNKNOWN: {record['reading_id']}")
            for key in IDENTITY_FIELDS:
                if record[key] != snapshot[key]:
                    raise ValueError(f"EVIDENCE_VERSION_MISMATCH: {record['id']}.{key}")
    return result


def _acyclic(items: dict[str, dict], field: str, label: str) -> None:
    visiting, complete = set(), set()

    def visit(key):
        if key in visiting:
            raise ValueError(f"CYCLIC_DEPENDENCY: {label}: {key}")
        if key in complete:
            return
        visiting.add(key)
        for child in items[key][field]:
            visit(child)
        visiting.remove(key)
        complete.add(key)

    for key in items:
        visit(key)


def _validate_numerical_facts(claims: dict[str, dict], evidence: dict[str, dict]) -> None:
    facts, owners = {}, {}
    for claim in claims.values():
        for fact in claim["numerical_facts"]:
            if fact["id"] in facts:
                raise ValueError("DUPLICATE_ID: numerical_facts")
            facts[fact["id"]], owners[fact["id"]] = fact, claim
            _links(fact["evidence_ids"], claim["evidence_ids"], fact["id"], nonempty=True)
            _links(fact["evidence_ids"], evidence, fact["id"], nonempty=True)
            _prose(fact["value"], fact["id"])
            if fact.get('visual_source') and fact['kind']!='visual_reported':raise ValueError('VISUAL_SOURCE_KIND_MISMATCH')
            if fact.get('quantity'):
                from .quantities import validate_descriptor
                validate_descriptor(fact)
            if fact["kind"] == "reported":
                if fact["source_value"] is None or fact["source_unit"] is None:
                    raise ValueError(f"NUMERICAL_SOURCE_REQUIRED: {fact['id']}")
                if fact["value"] != fact["source_value"] or fact["unit"] != fact["source_unit"]:
                    raise ValueError(f"NUMERICAL_TRANSFORMATION_UNDECLARED: {fact['id']}")
                # A following full stop ends a sentence; a dot followed by a
                # digit continues a numeric token and cannot be truncated.
                value_pattern = r"(?<![\d.eE+\-−])" + re.escape(fact["source_value"]) + r"(?![\deE]|\.\d)"
                unit_pattern = r"(?<![^\W\d_])" + re.escape(fact["source_unit"]) + r"(?![^\W\d_])"
                if not fact["source_value"] or not any(
                    re.search(value_pattern, evidence[eid]["source_exact_span"]) and
                    (not fact["source_unit"] or re.search(unit_pattern, evidence[eid]["source_exact_span"]))
                    for eid in fact["evidence_ids"]
                ):
                    raise ValueError(f"NUMERICAL_SOURCE_MISMATCH: {fact['id']}")
                if fact["input_fact_ids"] or fact["calculation"] is not None:
                    raise ValueError(f"NUMERICAL_KIND_MISMATCH: {fact['id']}")
            elif fact['kind']=='visual_reported':
                if not fact.get('visual_source') or fact['value']!=fact['source_value'] or fact['unit']!=fact['source_unit']:
                    raise ValueError('VISUAL_QUANTITY_SOURCE_REQUIRED: '+fact['id'])
                if fact['input_fact_ids'] or fact['calculation'] is not None:raise ValueError('NUMERICAL_KIND_MISMATCH: '+fact['id'])
            else:
                if fact["source_value"] is not None or fact["source_unit"] is not None:
                    raise ValueError(f"DERIVED_VALUE_NOT_SOURCE: {fact['id']}")
                if not fact["calculation"] or not fact["input_fact_ids"]:
                    raise ValueError(f"CALCULATION_REQUIRED: {fact['id']}")
                if claim["kind"] != "system_inference" or "derived_quantity" not in claim["risk_flags"]:
                    raise ValueError(f"DERIVED_RISK_REQUIRED: {fact['id']}")
    for fact in facts.values():
        _links(fact["input_fact_ids"], facts, fact["id"])
        for input_id in fact["input_fact_ids"]:
            input_claim = owners[input_id]
            owner = owners[fact["id"]]
            if input_claim["id"] != owner["id"] and input_claim["id"] not in owner["premise_claim_ids"]:
                raise ValueError(f"CALCULATION_PREMISE_REQUIRED: {fact['id']}")
            if not set(facts[input_id]["evidence_ids"]).issubset(fact["evidence_ids"]):
                raise ValueError(f"CALCULATION_EVIDENCE_MISSING: {fact['id']}")
    _acyclic(facts, "input_fact_ids", "numerical_facts")


def validate_plan(plan: dict, evidence, corpus: dict, contract: dict, *, templates=None) -> dict:
    result = _model(ArgumentPlan, plan)
    from .outline import validate_outline
    validate_outline(result)
    contract = validate_contract(contract)
    corpus = validate_corpus(corpus)
    records = _index(validate_evidence(evidence, corpus), "evidence")
    readings = _index(corpus["readings"], "readings", "reading_id")
    claims = _index(result["claims"], "claims")
    relations = _index(result["relations"], "relations")
    paragraphs = _index(result["paragraphs"], "paragraphs")
    _index(result["contexts"], "contexts")
    all_sentences = [sentence for paragraph in paragraphs.values() for sentence in paragraph["sentences"]]
    _index(all_sentences, "sentences")
    for context in result["contexts"]:
        _links(context["evidence_ids"], records, context["id"], nonempty=True)
        _prose(context["summary"], context["id"])
    for claim in claims.values():
        _prose(claim["text"], claim["id"])
        _links(claim["evidence_ids"], records, claim["id"], nonempty=True)
        _links(claim["premise_claim_ids"], claims, claim["id"])
        if any(records[eid]["source_type"] == "reference" for eid in claim["evidence_ids"]):
            raise ValueError(f"REFERENCE_IS_NOT_FINDING_EVIDENCE: {claim['id']}")
        if claim["kind"] in {"system_synthesis", "system_inference"} and not claim["premise_claim_ids"]:
            raise ValueError(f"PREMISES_REQUIRED: {claim['id']}")
        if claim["premise_claim_ids"]:
            premise_evidence = {eid for cid in claim["premise_claim_ids"] for eid in claims[cid]["evidence_ids"]}
            if not premise_evidence.issubset(claim["evidence_ids"]):
                raise ValueError(f"PREMISE_EVIDENCE_MISSING: {claim['id']}")
    _acyclic(claims, "premise_claim_ids", "claims")
    _validate_numerical_facts(claims, records)
    for relation in relations.values():
        _links([relation["source_claim_id"], relation["target_claim_id"]], claims, relation["id"])
        endpoints = [claims[relation[key]] for key in ("source_claim_id", "target_claim_id")]
        expected = {eid for claim in endpoints for eid in claim["evidence_ids"]}
        _links(relation["evidence_ids"], expected, relation["id"], nonempty=True)
        if any(not set(claim["evidence_ids"]).intersection(relation["evidence_ids"]) for claim in endpoints):
            raise ValueError(f"RELATION_EVIDENCE_MISSING: {relation['id']}")
        _prose(relation["rationale"], relation["id"])
        if relation["kind"] == "comparable":
            if relation["comparable"] is None or not relation["comparison_dimensions"]:
                raise ValueError(f"COMPARABILITY_REQUIRED: {relation['id']}")
    role_keys = []
    included = {}
    for role in result["paper_roles"]:
        _links([role["reading_id"]], readings, "paper_role.reading_id")
        _links([role["paragraph_id"]], paragraphs, "paper_role.paragraph_id")
        key = (role["reading_id"], role["paragraph_id"])
        role_keys.append(key)
        _links(role["evidence_ids"], records, "paper_role.evidence_ids")
        if any(records[eid]["reading_id"] != role["reading_id"] for eid in role["evidence_ids"]):
            raise ValueError("PAPER_ROLE_EVIDENCE_MISMATCH")
        _budget(role, "paper_role")
        for score in role["scores"].values():
            _prose(score["reason"], "paper_role.score.reason")
        if role["inclusion"] == "included":
            if role["evidence_status"] == "missing" or not role["evidence_ids"]:
                raise ValueError("INCLUDED_ROLE_NEEDS_EVIDENCE")
            included[key] = role
    _unique(role_keys, "paper_roles")
    for paragraph in paragraphs.values():
        _prose(paragraph["question"], paragraph["id"])
        _prose(paragraph["intent"], paragraph["id"])
        template = get_template(paragraph["template_id"], templates)
        functions = {sentence["function"] for sentence in paragraph["sentences"]}
        if not functions.issubset(template["functions"]) or not set(template["required_functions"]).issubset(functions):
            raise ValueError(f"TEMPLATE_FUNCTIONS_INVALID: {paragraph['id']} uses {template['id']}; "
                             f"create a separate planned sentence for each missing function "
                             f"{sorted(set(template['required_functions'])-functions)}; allowed={template['functions']}")
        for sentence in paragraph["sentences"]:
            _budget(sentence, sentence["id"])
            _links(sentence["claim_ids"], claims, sentence["id"], nonempty=True)
            _links(sentence["evidence_ids"], records, sentence["id"], nonempty=True)
            _links(sentence["relation_ids"], relations, sentence["id"])
            allowed = {eid for cid in sentence["claim_ids"] for eid in claims[cid]["evidence_ids"]}
            if set(sentence["evidence_ids"]) != allowed:
                raise ValueError(f"SENTENCE_CLAIM_EVIDENCE_MISMATCH: {sentence['id']}")
            if set(sentence["citation_intents"]) != set(sentence["evidence_ids"]):
                raise ValueError(f"CITATION_INTENT_MISMATCH: {sentence['id']}")
            for rid in sentence["relation_ids"]:
                relation = relations[rid]
                if not {relation["source_claim_id"], relation["target_claim_id"]}.issubset(sentence["claim_ids"]):
                    raise ValueError(f"SENTENCE_RELATION_MISMATCH: {sentence['id']}")
            if sentence["function"] == "compare" and not sentence["relation_ids"]:
                raise ValueError(f"COMPARISON_RELATION_REQUIRED: {sentence['id']}")
            comparable_relations = [relations[rid] for rid in sentence["relation_ids"] if relations[rid]["kind"] == "comparable"]
            if sentence["comparison_mode"] != "qualitative" and sentence["function"] != "compare":
                raise ValueError(f"COMPARISON_MODE_INVALID: {sentence['id']}")
            if sentence["comparison_mode"] == "not_comparable" and not any(
                relation["comparable"] is False for relation in comparable_relations
            ):
                raise ValueError(f"NOT_COMPARABLE_RELATION_REQUIRED: {sentence['id']}")
            if sentence["comparison_mode"] == "quantitative_ranking":
                if not comparable_relations or any(relation["comparable"] is not True for relation in comparable_relations):
                    raise ValueError(f"QUANTITATIVE_COMPARABILITY_REQUIRED: {sentence['id']}")
                required = set(QUANTITATIVE_CONDITIONS) | set(contract["comparison_dimensions"])
                for relation in comparable_relations:
                    if not required.issubset(relation["conditions"]) or any(
                        relation["conditions"][key] in (None, "", [], {}) for key in required
                    ):
                        raise ValueError(f"QUANTITATIVE_COMPARABILITY_REQUIRED: {relation['id']}")
                    for key in required:
                        left, right = claims[relation["source_claim_id"]], claims[relation["target_claim_id"]]
                        if key in left["conditions"] and key in right["conditions"] and left["conditions"][key] != right["conditions"][key]:
                            raise ValueError(f"QUANTITATIVE_CONDITION_CONFLICT: {relation['id']}.{key}")
            nested = any(key in sentence["claim_ids"] for key in sentence["required_conditions"])
            for cid in sentence["claim_ids"]:
                actual_conditions = sentence["required_conditions"].get(cid, {}) if nested else sentence["required_conditions"]
                if not isinstance(actual_conditions, dict):
                    raise ValueError(f"SENTENCE_CONDITION_INVALID: {sentence['id']}.{cid}")
                for key, value in claims[cid]["conditions"].items():
                    if key not in actual_conditions or actual_conditions[key] != value:
                        raise ValueError(f"SENTENCE_CONDITION_MISSING: {sentence['id']}.{cid}.{key}")
            for eid in sentence["evidence_ids"]:
                role = included.get((records[eid]["reading_id"], paragraph["id"]))
                if role is None or eid not in role["evidence_ids"]:
                    raise ValueError(f"SENTENCE_ROLE_MISSING: {sentence['id']}: {eid}")
    quality=result.get('quality_contract_version')=='review-quality-1'
    if quality:
        if any(s['min_chars']!=0 for s in all_sentences):raise ValueError('QUALITY_UNIT_MINIMUM_MUST_BE_ZERO')
        if any(p['target_min_chars']>p['target_max_chars'] for p in result['paragraphs']):raise ValueError('PARAGRAPH_BUDGET_INVALID')
        if sum(p['target_min_chars'] for p in result['paragraphs'])>contract['target_max_chars'] or sum(p['target_max_chars'] for p in result['paragraphs'])<contract['target_min_chars']:
            raise ValueError('PLAN_CHAR_BUDGET_IMPOSSIBLE')
    elif sum(sentence["min_chars"] for sentence in all_sentences) > contract["target_max_chars"] or sum(
        sentence["max_chars"] for sentence in all_sentences
    ) < contract["target_min_chars"]:
        raise ValueError("PLAN_CHAR_BUDGET_IMPOSSIBLE")
    from .budgets import validate_role_budgets
    if not quality:validate_role_budgets(result, list(records.values()))
    from .paper_count import require_paper_count
    require_paper_count(all_sentences, list(records.values()), contract, corpus)
    return result


def validate_draft(draft: dict, plan: dict, evidence) -> dict:
    result = _model(Draft, draft)
    plan = _model(ArgumentPlan, plan)
    records = _index(validate_evidence(evidence), "evidence")
    sentences = [sentence for paragraph in plan["paragraphs"] for sentence in paragraph["sentences"]]
    planned = _index(sentences, "planned sentences")
    actual = _index(result["sentences"], "draft sentences")
    if list(actual) != list(planned):
        raise ValueError("DRAFT_PLAN_COVERAGE_MISMATCH: sentence IDs and order must match plan")
    for sentence in actual.values():
        _prose(sentence["text"], sentence["id"])
        if any(unicodedata.category(char) == 'Cf' for char in sentence['text']):
            raise ValueError(f"INVISIBLE_PROSE_CHARACTERS: {sentence['id']}: remove hidden format characters; use readable supported prose")
        expected = planned[sentence["id"]]
        for key in ("claim_ids", "evidence_ids", "citation_intents"):
            if sentence[key] != expected[key]:
                raise ValueError(f"DRAFT_PLAN_LINK_MISMATCH: {sentence['id']}.{key}")
        _links(sentence["evidence_ids"], records, sentence["id"], nonempty=True)
        if not expected["min_chars"] <= count_chars(sentence["text"]) <= expected["max_chars"]:
            raise ValueError(f"DRAFT_CHAR_BUDGET: {sentence['id']}")
        if re.search(r"\[\s*(?:Citation\s*)?\d+(?:\s*[,;，]\s*\d+)*\s*\]|\[LLM MEMORY|@cite_|\\cite\{", sentence["text"], re.I):
            raise ValueError(f"UNMANAGED_CITATION: {sentence['id']}")
    # Split a multi-source sentence equally across its cited reading versions;
    # this deterministic accounting is a discussion budget, not evidence weight.
    for paragraph in ([] if plan.get('quality_contract_version')=='review-quality-1' else plan["paragraphs"]):
        allocation = {}
        for planned_sentence in paragraph["sentences"]:
            sentence = actual[planned_sentence["id"]]
            sources = {records[eid]["reading_id"] for eid in sentence["evidence_ids"]}
            for rid in sources:
                allocation[rid] = allocation.get(rid, 0) + count_chars(sentence["text"]) / len(sources)
        for role in plan["paper_roles"]:
            if role["paragraph_id"] == paragraph["id"] and role["inclusion"] == "included":
                used = allocation.get(role["reading_id"], 0)
                if not role["min_chars"] <= used <= role["max_chars"]:
                    raise ValueError(f"DRAFT_ROLE_BUDGET: {paragraph['id']}.{role['reading_id']}: {used:g}")
    return result


def validate_audit(audit: dict, draft: dict) -> dict:
    result = _model(Audit, audit)
    sentences = _index(_model(Draft, draft)["sentences"], "draft sentences")
    findings = _index(result["sentences"], "audit sentences", "sentence_id")
    if set(findings) != set(sentences):
        raise ValueError("AUDIT_COVERAGE_MISMATCH: every draft sentence needs one finding")
    for finding in findings.values():
        _prose(finding["reason"], finding["sentence_id"])
        expected = sentences[finding["sentence_id"]]["evidence_ids"]
        _links(finding["evidence_ids"], expected, finding["sentence_id"], nonempty=True)
        if set(finding["evidence_ids"]) != set(expected):
            raise ValueError(f"AUDIT_EVIDENCE_COVERAGE: {finding['sentence_id']}")
        if finding["verdict"] == "supported" and finding["issues"]:
            raise ValueError(f"AUDIT_VERDICT_CONFLICT: {finding['sentence_id']}")
    return result


def merge_audit_findings(audit,draft,plan,evidence):
    """Preserve model findings and add deterministic failures without approving them."""
    value=validate_audit(audit,draft)
    rules=deterministic_findings(draft,plan,evidence)
    by_id={item['sentence_id']:item for item in value['sentences']}
    severity={'supported':0,'needs_review':1,'unsupported':2}
    for finding in rules:
        item=by_id[finding['sentence_id']]
        verdict='unsupported' if 'unstructured_quantity' in finding['risk_flags'] else finding['verdict']
        if severity[verdict]>severity[item['verdict']]:item['verdict']=verdict
        item['reason']+=' | Rule check: '+finding['reason']
        item['issues']=list(dict.fromkeys(item['issues']+finding['issues']))
        item['risk_flags']=sorted(set(item['risk_flags']+finding['risk_flags']))
        if value.get('quality_contract_version')=='review-quality-1':
            numeric=bool(set(finding['risk_flags'])&{'unstructured_quantity','numerical_fact_mismatch'})
            detail={'category':'numerical_binding' if numeric else 'human_judgment',
                    'action':'plan_proposal' if numeric else 'human_judgment','reason':'; '.join(finding['issues'])}
            if detail not in item['issue_details']:item['issue_details'].append(detail)
    return value


def deterministic_findings(draft: dict, plan: dict, evidence) -> list[dict]:
    """Return partial machine audit findings, never successful semantic verdicts.

    Recognized numerical quantities are checked against *this sentence's* claim
    facts. Bare years and Chinese ordinals are deliberately not quantity matches.
    Other mathematics, paraphrases and entailment still require semantic review.
    The service must preserve these findings when merging a model's audit.
    """
    draft = _model(Draft, draft)
    plan = _model(ArgumentPlan, plan)
    records = _index(validate_evidence(evidence), "evidence")
    claims = _index(plan["claims"], "claims")
    planned = _index([s for p in plan["paragraphs"] for s in p["sentences"]], "sentences")
    _validate_numerical_facts(claims, records)
    findings = []
    for sentence in draft["sentences"]:
        if sentence["id"] not in planned:
            raise ValueError(f"UNKNOWN_REFERENCE: {sentence['id']}")
        _links(sentence["claim_ids"], claims, sentence["id"], nonempty=True)
        _links(sentence["evidence_ids"], records, sentence["id"], nonempty=True)
        facts = [fact for cid in sentence["claim_ids"] for fact in claims[cid]["numerical_facts"]]
        # PDF temperature glyph variants are typographic, not unit conversion.
        normalize = _quantity_spelling
        declared = {(normalize(fact["value"]), _unit_spelling(fact["unit"])) for fact in facts}
        bound_records = [records[eid] for eid in sentence['evidence_ids']]
        flags, issues, verdict = [], [], "needs_review"
        from .quantities import iter_quantities,matches as quantity_matches
        match_stream=iter_quantities(sentence['text']) if plan.get('quality_contract_version')=='review-quality-1' else _QUANTITY.finditer(sentence['text'])
        for match in match_stream:
            if (_bound_material_grade(match, sentence['text'], [claims[cid] for cid in sentence['claim_ids']], bound_records)
                    or _bound_symbolic_identifier(match, sentence['text'], bound_records)):
                continue
            quantity = (normalize(match["value"]), _unit_spelling(match["unit"]))
            if quantity in declared and plan.get('quality_contract_version')!='review-quality-1':
                continue
            if any(quantity_matches(match,sentence['text'],fact) for fact in facts):
                continue
            if any(quantity[0] == value or quantity[1] == unit for value, unit in declared):
                flags.append("numerical_fact_mismatch")
                issues.append(f"数量 {match.group().strip()} 与本句计划中绑定的数值或单位不一致。")
                verdict = "unsupported"
            else:
                flags.append("unstructured_quantity")
                issues.append(f"数量 {match.group().strip()} 尚未绑定本句Claim的NumericalFact，需核对原文。")
        for cid in sentence["claim_ids"]:
            if any(fact["kind"] == "derived" for fact in claims[cid]["numerical_facts"]):
                flags.append("derived_quantity")
                issues.append("衍生量的输入、计算和解释需要独立复核；原文定位不验证计算正确性。")
        if planned[sentence["id"]]["comparison_mode"] == "quantitative_ranking":
            flags.append("quantitative_comparison")
            issues.append("定量排序需核查来源的实际可比性；声明的统一条件仅通过了结构校验。")
        if flags:
            findings.append({"sentence_id": sentence["id"], "verdict": verdict,
                             "reason": "规则检查发现需独立核对的数值或比较，不能由引用格式通过替代语义审查。",
                             "evidence_ids": sentence["evidence_ids"], "risk_flags": sorted(set(flags)),
                             "issues": list(dict.fromkeys(issues))})
    return findings
