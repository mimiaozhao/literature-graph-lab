"""Hand DualRAG's classifications and potential conflicts to a bounded semantic review."""
from typing import Literal
from pydantic import Field
from review_writing.schemas import StrictModel,NonEmpty
from .retrieval import rank


class Revision(StrictModel):
    paper:NonEmpty
    level:Literal["core","support","background","application","adjacent"]
    reason:NonEmpty


class Relation(StrictModel):
    pair:NonEmpty
    status:Literal["agreement","different_conditions","conflict","insufficient"]
    reason:NonEmpty
    refs:list[str]


class Interpretation(StrictModel):
    changes:list[Revision]
    comparisons:list[Relation]


def preview_records(p,question,n=2):
    records=p["records"]
    order=rank(question,[(eid,r["source_exact_span"]) for eid,r in records.items()])
    selected=list(dict.fromkeys(order+list(records)))[:n]
    out=[]
    for key in selected:
        r=records[key];text=r["source_exact_span"]
        out.append({"id":key,"page":r["page"],"text":text[:950],"excerpt_continues":len(text)>950,
                    "conditions":[str(c)[:160] for c in r.get("conditions",[])[:3]]})
    return out


def packets(s,pool,analysis):
    from .flow import groups
    levels={p:k for k,ids in analysis["levels"].items() for p in ids}
    by_key={p["key"]:p for p in pool.values()}
    rows=[{"key":k,"title":p["meta"]["title"],"level":levels.get(k,"adjacent"),
           "originals":preview_records(p,s["question"])} for k,p in by_key.items()]
    for batch in groups(rows,90000):yield {"papers":batch,"pairs":[]}
    candidates=analysis["conflicts"].get("candidates",[])
    seen=set()
    for pair in candidates:
        keys=tuple(dict.fromkeys((pair["a"],pair["b"])))
        if len(keys)!=2 or set(keys)-by_key.keys() or frozenset(keys) in seen:continue
        seen.add(frozenset(keys))
        yield {"papers":[{"key":k,"title":by_key[k]["meta"]["title"],"originals":preview_records(by_key[k],s["question"],4)}
                         for k in keys],"pairs":[{"id":" / ".join(keys),"papers":list(keys),"hint":pair["hint"]}]}
    for k in dict.fromkeys(analysis["conflicts"].get("flagged",[])):
        if k in by_key and not any(k in pair for pair in seen):
            yield {"papers":[{"key":k,"title":by_key[k]["meta"]["title"],
                              "originals":preview_records(by_key[k],s["question"]+" however whereas discrepancy",4)}],
                   "pairs":[{"id":k,"papers":[k],"hint":"核对文中分歧信号是否由测试条件、范围或真实冲突引起。"}]}
