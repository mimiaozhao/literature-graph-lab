"""Carry approved-plan paragraphs across a source revision only with identical scientific inputs."""
from copy import deepcopy

FIELDS=("contract","profile","templates","quality_policy","corpus","evidence","plan","draft","audit","research_context")


def capture(service,project):
    heads=project["heads"]
    if {"research_context","plan","draft","audit"}<=heads.keys():
        return {k:deepcopy(heads[k]) for k in FIELDS if k in heads}
    return None


def signature(paragraph,data):
    plan=data["plan"]
    contexts=data["research_context"]
    sections={node["id"] for node in plan.get("outline",[]) if paragraph["id"] in node["paragraph_ids"]}
    section_inputs=[r for r in contexts.get("sections",[]) if r["node_id"] in sections]
    claims={c["id"]:c for c in plan["claims"]}
    needed={cid for s in paragraph["sentences"] for cid in s["claim_ids"]}
    relation_ids={rid for s in paragraph["sentences"] for rid in s.get("relation_ids",[])}
    relations=[r for r in plan["relations"] if r["id"] in relation_ids]
    for r in relations:needed.update((r["source_claim_id"],r["target_claim_id"]))
    pending=list(needed)
    while pending:
        for parent in claims[pending.pop()].get("premise_claim_ids",[]):
            if parent not in needed:
                needed.add(parent)
                pending.append(parent)
    claim_inputs=[claims[k] for k in sorted(needed)]
    roles=[r for r in plan["paper_roles"] if r["paragraph_id"]==paragraph["id"]]
    eids={eid for item in [*paragraph["sentences"],*claim_inputs,*roles,*relations,*section_inputs] for eid in item.get("evidence_ids",[])}
    records=[r for r in data["evidence"]["records"] if r["id"] in eids]
    rids={r["reading_id"] for r in records}|{r["reading_id"] for r in roles}
    return (paragraph,section_inputs,claim_inputs,roles,relations,sorted(records,key=lambda r:r["id"]),
            sorted((r for r in data["corpus"]["readings"] if r["reading_id"] in rids),key=lambda r:r["reading_id"]))


def retained(service,project):
    refs=service._data(project,"source_revision_base",{})
    if not refs or any(refs.get(k)!=project["heads"].get(k) and
                       (refs.get(k) or {}).get("sha256")!=(project["heads"].get(k) or {}).get("sha256")
                       for k in ("contract","profile","templates","quality_policy")):
        return {"sentences":[]}
    old={k:service.store.load(v) for k,v in refs.items()}
    current={k:service._data(project,k,{}) for k in ("plan","corpus","evidence","research_context")}
    by_id={p["id"]:p for p in old["plan"]["paragraphs"]}
    sentences={s["id"]:s for s in old["draft"]["sentences"]}
    passed={j["sentence_id"] for j in old["audit"]["sentences"] if j["verdict"]=="supported"}
    result=[]
    for p in current["plan"]["paragraphs"]:
        ids=[s["id"] for s in p["sentences"]]
        if p["id"] in by_id and set(ids)<=passed & sentences.keys() and signature(by_id[p["id"]],old)==signature(p,current):
            result.extend(deepcopy(sentences[i]) for i in ids)
    return {"sentences":result}
