"""Versioned writing contracts; models describe provenance, never human approval."""
from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr, field_validator, model_validator


SCHEMA_VERSION = "review-writing-1.0"
NonEmpty = Annotated[StrictStr, Field(min_length=1, pattern=r"\S")]
Digest = Annotated[StrictStr, Field(pattern=r"^[a-f0-9]{64}$")]
Origin = Literal["author_report", "author_hypothesis", "system_synthesis", "system_inference"]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, validate_default=True, allow_inf_nan=False)


class ResearchContract(StrictModel):
    question: NonEmpty
    scope_in: list[NonEmpty] = Field(min_length=1)
    scope_out: list[NonEmpty] = Field(default_factory=list)
    comparison_dimensions: list[NonEmpty] = Field(default_factory=list)
    target_min_chars: StrictInt = Field(default=1500, ge=1)
    target_max_chars: StrictInt = Field(default=2000, ge=1)
    min_papers: StrictInt = Field(default=0, ge=0)
    language: Literal["zh", "en"] = "zh"
    max_auto_revisions: StrictInt = Field(default=2, ge=0, le=2)

    @model_validator(mode="after")
    def check_range(self):
        if self.target_min_chars > self.target_max_chars:
            raise ValueError("target_min_chars must not exceed target_max_chars")
        return self


class ReadingSnapshot(StrictModel):
    reading_id: NonEmpty
    paper_id: NonEmpty
    reading_paper_id: NonEmpty
    pdf_sha256: Digest
    source_version_id: NonEmpty
    source_map_sha256: Digest
    knowledge_sha256: Digest
    index_fingerprint: NonEmpty
    title: StrictStr = ""
    authors: list[StrictStr] = Field(default_factory=list)
    year: StrictInt | None = None
    doi: StrictStr | None = None
    processing_version: StrictStr = ""
    metadata: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def check_pdf_version(self):
        if self.source_version_id != "sha256:" + self.pdf_sha256:
            raise ValueError("source_version_id must match pdf_sha256")
        return self


class PdfSnapshot(ReadingSnapshot):
    """The legacy selection field carries a typed PDF selector, never a reading record."""
    source_kind: Literal["pdf"]
    file_id: NonEmpty
    reading_paper_id: None = None
    source_map_sha256: None = None
    knowledge_sha256: None = None

    @model_validator(mode="after")
    def check_selector(self):
        if self.reading_id != "pdf:" + self.file_id + "@" + self.pdf_sha256:
            raise ValueError("PDF_SELECTOR_MISMATCH")
        return self


class CorpusSnapshot(StrictModel):
    schema_version: Literal["review-writing-1.0"] = SCHEMA_VERSION
    readings: list[ReadingSnapshot | PdfSnapshot] = Field(min_length=1)


class EvidenceRecord(StrictModel):
    id: NonEmpty
    reading_id: NonEmpty
    paper_id: NonEmpty
    reading_paper_id: NonEmpty
    pdf_sha256: Digest
    source_version_id: NonEmpty
    source_map_sha256: Digest
    knowledge_sha256: Digest
    node_id: NonEmpty
    card_id: NonEmpty | None = None
    node_char_span: list[StrictInt] = Field(min_length=2, max_length=2)
    source_exact_span: NonEmpty
    page: StrictInt = Field(ge=1)
    bbox: list[float] = Field(min_length=4, max_length=4)
    index_fingerprint: NonEmpty
    source_type: Literal["full_text", "abstract", "reference"] = "full_text"
    origin: Origin | None = None
    conditions: list[NonEmpty] = Field(default_factory=list)

    @field_validator("bbox", mode="before")
    @classmethod
    def numeric_box(cls, value):
        if not isinstance(value, list) or any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in value):
            raise ValueError("bbox must be a list of four finite numbers")
        return value

    @model_validator(mode="after")
    def check_anchor(self):
        start, end = self.node_char_span
        if start < 0 or end <= start or end - start != len(self.source_exact_span):
            raise ValueError("node_char_span length must equal source_exact_span length")
        if self.source_version_id != "sha256:" + self.pdf_sha256:
            raise ValueError("source_version_id must match pdf_sha256")
        x0, y0, x1, y1 = self.bbox
        if x0 < 0 or y0 < 0 or x1 <= x0 or y1 <= y0:
            raise ValueError("bbox must have positive area and nonnegative coordinates")
        return self


class PdfEvidenceRecord(EvidenceRecord):
    source_kind: Literal["pdf"]
    file_id: NonEmpty
    block: StrictInt = Field(ge=0)
    reading_paper_id: None = None
    source_map_sha256: None = None
    knowledge_sha256: None = None
    card_id: None = None

    @model_validator(mode="after")
    def check_pdf_anchor(self):
        if self.reading_id!="pdf:"+self.file_id+"@"+self.pdf_sha256 or self.node_id!=self.id:
            raise ValueError("PDF_EVIDENCE_SELECTOR_MISMATCH")
        return self


class EvidenceContext(StrictModel):
    id: NonEmpty
    question: NonEmpty
    evidence_ids: list[NonEmpty] = Field(min_length=1)
    summary: NonEmpty
    relevance: StrictInt | None = Field(default=None, ge=0, le=4)


class NumericalFact(StrictModel):
    """Source literals and derived values stay separate; calculations are not executed."""
    id: NonEmpty
    value: NonEmpty
    unit: StrictStr
    evidence_ids: list[NonEmpty] = Field(min_length=1)
    kind: Literal["reported", "derived"] = "reported"
    source_value: StrictStr | None = None
    source_unit: StrictStr | None = None
    calculation: NonEmpty | None = None
    input_fact_ids: list[NonEmpty] = Field(default_factory=list)


class Claim(StrictModel):
    id: NonEmpty
    text: NonEmpty
    evidence_ids: list[NonEmpty] = Field(min_length=1)
    kind: Origin = "author_report"
    premise_claim_ids: list[NonEmpty] = Field(default_factory=list)
    conditions: dict[str, Any] = Field(default_factory=dict)
    limitations: list[NonEmpty] = Field(default_factory=list)
    risk_flags: list[NonEmpty] = Field(default_factory=list)
    numerical_facts: list[NumericalFact] = Field(default_factory=list)


class Relation(StrictModel):
    id: NonEmpty
    kind: Literal["supports", "opposes", "qualifies", "background", "comparable"]
    source_claim_id: NonEmpty
    target_claim_id: NonEmpty
    evidence_ids: list[NonEmpty] = Field(min_length=1)
    rationale: NonEmpty
    comparison_dimensions: list[NonEmpty] = Field(default_factory=list)
    conditions: dict[str, Any] = Field(default_factory=dict)
    comparable: bool | None = None


class RoleScore(StrictModel):
    value: StrictInt | None = Field(ge=0, le=4)
    reason: NonEmpty


class RoleScores(StrictModel):
    relevance: RoleScore
    contribution: RoleScore
    complementarity: RoleScore


class PaperRole(StrictModel):
    reading_id: NonEmpty
    paragraph_id: NonEmpty
    role: Literal["background", "theory", "core", "example", "comparator", "counterexample"]
    scores: RoleScores
    evidence_status: Literal["available", "partial", "missing"] = "available"
    inclusion: Literal["included", "excluded", "needs_evidence"] = "included"
    evidence_ids: list[NonEmpty] = Field(default_factory=list)
    min_chars: StrictInt = Field(default=0, ge=0)
    max_chars: StrictInt = Field(default=300, ge=1)


CitationIntent = Literal["background", "method", "support", "contrast", "limitation"]
SentenceFunction = Literal["frame", "report", "explain", "compare", "synthesize", "qualify", "transition"]
class SentencePlan(StrictModel):
    id: NonEmpty
    function: SentenceFunction
    claim_ids: list[NonEmpty] = Field(min_length=1)
    evidence_ids: list[NonEmpty] = Field(min_length=1)
    citation_intents: dict[str, CitationIntent]
    relation_ids: list[NonEmpty] = Field(default_factory=list)
    required_conditions: dict[str, Any] = Field(default_factory=dict)
    min_chars: StrictInt = Field(default=0, ge=0)
    max_chars: StrictInt = Field(default=300, ge=1)
    comparison_mode: Literal["qualitative", "quantitative_ranking", "not_comparable"] = "qualitative"


class Paragraph(StrictModel):
    id: NonEmpty
    template_id: NonEmpty
    question: NonEmpty
    intent: NonEmpty
    sentences: list[SentencePlan] = Field(min_length=1)


class OutlineNode(StrictModel):
    id: NonEmpty
    level: StrictInt = Field(ge=1, le=4)
    title: NonEmpty = Field(description="Concise thesis-style chapter/section heading, without numbering")
    summary: NonEmpty = Field(description="Explain what this section covers and its argument, scope and limitations")
    paragraph_ids: list[NonEmpty] = Field(default_factory=list)
    evidence_gap: StrictStr = ""


class ArgumentPlan(StrictModel):
    claims: list[Claim] = Field(min_length=1)
    relations: list[Relation]
    paper_roles: list[PaperRole] = Field(min_length=1)
    paragraphs: list[Paragraph] = Field(min_length=1)
    contexts: list[EvidenceContext] = Field(default_factory=list)
    outline: list[OutlineNode] = Field(default_factory=list, description="Thesis-style table of contents in preorder, levels 1–4; bind each paragraph exactly once in paragraph order")


class SentenceDraft(StrictModel):
    id: NonEmpty
    text: NonEmpty
    claim_ids: list[NonEmpty] = Field(min_length=1)
    evidence_ids: list[NonEmpty] = Field(min_length=1)
    citation_intents: dict[str, CitationIntent]


class Draft(StrictModel):
    sentences: list[SentenceDraft] = Field(min_length=1)


class SentenceAudit(StrictModel):
    sentence_id: NonEmpty
    verdict: Literal["supported", "unsupported", "needs_review"]
    reason: NonEmpty
    evidence_ids: list[NonEmpty] = Field(min_length=1)
    risk_flags: list[NonEmpty] = Field(default_factory=list)
    issues: list[NonEmpty] = Field(default_factory=list)


class Audit(StrictModel):
    sentences: list[SentenceAudit] = Field(min_length=1)


class ParagraphTemplate(StrictModel):
    id: NonEmpty
    name: NonEmpty
    description: NonEmpty
    functions: list[SentenceFunction] = Field(min_length=1)
    required_functions: list[SentenceFunction] = Field(min_length=1)
