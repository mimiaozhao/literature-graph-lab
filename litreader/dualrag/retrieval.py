"""Map the published local corpus to DualRAG's paper-hit and structure-hit contracts."""
from collections import Counter, defaultdict
import json
import math
from pathlib import Path
import re

from litreading.rag_engine import search_terms
from review_writing.store import digest
from ..evidence_sources import frozen_sources, file_version
from ..evidence_trace import select_papers
from .vendor.tasks.review.gap_analyzer import analyze_gaps
from .vendor.tasks.review.keyword_miner import mine_keywords
from .vendor.tasks.review.query_builder import build_queries
from .vendor.tasks.review.evidence_organizer import organize_evidence
from .vendor.tasks.review.conflict_checker import check_conflicts
from .vendor.tasks.review.outline_planner import plan_outline
from .vendor.tasks.review.sparse_scanner import scan_sparse_keywords


def words(text):
    return {w for w in search_terms(str(text)) if len(w)>1 and w not in {"the","of","and","in","to","for","is","was","were","with","that","are"}}


def rank(query, texts):
    terms=words(query)
    indexed=[(key,words(value)) for key,value in texts]
    counts=Counter(term for _,tokens in indexed for term in terms & tokens)
    scores=[(sum(math.log(1+(1+len(indexed))/(1+counts[t])) for t in terms & tokens),key) for key,tokens in indexed]
    return [key for score,key in sorted(scores,key=lambda v:-v[0]) if score>0]


def evidence_artifact(service, rows, records, versions):
    """Normalize identity once. Historical review roles and judgments never enter this pool."""
    papers={}
    by_source=defaultdict(list)
    for record in records:
        if record["source_type"]!="reference":
            by_source[record["reading_id"]].append(record)
    unavailable=[]
    for row in rows:
        rid=row["reading_id"]
        pid=service.lab.canonical_paper_id(row["paper_id"])
        original=by_source[rid]
        try:
            if not original:
                raise ValueError("没有可定位的正文证据")
            service.evidence_trace.sources.verify(original)
            layers=[] if row.get("file_id") else service.evidence_trace.sources.layers(
                {"reading_id":rid,"reading_binding":row},original)
            from .structure import original_sections
            layers=layers+original_sections(service,row,original)
            merge_packet(papers,pid,{**row.get("metadata",{}),**row},original,layers)
        except (OSError,KeyError,ValueError,RuntimeError) as exc:
            unavailable.append({"source":rid,"reason":str(exc)})
    return papers, unavailable


def merge_packet(papers,pid,meta,records,layers):
    # A bibliography-only hit has no statement that the reviewer can cite.
    # Do not allocate a paper key or inflate the available-source count.
    originals=[e for e in records if e["source_type"]!="reference" and (e.get("source_exact_span") or "").strip()]
    if not originals:
        return
    p=papers.setdefault(pid,{"key":f"P{len(papers)+1:04d}","meta":{k:meta.get(k) for k in
        ("title","authors","year","doi","abstract","keywords","type")},"records":{},"layers":[]})
    p["meta"]["title"]=p["meta"].get("title") or pid
    for e in originals:
        if e["id"] in p["records"] and p["records"][e["id"]]!=e:
            raise ValueError("EVIDENCE_ID_COLLISION")
        p["records"][e["id"]]=e
    paths={(l["path"],l.get("reading_id")) for l in p["layers"]}
    for layer in layers:
        item={**layer,"reading_id":layer.get("reading_id") or meta.get("reading_id")}
        if (item["path"],item["reading_id"]) not in paths:
            p["layers"].append(item)
            paths.add((item["path"],item["reading_id"]))


def query_local(service, snapshot, queries, pool, limit):
    from .structure import original_sections
    rows=select_papers(service.search_engine,queries,snapshot, min(200,limit*2))
    for row in rows[:limit]:
        packet=service.evidence_trace.sources.published(row,snapshot," ".join(queries))
        if packet and packet["records"]:
            native=original_sections(service,packet["paper"],packet["records"]) if row["paper_id"] not in pool else []
            merge_packet(pool,row["paper_id"],{**packet["paper"],"reading_id":row["reading_id"]},packet["records"],packet["layers"]+native)
    for q in queries:
        for pid,pages in service.evidence_trace.sources.raw_candidates(q,snapshot,min(5,limit)):
            packet=service.evidence_trace.sources.raw_packet(pid,snapshot["pdfs"][pid],pages,q)
            if packet["records"]:
                native=original_sections(service,packet["paper"],packet["records"]) if pid not in pool else []
                merge_packet(pool,pid,packet["paper"],packet["records"],native)


def hits(pool):
    output=[]
    for p in pool.values():
        meta=p["meta"]
        output.append({"doc_id":p["key"],"title":meta.get("title") or p["key"],"year":str(meta.get("year") or ""),
            "authors":meta.get("authors") or [],"abstract":meta.get("abstract") or "",
            "keywords":[str(k) for k in meta.get("keywords") or [] if isinstance(k,str)],
            "chunks":[r["source_exact_span"] for r in p["records"].values()]})
    return output


def discover(service, s, pool, bilingual, snapshot):
    from .structure import structure_search,reference_gaps
    question=s["question"]
    queries=list(dict.fromkeys([question,*bilingual]))
    log=[]
    history=[]
    tree=[]
    if snapshot is not None:query_local(service,snapshot,queries,pool,max(12,s["minimum"]))
    while True:
        round_no=len(log)
        papers=hits(pool)
        if not papers:break
        lookup={p["doc_id"]:p for p in papers}
        texts=[(p["doc_id"]," ".join([p["title"],p["abstract"],*p["chunks"]])) for p in papers]
        primary=list(dict.fromkeys(k for q in queries for k in rank(q,texts)[:12]))
        seeds=mine_keywords([lookup[k] for k in primary] or papers,top_n=12).get("seeds",[])
        expanded=" ".join([*seeds,*[lookup[k]["title"] for k in primary[:3]]])
        if snapshot is not None:
            for q in dict.fromkeys([question,expanded]):
                for row in structure_search(service,q,snapshot):
                    packet=service.evidence_trace.sources.published(row,snapshot,q)
                    if packet and packet["records"]:
                        merge_packet(pool,row["paper_id"],{**packet["paper"],"reading_id":row["reading_id"]},packet["records"],packet["layers"])
        structure=[]
        for p in pool.values():
            for layer in p["layers"]:
                structure.append((len(structure),p["key"],layer))
        nav=[(n,l["title"]+" "+str(l["text"])) for n,_,l in structure]
        locations=list(dict.fromkeys(n for q in (question,expanded,*queries) for n in rank(q,nav)[:4]))
        tree=[{"path":structure[n][1]+" → "+structure[n][2]["title"],
               "origin":structure[n][2].get("origin","reading_layer"),"paper":structure[n][1],
               "paragraphs":[{"text":str(structure[n][2]["text"]),"is_primary":True}]} for n in locations]
        refine=" ".join([question,*[x["path"] for x in tree[:6]]])
        if snapshot is not None and tree:
            query_local(service,snapshot,[refine],pool,max(12,s["minimum"]))
            papers=hits(pool)
            lookup={p["doc_id"]:p for p in papers}
            texts=[(p["doc_id"]," ".join([p["title"],p["abstract"],*p["chunks"]])) for p in papers]
        returned=rank(refine,texts)[:12] if tree else []
        added=set(primary+returned)-set(history)
        history.extend(k for k in dict.fromkeys(primary+returned) if k in added)
        report=analyze_gaps([lookup[k] for k in dict.fromkeys(history) if k in lookup],tree,question)
        gaps=report.get("gaps",[])
        topic_terms=words(" ".join([question,*bilingual]))
        drift=[k for k in returned if k not in primary and not topic_terms & words(lookup[k]["title"]+" "+lookup[k]["abstract"])]
        log.append({"round":round_no,"queries":queries,"structure_queries":[question,expanded],"paths":[x["path"] for x in tree],
                    "structure_origins":[{"path":x["path"],"origin":x["origin"]} for x in tree],"possible_query_drift":drift,
                    "primary":primary,"refine":returned,"new":len(added),"gaps":gaps})
        if not gaps or len(log)>=s.get('options',{}).get('rounds',10) or (len(log)>=2 and not added and not log[-2]["new"]):break
        patterns=build_queries(seeds,[lookup[k] for k in primary],angles=[g["label"] for g in gaps])
        queries=list(dict.fromkeys([refine,*[x["query"] for x in patterns.get("queries",[])],*bilingual]))[:18]
        if snapshot is not None:query_local(service,snapshot,queries,pool,max(12,s["minimum"]))
    papers=hits(pool)
    lookup={p["doc_id"]:p for p in papers}
    ranked=[lookup[k] for k in history if k in lookup]
    organized=organize_evidence(ranked+[p for p in papers if p["doc_id"] not in history],question)
    levels={k:[v["doc_id"] for v in vals] for k,vals in organized.get("levels",{}).items()}
    conflicts=check_conflicts([hit for level in ("core","support","background") for hit in organized.get("levels",{}).get(level,[])],organized.get("clusters",{}))
    sparse=scan_sparse_keywords(mine_keywords(papers).get("seeds",[]),papers,tree)
    return {"rounds":log,"levels":levels,"timeline":organized.get("timeline",[]),"clusters":organized.get("clusters",{}),
            "conflicts":conflicts,"outline_seed":plan_outline(organized,question).get("outline_md",""),
            "gaps":log[-1]["gaps"] if log else [],"sparse":sparse.get("sparse_keywords",[]),
            "uncollected_references":reference_gaps(service,pool)}
