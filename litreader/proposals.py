"""Section-based grant applications with scientific and applicant sources kept distinct."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import uuid
from typing import Literal

from pydantic import Field
from litreading.rag_engine import search_terms
from review_writing.schemas import StrictModel,NonEmpty
from review_writing.store import digest
from .evidence_flow import WritingFlow
from .evidence_trace import Audit
from .evidence_sources import unique,source_url
from .proposal_documents import asset_record,basic_template,fill_template,template_fields


def bibliography_field(field):
    """Recognise a dedicated bibliography, preserving mixed narrative sections."""
    title=re.sub(r"^\s*(?:第?[一二三四五六七八九十0-9]+[章节、.．)]|[（(][一二三四五六七八九十0-9]+[）)])\s*",
                 "",field["title"]).strip()
    return bool(re.fullmatch(r"(?:主要)?(?:参考文献(?:目录|列表)?|references|bibliography)\s*(?:[（(].*?[）)])?[:：]?",title,re.I))


class Objective(StrictModel):
    problem:NonEmpty
    objective:NonEmpty
    activity:NonEmpty
    method:NonEmpty
    measure:NonEmpty
    outcome:NonEmpty
    sections:list[NonEmpty]=Field(min_length=1)


class Correspondence(StrictModel):
    objectives:list[Objective]=Field(min_length=1)
    requirements:list[str]
    gaps:list[str]


class Statement(StrictModel):
    kind:Literal["literature","team","plan","gap"]
    text:NonEmpty
    refs:list[str]


class SectionDraft(StrictModel):
    paragraphs:list[list[Statement]]=Field(min_length=1)
    missing:list[str]


class Proposals(WritingFlow):
    kind, lane="reader_grant_proposals","proposals"
    models={"grant_map":Correspondence,"grant_section":SectionDraft,"grant_audit":Audit}
    prompts={
        "grant_map":"依据用户设想、指南及栏目建立论证对应表。每个目标说明科学问题、研究内容、路线、可操作的验证指标、预期成果与受影响的栏目键。指南逐项提取章序、字数和约束。缺少的信息列为待补。修订时保留未涉及的对应行。",
        "grant_section":"只写指定的申报栏目，遵守指南、目标及篇幅。按段落逐句输出。文献事实只引 literature ID；已具备的条件或前期成果只引 team 材料 ID。拟开展工作写将来时，缺资料写 gap。历史申请书只供体例参考。不要手写引文编号。",
        "grant_audit":"独立逐句核对申请书。文献性事实看所引论文原文，申请人已有成果和条件看所引团队材料。对照指南、目标、指标和计划。未经证实的既成事实或混淆实施计划与已取得结果判不通过，指出原因。每句按从1开始的序号给判定。"
    }

    def summary(self,s):
        body=[f for f in s.get("sections",[]) if not bibliography_field(f)]
        completed=sum(f["key"] in s.get("drafts",{}) for f in body)
        pending=next((f for f in body if f["key"] not in s.get("drafts",{})),None)
        return {**super().summary(s),"section_count":len(body),"sections_completed":completed,
                "section_title":pending["title"] if pending and s.get("phase") in {"sections","section_audit"} else None}

    def asset(self,workspace,name,role,blob):
        workspace=self.workspace_key(workspace)
        try:data=asset_record(name,role,blob)
        except (OSError,UnicodeError,RuntimeError) as exc:
            raise ValueError("材料无法解析，请检查文件格式或加密状态") from exc
        aid="asset_"+digest([workspace,data["sha256"],role,data["name"]])[:24]
        folder=self.service.root/".state/reader/proposal_materials"/workspace
        folder.mkdir(parents=True,exist_ok=True)
        path=folder/(aid+Path(name).suffix.lower())
        if not path.is_file():
            tmp=folder/(uuid.uuid4().hex+".tmp")
            tmp.write_bytes(blob)
            tmp.replace(path)
        self.store.put("proposal_materials",{**data,"id":aid,"workspace":workspace,"path":str(path)})
        return {k:v for k,v in {**data,"id":aid}.items() if k!="segments"}

    @staticmethod
    def workspace_key(value):
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}",value):
            raise ValueError("INVALID_MATERIAL_WORKSPACE")
        return value

    def material(self,workspace,aid):
        try:data=self.store.get("proposal_materials",aid)
        except KeyError as exc:raise ValueError("上传材料记录已失效，请移除后重新添加。") from exc
        if data["workspace"]!=workspace:raise ValueError("PROJECT_MATERIAL_SCOPE")
        try:blob=Path(data["path"]).read_bytes()
        except OSError as exc:raise ValueError("找不到项目材料，请重新添加："+data["name"]) from exc
        if hashlib.sha256(blob).hexdigest()!=data["sha256"]:raise ValueError("PROJECT_MATERIAL_CHANGED")
        return data,blob

    def inputs(self,s):
        blob=basic_template(s["question"])
        materials=[]
        for aid in s["assets"]:
            data,asset=self.material(s["workspace"],aid)
            if data["role"]=="template":
                blob=asset
            else:
                for i,(location,text) in enumerate(data["segments"]):
                    for j,start in enumerate(range(0,len(text),1800)):
                        excerpt=text[start:start+1800]
                        if excerpt.strip():
                            materials.append({"id":f"{aid}.{i}.{j}","role":data["role"],"name":data["name"],
                                              "location":location,"sha256":data["sha256"],"text":excerpt})
        return blob,materials

    def create(self,question,idea,depth,workspace,assets,mapping,trace_id,request_id):
        params=dict(question=question.strip(),idea=idea.strip(),workspace=self.workspace_key(workspace),
                    assets=unique(assets),depth=depth,trace_id=trace_id)
        if not params["question"] or not params["idea"]:raise ValueError("项目题目与研究设想必填")
        if depth not in {"standard","deep"}:raise ValueError("请选择标准或深入追查。")
        def initial():
            if sum(self.material(workspace,a)[0]["role"]=="template" for a in params["assets"])>1:
                raise ValueError("请选择一份当次模板")
            blob,_=self.inputs(params)
            fields=template_fields(blob)
            if mapping:
                from .proposal_documents import paragraph_catalog
                allowed={f["key"] for f in fields+paragraph_catalog(blob)}
                if any(m["key"] not in allowed or not m["title"].strip() for m in mapping):raise ValueError("INVALID_TEMPLATE_MAPPING")
                fields=[dict(m) for m in mapping]
                if any(m.get("min_chars") and m.get("max_chars") and m["min_chars"]>m["max_chars"] for m in fields):
                    raise ValueError("栏目最少字数不能超过最多字数")
            if not fields or len({f["key"] for f in fields})!=len(fields):
                raise ValueError("请先为模板的填写位置映射栏目")
            if not any(not bibliography_field(f) for f in fields):
                raise ValueError("请至少选择一个正文栏目，参考文献会根据正文引用生成。")
            if trace_id:
                trace=self.service.evidence_trace.get(trace_id)
                if trace["execution_status"]!="completed":raise ValueError("请选择已完成的追查")
            return {**params,"phase":"evidence","sections":fields,"drafts":{},"audits":{},"history":[],"version":1}
        return self.summary(self.new(request_id,[params,mapping],initial))

    def validate_task(self,t,result):
        value=super().validate_task(t,result)
        inputs=t["inputs"]
        if t["stage"]=="grant_map":
            keys={x["key"] for x in inputs["sections"]}
            if any(not set(obj["sections"])<=keys for obj in value["objectives"]):
                raise ValueError("UNKNOWN_TEMPLATE_SECTION")
        if t["stage"]=="grant_section":
            allowed={r["id"]:r["role"] for r in inputs["sources"]}
            if not all(value["paragraphs"]):raise ValueError("EMPTY_SECTION")
            for para in value["paragraphs"]:
                for st in para:
                    if not set(st["refs"])<=allowed.keys():raise ValueError("UNKNOWN_SOURCE")
                    if any(allowed[r]=="example" for r in st["refs"]):
                        raise ValueError("往年申请书只能参考体例，不能用作本项目的证据。")
                    if st["kind"] in {"team","literature"} and (not st["refs"] or any(allowed[r]!=st["kind"] for r in st["refs"])):
                        raise ValueError("MISSING_OR_WRONG_FACT_SOURCE")
            length=sum(len(st["text"].strip()) for para in value["paragraphs"] for st in para)
            section=inputs["section"]
            if section.get("max_chars") and length>section["max_chars"]:
                raise ValueError(f"栏目正文 {length} 字，超过上限 {section['max_chars']}")
            if section.get("min_chars") and length<section["min_chars"] and not value["missing"]:
                raise ValueError("正文未达最低篇幅；请补充已有论据，资料不足时明确填写待补材料。")
        if t["stage"]=="grant_audit" and sorted(j["sentence"] for j in value["judgments"])!=list(range(1,len(inputs["sentences"])+1)):
            raise ValueError("AUDIT_EACH_SENTENCE_ONCE")
        return value

    def control(self,sid,action,revision):
        with self.service.lock:
            result=super().control(sid,action,revision)
            s=self.get(sid)
            if s.get("owns_trace") and s["phase"]=="evidence":
                flow=self.service.evidence_trace
                child=flow.get(s["trace_id"])
                states={"resume":{"paused","failed"},"pause":{"running","queued"},"cancel":{"running","queued","failed","paused"}}
                if child["execution_status"] in states[action]:
                    flow.control(child["id"],action,child["revision"])
            return result

    @staticmethod
    def choose_sources(query,items,limit):
        tokens=set(search_terms(query))
        return sorted(items,key=lambda x:-len(tokens.intersection(search_terms(x["text"]))))[:limit]

    def advance(self,s):
        traceflow=self.service.evidence_trace
        if s["phase"]=="evidence":
            if not s.get("trace_id"):
                # A pause/cancel must see either no child or the linked child.
                with self.service.lock:
                    current=self.get(s["id"])
                    if current["revision"]!=s["revision"] or current.get("trace_id"):
                        return
                    trace=traceflow.create(s["question"]+"\n"+s["idea"],s["depth"],s["id"]+"-sources")
                    self.commit(s,trace_id=trace["id"],owns_trace=True)
                return
            trace=traceflow.get(s["trace_id"])
            if trace["execution_status"] in {"paused","cancelled","failed"}:
                raise ValueError("引用追查需要处理："+trace["id"]+" "+str(trace.get("error") or trace["execution_status"]))
            if trace["execution_status"]=="completed":self.commit(s,phase="map")
            return
        blob,materials=self.inputs(s)
        trace=traceflow.get(s["trace_id"])
        records=list(trace["evidence"].values())
        refs=[{"id":r["id"],"role":"literature","text":r["source_exact_span"],"paper":r["paper_id"],"page":r["page"]} for r in records]
        ctx={"topic":s["question"],"idea":s["idea"],"sections":s["sections"]}
        if s["phase"]=="map":
            ctx["guidelines"]=self.choose_sources(s["question"]+" 申报要求 字数 栏目 条件", [m for m in materials if m["role"]=="guide"],36)
            ctx["literature_coverage"]=trace.get("coverage",[])
            matrix=self.generate(s,"grant_map",ctx)
            self.commit(s,matrix=matrix,phase="sections")
            return
        pending=[f for f in s["sections"] if f["key"] not in s["drafts"] and not bibliography_field(f)]
        if not pending:
            cited={r for draft in s["drafts"].values() for paragraph in draft["paragraphs"] for sentence in paragraph for r in sentence["refs"]}
            traceflow.sources.verify([r for r in records if r["id"] in cited])
            self.commit(s,phase="complete",execution_status="completed")
            return
        sec=pending[0]
        query=sec["title"]+" "+s["idea"]
        sources=self.choose_sources(query,refs,14)
        for role,n in (("guide",8),("team",12),("example",2)):
            sources.extend(self.choose_sources(query,[m for m in materials if m["role"]==role],n))
        ctx.update(section=sec,matrix=s["matrix"],sources=sources,revision_note=s.get("change",""))
        if s["phase"]=="sections":
            if s.get("feedback"):ctx.update(feedback=s["feedback"],previous=s["candidate"])
            draft=self.generate(s,"grant_section",ctx)
            self.commit(s,candidate=draft,phase="section_audit")
            return
        sentences=[a for p in s["candidate"]["paragraphs"] for a in p]
        audit=self.generate(s,"grant_audit",{**ctx,"sentences":sentences})["judgments"]
        bad={x["sentence"]:x["reason"] for x in audit if not x["supported"]}
        if bad and not s.get("feedback"):
            self.commit(s,feedback=audit,phase="sections")
            return
        i=0
        draft=s["candidate"]
        for p in draft["paragraphs"]:
            for j in range(len(p)):
                i+=1
                if i in bad:
                    p[j]={"text":"待补："+bad[i],"kind":"gap","refs":[]}
                    draft["missing"].append(bad[i])
        self.commit(s,drafts={**s["drafts"],sec["key"]:draft},audits={**s["audits"],sec["key"]:audit},
                    feedback=[],candidate=None,phase="sections")

    def revise(self,sid,revision,objective,changes):
        s=self.get(sid)
        if revision!=s["revision"] or s["execution_status"]!="completed":raise ValueError("STALE_OR_UNFINISHED_PROPOSAL")
        objectives=list(s["matrix"]["objectives"])
        if not 0<=objective<len(objectives):raise ValueError("UNKNOWN_OBJECTIVE")
        before=objectives[objective]
        after=Objective.model_validate(changes).model_dump()
        if not set(after["sections"])<={f["key"] for f in s["sections"]}:raise ValueError("UNKNOWN_SECTION")
        targets=set(before["sections"]+after["sections"])
        objectives[objective]=after
        history=s["history"]+[{"version":s["version"],"matrix":s["matrix"],"drafts":s["drafts"],"audits":s["audits"],
                               "revision":s["revision"],"updated_at":s["updated_at"]}]
        out=self.save(sid,revision,revision=revision+1,version=s["version"]+1,phase="sections",execution_status="queued",
                      history=history,matrix={**s["matrix"],"objectives":objectives},change=after["objective"],
                      drafts={k:v for k,v in s["drafts"].items() if k not in targets},
                      audits={k:v for k,v in s["audits"].items() if k not in targets},feedback=[],task_id=None)
        self.service.scheduler.wake()
        return self.summary(out)

    def version(self,sid,version=None):
        s=self.get(sid)
        s["latest_version"]=s["version"]
        if version is None or version==s["version"]:return s
        for previous in s.get("history",[]):
            if previous["version"]==version:
                return {**s,**previous,"phase":"complete","execution_status":"completed","error":None,"task_id":None,
                        "updated_at":previous.get("updated_at"),"revision":previous.get("revision")}
        raise KeyError(f"申报书版本 {version}")

    def source(self,sid,ref,version=None):
        s=self.version(sid,version)
        selected={r for draft in s["drafts"].values() for paragraph in draft["paragraphs"] for sentence in paragraph for r in sentence["refs"]}
        if ref not in selected:raise KeyError(ref)
        trace=self.service.evidence_trace.get(s["trace_id"])
        if ref in trace["evidence"]:
            r=trace["evidence"][ref]
            self.service.evidence_trace.sources.verify([r])
            return {**r,"role":"literature","paper":trace["papers"][r["paper_id"]],"url":source_url(r)}
        _,materials=self.inputs(s)
        material=next((m for m in materials if m["id"]==ref),None)
        if not material:raise ValueError("无法定位这一版本所引用的项目材料。")
        return material

    def export(self,sid,fmt,version=None):
        s=self.version(sid,version)
        if s["execution_status"]!="completed":raise ValueError("申请书仍在生成")
        blob,materials=self.inputs(s)
        trace=self.service.evidence_trace.get(s["trace_id"])
        evidence=trace["evidence"]
        used=unique(r for field in s["sections"] for para in s["drafts"].get(field["key"],{}).get("paragraphs",[])
                    for st in para for r in st["refs"])
        if set(used)-evidence.keys()-{m["id"] for m in materials}:
            raise ValueError("申请书有尚未定位的引用，请核对原始材料。")
        verified=[evidence[r] for r in used if r in evidence]
        self.service.evidence_trace.sources.verify(verified)
        paper_ids=unique(r["paper_id"] for r in verified)
        numbers={pid:i for i,pid in enumerate(paper_ids,1)}
        bibliography=["["+str(numbers[pid])+"] "+trace["papers"][pid]["title"]+" "+str(trace["papers"][pid].get("year") or "")+
                      (" DOI "+trace["papers"][pid]["doi"] if trace["papers"][pid].get("doi") else "") for pid in paper_ids]
        sections=[]
        ref_field=False
        missing=list(s["matrix"]["gaps"])
        for f in s["sections"]:
            if bibliography_field(f) or ("参考文献" in f["title"] and f["key"] not in s["drafts"]):
                body="\n".join(bibliography)
                ref_field=True
            else:
                d=s["drafts"][f["key"]]
                paragraphs=[]
                for para in d["paragraphs"]:
                    lines=[]
                    for st in para:
                        citations=unique(numbers[evidence[k]["paper_id"]] for k in st["refs"] if k in evidence)
                        cite="".join(f"[{n}]" for n in citations)
                        sentence=st["text"].strip()
                        if cite:
                            punctuation=re.search(r"[。！？.!?]+$",sentence)
                            pos=punctuation.start() if punctuation else len(sentence)
                            sentence=sentence[:pos]+cite+sentence[pos:]
                        if lines and lines[-1][-1:].isascii() and sentence[:1].isascii():
                            sentence=" "+sentence
                        lines.append(sentence)
                    paragraphs.append("".join(lines))
                body="\n".join(paragraphs)
                missing.extend(d["missing"])
            sections.append([f["key"],body])
        if bibliography and not ref_field:
            sections[-1][1]+="\n参考文献\n"+"\n".join(bibliography)
        if fmt=="docx":return fill_template(blob,sections)
        if fmt=="md":
            return ("\n\n".join(["# "+s["question"]]+["## "+f["title"]+"\n\n"+entry[1] for f,entry in zip(s["sections"],sections)])+"\n").encode()
        ledger={"version":s["version"],"topic":s["question"],"matrix":s["matrix"],"sections":s["drafts"],"audit":s["audits"],
                "literature":[{**r,"url":source_url(r)} for r in verified],"materials":[m for m in materials if m["id"] in used],
                "missing":unique(missing),"references":bibliography}
        return json.dumps(ledger,ensure_ascii=False,indent=2).encode()
