"""Pre-evidence planning and section-level screening contracts."""
from typing import Literal
from pydantic import Field
from review_writing.schemas import StrictModel, NonEmpty, StrictInt
from review_writing.store import digest


class EvidenceNeed(StrictModel):
    id: NonEmpty
    description: NonEmpty
    kind: Literal["general", "background", "method", "mechanism", "performance", "comparison", "limitation"]
    min_papers: StrictInt = Field(default=1, ge=1, le=10)


class ResearchNode(StrictModel):
    id: NonEmpty
    level: StrictInt = Field(ge=1, le=4)
    title: NonEmpty
    summary: NonEmpty
    question: NonEmpty
    needs: list[EvidenceNeed] = Field(default_factory=list)
    queries_zh: list[NonEmpty] = Field(default_factory=list, max_length=3)
    queries_en: list[NonEmpty] = Field(default_factory=list, max_length=3)


class ResearchOutline(StrictModel):
    nodes: list[ResearchNode] = Field(min_length=1, max_length=100)


class PaperDecision(StrictModel):
    reading_id: NonEmpty
    classification: Literal["direct", "background", "needs_review", "excluded"]
    need_ids: list[NonEmpty]
    reason: NonEmpty
    supports: NonEmpty
    cannot_support: NonEmpty
    evidence_ids: list[NonEmpty]


class NeedCoverage(StrictModel):
    need_id: NonEmpty
    status: Literal["supported", "partial", "missing"]
    reason: NonEmpty
    evidence_ids: list[NonEmpty]


class SectionScreen(StrictModel):
    decisions: list[PaperDecision]


class CandidateDecision(StrictModel):
    paper_id: NonEmpty
    classification: Literal["direct", "background", "needs_review", "excluded"]
    need_ids: list[NonEmpty]
    reason: NonEmpty
    metadata_quotes: list[NonEmpty]


class CandidateScreen(StrictModel):
    decisions: list[CandidateDecision]


class SectionCoverage(StrictModel):
    coverage: list[NeedCoverage]


MODELS = {"outline": ResearchOutline, "section_screen": SectionScreen, "candidate_screen": CandidateScreen, "section_coverage": SectionCoverage}


def validate_outline(value):
    value = ResearchOutline.model_validate(value).model_dump()
    previous, ids, needs = 0, set(), set()
    for i, node in enumerate(value["nodes"]):
        if node["id"] in ids or node["level"] > previous + 1:
            raise ValueError("OUTLINE_INVALID: 标题 ID 必须唯一，层级从一级开始且不能跳级")
        ids.add(node["id"]); previous = node["level"]
        leaf = i + 1 == len(value["nodes"]) or value["nodes"][i + 1]["level"] <= node["level"]
        if leaf and not node["needs"]:
            raise ValueError("OUTLINE_NEEDS_REQUIRED: 每个末级章节需要明确证据需求")
        if node["needs"] and not (node["queries_zh"] or node["queries_en"]):
            raise ValueError("OUTLINE_QUERY_REQUIRED")
        for need in node["needs"]:
            if need["id"] in needs:
                raise ValueError("DUPLICATE_NEED_ID")
            needs.add(need["id"])
    if max(n["level"] for n in value["nodes"]) < 2:
        raise ValueError("OUTLINE_HIERARCHY_REQUIRED: 至少包含章和节，最多四级")
    return value


def requirements(outline, contract, profile_hash):
    ancestors, result = [], []
    for node in outline["nodes"]:
        ancestors = ancestors[:node["level"] - 1]
        ancestors.append({k: node[k] for k in ("id", "title", "summary", "question")})
        if node["needs"]:
            requirement = {"node_id": node["id"], "ancestors": list(ancestors), "needs": node["needs"],
                           "queries_zh": node["queries_zh"], "queries_en": node["queries_en"], "contract": contract}
            result.append({**requirement, "hash": digest([requirement, profile_hash])})
    return result


def validate_screen(stage, result, inputs):
    coverage_stage = stage == "section_coverage"
    result = MODELS[stage].model_validate(result).model_dump()
    if coverage_stage:
        result = {**result, **SectionScreen.model_validate({"decisions":inputs["decisions"]}).model_dump()}
    needs = {n["id"]: n for n in inputs["requirement"]["needs"]}
    key = "paper_id" if stage == "candidate_screen" else "reading_id"
    candidates = {p[key]: p for p in inputs["candidates"]}
    decisions = {p[key]: p for p in result["decisions"]}
    if len(decisions) != len(result["decisions"]) or set(decisions) != set(candidates):
        raise ValueError("SCREEN_CANDIDATES_MISMATCH: 每篇候选必须恰好判断一次")
    records = {r["id"]: r for r in inputs.get("evidence", [])}
    for rid, decision in decisions.items():
        if not set(decision["need_ids"]) <= needs.keys():
            raise ValueError("UNKNOWN_NEED_ID")
        usable = decision["classification"] in {"direct", "background"}
        if usable and not decision["need_ids"]:
            raise ValueError("SCREEN_NEED_REQUIRED")
        if stage == "candidate_screen":
            paper = candidates[rid]
            metadata = "\n".join(str(paper.get(k) or "") for k in ("title", "abstract"))
            if any(q not in metadata for q in decision["metadata_quotes"]):
                raise ValueError("METADATA_QUOTE_MISMATCH")
            if usable and (not isinstance(paper.get("abstract"),str) or not paper["abstract"].strip() or not decision["metadata_quotes"]):
                raise ValueError("CANDIDATE_ABSTRACT_REQUIRED: 摘要缺失的候选保留待核查")
        else:
            for eid in decision["evidence_ids"]:
                if eid not in records or records[eid]["reading_id"] != rid or records[eid]["source_type"] == "reference":
                    allowed = [e["id"] for e in records.values() if e["reading_id"] == rid and e["source_type"] != "reference"]
                    raise ValueError(f"SCREEN_EVIDENCE_MISMATCH: reading_id={rid}; invalid={eid}; allowed={allowed}")
            if usable and not decision["evidence_ids"]:
                raise ValueError("SCREEN_EVIDENCE_REQUIRED")
    if coverage_stage:
        coverage = {c["need_id"]: c for c in result["coverage"]}
        if len(coverage) != len(result["coverage"]) or set(coverage) != set(needs):
            raise ValueError("SCREEN_COVERAGE_MISMATCH")
        for nid, item in coverage.items():
            from .coverage_policy import coverage_evidence_policy
            policy = coverage_evidence_policy(needs[nid], result['decisions'])
            allowed = set(policy['supported' if item['status']=='supported' else 'contextual'])
            if not set(item["evidence_ids"]) <= allowed:
                raise ValueError(f"COVERAGE_EVIDENCE_MISMATCH: need_id={nid}; allowed={sorted(allowed)}; actual={item['evidence_ids']}")
            if item["status"] == "supported":
                papers = {records[eid]["paper_id"] for eid in item["evidence_ids"]}
                minimum = policy['minimum_papers']
                if len(papers) < minimum:
                    raise ValueError(f"COVERAGE_INSUFFICIENT_PAPERS: need_id={nid}; minimum={minimum}; actual={len(papers)}. Use partial/missing when insufficient; bibliography entries are not inspected papers.")
    return {"coverage":result["coverage"]} if coverage_stage else result
