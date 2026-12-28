"""Shared checkpoints for question tracing and project proposal authoring."""
from __future__ import annotations

from copy import deepcopy
import json

from litgraph.store import now,dumps
from review_writing.store import digest
from .research_tasks import ResearchTasks


class WritingTasks(ResearchTasks):
    @staticmethod
    def aliases(inputs):
        found = []
        def walk(value):
            if isinstance(value,list):
                for child in value: walk(child)
            elif isinstance(value,dict):
                for child in value.values(): walk(child)
            elif isinstance(value,str) and value.startswith(("evidence_", "pdf_evidence_", "asset_")) and " " not in value:
                found.append(value)
        walk(inputs)
        return {s:f"E{i}" for i,s in enumerate(dict.fromkeys(found),1)}

    @staticmethod
    def translate(value,lookup):
        if isinstance(value,dict):return {k:WritingTasks.translate(v,lookup) for k,v in value.items()}
        if isinstance(value,list):return [WritingTasks.translate(v,lookup) for v in value]
        return lookup.get(value,value) if isinstance(value,str) else value

    def bundle(self, tid):
        t = self.task(tid)
        if t['stage'].startswith('language_'):
            from . import manuscript
            payload=deepcopy(t['inputs'])
            schema=manuscript.schema(t['stage'],payload)
            payload.pop('schema',None)
            return {'task_id':tid,'stage':t['stage'],'revision':t['revision'],'input_hash':t['input_hash'],
                    'inputs':payload,'output_schema':schema,'source_policy':'local_only',
                    'instructions':t['profile_snapshot']['writing_prompts'][t['stage']],
                    'profile_snapshot':{'hash':t['profile_snapshot']['hash'],'profile':{'defaults':t['profile_snapshot']['profile']['defaults']}}}
        schema = self.flow.models[t["stage"]].model_json_schema()
        inputs = self.translate(t["inputs"],self.aliases(t["inputs"]))
        instruction = t["profile_snapshot"]["writing_prompts"][t["stage"]]
        if t['stage'] in {'grant_design','grant_section','grant_select','grant_guide','grant_overall','grant_support'}:
            from .grant_design import constrain
            instruction += constrain(t['stage'],inputs,schema)
        if isinstance(inputs.get("needs"),list):
            inputs["needs"] = [{**need,"need":i} for i,need in enumerate(inputs["needs"],1)]
            for definition in schema.get("$defs",{}).values():
                need = definition.get("properties",{}).get("need")
                if need is not None:
                    need["enum"] = list(range(1,len(inputs["needs"])+1))
            instruction += " 使用输入显式给出的 need 编号（从 1 开始）。"
        if t["stage"] in {"trace_audit","grant_audit"}:
            key = "answer" if t["stage"]=="trace_audit" else "sentences"
            inputs[key] = [{**sentence,"sentence":i} for i,sentence in enumerate(inputs[key],1)]
            schema["$defs"]["Judgment"]["properties"]["sentence"]["enum"] = list(range(1,len(inputs[key])+1))
        if t["stage"]=="trace_answer":
            binding={}
            for i in range(1,len(inputs["needs"])+1):
                binding[i]=sorted({e for f in inputs["findings"] if f["need"]==i and f.get("status")!="missing"
                                   for e in f["evidence"]})
            inputs["permitted_evidence"]=[{"need":i,"evidence":ids} for i,ids in binding.items()]
            variants=[]
            for i,ids in binding.items():
                variant=deepcopy(schema["$defs"]["Sentence"])
                props=variant["properties"]
                props["need"]["enum"]=[i]
                if ids:props["evidence"]["items"]["enum"]=ids
                else:
                    props["kind"]["enum"]=["gap"]
                    props["evidence"]["maxItems"]=0
                variants.append(variant)
            schema["properties"]["sentences"]["items"]={"anyOf":variants}
            instruction+=" 每句只能引用对应 need 的 permitted_evidence；有跨问题的内容请归到有相应证据的子问题。"
        if t["stage"] in {"trace_assess","trace_combine"}:
            variants=[]
            permitted=[]
            for i in range(1,len(inputs["needs"])+1):
                ids=sorted({e["id"] for p in inputs.get("papers",[]) for e in p["records"]} |
                           {eid for f in inputs.get("findings",[]) if f["need"]==i for eid in f["evidence"]})
                permitted.append({"need":i,"evidence":ids})
                variant=deepcopy(schema["$defs"]["Finding"])
                props=variant["properties"]
                props["need"]["enum"]=[i]
                if ids:props["evidence"]["items"]["enum"]=ids
                else:
                    props["status"]["enum"]=["missing"]
                    props["evidence"]["maxItems"]=0
                variants.append(variant)
            inputs["permitted_evidence"]=permitted
            schema["properties"]["findings"]["items"]={"anyOf":variants}
            instruction+=" 逐项选择 permitted_evidence 中本项允许的编号。missing 项必须填空 evidence。"
        return {"task_id":tid, "stage":t["stage"], "revision":t["revision"], "input_hash":t["input_hash"],
                "inputs":inputs, "output_schema":schema, "source_policy":"local_only",
                "profile_snapshot":{"hash":t["profile_snapshot"]["hash"],"profile":{"defaults":t["profile_snapshot"]["profile"]["defaults"]}},
                "instructions":instruction}


class WritingFlow:
    def __init__(self, service):
        self.service, self.store = service, service.lab.store
        self.tasks = WritingTasks(self)

    def new(self, request_id, parameters, initial):
        if not isinstance(request_id,str) or not 1 <= len(request_id.strip()) <= 200:
            raise ValueError("REQUEST_ID_REQUIRED")
        sid = self.kind + "_" + digest(request_id)[:24]
        fingerprint = digest(parameters)
        with self.service.lock:
            try:
                existing = self.get(sid)
            except KeyError:
                existing = None
            if existing:
                if existing["request_hash"] != fingerprint:
                    raise ValueError("IDEMPOTENCY_CONFLICT")
                return existing
            profile = deepcopy(self.service.profiles.get())
            profile["writing_prompts"] = dict(self.prompts)
            profile["hash"] = digest([profile["hash"],self.prompts])
            value = {"id":sid,"revision":1,"request_hash":fingerprint,"profile_snapshot":profile,
                     "created_at":now(),"updated_at":now(),"execution_status":"queued","error":None,
                     "task_id":None,**initial()}
            if value.get('workflow_version',1)>=2:
                from .manuscript import instructions
                instructions(profile,self,value)
            with self.store.tx() as db:
                db.execute('BEGIN IMMEDIATE')
                if value.get('workflow_version',1)>=2 and not db.execute('SELECT 1 FROM records WHERE kind=? AND id=?',(self.kind,sid)).fetchone():
                    from .research_space import bind_context
                    bind_context(db,value,self.kind)
                db.execute("INSERT OR IGNORE INTO records(kind,id,data) VALUES(?,?,?)",(self.kind,sid,dumps(value)))
                stored=json.loads(db.execute("SELECT data FROM records WHERE kind=? AND id=?",(self.kind,sid)).fetchone()[0])
                if stored["request_hash"]!=fingerprint:raise ValueError("IDEMPOTENCY_CONFLICT")
                value=stored
        self.service.scheduler.wake()
        return value

    def get(self,sid):
        return self.store.get(self.kind,sid)

    def save(self,sid,expected_revision=None,**changes):
        with self.service.lock,self.store.tx() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT data FROM records WHERE kind=? AND id=?",(self.kind,sid)).fetchone()
            if not row:raise KeyError(sid)
            s = json.loads(row[0])
            if expected_revision is not None and s["revision"] != expected_revision:
                raise ValueError("STALE_WORKFLOW_REVISION")
            s.update(changes,updated_at=now())
            db.execute("UPDATE records SET data=? WHERE kind=? AND id=?",(dumps(s),self.kind,sid))
            return s

    def commit(self,s,**changes):
        changes.setdefault("task_id",None)
        result=self.save(s["id"],s["revision"],**changes)
        if changes.get("phase") in {"outline_review","delivered","insufficient","complete"} and result.get('options'):
            from .source_suggestions import on_transition
            try:on_transition(self,result)
            except Exception:
                import logging
                logging.getLogger(__name__).exception("External metadata discovery unavailable for %s",s['id'])
        return result

    def history(self):
        return self.store.project(self.kind,("id","question","depth","phase","execution_status","revision","updated_at","error"))

    def recover(self,scheduler):
        for row in self.history():
            if row["execution_status"] in {"queued","running"}:
                s = self.get(row["id"])
                if s.get("task_id"):
                    scheduler.recover_task(self.tasks,s["task_id"])
                self.commit(s,execution_status="paused",task_id=s.get("task_id"),error="服务已重启，可从已保存阶段继续。")

    def control(self,sid,action,revision):
        with self.service.lock:
            s = self.get(sid)
            if s["revision"] != revision:
                raise ValueError("STALE_WORKFLOW_REVISION")
            state = s["execution_status"]
            if state in {"completed","cancelled"} or action not in {"pause","resume","cancel"}:
                raise ValueError("INVALID_CONTROL")
            if action == "resume" and state not in {"paused","failed"}:
                raise ValueError("RESUME_REQUIRES_PAUSED_OR_FAILED")
            if action != "resume":
                self.service.scheduler.workflow_workers.cancel(self.lane,sid)
            state = {"resume":"queued","pause":"paused","cancel":"cancelled"}[action]
            s = self.save(sid,revision,revision=revision+1,execution_status=state,task_id=None,error=None)
        self.service.scheduler.wake()
        return self.summary(s)

    def task_profile(self,s):
        return s["profile_snapshot"]

    def guard_valid(self,t):
        s = self.get(t["session_id"])
        return (s["revision"] == t["guard"]["revision"] and s["phase"] == t["guard"]["phase"]
                and s["execution_status"] in {"queued","running"} and s.get("task_id") == t["id"])

    def validate_task(self,t,result):
        if t["stage"].startswith("language_"):
            from .manuscript import validate
            return validate(t,result)
        keys={v:k for k,v in self.tasks.aliases(t["inputs"]).items()}
        return self.models[t["stage"]].model_validate(self.tasks.translate(result,keys)).model_dump()

    def generate(self,s,stage,inputs):
        t = self.tasks.create(s,stage,inputs,{"revision":s["revision"],"phase":s["phase"]})
        self.save(s["id"],s["revision"],task_id=t["id"],execution_status="running")
        if t["status"] != "completed":
            self.service.scheduler._generate(self.tasks,t,session_id=s["id"],session_api=self)
        t = self.tasks.task(t["id"])
        if t["status"] != "completed":
            raise ValueError("GENERATION_INTERRUPTED")
        return t["result"]

    def step(self,s):
        try:
            if s['execution_status'] not in {'queued','running'}:return
            if s['phase'] in {'edit_audit','reaudit','reaudit_done'}:
                from .revisions import advance
                return advance(self,s)
            if s['phase']=='language':
                from .manuscript import advance
                return advance(self,s)
            self.advance(s)
        except Exception as error:
            with self.service.lock:
                current = self.get(s["id"])
                if current["revision"] == s["revision"] and current["execution_status"] in {"running","queued"}:
                    self.save(s["id"],s["revision"],execution_status="failed",error=str(error),
                              failure={'stage':s['phase'],'at':now(),'task_id':current.get('task_id'),
                                       'batch':s.get('batch_index',s.get('batch_cursor')),'chapter':s.get('chapter'),
                                       'code':getattr(error,'code',type(error).__name__)})

    def summary(self,s):
        return {key:s.get(key) for key in ("id","question","depth","phase","revision","execution_status","error","updated_at")}
