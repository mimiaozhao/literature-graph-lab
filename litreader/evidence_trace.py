"""Question-driven retrieval, frozen evidence and independently audited answers."""
from collections import defaultdict
import json
from typing import Literal

from pydantic import Field
from review_writing.schemas import StrictModel,NonEmpty
from review_writing.store import digest
from .evidence_flow import WritingFlow
from .evidence_sources import EvidenceSources,frozen_sources,source_url,unique

BUDGETS = {"standard":(12,6,2,"800–1500"),"deep":(30,8,3,"2000–3500")}


def budget(s):
    if not s.get('options'):return BUDGETS[s['depth']]
    opts=s['options']
    return opts['papers'],(6 if opts['papers']<=12 else 8),opts['rounds'],('800–1500' if opts['papers']<=12 else '2000–3500')


class Need(StrictModel):
    question: NonEmpty
    queries: list[NonEmpty] = Field(min_length=1,max_length=2)


class Outline(StrictModel):
    needs: list[Need] = Field(min_length=1,max_length=8)


class Finding(StrictModel):
    need: int
    status: Literal["supported","partial","disputed","missing"]
    reason: NonEmpty
    conditions: str
    evidence: list[str]
    followups: list[NonEmpty] = Field(max_length=2)


class Assessment(StrictModel):
    findings: list[Finding]


class Sentence(StrictModel):
    need: int
    kind: Literal["fact","inference","gap"]
    text: NonEmpty
    evidence: list[str]


class Answer(StrictModel):
    sentences: list[Sentence] = Field(min_length=1)


class Judgment(StrictModel):
    sentence: int
    supported: bool
    reason: NonEmpty


class Audit(StrictModel):
    judgments: list[Judgment]


def _parts(value):
    """Window long text on the wire only; citations retain their original identifier."""
    if len(json.dumps(value,ensure_ascii=False))<=23000:
        yield value
        return
    field=max((k for k,v in value.items() if isinstance(v,str)),key=lambda k:len(value[k]),default=None)
    if field is None or len(value[field])<1000:
        raise ValueError("单条证据的附加信息过长，请核对该来源："+str(value.get('id','')))
    original=value[field]
    for start in range(0,len(original),10000):
        text=original[start:start+10000]
        part={**value,field:text,"fragment":{"field":field,"start":start,"end":start+len(text),"total":len(original)}}
        if len(json.dumps(part,ensure_ascii=False))>23000:
            raise ValueError("单条证据的附加信息过长，请核对该来源："+str(value.get('id','')))
        yield part


def batches(packets):
    """Bound packets, retaining each original excerpt even across batch boundaries."""
    current, size = [], 0
    for packet in packets:
        identity = {k:packet[k] for k in ("paper_id","title","limitations") if k in packet}
        item = {**identity,"records":[],"layers":[],"cards":[]}
        chunks = []
        for field in ("records","layers","cards"):
            for value in (part for v in packet[field] for part in _parts(v)):
                n = len(json.dumps(value,ensure_ascii=False))
                if any(item[key] for key in ("records","layers","cards")) and len(json.dumps(item,ensure_ascii=False)) + n > 23100:
                    chunks.append(item)
                    item = {**identity,"records":[],"layers":[],"cards":[]}
                item[field].append(value)
        chunks.append(item)
        for item in chunks:
            n = len(json.dumps(item,ensure_ascii=False))
            if current and (len(current) >= 3 or size+n > 23900):
                yield current
                current,size = [],0
            current.append(item)
            size += n
    if current:
        yield current


def select_papers(search, queries, snapshot, per_query, warnings=None):
    if callable(getattr(search,"search_many",None)):
        try:
            rankings = search.search_many(queries,limit=min(200,per_query),screening="section")
        except (RuntimeError,ValueError,OSError,TimeoutError) as exc:
            if not callable(getattr(search,"keyword_search_many",None)) or not any(
                marker in str(exc).upper() for marker in ("MODEL","WORKER","EMBED","TIMEOUT","TIMED OUT","ONNX","PYTHON_NOT_FOUND")
            ):raise
            rankings=search.keyword_search_many(queries,limit=min(200,per_query))
            if warnings is not None:warnings.append("语义检索不可用，本轮采用已有关键词索引："+str(exc))
    else:
        from inspect import signature
        options={"screening":"section"} if "screening" in signature(search.search).parameters else {}
        rankings = {q:search.search(q,limit=min(200,per_query),**options) for q in queries}
    scores, rows = defaultdict(float), {}
    for q in queries:
        for rank, row in enumerate(rankings[q]["results"],1):
            pid = row["paper_id"]
            version = snapshot["readings"].get(pid)
            if not version or version["reading_id"] != row["reading_id"]:
                continue
            scores[pid] += 1/(60+rank)
            if pid not in rows:
                rows[pid] = {**row,"matches":[]}
            for match in row.get("matches",[]):
                if match not in rows[pid]["matches"]:
                    rows[pid]["matches"].append(match)
    ranked=sorted(rows.values(), key=lambda row:(-scores[row["paper_id"]],row["paper_id"]))
    primary=next((r["paper_id"] for r in rankings[queries[0]]["results"] if r["paper_id"] in rows),None) if queries else None
    return ([rows[primary]] if primary else [])+[r for r in ranked if r["paper_id"]!=primary]


class EvidenceTrace(WritingFlow):
    kind, lane = "reader_evidence_traces","evidence_trace"
    models = {"trace_questions":Outline,"trace_assess":Assessment,"trace_combine":Assessment,"trace_answer":Answer,"trace_audit":Audit}
    prompts = {
        "trace_questions":"拆解研究问题，输出不超过 max_needs 个具体可检验的子问题。每项给一至两个精炼中英文检索式；保留原问题的边界。",
        "trace_assess":"逐项核对本批论文的原文。每个需求返回一项。evidence 只选本批原文 ID。fragment 标记同一原文的连续片段，仅核对当前片段，不推断未显示的内容。区分前提、实验条件、反例与局限；机器解读用于定位。disputed 需说明可比条件，异条件差异标 partial。缺口提供最多两个新检索式。",
        "trace_combine":"跨论文和批次逐项合并证据。按试验条件、量纲、对象和指标定义判断是否可比，说明分歧与例外。每项返回一行，只选择本需求已核对的原文 ID。对可比条件下互相冲突的证据返回 disputed，异条件差异在 conditions 中说明，不将最高检索分当作共识。每个仍有缺口的需求最多给两个不同的补搜词。",
        "trace_answer":"以用户语言回答。每个事实句、推断句绑定所属子问题及实际支持它的原文 ID。推断说明前提。证据不足用 gap；区分库内缺口与领域空白。保留数值单位、工况和冲突。按篇幅建议但不填充。",
        "trace_audit":"逐句独立审查是否得到所引原文支持，检查数值、单位、适用范围、跨论文可比性及推断标注。必须逐条给出判定并写明原因，不能用检索相关性替代支持。"
    }

    def __init__(self,service):
        super().__init__(service)
        self.sources = EvidenceSources(service)

    def create(self,question,depth,request_id,options=None):
        question = question.strip()
        if not question or depth not in BUDGETS:
            raise ValueError("INVALID_TRACE_REQUEST")
        params = {"question":question,"depth":depth}
        from .research_space import coerce_budget,map_scope,filter_scope,pinned,coverage
        params.update(coerce_budget(options))
        def initial():
            snapshot=frozen_sources(self.service.lab)
            meta={}
            if options is not None:
                scope=map_scope(self.service,question,params['options']['directions'])
                if params['options'].get('set_id'):
                    items=pinned(self.service,params['options']['set_id'])
                    for row in items:
                        pid=row['paper_id']
                        if row.get('file_id'):
                            snapshot['readings'].pop(pid,None)
                            snapshot['pdfs'][pid]={'file_id':row['file_id'],'sha256':row['pdf_sha256']}
                        else:
                            snapshot['pdfs'].pop(pid,None)
                            snapshot['readings'][pid]={k:row[k] for k in ('reading_id','pdf_sha256','knowledge_sha256','source_map_sha256')}
                    ids={r['paper_id'] for r in items}
                    snapshot={k:{pid:v for pid,v in group.items() if pid in ids} for k,group in snapshot.items()}
                    params['options']['papers']=max(len(ids),params['options']['papers'])
                    meta['pinned_items']=items
                else:snapshot=filter_scope(snapshot,scope)
                meta.update(map_scope=scope,map_coverage=coverage(scope,set(snapshot['readings'])|set(snapshot['pdfs'])))
            return {**params,**meta,"phase":"decompose","snapshot":snapshot,"round":0,"papers":{},
                    "evidence":{},"trace":[],"gaps":[],"findings":[],"used_queries":[],"repair_count":0}
        return self.summary(self.new(request_id,params,initial))

    def summary(self,s):
        return {**super().summary(s),"round":s["round"],"papers_checked":len(s["papers"]),
                "round_limit":budget(s)[2],"batch_count":len(s.get("batch_list",[])),
                "context_id":s.get('context_id'),"map_coverage":s.get('map_coverage'),"options":s.get('options'),
                "batches_checked":s.get("batch_cursor",0),
                "evidence_count":len(s["evidence"]),"stop_reason":s.get("stop_reason")}

    def validate_task(self,t,result):
        value = super().validate_task(t,result)
        inputs,stage = t["inputs"],t["stage"]
        if stage=="trace_questions" and len(value["needs"]) > inputs["max_needs"]:
            raise ValueError("TOO_MANY_NEEDS")
        if stage in {"trace_assess","trace_combine"}:
            n=len(inputs["needs"])
            if sorted(f["need"] for f in value["findings"])!=list(range(1,n+1)):
                raise ValueError("COVER_EACH_NEED_ONCE")
            ids={e["id"] for p in inputs.get("papers",[]) for e in p["records"]}
            for f in value["findings"]:
                allowed=ids if stage=="trace_assess" else {eid for item in inputs["findings"] if item["need"]==f["need"] for eid in item["evidence"]}
                f["evidence"]=unique(f["evidence"])
                if not set(f["evidence"]) <= allowed or (f["status"]=="missing") != (not f["evidence"]):
                    raise ValueError("SELECT_ORIGINAL_EVIDENCE")
                if f["status"]=="disputed" and len(set(f["evidence"]))<2:raise ValueError("分歧需要核对双方原文")
        if stage=="trace_answer":
            allowed=defaultdict(set)
            for f in inputs["findings"]:
                if f["status"]!="missing":
                    allowed[f["need"]].update(f["evidence"])
            for sentence in value["sentences"]:
                if not 1<=sentence["need"]<=len(inputs["needs"]) or not set(sentence["evidence"])<=allowed[sentence["need"]]:
                    raise ValueError(f"INVALID_ANSWER_BINDING: 子问题 {sentence['need']} 的句子「{sentence['text'][:100]}」引用超出本项许可集合。请查看本项 permitted_evidence。")
                if sentence["kind"]!="gap" and not sentence["evidence"]:
                    raise ValueError("FACT_REQUIRES_EVIDENCE")
            if {x["need"] for x in value["sentences"]} != set(range(1,len(inputs["needs"])+1)):
                raise ValueError("ADDRESS_EACH_NEED")
        if stage=="trace_audit" and sorted(j["sentence"] for j in value["judgments"])!=list(range(1,len(inputs["answer"])+1)):
            raise ValueError("AUDIT_EACH_SENTENCE_ONCE")
        return value

    def _round(self,s):
        cap,_,max_rounds,_=budget(s)
        queries = s["queries"]
        papers,evidence=dict(s["papers"]),dict(s["evidence"])
        added, packets, context_terms, errors = [], [], [], []
        # Leave space for fresh independent papers in subsequent rounds.
        remaining=max(1,max_rounds-s["round"])
        allowance=max(1,round((cap-len(papers))/remaining))
        target = min(cap,len(papers)+allowance)
        def include(packet):
            if not packet:
                return
            pid=packet["paper_id"]
            paper=packet["paper"]
            for gap in packet['gaps']:
                if isinstance(gap,dict):
                    detail=gap.get('reason') or gap.get('message') or gap.get('code') or '原文片段信息不完整'
                    errors.append(f"{pid} · {detail}")
                else:errors.append(str(gap))
            if not packet["records"]:
                return
            papers[pid]={"title":paper.get("title",pid),"doi":paper.get("doi"),"year":paper.get("year"),
                         "reading_id":packet.get("reading_id"),"file_id":packet.get("file_id")}
            fresh=[]
            for record in packet["records"]:
                if record["id"] not in evidence:
                    fresh.append(record)
                    evidence[record["id"]]=record
                    added.append(record["id"])
            if fresh:
                for item in packet["layers"]:
                    if item["title"] not in {"L0","L1","L2","L3","L4"}:
                        context_terms.append(item["title"])
                packets.append({"paper_id":pid,"title":papers[pid]["title"],"records":fresh,"limitations":packet["gaps"],
                                "cards":packet["cards"],"layers":packet["layers"]})
        raw_slots=0
        if s["round"] and s["snapshot"]["pdfs"]:
            raw_slots=min(2,allowance)
        if s.get('pinned_items'):
            from .dualrag.retrieval import evidence_artifact
            items=s['pinned_items']
            rids=unique(r['reading_id'] for r in items)
            gateway=self.service.lab.review.gateway
            target=cap
            for i in range(0,len(rids),8):
                snap=gateway.snapshot(rids[i:i+8])
                from .pinned_evidence import collect
                evidence_rows,gaps=collect(self.service,snap['readings'],items,s['question'])
                errors.extend(v['reason'] for v in gaps)
                fixed,problems=evidence_artifact(self.service,snap['readings'],evidence_rows,None)
                errors.extend(v['reason'] for v in problems)
                for pid,p in fixed.items():
                    row=next(r for r in items if r['paper_id']==pid)
                    include({'paper_id':pid,'paper':p['meta'],'records':list(p['records'].values()),
                             'layers':p['layers'],'cards':[],'gaps':[],'reading_id':None if row.get('file_id') else row['reading_id'],
                             'file_id':row.get('file_id')})
            rows=[]
        else:rows=select_papers(self.service.search_engine,queries,s["snapshot"],max(15,cap*2),errors)
        if s.get('map_scope'):
            from .dualrag.discovery import NOTICE
            from .dualrag.structure import structure_search
            scope=s['map_scope']
            if not s.get('pinned_items'):
                found={r['paper_id'] for r in rows}
                for hit in structure_search(self.service,queries[0],s['snapshot']):
                    if hit['paper_id'] not in found:rows.append(hit)
            preferred=set(scope['preferred'])
            rows=[row for row in rows if not NOTICE.match(row['paper'].get('title') or '')]
            rows=sorted(enumerate(rows),key=lambda pair:pair[0]-min(5,len(
                preferred.intersection(scope['papers'].get(pair[1]['paper_id'],{}).get('paths',[]))))*2)
            rows=[r for _,r in rows]
        def include_published(row):
            try:
                include(self.sources.published(row,s["snapshot"]," ".join(queries)))
            except (OSError,KeyError,ValueError) as exc:
                errors.append(f"{row['paper_id']} 的解读未能通过来源核对：{exc}")
        rest=iter(rows)
        while len(papers)<target-raw_slots:
            row=next(rest,None)
            if row is None:break
            include_published(row)
        if not s.get("pinned_items") and len(papers)<target and (s["round"]>0 or not packets):
            for q in queries:
                for pid,pages in self.sources.raw_candidates(q,s["snapshot"],target,errors):
                    if len(papers)>=target:break
                    try:
                        include(self.sources.raw_packet(pid,s["snapshot"]["pdfs"][pid],pages,q))
                    except (OSError,KeyError,ValueError) as exc:
                        errors.append(f"{pid} 的 PDF 未能通过来源核对：{exc}")
                if len(papers)>=target:break
        for row in rest:
            if len(papers)>=target:break
            include_published(row)
        batch_list=list(batches(packets))
        updates={}
        if s.get('map_scope'):
            from .research_space import coverage
            from .dualrag.flow import groups
            batch_list=list(groups((p for batch in batch_list for p in batch),110000))
            candidate_ids=set(s.get('candidate_ids',[]))|set(papers)|{r['paper_id'] for r in rows}
            updates={'candidate_ids':sorted(candidate_ids),'map_coverage':coverage(s['map_scope'],
                     set(s['snapshot']['readings'])|set(s['snapshot']['pdfs']),papers,candidates=candidate_ids)}
        event={"round":s["round"],"queries":queries,"papers":[p["paper_id"] for p in packets],"added":added,
               "paths":[{"paper_id":p["paper_id"],"title":p["title"],"layers":p["layers"],"cards":p["cards"]} for p in packets],
               "warnings":unique(errors),"context_terms":unique(context_terms)[:6]}
        self.commit(s,papers=papers,evidence=evidence,trace=[*s["trace"],event],used_queries=unique(s["used_queries"]+queries),
                    batch_list=batch_list,batch_cursor=0,round_findings=[],phase="assess",**updates)

    def advance(self,s):
        phase=s["phase"]
        cap,maximum,rounds,length=budget(s)
        if phase=="decompose":
            needs=self.generate(s,"trace_questions",{"question":s["question"],"max_needs":maximum})["needs"]
            queries=unique([s["question"]]+[q for n in needs for q in n["queries"]])
            self.commit(s,needs=needs,queries=queries,phase="retrieve")
        elif phase=="retrieve":
            self._round(s)
        elif phase=="assess":
            cursor=s["batch_cursor"]
            if cursor<len(s["batch_list"]):
                inputs={"question":s["question"],"needs":s["needs"],"papers":s["batch_list"][cursor]}
                findings=self.generate(s,"trace_assess",inputs)["findings"]
                self.commit(s,batch_cursor=cursor+1,round_findings=s["round_findings"]+findings)
                return
            all_findings=s.get("combined_findings",s["findings"])+s["round_findings"]
            scoped=all_findings
            if len(all_findings)>len(s["needs"]) and s["round_findings"] and "trace_combine" in s["profile_snapshot"]["writing_prompts"]:
                scoped=self.generate(s,"trace_combine",{"question":s["question"],"needs":s["needs"],
                    "findings":all_findings,"source_papers":[{"id":e,"paper_id":s["evidence"][e]["paper_id"]} for e in
                        unique(e for f in all_findings for e in f["evidence"])]})["findings"]
            coverage=self.coverage(s["needs"],scoped)
            queries=[]
            for row in coverage:
                if row["status"] not in {"missing","partial"}:continue
                words=unique([q for f in reversed(scoped) if f["need"]==row["need"] for q in f["followups"]]+s["trace"][-1]["context_terms"])
                queries.extend([q for q in words if q not in s["used_queries"]][:2])
            queries=unique(queries)
            queries=[q for q in queries if q not in s["used_queries"]]
            if not queries and s["round"]==0 and s["snapshot"]["pdfs"] and any(
                row["status"] in {"missing","partial"} for row in coverage):
                queries=[s["question"]]
            reason=("fixed_scope" if s.get('pinned_items') else
                    "covered" if all(f["status"] in {"supported","disputed"} for f in coverage) else
                    "no_new_evidence" if not s["trace"][-1]["added"] and (not s.get('options') or
                       len(s['trace'])>1 and not s['trace'][-2]['added']) else "paper_budget" if len(s["papers"])>=cap else
                    "round_budget" if s["round"]+1>=rounds else "no_new_query" if not queries else "")
            self.commit(s,findings=s["findings"]+s["round_findings"],combined_findings=scoped,
                        coverage=coverage,stop_reason=reason,queries=queries,
                        phase="answer" if reason else "retrieve",round=s["round"]+int(not reason),batch_list=[])
        elif phase=="answer":
            if not s["evidence"]:
                answer=[{"need":i,"kind":"gap","text":"本次库内追查未找到可核对的原文。","evidence":[]} for i in range(1,len(s["needs"])+1)]
                self.commit(s,answer=answer,phase="complete",execution_status="completed")
                return
            findings=s.get("combined_findings",s["findings"])
            inputs={"question":s["question"],"needs":s["needs"],"length":length,"coverage":s["coverage"],
                    "findings":findings,"records":self._cited(s,findings)}
            if s.get("audit"):
                inputs.update(previous=s["answer"],audit=s["audit"])
            answer=self.generate(s,"trace_answer",inputs)["sentences"]
            self.commit(s,answer=answer,phase="audit")
        elif phase=="audit":
            audit=self.generate(s,"trace_audit",{"question":s["question"],"needs":s["needs"],"answer":s["answer"],
                                                 "records":self._cited(s,s["answer"])})["judgments"]
            bad={j["sentence"]:j["reason"] for j in audit if not j["supported"]}
            if bad and not s["repair_count"]:
                self.commit(s,audit=audit,repair_count=1,phase="answer")
                return
            answer=[({"need":row["need"],"kind":"gap","text":"原文支持不足："+bad[i],"evidence":[]}
                     if i in bad else row) for i,row in enumerate(s["answer"],1)]
            self.sources.verify(list(s["evidence"].values()))
            coverage=[dict(item) for item in s["coverage"]]
            for item in coverage:
                scoped=[v for v in answer if v["need"]==item["need"]]
                if not any(v["kind"]!="gap" and v["evidence"] for v in scoped):
                    item["status"]="missing"
            self.commit(s,answer=answer,audit=audit,coverage=coverage,phase="complete",execution_status="completed")

    @staticmethod
    def _cited(s,rows):
        return [s["evidence"][eid] for eid in unique(e for row in rows for e in row["evidence"])]

    @staticmethod
    def coverage(needs,findings):
        output=[]
        for i,n in enumerate(needs,1):
            scoped=[f for f in findings if f["need"]==i]
            status=next((k for k in ("disputed","supported","partial") if any(f["status"]==k for f in scoped)),"missing")
            output.append({"need":i,"question":n["question"],"status":status,
                           "findings":[{"reason":f["reason"],"conditions":f["conditions"],"evidence":f["evidence"]} for f in scoped]})
        return output

    def view(self,sid,view="progress",offset=0,limit=30):
        s=self.get(sid)
        result=self.summary(s)
        if view=="answer":
            completed=s["execution_status"]=="completed"
            citations=self._cited(s,s.get("answer",[])) if completed else []
            result.update(answer=s.get("answer",[]) if s["execution_status"]=="completed" else [],
                          citations=[{**r,"url":source_url(r),"paper":s["papers"][r["paper_id"]]} for r in citations],
                          coverage=s.get("coverage",[]),needs=s.get("needs",[]),
                          warnings=unique(w for r in s.get("trace",[]) for w in r.get("warnings",[])),
                          markdown=self.markdown(s) if s["execution_status"]=="completed" else "")
        elif view in {"trace","evidence"}:
            rows=s["trace"] if view=="trace" else list(s["evidence"].values())
            items=rows[offset:offset+limit]
            if view=="evidence":
                items=[{**r,"url":source_url(r),"paper":s["papers"][r["paper_id"]]} for r in items]
            result.update(items=items,total=len(rows),next_offset=offset+limit if offset+limit<len(rows) else None)
        return result

    @staticmethod
    def markdown(s):
        lines=["# "+s["question"],""]
        for sentence in s.get("answer",[]):
            citations=[]
            for eid in sentence["evidence"]:
                r=s["evidence"][eid]
                citations.append(f"[{s['papers'][r['paper_id']]['title']}，PDF 第 {r['page']} 页]({source_url(r)})")
            prefix={"gap":"证据缺口：","inference":"综合推断：","fact":""}[sentence["kind"]]
            lines.extend([prefix+sentence["text"]+" "+" ".join(citations),""])
        if s.get("coverage"):
            lines.extend(["## 证据覆盖",""])
            names={"missing":"缺少证据","partial":"部分支持","supported":"有支持","disputed":"存在分歧"}
            for c in s["coverage"]:
                lines.append("- "+c["question"]+"（"+names[c["status"]]+"）")
                for f in c["findings"]:
                    if f["conditions"]:lines.append("  - "+f["conditions"])
        lines.extend(["","## 检索范围","",f"本次核对 {len(s['papers'])} 篇文献，取得 {len(s['evidence'])} 条原文。"])
        return "\n".join(lines)
