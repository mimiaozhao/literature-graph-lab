"""Bound section coverage by model-input bytes while keeping the parent task immutable."""
from copy import deepcopy
import json
from pathlib import Path

from review_writing.store import digest
from .model_inputs import encoded_size
from .research_schema import SectionCoverage, validate_screen
from .structured_output import coverage_references, screen_wire_schema, screen_repair_context
from .review_generation_errors import ReviewPartPending

VERSION = "section-coverage-parts-v1"
BUDGET = 375_000
# Room for the executor's fixed transport instructions. Its final 1 MB guard remains active.
FRAMING_RESERVE = 12_000
ABSOLUTE_BUDGET = 950_000
STAGE = "section_coverage"


def compact(inputs):
    """The earlier screening decisions already incorporate card and layer context."""
    keep = ("id", "reading_id", "paper_id", "node_id", "page", "source_type", "source_kind",
            "source_exact_span", "origin", "conditions")
    return {
        "requirement": deepcopy(inputs["requirement"]),
        "candidates": [{k: c[k] for k in ("reading_id", "title", "source_kind") if k in c}
                       for c in inputs["candidates"]],
        "decisions": deepcopy(inputs["decisions"]),
        "evidence": [{k: e[k] for k in keep if k in e} for e in inputs["evidence"]],
    }


def subset(inputs, needs, papers, evidence=None):
    chosen = {n["id"] for n in needs}
    ids = set(papers)
    records = [e for e in inputs["evidence"] if e["reading_id"] in ids and
               (evidence is None or e["id"] in evidence)]
    allowed = {e["id"] for e in records}
    decisions = [{**d, "need_ids": [n for n in d["need_ids"] if n in chosen],
                  "evidence_ids": [e for e in d["evidence_ids"] if e in allowed]}
                 for d in inputs["decisions"] if d["reading_id"] in ids]
    return {"requirement": {**inputs["requirement"], "needs": needs},
            "candidates": [c for c in inputs["candidates"] if c["reading_id"] in ids],
            "decisions": decisions, "evidence": records}


def child(bundle, inputs, kind):
    profile = bundle.get("profile_snapshot") or {}
    return {"task_id": bundle["task_id"], "stage": STAGE, "revision": bundle.get("revision", 0),
            "input_hash": bundle.get("input_hash"), "profile_hash": bundle.get("profile_hash"),
            "profile_snapshot": {"hash": profile.get("hash"), "profile": {"defaults": profile.get("profile", {}).get("defaults", {})}},
            "output_schema": SectionCoverage.model_json_schema(), "inputs": inputs, "coverage_part": kind,
            "instructions": bundle.get("instructions", "") + "\n" + {
                "whole": "判断本节所列需求的覆盖程度，解释证据支持的条件和局限。",
                "leaf": "此为同一需求的部分语料。逐条核对本批原文，指出一致、分歧、条件及局限。仅按本批实际支持给出判断。单批不足时用 partial 并保留可以支持该需求的引用，交给全节综合。",
                "merge": "综合全部所列分批核对结果及原文引用，保留矛盾和适用条件。分批理由是核查记录。仅在证据合起来实质支持需求且满足独立论文数时判 supported。不得按票数、批次数或篇数自动升级结论。"
            }[kind]}


def wire_bound(bundle):
    """Measure the keyed schema and numeric evidence table that will go to Codex."""
    inputs, schema, _ = coverage_references(bundle["inputs"], bundle["output_schema"])
    wire = screen_wire_schema(schema, inputs, STAGE)
    model = screen_repair_context({**bundle, "inputs": inputs, "output_schema": wire})
    return encoded_size(model) + FRAMING_RESERVE


def groups(bundle, budget):
    inputs = compact(bundle["inputs"])
    needs = inputs["requirement"]["needs"]
    if not needs:
        raise ValueError("COVERAGE_NEEDS_REQUIRED")
    if wire_bound(child(bundle, inputs, "whole")) <= budget:
        return [(inputs, [inputs])]

    def split(part):
        if wire_bound(child(bundle, part, "leaf")) <= budget:
            return [part]
        papers = [c["reading_id"] for c in part["candidates"]]
        records = part["evidence"]
        if len(papers)>1:
            half=len(papers)//2
            smaller=[subset(part, part["requirement"]["needs"], p) for p in (papers[:half], papers[half:])]
        elif len(records)>1:
            half=len(records)//2
            smaller=[subset(part, part["requirement"]["needs"], papers, {e["id"] for e in block})
                     for block in (records[:half], records[half:])]
        else:
            if wire_bound(child(bundle,part,"leaf")) > ABSOLUTE_BUDGET:
                raise ValueError("COVERAGE_RECORD_TOO_LARGE: 单条原文或需求超限；保留原文和原任务。")
            return [part]
        return [leaf for p in smaller for leaf in split(p)]

    result=[]
    for index,need in enumerate(needs):
        # Unassigned manual selections remain accounted for in the first group.
        papers=[d["reading_id"] for d in inputs["decisions"] if need["id"] in d["need_ids"]
                or (index==0 and not d["need_ids"])]
        part=subset(inputs,[need],papers)
        result.append((part,split(part)))
    all_parts=[p for _,parts in result for p in parts]
    if ({e["id"] for p in all_parts for e in p["evidence"]}!={e["id"] for e in inputs["evidence"]} or
        {c["reading_id"] for p in all_parts for c in p["candidates"]}!={c["reading_id"] for c in inputs["candidates"]}):
        raise ValueError("COVERAGE_PARTITION_INCOMPLETE")
    return result


def merge_inputs(group, findings, bundle, budget):
    refs={eid for f in findings for eid in f["evidence_ids"]}
    papers={e["reading_id"] for e in group["evidence"] if e["id"] in refs}
    part=subset(group,group["requirement"]["needs"],papers,refs)
    mapping={e["id"]:i for i,e in enumerate(part["evidence"],1)}
    part["batch_findings"]=[{"status":f["status"],"reason":f["reason"],
                             "evidence_refs":[mapping[e] for e in f["evidence_ids"]]} for f in findings]
    if wire_bound(child(bundle,part,"merge"))>budget:
        # All quoted text was checked in immutable leaf calls. At a large reduction
        # use those checked findings and source bindings, never truncated quotations.
        part["evidence"]=[{k:v for k,v in e.items() if k not in {"source_exact_span","conditions"}} for e in part["evidence"]]
        part["evidence_representation"]="原文已在对应子批逐条核对；此表列出引文定位，判断依据见 batch_findings"
    return part


def step(executor,bundle,budget=BUDGET):
    from .review_partition import _write
    # Validate memberships before a projection can filter anything.
    original=bundle["inputs"]
    validate_screen("section_screen",{"decisions":original["decisions"]},original)
    plan=groups(bundle,budget)
    identity=digest([VERSION,bundle["task_id"],bundle.get("input_hash"),original,
                     bundle.get("profile_hash"),bundle.get("instructions"),budget])
    root=Path(executor.root)/".state/reader/coverage_parts"/identity
    root.mkdir(parents=True,exist_ok=True)
    total=sum(2*len(leaves)-1 for _,leaves in plan)
    used_model=False
    completed=0

    def run(name,part,kind):
        nonlocal used_model,completed
        b=child(bundle,part,kind)
        if bundle.get("validation_feedback"):b["validation_feedback"]=bundle["validation_feedback"]
        key=digest([VERSION,name,kind,part])
        path=root/(key+".json")
        if path.exists():
            rec=json.loads(path.read_text(encoding="utf-8"))
            if rec.get("input")!=key or rec.get("result_hash")!=digest(rec.get("result")):
                raise ValueError("COVERAGE_CHECKPOINT_HASH_MISMATCH")
            checked=validate_screen(STAGE,rec["result"],part)
        else:
            if used_model:
                raise ReviewPartPending({"task_id":bundle["task_id"],"stage":STAGE,"completed":completed,"total":total,"checkpoint":str(root)})
            size=wire_bound(b)
            if size>ABSOLUTE_BUDGET:raise ValueError(f"COVERAGE_PART_TOO_LARGE: {name}, {size} bytes")
            output=executor._generate(b)
            try:
                checked=validate_screen(STAGE,output,part)
            except ValueError as exc:
                from .codex_executor import CodexExecutionError
                raise CodexExecutionError("CODEX_INVALID_RESULT",str(exc),result=output) from exc
            _write(path,{"input":key,"name":name,"kind":kind,"result":checked,"result_hash":digest(checked),
                         "reading_ids":[c["reading_id"] for c in part["candidates"]],
                         "evidence_ids":[e["id"] for e in part["evidence"]],
                         "wire_bound_bytes":size,"run_id":(executor.last_run or {}).get("id")})
            used_model=True
        completed+=1
        return checked["coverage"]

    output=[]
    for i,(group,parts) in enumerate(plan):
        level=[run(f"{i}/{j}",part,"whole" if len(parts)==1 else "leaf") for j,part in enumerate(parts)]
        depth=0
        while len(level)>1:
            merged=[]
            for j in range(0,len(level),2):
                if j+1==len(level):
                    merged.append(level[j]);continue
                part=merge_inputs(group,level[j]+level[j+1],bundle,budget)
                merged.append(run(f"{i}/merge/{depth}/{j}",part,"merge"))
            level=merged
            depth+=1
        output.extend(level[0])
    return validate_screen(STAGE,{"coverage":output},original)

