"""Use the same frozen sources for section retrieval, additional searches and binding."""
from review_writing.pdf_sources import for_review,selector,snapshot_pdf
from review_writing.store import digest
from litgraph.store import now
from .evidence_sources import unique
from .evidence_trace import select_papers


def fixed_match(flow,rid,requirement):
    """Select saved cards within the explicitly chosen paper, with no reading job."""
    from .selection_evidence import reading_binding
    from litreading.rag_engine import search_terms
    from math import log
    reading=flow.service.lab.reading.get(rid)
    terms=" ".join([requirement["ancestors"][-1]["question"],*requirement["queries_zh"],*requirement["queries_en"],
                    *(n["description"] for n in requirement["needs"])])
    q=set(search_terms(terms))
    cards=[]
    offset=0
    while offset is not None:
        result=flow.service.lab.reading.cards(rid,offset=offset,limit=200)
        cards.extend(result["cards"]);offset=result.get("next_offset")
    def words(card):
        return set(search_terms(" ".join(str(card.get(k,"")) for k in ("title","claim","conditions","review_summary"))))
    docs=[words(c) for c in cards]
    weights={t:log(1+(len(cards)+1)/(1+sum(t in words for words in docs))) for t in q}
    scored=[]
    for c,w in zip(cards,docs):
        title=set(search_terms(str(c.get("title",""))))
        score=sum(weights[t]*(3 if t in title else 1) for t in q & w)
        if score:scored.append((score,c))
    chosen=[c for _,c in sorted(scored,key=lambda item:-item[0])[:5]]
    return {"paper_id":flow.service.lab.canonical_paper_id(reading["paper_id"]),"reading_id":rid,
            "reading_binding":reading_binding(reading),"with_layers":True,"evidence_question":terms,
            "matches":[{"card_id":c["id"],"locations":[{"node_id":nid} for nid in c.get("evidence_node_ids",[])[:3]]} for c in chosen]}


def first_pass(flow,session,section):
    req=section["requirement"]
    queries=unique([session["topic"],req["ancestors"][-1]["question"]]+req["queries_zh"][:2]+req["queries_en"][:2])
    snapshot=session["research"]["evidence_sources"]
    rows=select_papers(flow.service.search_engine,queries,snapshot,min(200,max(40,session["target_papers"])))
    rows=[{**r,"with_layers":True,"evidence_question":" ".join(queries)} for r in rows]
    if trace_id:=session["research"].get("evidence_trace_id"):
        reused=trace_matches(flow,trace_id,snapshot,queries)
        ids={r["paper_id"] for r in reused}
        rows=reused+[r for r in rows if r["paper_id"] not in ids]
    return rows,queries


def trace_matches(flow,trace_id,snapshot,queries):
    from litreading.rag_engine import search_terms
    trace=flow.service.evidence_trace.get(trace_id)
    terms=set(search_terms(" ".join(queries)))
    out=[]
    for pid,paper in trace["papers"].items():
        version=snapshot["readings"].get(pid) or snapshot["pdfs"].get(pid)
        if not version:continue
        rows=[r for r in trace["evidence"].values() if r["paper_id"]==pid and
              terms.intersection(search_terms(r["source_exact_span"])) and
              r["pdf_sha256"]==version.get("pdf_sha256",version.get("sha256"))]
        if not rows:continue
        if paper.get("file_id"):
            if version.get("file_id")!=paper["file_id"]:continue
            rid=selector(paper["file_id"],version["sha256"])
            frozen=snapshot_pdf(flow.service.lab,rid)
            rows=[for_review(frozen,r) for r in rows]
            for row in rows:flow.store.put("review_pdf_evidence",row)
        else:
            rid=paper["reading_id"]
            if version.get("reading_id")!=rid:continue
            frozen=flow.service.lab.review.gateway.snapshot([rid])["readings"][0]
            if any(row["knowledge_sha256"]!=frozen["knowledge_sha256"] or row["source_map_sha256"]!=frozen["source_map_sha256"] for row in rows):
                raise ValueError("READING_VERSION_CHANGED: "+rid)
        key=digest([trace_id,queries,rid,[r["id"] for r in rows]])
        layers=[item for event in trace["trace"] for path in event["paths"] if path["paper_id"]==pid for item in path["layers"]]
        flow.store.put("reader_section_evidence",{"id":key,"reading_id":rid,"snapshot":frozen,"stamp":flow.evidence.stamp(rid),
                       "records":rows,"cards":[],"layers":layers,"gaps":[]})
        out.append({"reading_id":rid,"paper_id":pid,"paper":paper,"matches":[],"section_cache_key":key})
    return out


def evidence_table(section,papers,records):
    import re
    metadata={p["reading_id"]:p["paper"] for p in papers}
    by_id={r["id"]:r for r in records}
    out=[]
    needs={n["id"]:n for n in section.get("requirement",{}).get("needs",[])}
    for d in section.get("decisions",[]):
        rid=d["reading_id"]
        paper=metadata.get(rid,{})
        used=[by_id[e] for e in d.get("evidence_ids",[]) if e in by_id]
        conditions=unique(c for r in used for c in r.get("conditions",[]))
        methods=[c for c in conditions if re.match(r"(?i)^(?:method|test|instrument|protocol|测量方法|试验方法|仪器|测试方法)\s*[:：]",c)]
        if not methods and any(needs.get(n,{}).get("kind")=="method" for n in d.get("need_ids",[])):
            methods=[d.get("supports","")]
        out.append({"source":rid,"title":paper.get("title",rid),"year":paper.get("year"),
                    "role":d.get("classification"),"result":d.get("supports",""),"limit":d.get("cannot_support",""),
                    "conditions":conditions,"methods":methods,"questions":[needs.get(n,{}).get("description",n) for n in d.get("need_ids",[])],
                    "pages":sorted({r["page"] for r in used}),"needs":d.get("need_ids",[]),"evidence":d.get("evidence_ids",[])})
    return sorted(out,key=lambda r:(str(r["year"] or "9999"),r["title"]))


def pdf_match(flow,pid,version,pages,query):
    rid=selector(version["file_id"],version["sha256"])
    frozen=snapshot_pdf(flow.service.lab,rid)
    packet=flow.service.evidence_trace.sources.raw_packet(pid,version,pages,query)
    records=[]
    for raw in packet["records"]:
        r=for_review(frozen,raw)
        flow.store.put("review_pdf_evidence",r)
        records.append(r)
    if not records:return None
    key=digest([rid,[r["id"] for r in records]])
    flow.store.put("reader_section_evidence",{"id":key,"reading_id":rid,"stamp":version["sha256"],
                   "snapshot":frozen,"records":records,"cards":[],"layers":[],"gaps":packet["gaps"]})
    return {"reading_id":rid,"paper_id":pid,"paper":packet["paper"],"matches":[],
            "source_kind":"pdf","section_cache_key":key,"pdf_url":"/api/v1/files/"+version["file_id"]}


def supplement(flow,session,sections):
    from .section_work import has_gaps
    from .research_count import minimum_check
    research=session["research"]
    snap=research["evidence_sources"]
    below=not minimum_check(flow,session,sections)["met"]
    if below:
        continued=False
        for sec in sections:
            seen={m["reading_id"] for m in sec["matches"]}
            more=[m for m in sec.get("local_pool",[]) if m["reading_id"] not in seen][:20]
            if more:
                flow.save_section(sec,status="collecting",matches=sec["matches"]+more,
                                  source_log=sec["source_log"]+[{"kind":"local","status":"continued","found":len(more),"at":now()}])
                continued=True
        if continued:
            flow.save(session["id"],research["revision"],phase="searching",error=None)
            return
    updates=[]
    if research["round"] < research["max_rounds"]:
        for sec in sections:
            if not below and not has_gaps(sec):continue
            packets=[flow.evidence.load(k) for k in sec["evidence_cache_keys"]]
            titles=unique(i["title"] for p in packets for i in p.get("layers",[]) if i["title"] not in {"L0","L1","L2","L3","L4"})
            req=sec["requirement"]
            queries=unique([req["ancestors"][-1]["question"]]+req["queries_en"][:2]+[c["reason"] for c in sec["coverage"] if c["status"]!="supported"]+titles[:4])
            existing={m["paper_id"] for m in sec["matches"]}
            more=[]
            for r in select_papers(flow.service.search_engine,queries,snap,min(200,max(40,session["target_papers"]))):
                if r["paper_id"] not in existing:
                    more.append({**r,"with_layers":True,"evidence_question":" ".join(queries)})
                    existing.add(r["paper_id"])
                if len(more)>=10:break
            for q in queries:
                for pid,pages in flow.service.evidence_trace.sources.raw_candidates(q,snap,20):
                    if pid in existing:continue
                    m=pdf_match(flow,pid,snap["pdfs"][pid],pages,q)
                    if m:
                        more.append(m)
                        existing.add(pid)
                    if len(more)>=20:break
                if len(more)>=20:break
            if more:
                updates.append((sec,more,queries))
    for sec,more,queries in updates:
        flow.save_section(sec,status="collecting",matches=sec["matches"]+more,
                          source_log=sec["source_log"]+[{"kind":"local","round":research["round"]+1,
                              "queries":queries,"found":len(more),"at":now()}])
    flow.save(session["id"],research["revision"],phase="searching" if updates else "binding",
              round=research["round"]+int(bool(updates)),error=None)
