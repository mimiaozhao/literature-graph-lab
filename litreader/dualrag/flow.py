"""Evidence-first reviews. A single user confirmation separates discovery and writing."""
from collections import defaultdict
import json
import os
from pathlib import Path
import re
import uuid

from pydantic import Field
from review_writing.schemas import StrictModel, NonEmpty
from review_writing.store import digest
from ..evidence_flow import WritingFlow,WritingTasks
from ..evidence_sources import frozen_sources
from .retrieval import evidence_artifact, discover, hits, query_local, rank
from .vendor.tasks.review.consistency_guard import guard_consistency
from .interpret import Interpretation,packets

LIMIT=185_000


def size(value):
    return len(json.dumps(value,ensure_ascii=False,separators=(",",":")).encode())


def groups(rows, limit=LIMIT):
    batch=[]
    used=2
    for row in rows:
        cost=size(row)
        if cost+2>limit:raise ValueError("单条材料超过生成预算，请核对该来源："+str(row.get("id","")))
        if batch and used+cost+1>limit:
            yield batch
            batch=[];used=2
        used+=cost+int(bool(batch))
        batch.append(row)
    if batch:yield batch


def windows(row):
    """Keep full immutable records; exceptionally long text travels in ordered character ranges."""
    if size(row)+2<=LIMIT:return [row]
    text=row.get("text","")
    metadata={k:v for k,v in row.items() if k!="text"}
    if not text or size(metadata)>LIMIT//2:raise ValueError("单条材料的元数据过大")
    return [{**metadata,"text":text[i:i+12000],"span":[i,min(i+12000,len(text))]}
            for i in range(0,len(text),12000)]


def chapter_allowance(total, count, index):
    """Share the full character budget, including its remainder."""
    return total//count + int(index < total%count)


def prose_length(paragraphs):
    return sum(len(re.sub(r"\s","",p["text"])) for p in paragraphs if p)


class Terms(StrictModel):
    chinese:NonEmpty
    english:NonEmpty


class Chapter(StrictModel):
    title:NonEmpty
    claim:NonEmpty
    papers:list[str]=Field(min_length=1)
    gap:str


class Outline(StrictModel):
    chapters:list[Chapter]=Field(min_length=1,max_length=12)


class Text(StrictModel):
    text:NonEmpty
    refs:list[str]=Field(min_length=1)


class Prose(StrictModel):
    paragraphs:list[Text]
    gaps:list[str]


class Verdict(StrictModel):
    index:int
    supported:bool
    reason:NonEmpty


class Audit(StrictModel):
    judgments:list[Verdict]


class ChapterIssue(StrictModel):
    chapter:int
    reason:NonEmpty


class Coherence(StrictModel):
    problems:list[ChapterIssue]


class ReviewTasks(WritingTasks):
    def bundle(self,tid):
        b=super().bundle(tid)
        stage=b["stage"];schema=b["output_schema"];data=b["inputs"]
        if stage=="dr_outline":
            schema["$defs"]["Chapter"]["properties"]["papers"]["items"]["enum"]=[p["key"] for p in data["papers"]]
        elif stage=="dr_interpret":
            schema["$defs"]["Revision"]["properties"]["paper"]["enum"]=[p["key"] for p in data["papers"]]
            if not data["pairs"]:
                schema["properties"]["comparisons"]["maxItems"]=0
            else:
                props=schema["$defs"]["Relation"]["properties"]
                props["pair"]["enum"]=[p["id"] for p in data["pairs"]]
                props["refs"]["items"]["enum"]=[e["id"] for p in data["papers"] for e in p["originals"]]
                b["instructions"]+=" refs 中仅填提供的 E 编号，不加论文前缀。证据不足可留空。"
        elif stage in {"dr_notes","dr_write"}:
            if data.get("compression_targets"):
                props={k:{"type":"string","minLength":1,"maxLength":v} for k,v in data["compression_targets"].items()}
                b["output_schema"]={"type":"object","additionalProperties":False,"properties":props,"required":list(props)}
                b["instructions"]="精简各段到标明的字符上限以内。保留事实、条件、数值及结论边界，删除重复背景。只返回每段的完整新正文，引用由程序原样恢复。"
                return b
            refs=sorted({ref for row in data["materials"] for ref in row["refs"]})
            if not refs:
                schema["properties"]["paragraphs"]["maxItems"]=0
            elif len(refs)<=500:
                schema["$defs"]["Text"]["properties"]["refs"]["items"]["enum"]=refs
            else:
                # Large enums can exceed the structured-output transport limits.
                # validate_task enforces membership against the exact batch after translation.
                b["instructions"]+=" 引文编号只能来自本批材料的 refs，逐项核对，禁止编造。"
            if stage=="dr_notes" and data.get("reduce_notes"):
                b["instructions"]+=" 合并重复论述，把本批笔记压缩到原长度的一半以内，保留支撑原文编号、研究条件和无法核实的限制。"
            if data.get("repair_one"):
                schema["properties"]["paragraphs"]["maxItems"]=1 if refs else 0
                schema["$defs"]["Text"]["properties"]["text"]["maxLength"]=data["paragraph_maximum"]
                b["instructions"]+=" 只修订这一段，直接删去无法核实的部分，保留能证明的完整句。整段缺少依据时 paragraphs 返回空，并在 gaps 说明。"
        elif stage=="dr_check":
            schema["$defs"]["Verdict"]["properties"]["index"]["enum"]=[p["index"] for p in data["paragraphs"]]
        elif stage=="dr_coherence":
            schema["$defs"]["ChapterIssue"]["properties"]["chapter"]["enum"]=list(dict.fromkeys(p["chapter"] for p in data["passages"]))
        return b


class DualReview(WritingFlow):
    kind,lane="dualrag_review","dual_review"
    models={"dr_terms":Terms,"dr_outline":Outline,"dr_notes":Prose,"dr_write":Prose,"dr_check":Audit,"dr_coherence":Coherence,"dr_interpret":Interpretation}
    prompts={
        "dr_interpret":"按研究问题和原文复核五级分级。changes 只返回真正需要调整的 paper、level、reason，无需为每篇填写。若提供 pairs，就每对比较原文的研究对象、工况、指标、单位和结论，引用双方实际支持的原文 ID。不能确认可比或信息不足时选 insufficient，切勿把相关性当作矛盾。无 pairs 时 comparisons 为空。",
        "dr_coherence":"按章节论点检查全文。仅列可具体定位的跨章重复、同一术语或指标前后不一致、工况差异被写作结论冲突等实质问题。不同单位下的合理比较应保留。为需要回改的章节提供精确原因，未发现问题时返回空数组。不要重写文章。",
        "dr_terms":"为库内文献检索各写一个精炼中英文查询。保留原题核心概念、研究对象和范围。",
        "dr_outline":"根据分级证据池、时间线、冲突线索与原包骨架拟定服务研究问题的目录。每章一个论点，列出最有依据的论文 key，写明缺口。按证据决定章数；同主题同年代工作合并。避免逐篇罗列，保留条件差异。只输出章节和论点，不写正文。",
        "dr_notes":"围绕本章论点整理完整引文或带原文编号的前批笔记。提炼可比较的结果、条件、反例和局限。每段 refs 只用对应材料给出的原文编号。尽可能涵盖有实际贡献的不同论文。没有证据的结论列入 gaps。文字精炼。",
        "dr_write":"按本章论点写自然语言综述。每段为主题句、跨文献证据与过渡，按机制或时间演进组织；按给出的篇幅和实际引用目标写。事实和数值必须由所列原文或已核查笔记支持。相异工况不可直接比较；无法解决的分歧并列。用自然语言，不输出内部编号、模型操作、占位或手写引文，系统按 refs 插入作者年份。不要虚构来源或为了篇数添加无关引文。",
        "dr_check":"逐段对照该段直接引用的原文。检查数值、单位、适用边界、二手引述、因果关系、条件可比性及叙述是否重复。凡原文不能支持的陈述请指出具体问题；按输入 index 每段判定一次。"
    }

    def __init__(self,service):
        super().__init__(service)
        self.tasks=ReviewTasks(self)

    def artifact(self,value):
        key=digest(value)
        folder=self.service.root/".state/reader/dualrag_reviews"
        folder.mkdir(parents=True,exist_ok=True)
        path=folder/(key+".json")
        if not path.exists():
            tmp=folder/(uuid.uuid4().hex+".tmp")
            tmp.write_text(json.dumps(value,ensure_ascii=False,separators=(",",":")),encoding="utf-8")
            os.replace(tmp,path)
        return key

    def data(self,key):
        if not re.fullmatch(r"[0-9a-f]{64}",key):raise ValueError("INVALID_REVIEW_ARTIFACT")
        value=json.loads((self.service.root/".state/reader/dualrag_reviews"/(key+".json")).read_text(encoding="utf-8"))
        if digest(value)!=key:raise ValueError("综述快照内容发生变化")
        return value

    def create(self,question,minimum,min_chars,max_chars,request_id,scope_in=(),scope_out=(),legacy=None,language="zh",cohort=None,cohort_identity=None,
               evidence_trace_id=None,reading_ids=None):
        question=question.strip()
        if not question or min_chars<1 or max_chars<min_chars or not 1<=minimum<=200:raise ValueError("请核对研究问题、篇数和篇幅")
        params=dict(question=question,minimum=minimum,min_chars=min_chars,max_chars=max_chars,
                    scope_in=list(scope_in),scope_out=list(scope_out),language=language,legacy=legacy,cohort_identity=cohort_identity)
        def initial():
            frozen=cohort() if cohort else None
            selected=[{"reading_id":r["reading_id"],"title":r.get("title") or r["reading_id"]}
                      for r in frozen["rows"]] if reading_ids else []
            return {**params,"phase":"terms","fixed":frozen is not None,"sources":self.artifact(frozen if frozen is not None else frozen_sources(self.service.lab)),
                    "evidence_trace_id":evidence_trace_id,"reading_ids":reading_ids,"selected":selected,
                    "selection_count":len(frozen["rows"]) if frozen is not None else None,
                    "cursor":0,"packs":[],"unavailable":[],"drafts":[],"chapter":0,"warnings":[]}
        fingerprint={k:v for k,v in params.items() if k!="cohort_identity" or v is not None}
        return self.summary(self.new(request_id,fingerprint,initial))

    def legacy_selection(self,sid):
        old=self.store.get("reader_reviews",sid)
        if not old.get("project_id") or not old.get("contract"):
            raise ValueError("历史综述还没有冻结选文，请新建综述并重新选择范围。")
        project=self.service.lab.review.get(old["project_id"])
        sections=(old.get("research") or {}).get("sections",{})
        selectors=list(dict.fromkeys(r for k in sections.values()
            for r in self.store.get("reader_sections",k).get("selected",[])))
        if not sections:
            selectors=list(dict.fromkeys(old.get("reading_ids",[])))
        if not selectors:
            raise ValueError("历史综述没有已确认的文献，无法复用选文。")
        if not all(project.get("heads",{}).get(k) for k in ("corpus","evidence")):
            raise ValueError("历史综述缺少冻结的语料或证据，请先核对旧任务。")
        corpus=self.service.lab.review._data(project,"corpus")["readings"]
        rows={r["reading_id"]:r for r in corpus}
        missing=set(selectors)-rows.keys()
        if missing:raise ValueError("旧任务的选文与冻结语料不同，请先核对："+str(sorted(missing)))
        return old,project,[rows[k] for k in selectors]

    def migrate(self,sid):
        old,project,rows=self.legacy_selection(sid)
        selectors=[r["reading_id"] for r in rows]
        def frozen():
            selected=set(selectors)
            records=self.service.lab.review._data(project,"evidence")["records"]
            return {"rows":rows,"records":[r for r in records if r["reading_id"] in selected]}
        c=old["contract"]
        return self.create(old["topic"],old["target_papers"],c["target_min_chars"],c["target_max_chars"],
            "from:"+sid+":"+digest([selectors,project["heads"]["corpus"]["sha256"],project["heads"]["evidence"]["sha256"],c]),
            c.get("scope_in",[]),c.get("scope_out",[]),sid,c.get("language","zh"),frozen)

    def selected_versions(self,chosen):
        """Freeze version identities in one read. Workers verify files and anchors in small batches."""
        with self.store.tx() as db:
            db.execute("BEGIN")
            rows=[dict(row) for row in db.execute("""
                SELECT r.id AS reading_id,coalesce(a.paper_id,json_extract(r.data,'$.paper_id')) AS paper_id,
                       json_extract(r.data,'$.pdf_sha256') AS pdf_sha256,
                       json_extract(r.data,'$.knowledge_sha256') AS knowledge_sha256,
                       json_extract(r.data,'$.source_map_sha256') AS source_map_sha256,
                       coalesce(nullif(json_extract(p.data,'$.title'),''),r.id) AS title
                FROM json_each(?) i JOIN records r ON r.kind='readings' AND r.id=i.value
                LEFT JOIN aliases a ON a.alias=json_extract(r.data,'$.paper_id')
                LEFT JOIN papers p ON p.id=coalesce(a.paper_id,json_extract(r.data,'$.paper_id'))
                WHERE json_extract(r.data,'$.status')='ready' AND json_extract(r.data,'$.validation.ok')=1
                ORDER BY i.key""",(json.dumps(chosen),))]
        if len(rows)!=len(chosen) or not all(all(row.values()) for row in rows):
            raise ValueError("选文中有尚未完成解读或已失效的版本，请刷新文献清单。")
        if len({r["paper_id"] for r in rows})!=len(rows):
            raise ValueError("同一篇论文只能选一个解读版本。")
        return {"rows":rows,"records":[],"collect_saved":True,"deferred_snapshot":True}

    def from_contract(self,contract,reading_ids=None,graph_id=None,allow_multiple_versions=False,request_id=None,
                      evidence_trace_id=None,defer_selected=False):
        from review_writing.validation import validate_contract
        c=validate_contract(contract)
        chosen=list(dict.fromkeys(reading_ids or []))
        if (graph_id is not None or reading_ids is not None) and not chosen and not evidence_trace_id:
            raise ValueError("请显式选择要纳入综述的阅读版本或 PDF。")
        def frozen():
            if defer_selected and graph_id is None and not allow_multiple_versions and not any(r.startswith("pdf:") for r in chosen):
                return self.selected_versions(chosen)
            rows=self.service.lab.review.gateway.snapshot(chosen,graph_id,allow_multiple_versions)["readings"]
            return {"rows":rows,"records":[],"collect_saved":True}
        cohort=frozen if chosen else None
        if evidence_trace_id and not chosen:
            t=self.service.evidence_trace.get(evidence_trace_id)
            if t["execution_status"]!="completed":raise ValueError("所选证据包尚未完成")
            from review_writing.pdf_sources import selector,for_review
            ids=[p.get("reading_id") or selector(p["file_id"],t["snapshot"]["pdfs"][pid]["sha256"]) for pid,p in t["papers"].items()]
            if not ids:
                raise ValueError("证据包中没有可用于综述的论文。")
            rows=self.service.lab.review.gateway.snapshot(ids,graph_id,allow_multiple_versions)["readings"]
            by_pid={r["paper_id"]:r for r in rows}
            records=[for_review(by_pid[r["paper_id"]],r) if r.get("file_id") else r for r in t["evidence"].values()]
            cohort=lambda:{"rows":rows,"records":records}
        return self.create(c["question"],max(1,c.get("min_papers",1)),c["target_min_chars"],c["target_max_chars"],
                           request_id or uuid.uuid4().hex,c["scope_in"],c["scope_out"],language=c["language"],cohort=cohort,
                           cohort_identity=digest([chosen,graph_id,allow_multiple_versions,evidence_trace_id]),
                           evidence_trace_id=evidence_trace_id if not chosen else None,reading_ids=chosen or None)

    def history(self):
        columns=("id","question","depth","phase","execution_status","revision","created_at","updated_at","error",
                 "minimum","min_chars","max_chars","language","legacy","chapter","pool_count","counts","evidence_trace_id")
        rows=self.store.project(self.kind,columns)
        for row in rows:
            if isinstance(row["counts"],str):
                row["counts"]=json.loads(row["counts"])
        return sorted(rows,key=lambda row:row["updated_at"] or "",reverse=True)

    def summary(self,s):
        return {**super().summary(s),**{k:s.get(k) for k in ("minimum","min_chars","max_chars","legacy","chapter","cursor","counts","unavailable","warnings","stop_reason",
            "scope_in","scope_out","fixed","language","evidence_trace_id","reading_ids","selected","created_at")}}

    def view(self,sid):
        from .render import author
        from ..evidence_sources import source_url
        s=self.get(sid)
        if s.get("legacy") and s.get("fixed") and not s.get("selected") and s["execution_status"] not in {"running","queued"}:
            # Recover pre-selection-UI snapshots, including PDF-only selectors.
            rows=self.data(s["sources"])["rows"]
            s["selected"]=[{"reading_id":r["reading_id"],"title":r.get("title") or r["reading_id"]} for r in rows]
            s["reading_ids"]=[r["reading_id"] for r in rows]
        pool=self.data(s["pool"]) if s.get("pool") else {}
        analysis=self.data(s["analysis"]) if s.get("analysis") else {}
        levels={key:level for level,keys in analysis.get("levels",{}).items() for key in keys}
        sources=[]
        by_ref={}
        for pid,paper in pool.items():
            meta=paper["meta"]
            info={"key":paper["key"],"paper_id":pid,"title":meta.get("title") or pid,
                  "year":meta.get("year"),"doi":meta.get("doi"),"author":author(meta,s.get("language","zh")),
                  "level":levels.get(paper["key"],"adjacent"),"record_count":len(paper["records"])}
            sources.append(info)
            by_ref.update({eid:(info,entry) for eid,entry in paper["records"].items()})
        drafts=[self.data(k) for k in s["drafts"]]
        cited=set()
        for chapter in drafts:
            for paragraph in chapter["paragraphs"]:
                citations={}
                for eid in paragraph["refs"]:
                    info,entry=by_ref[eid]
                    url=source_url(entry)
                    cited.add(info["key"])
                    link=citations.setdefault((info["key"],url),{**info,"url":url,"page":entry["page"],"refs":[]})
                    link["refs"].append(eid)
                paragraph["citations"]=list(citations.values())
        phase=s["phase"]
        status=s["execution_status"]
        total=len((s.get("outline") or {}).get("chapters",[]))
        cap=len(pool) if s.get("pool") or phase=="insufficient" else None
        editing=phase=="outline_review" and status=="awaiting_confirmation"
        units={"interpret":("interpret_units","interpret_cursor"),"notes":("pieces","batch_index"),
               "audit":("audit_units","batch_index")}.get(phase)
        batches=len(s.get(units[0],[])) if units else 0
        progress={"chapter":min(total,s.get("chapter",0)+1) if s.get("assignments") else 0,
                  "chapters":total,"completed_chapters":len(drafts),"batch":min(batches,s.get(units[1],0)+1) if units else 0,
                  "batches":batches,"checked_sources":s.get("cursor",0),"selected_sources":s.get("selection_count"),
                  "cited":len(cited),"characters":sum(prose_length(c["paragraphs"]) for c in drafts)}
        return {**self.summary(s),"outline":s.get("outline"),"outline_hash":s.get("outline_hash"),
                "selection_count":s.get("selection_count"),"pool_count":s.get("pool_count"),
                "drafts":drafts,"diagnostics":s.get("diagnostics"),"sources":sources,"progress":progress,
                "assignments":s.get("assignments",[]),"revision_issues":s.get("revision_issues",[]),
                "previous_counts":s.get("previous_counts"),
                "citation_capacity":cap,"citation_shortfall":max(0,s["minimum"]-len(cited)),
                "can_confirm":editing,"can_refresh_outline":editing,"can_resume":status in {"failed","paused"},
                "can_cancel":status in {"failed","paused","queued","running","awaiting_confirmation"},
                "can_revise":phase=="delivered" and status=="draft"}

    def evidence(self,sid,paper=None):
        from ..evidence_sources import source_url
        s=self.get(sid)
        rows=self.data(s["pool"]).values() if s.get("pool") else []
        result={"project_id":sid,"revision":s["revision"]}
        if paper is not None:
            row=next((p for p in rows if p["key"]==paper),None)
            if row is None:raise KeyError(paper)
            rows=[row]
            result.update(paper=row["meta"],layers=row["layers"])
        records=[r for p in rows for r in p["records"].values()]
        self.service.evidence_trace.sources.verify(records)
        return {**result,"records":[{**r,"url":source_url(r)} for r in records]}

    def validate_task(self,t,result):
        if t["stage"]=="dr_write" and t["inputs"].get("compression_targets"):
            limits=t["inputs"]["compression_targets"]
            if not isinstance(result,dict) or set(result)!=set(limits):raise ValueError("压缩稿段落不完整")
            if any(not isinstance(result[k],str) or not result[k].strip() or len(result[k])>v for k,v in limits.items()):
                raise ValueError("修订后的段落仍超出给定篇幅")
            return {"paragraphs":[{**p,"text":result[f"p{i}"]} for i,p in enumerate(t["inputs"]["original"])],"gaps":t["inputs"]["gaps"]}
        value=super().validate_task(t,result)
        i=t["inputs"]
        if t["stage"]=="dr_outline":
            self.check_outline(value,{p["key"] for p in i["papers"]})
        if t["stage"]=="dr_interpret":
            papers={r["key"]:{e["id"] for e in r["originals"]} for r in i["papers"]}
            if any(r["paper"] not in papers for r in value["changes"]):raise ValueError("未知论文")
            pairs={p["id"]:p["papers"] for p in i["pairs"]}
            if sorted(r["pair"] for r in value["comparisons"])!=sorted(pairs):raise ValueError("核对当前批次的配对")
            for row in value["comparisons"]:
                allowed=[papers[k] for k in pairs[row["pair"]]]
                refs=set(row["refs"])
                if not refs<=set.union(*allowed) or row["status"]!="insufficient" and not all(refs&v for v in allowed):
                    row.update(status="insufficient",refs=[],reason="该候选关系缺少可核对的配对原文，保留为待核线索。")
        if t["stage"] in {"dr_write","dr_notes"}:
            allowed={e for row in i["materials"] for e in row["refs"]}
            if t["stage"]=="dr_notes" and i.get("reduce_notes") and size(value["paragraphs"])>max(4096,size(i["materials"])*3//4):
                raise ValueError("这一批笔记合并后仍过长，请合并重复表述、保留原文编号和条件，并将长度压缩至原来的一半。")
            for p in value["paragraphs"]:
                if not set(p["refs"])<=allowed:raise ValueError("段落引用超出本批原文范围")
                p["refs"]=list(dict.fromkeys(p["refs"]))
                if re.search(r"\b(?:E\d+|P\d{4}|evidence_[0-9a-f]+)\b",p["text"]):
                    raise ValueError("正文只写科学论述，把内部引用标识放在 refs")
            # Reject non-converging summaries while the current model unit
            # is still retryable. A failed merge must not strand a checkpoint.
            if (t["stage"]=="dr_notes" and (i.get("reduce_notes") or size(i["materials"])>LIMIT//2)
                    and size(value["paragraphs"])>=size(i["materials"])):
                raise ValueError("本批笔记过长，请合并同类结论、保留每项原文编号并精简措辞。")
        if t["stage"]=="dr_check" and sorted(v["index"] for v in value["judgments"])!=sorted(x["index"] for x in i["paragraphs"]):
            raise ValueError("每段须核对一次")
        if t["stage"]=="dr_coherence" and any(v["chapter"] not in {p["chapter"] for p in i["passages"]} for v in value["problems"]):
            raise ValueError("只能标注当前批次的章节")
        return value

    @staticmethod
    def check_outline(outline,allowed):
        Outline.model_validate(outline)
        for ch in outline["chapters"]:
            if not set(ch["papers"])<=allowed:raise ValueError("目录包含证据池以外的论文")

    def save_outline(self,sid,revision,previous_hash,outline):
        with self.service.lock:
            s=self.get(sid)
            if (s["phase"]!="outline_review" or s["execution_status"]!="awaiting_confirmation" or
                    s["outline_hash"]!=previous_hash or s["revision"]!=revision):
                raise ValueError("目录状态已变化，请刷新后核对修改。")
            self.check_outline(outline,{p["key"] for p in self.data(s["pool"]).values()})
            if digest(outline)!=previous_hash:
                self.save(sid,revision,revision=revision+1,outline=outline,outline_hash=digest(outline),
                          previous_outline=self.artifact(s["outline"]))
        return self.view(sid)

    def confirm(self,sid,revision,previous_hash,outline):
        with self.service.lock:
            s=self.get(sid)
            if s["phase"]!="outline_review" or s["execution_status"]!="awaiting_confirmation" or s["outline_hash"]!=previous_hash:
                raise ValueError("目录状态已变化，请刷新")
            pool=self.data(s["pool"])
            self.check_outline(outline,{p["key"] for p in pool.values()})
            assignments=[list(dict.fromkeys(ch["papers"])) for ch in outline["chapters"]]
            for p in pool.values():
                if any(p["key"] in a for a in assignments):continue
                matches=rank(p["meta"]["title"],[(i,c["title"]+" "+c["claim"]) for i,c in enumerate(outline["chapters"])])
                assignments[matches[0] if matches else min(range(len(assignments)),key=lambda i:len(assignments[i]))].append(p["key"])
            out=self.save(sid,revision,revision=revision+1,phase="chapter",execution_status="queued",outline=outline,
                          outline_hash=digest(outline),assignments=assignments,task_id=None)
        self.service.scheduler.wake()
        return self.summary(out)

    def refresh_outline(self,sid,revision,previous_hash):
        s=self.get(sid)
        if s["phase"]!="outline_review" or s["execution_status"]!="awaiting_confirmation" or s["outline_hash"]!=previous_hash:
            raise ValueError("只能重新整理待确认的目录")
        # A refresh is explicit. An approved outline or concurrent edit cannot be replaced.
        from copy import deepcopy
        profile=deepcopy(self.service.profiles.get())
        profile["writing_prompts"]=dict(self.prompts)
        profile["hash"]=digest([profile["hash"],self.prompts])
        # A new outline reuses the already reviewed pool. A new query belongs
        # in a separate session so a refresh cannot change the chosen sources.
        next_phase="outline" if s.get("analysis") and s.get("pool") else "discover"
        out=self.save(sid,revision,revision=revision+1,previous_outline=self.artifact(s["outline"]),
                      profile_snapshot=profile,outline_fragments=[],phase=next_phase,execution_status="queued",task_id=None,error=None)
        self.service.scheduler.wake()
        return self.summary(out)

    def control(self,sid,action,revision):
        s=self.get(sid)
        if s["phase"]=="outline_review" and action!="cancel":raise ValueError("请先确认目录")
        if s["execution_status"]=="draft":raise ValueError("本次已保存草稿")
        return super().control(sid,action,revision)

    def revise(self,sid,revision):
        s=self.get(sid)
        if s["phase"]!="delivered" or s["execution_status"]!="draft":raise ValueError("只能修订已交付的草稿")
        chapters=[self.data(k) for k in s["drafts"]]
        lengths=[prose_length(c["paragraphs"]) for c in chapters]
        oversize=[i for i,n in enumerate(lengths) if n>chapter_allowance(s["max_chars"],len(chapters),i)]
        targets=[i for i,c in enumerate(chapters) if c["unresolved"] or not c["paragraphs"]]
        targets.extend(x["chapter"] for x in s.get("global_problems",[]))
        if sum(lengths)<s["min_chars"]:
            targets.extend(i for i,n in enumerate(lengths) if n<chapter_allowance(s["min_chars"],len(chapters),i))
        if s["counts"]["cited"]<s["minimum"]:
            owners={eid:p["key"] for p in self.data(s["pool"]).values() for eid in p["records"]}
            cited={owners[eid] for c in chapters for p in c["paragraphs"] for eid in p["refs"]}
            targets.extend(i for i,keys in enumerate(s["assignments"]) if set(keys)-cited)
        oversize=[i for i in oversize if i not in targets]
        targets=list(dict.fromkeys(targets+oversize))
        if not targets:targets=list(range(len(chapters)))
        out=self.save(sid,revision,revision=revision+1,execution_status="queued",phase="chapter",chapter=targets[0],
                      global_pending=targets[1:],global_revised=True,compress_existing=oversize,task_id=None,error=None,
                      previous_counts=s.get("counts"),counts=None,revision_issues=s.get("warnings",[]),warnings=[],
                      previous_drafts=[*s.get("previous_drafts",[]),s["drafts"]])
        self.service.scheduler.wake()
        return self.summary(out)

    def generate(self,s,stage,inputs):
        if size(inputs)>430_000:raise ValueError("本阶段材料超出字节预算，已保留已完成批次")
        return super().generate(s,stage,inputs)

    def advance(self,s):
        phase=s["phase"]
        if phase=="terms":
            q=self.generate(s,"dr_terms",{"question":s["question"],"scope_in":s["scope_in"],"scope_out":s["scope_out"]})
            self.commit(s,terms=[q["chinese"],q["english"]],phase="collect" if s["fixed"] else "discover")
        elif phase=="collect":
            f=self.data(s["sources"])
            rows=f["rows"][s["cursor"]:s["cursor"]+8]
            if not rows:
                self.commit(s,phase="discover",selection_count=len(f["rows"]));return
            ids={r["reading_id"] for r in rows}
            records=[r for r in f["records"] if r["reading_id"] in ids]
            if f.get("deferred_snapshot"):
                verified=self.service.lab.review.gateway.snapshot([r["reading_id"] for r in rows])["readings"]
                if (len(rows)!=len(verified) or any(any(current.get(k)!=v for k,v in frozen.items() if k!="title")
                        for frozen,current in zip(rows,verified))):
                    raise ValueError("选文版本在核对期间发生变化，请按当前版本重新选文。")
                rows=verified
            if f.get("collect_saved"):
                requests=[({"reading_id":r["reading_id"],"question":s["question"]} if r.get("file_id") else
                           {"reading_id":r["reading_id"],"saved_cards":True}) for r in rows]
                records=self.service.lab.review.gateway.collect({"readings":rows},requests)["records"]
            papers,errors=evidence_artifact(self.service,rows,records,None)
            self.commit(s,packs=[*s["packs"],self.artifact(papers)],unavailable=s["unavailable"]+errors,cursor=s["cursor"]+len(rows))
        elif phase=="discover":
            from .retrieval import merge_packet
            pool={}
            for key in s["packs"]:
                for pid,p in self.data(key).items():
                    merge_packet(pool,pid,p["meta"],p["records"].values(),p["layers"])
            result=discover(self.service,s,pool,s["terms"],None if s["fixed"] else self.data(s["sources"]))
            if not pool:
                self.commit(s,execution_status="draft",phase="insufficient",warnings=["现有范围内没有可核对的正文证据"]);return
            self.commit(s,pool=self.artifact(pool),analysis=self.artifact(result),pool_count=len(pool),phase="interpret",
                        interpret_units=[self.artifact(p) for p in packets(s,pool,result)],interpret_cursor=0)
        elif phase=="interpret":
            i=s["interpret_cursor"]
            analysis=self.data(s["analysis"])
            if i>=len(s["interpret_units"]):
                self.commit(s,phase="outline");return
            batch=self.data(s["interpret_units"][i])
            result=self.generate(s,"dr_interpret",{"question":s["question"],**batch})
            for change in result["changes"]:
                for ids in analysis["levels"].values():
                    if change["paper"] in ids:ids.remove(change["paper"])
                analysis["levels"][change["level"]].append(change["paper"])
            analysis.setdefault("classification_changes",[]).extend(result["changes"])
            analysis.setdefault("reviewed_comparisons",[]).extend(result["comparisons"])
            self.commit(s,analysis=self.artifact(analysis),interpret_cursor=i+1)
        elif phase=="outline":
            pool=self.data(s["pool"]);a=self.data(s["analysis"])
            rows=[{"key":p["key"],"title":p["meta"]["title"],"year":p["meta"]["year"],
                   "level":next((k for k,v in a["levels"].items() if p["key"] in v),"adjacent"),
                   "topics":list(dict.fromkeys(x["title"] for x in p["layers"]))[:4]} for p in pool.values()]
            for p,row in zip(pool.values(),rows):
                records=p["records"]
                order=rank(" ".join([s["question"],*s["terms"]]),[(eid,r["source_exact_span"]) for eid,r in records.items()])
                eid=(order or list(records))[0]
                r=records[eid]
                row["example"]={"page":r["page"],"source":r["source_exact_span"][:540],"partial":len(r["source_exact_span"])>540}
            inputs={"question":s["question"],"scope_in":s["scope_in"],"scope_out":s["scope_out"],"language":s["language"],"papers":rows,
                    "suggested_structure":a["outline_seed"],"reviewed_comparisons":a.get("reviewed_comparisons",[]),
                    "coverage_gaps":a["gaps"],"target_length":[s["min_chars"],s["max_chars"]]}
            if size(inputs)>LIMIT:
                panels=list(groups(rows,LIMIT//2))
                done=s.get("outline_fragments",[])
                if len(done)<len(panels):
                    fragment=self.generate(s,"dr_outline",{**inputs,"papers":panels[len(done)],"purpose":"归纳当前材料支持的候选论点"})
                    self.commit(s,outline_fragments=done+[self.artifact(fragment)]);return
                fragments=[ch for k in done for ch in self.data(k)["chapters"]]
                inputs["papers"]=[{"key":p["key"],"title":p["title"][:80]} for p in rows]
                inputs["evidence_themes"]=fragments
                if size(inputs)>LIMIT:
                    # All panels have already been examined. Merge the nearest topics with provenance.
                    chapters=[]
                    for ch in fragments:
                        near=rank(ch["title"],[(i,c["title"]) for i,c in enumerate(chapters)])
                        if len(chapters)<12 and not near:chapters.append(dict(ch));continue
                        i=near[0] if near else min(range(len(chapters)),key=lambda i:len(chapters[i]["papers"]))
                        chapters[i]["papers"]=list(dict.fromkeys(chapters[i]["papers"]+ch["papers"]))
                    outline={"chapters":chapters}
                    self.check_outline(outline,{r["key"] for r in rows})
                    self.commit(s,outline=outline,outline_hash=digest(outline),execution_status="awaiting_confirmation",phase="outline_review");return
            inputs["organization_advice"]="少量论文优先合并为二至三章。仅在证据足以支撑独立论点时新开章节。"
            outline=self.generate(s,"dr_outline",inputs)
            self.commit(s,outline=outline,outline_hash=digest(outline),execution_status="awaiting_confirmation",phase="outline_review")
        elif phase=="chapter":self.prepare_chapter(s)
        elif phase=="notes":self.notes(s)
        elif phase=="write":self.write(s)
        elif phase=="compress":self.compress(s)
        elif phase=="audit":self.audit(s)
        elif phase=="repair_units":self.repair_unit(s)
        elif phase=="audit_reduce":self.audit_reduce(s)
        elif phase=="coherence":self.coherence(s)
        elif phase=="finish":self.finish(s)

    def context(self,s):
        ch=s["outline"]["chapters"][s["chapter"]]
        return {"question":s["question"],"language":s["language"],"scope_in":s["scope_in"],"scope_out":s["scope_out"],
                "chapter":{"title":ch["title"],"claim":ch["claim"],"gap":ch["gap"]},
                "outline":[c["title"] for c in s["outline"]["chapters"]]}

    def prepare_chapter(self,s):
        if s["chapter"]>=len(s["assignments"]):
            self.commit(s,phase="coherence",coherence_cursor=0,global_problems=[]);return
        pool=self.data(s["pool"])
        keys=set(s["assignments"][s["chapter"]])
        rows=[{"paper":p["key"],"title":p["meta"]["title"],"year":p["meta"].get("year"),"refs":[e["id"]],
               "page":e["page"],"text":e["source_exact_span"],"conditions":e.get("conditions",[]),"origin":e.get("origin")}
              for p in pool.values() if p["key"] in keys for e in p["records"].values()]
        pieces=[self.artifact(g) for g in groups(w for row in rows for w in windows(row))]
        feedback=[p for p in s.get("global_problems",[]) if p["chapter"]==s["chapter"]]
        feedback.extend({"reason":reason} for reason in s.get("revision_issues",[]))
        if s["chapter"] in s.get("compress_existing",[]):
            old=self.data(s["drafts"][s["chapter"]])
            self.commit(s,phase="compress",candidate=self.artifact({k:old[k] for k in ("paragraphs","gaps")}),
                        compress_existing=[i for i in s["compress_existing"] if i!=s["chapter"]],repair=0,feedback=feedback,
                        pieces=pieces,note_keys=[],batch_index=0,chapter_gaps=[],chapter_source_count=len(keys))
            return
        self.commit(s,phase="notes" if len(pieces)>1 else "write",pieces=pieces,note_keys=[],batch_index=0,
                    repair=0,feedback=feedback,chapter_gaps=[],chapter_source_count=len(keys))

    def notes(self,s):
        idx=s["batch_index"]
        if idx<len(s["pieces"]):
            rows=self.data(s["pieces"][idx])
            value=self.generate(s,"dr_notes",{**self.context(s),"materials":rows,
                "reduce_notes":all("paper" not in r for r in rows)})
            notes=[{"text":p["text"],"refs":p["refs"]} for p in value["paragraphs"]]
            self.commit(s,note_keys=s["note_keys"]+[self.artifact(notes)],batch_index=idx+1,chapter_gaps=s["chapter_gaps"]+value["gaps"])
            return
        merged=[r for key in s["note_keys"] for r in self.data(key)]
        pieces=[self.artifact(g) for g in groups(w for row in merged for w in windows(row))]
        self.commit(s,pieces=pieces,phase="notes" if len(pieces)>1 else "write",note_keys=[],batch_index=0)

    def citation_plan(self,s,rows):
        owners={eid:p["key"] for p in self.data(s["pool"]).values() for eid in p["records"]}
        existing={owners[eid] for i,k in enumerate(s["drafts"]) if i!=s["chapter"]
                  for p in self.data(k)["paragraphs"] for eid in p["refs"]}
        available={eid:owners[eid] for row in rows for eid in row["refs"]}
        pending=s.get("global_pending",[]) if s.get("global_revised") else range(s["chapter"]+1,len(s["assignments"]))
        later={key for i in pending for key in s["assignments"][i]}-existing
        fresh=set(available.values())-existing
        remaining=max(0,s["minimum"]-len(existing))
        # Reserve enough distinct sources when subsequent chapters have few
        # choices. Repeated citations in other chapters never count twice.
        goal=min(len(fresh),max(remaining-len(later),(remaining+len(pending))//(1+len(pending))))
        return {"citation_goal":max(1,goal) if available else 0, "new_paper_goal":goal,
                "new_papers":sorted(fresh-later)+sorted(fresh&later),
                "reference_owners":[{"ref":eid,"paper":key} for eid,key in available.items()]
                    if any("paper" not in row for row in rows) else []}

    def write(self,s):
        rows=self.data(s["pieces"][0]) if s["pieces"] else []
        n=len(s["assignments"])
        comparisons=[c for c in self.data(s["analysis"]).get("reviewed_comparisons",[]) if set(c["pair"].split(" / "))<=set(s["assignments"][s["chapter"]])]
        neighbors=[]
        if s.get("global_problems"):
            for k in s["drafts"]:
                c=self.data(k)
                order=rank(s["outline"]["chapters"][s["chapter"]]["claim"],[(i,p["text"]) for i,p in enumerate(c["paragraphs"])])
                neighbors.append({"title":c["title"],"example":c["paragraphs"][order[0] if order else 0]["text"][:1800] if c["paragraphs"] else ""})
        maximum=chapter_allowance(s["max_chars"],n,s["chapter"])
        value=self.generate(s,"dr_write",{**self.context(s),"materials":rows,"reviewed_comparisons":comparisons,"existing_chapters":neighbors,
            "target_length":[chapter_allowance(s["min_chars"],n,s["chapter"]),maximum],
            **self.citation_plan(s,rows),"audit_feedback":s["feedback"],
            "writing_guide":"预算为本章所有段落合计，按不含空白、标题和引文标签的正文字符数计算。优先用有依据的跨论文比较，"
                "new_paper_goal 是本章应争取新增的不同论文数，new_papers 按其他章节较难覆盖的顺序排列。"
                "只在能直接支持段落陈述时引用。篇数不足请明示缺口，不要凑数。"})
        if prose_length(value["paragraphs"])>maximum:
            self.commit(s,phase="compress",candidate=self.artifact(value));return
        self.queue_audit(s,value)

    def compress(self,s):
        original=self.data(s["candidate"])
        rows=original["paragraphs"]
        maximum=chapter_allowance(s["max_chars"],len(s["assignments"]),s["chapter"])
        sizes=[len(p["text"]) for p in rows]
        if maximum<len(rows):raise ValueError("当前篇幅不足以容纳全部段落，请调整章节范围")
        available=maximum-len(rows)
        limits={f"p{i}":1+available*n//sum(sizes) for i,n in enumerate(sizes)}
        result=self.generate(s,"dr_write",{**self.context(s),"compression_targets":limits,"original":rows,"gaps":original["gaps"]})
        self.queue_audit(s,result)

    def queue_audit(self,s,value):
        records={k:e for p in self.data(s["pool"]).values() for k,e in p["records"].items()}
        audit_units=[];oversize=[]
        for i,p in enumerate(value["paragraphs"]):
            cited=[{"id":eid,"text":records[eid]["source_exact_span"],"conditions":records[eid].get("conditions",[])} for eid in p["refs"]]
            item={"index":i,"text":p["text"],"originals":cited}
            if size(item)+2<=LIMIT:audit_units.append(item)
            else:
                material=[w for r in cited for w in windows({"refs":[r["id"]],"text":r["text"],"conditions":r["conditions"]})]
                oversize.append({"index":i,"text":p["text"],"blocks":[self.artifact(g) for g in groups(material)],"notes":[]})
        self.commit(s,candidate=self.artifact(value),audit_units=[self.artifact(g) for g in groups(audit_units)],
                    oversized_audits=oversize,batch_index=0,judgments=[],phase="audit_reduce" if oversize else "audit")

    def audit_reduce(self,s):
        pending=s["oversized_audits"]
        item=pending[0]
        if self.reduce_statement(s,item,item["text"]):
            self.commit(s,oversized_audits=pending);return
        if not item["notes"]:
            rejection={"index":item["index"],"supported":False,"reason":"分批核对后缺少能支持该段的原文。"}
            self.commit(s,judgments=[*s["judgments"],rejection],oversized_audits=pending[1:],
                        phase="audit_reduce" if len(pending)>1 else "audit")
            return
        unit=self.artifact([{"index":item["index"],"text":item["text"],"checked_source_notes":item["notes"],
                             "unresolved_gaps":item.get("gaps",[])}])
        self.commit(s,audit_units=s["audit_units"]+[unit],oversized_audits=pending[1:],phase="audit_reduce" if len(pending)>1 else "audit")

    def reduce_statement(self,s,item,statement):
        """Checkpoint one complete batch per step, including gaps and reference IDs."""
        if item["blocks"]:
            material=self.data(item["blocks"][0])
            result=self.generate(s,"dr_notes",{**self.context(s),"check_statement":statement,"materials":material,
                "reduce_notes":item.get("reduce_notes",False),
                "task":"逐项核对待查论述与本批原文，保留条件、数值、支持与反例，标明无法核实的部分。"})
            item["blocks"].pop(0)
            item["notes"].extend(result["paragraphs"])
            item.setdefault("gaps",[]).extend(result["gaps"])
            return True
        length=size(item["notes"])
        if length<=LIMIT//2:
            return False
        item["reduce_notes"]=True
        item["blocks"]=[self.artifact(g) for g in groups(w for row in item["notes"] for w in windows(row))]
        item["notes"]=[]
        return True

    def audit(self,s):
        i=s["batch_index"]
        if i<len(s["audit_units"]):
            v=self.generate(s,"dr_check",{**self.context(s),"paragraphs":self.data(s["audit_units"][i])})
            self.commit(s,batch_index=i+1,judgments=s["judgments"]+v["judgments"]);return
        rejected={x["index"]:x["reason"] for x in s["judgments"] if not x["supported"]}
        candidate=self.data(s["candidate"])
        if rejected and not s["repair"]:
            self.commit(s,phase="repair_units",repair=1,repair_units=[{"index":i,"reason":r} for i,r in rejected.items()]);return
        chapter={**self.context(s)["chapter"],"paragraphs":[p for i,p in enumerate(candidate["paragraphs"]) if i not in rejected],
                 "gaps":list(dict.fromkeys(s["chapter_gaps"]+candidate["gaps"]+([s["outline"]["chapters"][s["chapter"]]["gap"] or "本节部分论述缺乏直接原文支持。"] if rejected else []))),
                 "unresolved":len(rejected),"audit":s["judgments"]}
        drafts=list(s["drafts"])
        if s["chapter"]==len(drafts):drafts.append(self.artifact(chapter))
        else:drafts[s["chapter"]]=self.artifact(chapter)
        pending=list(s.get("global_pending",[]))
        next_chapter=pending.pop(0) if pending else (len(drafts) if s.get("global_revised") else s["chapter"]+1)
        self.commit(s,drafts=drafts,chapter=next_chapter,global_pending=pending,phase="chapter")

    def repair_unit(self,s):
        candidate=self.data(s["candidate"])
        if not s["repair_units"]:
            candidate["paragraphs"]=[r for r in candidate["paragraphs"] if r]
            self.queue_audit(s,candidate);return
        issue=s["repair_units"][0];idx=issue["index"];old=candidate["paragraphs"][idx]
        if "blocks" not in issue:
            sources={eid:(p,e) for p in self.data(s["pool"]).values() if p["key"] in s["assignments"][s["chapter"]]
                     for eid,e in p["records"].items()}
            ranked=rank(old["text"]+" "+issue["reason"],[(eid,e["source_exact_span"]) for eid,(_,e) in sources.items()])
            material=[]
            for eid in dict.fromkeys(old["refs"]+ranked[:6]):
                p,e=sources[eid]
                material.extend(windows({"paper":p["key"],"title":p["meta"]["title"],"page":e["page"],
                                         "refs":[eid],"text":e["source_exact_span"],"conditions":e.get("conditions",[])}))
            if size(material)>LIMIT:
                issue.update(blocks=[self.artifact(g) for g in groups(material)],notes=[])
        if "blocks" in issue:
            if self.reduce_statement(s,issue,old["text"]):
                self.commit(s,repair_units=s["repair_units"]);return
            material=issue["notes"]
            candidate["gaps"].extend(issue.get("gaps",[]))
        cap=chapter_allowance(s["max_chars"],len(s["assignments"]),s["chapter"])
        limit=max(1,cap-prose_length(r for i,r in enumerate(candidate["paragraphs"]) if i!=idx))
        if material:
            result=self.generate(s,"dr_write",{**self.context(s),"repair_one":True,"paragraph_maximum":limit,
                "materials":material,"previous":old,"reason":issue["reason"]})
        else:
            result={"paragraphs":[],"gaps":["原文不足以修订该段，已保留证据缺口。"]}
        candidate["paragraphs"][idx]=next(iter(result["paragraphs"]),None)
        candidate["gaps"].extend(result["gaps"])
        self.commit(s,candidate=self.artifact(candidate),repair_units=s["repair_units"][1:])

    def coherence(self,s):
        passages=[{"chapter":i,"text":p["text"]} for i,k in enumerate(s["drafts"]) for p in self.data(k)["paragraphs"]]
        batches=list(groups(passages))
        i=s["coherence_cursor"]
        if i<len(batches):
            result=self.generate(s,"dr_coherence",{"question":s["question"],"outline":[c["claim"] for c in s["outline"]["chapters"]],
                                                  "passages":batches[i]})
            self.commit(s,coherence_cursor=i+1,global_problems=s["global_problems"]+result["problems"]);return
        targets=list(dict.fromkeys(p["chapter"] for p in s["global_problems"]))
        if targets and not s.get("global_revised"):
            self.commit(s,chapter=targets[0],global_pending=targets[1:],phase="chapter",global_revised=True)
        else:self.commit(s,phase="finish")

    def finish(self,s):
        from .render import assemble, choose_figures
        pool=self.data(s["pool"])
        chapters=[self.data(k) for k in s["drafts"]]
        article,records=assemble(s,chapters,pool)
        self.service.evidence_trace.sources.verify(list(records.values()))
        checks=guard_consistency(article["markdown"],hits(pool))
        used=len(article["references"])
        chars=sum(prose_length(c["paragraphs"]) for c in chapters)
        issues=[]
        if used<s["minimum"]:issues.append(f"实际引用 {used} 篇，距最低要求还差 {s['minimum']-used} 篇")
        if not s["min_chars"]<=chars<=s["max_chars"]:issues.append(f"实质正文 {chars} 字，要求 {s['min_chars']}–{s['max_chars']} 字")
        if any(not c["paragraphs"] or c["unresolved"] for c in chapters):issues.append("有章节缺少核查通过的论述")
        issues.extend(p["reason"] for p in s.get("global_problems",[]))
        if checks.get("accuracy",{}).get("leaks"):issues.append("一致性检查发现内部标识")
        figures,figure_log=choose_figures(self,s,chapters,records,pool)
        self.commit(s,phase="delivered",execution_status="draft" if issues else "completed",figures=figures,
                    counts={"cited":used,"characters":chars},warnings=issues,diagnostics=self.artifact({"consistency":checks,"figures":figure_log}))
