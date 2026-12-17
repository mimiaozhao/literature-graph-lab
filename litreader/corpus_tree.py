"""Versioned whole-corpus research directions from validated readings.

The model synthesizes the outline, then reads every paper's cards and logical
layers in bounded batches. Counts, identities, references and coverage are
validated by the application. Opening the tree never starts model work.
"""
from copy import deepcopy
from collections import OrderedDict
from pathlib import Path
from typing import Literal
import json
import threading
import uuid

from pydantic import BaseModel,ConfigDict,Field
from litgraph.store import now,dumps
from review_writing.store import digest
from .research_tasks import ResearchTasks

KIND='reader_corpus_trees'
HEAD='reader_corpus_tree_head'
ACTIVE={'collecting','outline','outline_review','assigning','publishing'}
OUTLINE_BUDGET=750_000
PROMPTS={
 'corpus_tree_outline':'''你要综合整个已完成阅读语料库，构建由粗到细、最多六级的研究方向树。以每篇论文的知识卡和逻辑树归纳研究对象、科学问题、机制、方法、适用条件及相互关系；输入覆盖所有论文，不能按预置关键词、标签目录、导入批次或文件夹代替归纳。已有标签仅辅助理解。一级方向数量由当前语料的真实研究问题决定，不设默认数量目标；少量文献支持的独立主题也应保留，不能为缩小树规模而吞并；同级方向采用一致的研究视角并明确边界，下级围绕具体论文工作的对象、方法、机制或子问题展开。不得以出版商、来源、处理状态或泛泛的“其他”作为研究方向。每个下级必须语义从属于上级，跨方向论文允许多重归属。每个节点给出来自输入paper_ref及其card_ref或logic_ref的basis，不凭空创造没有本库依据的学科缺口。节点标题和description用中文。outline投影可能仅保留概览摘录和知识卡标题；后续逐篇归属阶段会检查完整知识卡及L0–L4逻辑树。不要按篇数判断科学成熟度。稀疏仅表示当前本地文献库收录较少。若提供inputs.seed_outline，它只是旧版树的结构参考，不是科学证据或固定目录。必须依据当前inputs.papers为每个节点重新建立basis，不能沿用旧论文、知识卡或逻辑引用，也不能沿用旧计数。可根据当前语料有依据地新增、合并或删除方向；不要无故丢失仍有当前材料支持的稀疏独立主题。只返回schema要求的nodes和summary。''',
 'corpus_tree_assign':'''将本批次每篇已完成阅读的论文归入已综合生成的研究方向树。逐篇阅读全部知识卡(包括conditions与origin)和完整L0–L4逻辑树，以本论文自身工作为依据，已有标签仅辅助；不可把背景、引用的别篇工作或否定的方法误作本文工作。允许一个论文属于多个方向，尽可能选最具体且有依据的末级方向；缺少证据时可选较宽上级，不能硬凑。对每个给定paper_ref恰好返回一次，包括无法归属者。assigned必须有placements；每个placement用该论文自己的card_refs(至少一个)及可选logic_refs锚定理由。uncertain必须placements为空，说明原因并返回用于判断的uncertain_card_refs；不得遗漏论文或发明卡片。只用整数选择器引用冻结输入，由程序恢复真实标识及原文依据。不要抄DOI或原文引文。不能把本地稀疏解释为全领域研究空白。''',
 'corpus_tree_outline_review':'''本阶段是全库研究方向初稿的独立语义复核，而不是为初稿辩护。输入previous_outline是待审核初稿，papers仍覆盖同一冻结语料的全部论文和知识卡标题，并保留逻辑概览。逐一核对：每个下级是否真的是父级所指研究对象、科学问题或贡献的子方向；同级划分是否采用一致视角且边界清楚；是否因为论文都使用实验/计算/表征工具，就把本质不同的科学问题塞进“跨研究”“非架构”“个案”等混合容器。真实方法研究可以独立成方向，但使用某工具不等于以该方法为主要研究贡献。遇到异质容器，应依据其论文真实问题拆分、重挂或重新组织，少量文献也不能被笼统吞并。不能靠重命名或免责声明掩盖父子不相容；不得删除不便归属的论文，不得把本库稀少当作领域空白。既有标签、来源和导入批次不能决定研究层级。允许合并、拆分或修改原节点，返回完整修正后的分层树及与之相符的新summary，并为每个节点提供真实paper_ref/card_refs/logic_refs依据；若初稿已经合格，可保留相应结构。最终只返回原Outline schema的nodes和summary，不输出另一个审查对象。'''}


# Facet labels describe a direction, not a replacement for evidence-backed membership.
FACET_GUIDANCE = """导航兼容所有学科，不预设超材料或任何固定学科目录。为每个方向填写facets：object表示研究对象、结构、材料、体系、算法对象等；question表示科学问题或功能目标；mechanism表示机理或过程；method表示方法；context表示条件或应用环境。可以多选，但必须符合该方向实际范围。跨维度论文继续允许多重归属，由程序对对象与问题取交集筛选。宽泛大类是汇总入口，不能因为三级上限把数百篇不同问题混在一个末级。必要时向四至六级细分，末级围绕可辨认的问题、机制或对象差异组织；可浏览的约10至40篇是检查粒度的提示，不是必须凑齐或强制截断的配额。没有依据不得为凑篇数拆分，不按标题关键词代替完整知识卡归属判断。少量独立领域、对象和机制必须保留。"""
for _stage in ('corpus_tree_outline', 'corpus_tree_outline_review'):
    PROMPTS[_stage] += '\n' + FACET_GUIDANCE


def outline_review_transition(session):
    """Pause a new outline version while retaining every old decision for audit."""
    if session.get('result_hash') or session['phase']=='completed':raise ValueError('CORPUS_REVIEW_PUBLISHED_BUILD')
    if session['execution_status'] not in {'paused','failed'}:raise ValueError('CORPUS_REVIEW_REQUIRES_PAUSED_TASK')
    previous=session.get('outline') or session.get('draft_outline')
    if not previous or not session.get('snapshot_hash'):raise ValueError('CORPUS_REVIEW_OUTLINE_REQUIRED')
    audit={key:deepcopy(session.get(key)) for key in ('revision','epoch','phase','execution_status','snapshot_hash',
        'outline','draft_outline','outline_task','outline_review_task','task_id','assignment_tasks','completed',
        'last_submission','prompt_snapshot','error')}
    audit.update(event='outline_semantic_review_requested',recorded_at=now())
    return {**session,'revision':session['revision']+1,'epoch':session['epoch']+1,
        'phase':'outline_review','execution_status':'paused','draft_outline':deepcopy(previous),'outline':None,
        'outline_cursor':0,'outline_working':None,
        'outline_review_task':None,'outline_review_completed':False,'task_id':None,'last_submission':'',
        'assignment_tasks':[],'completed':0,'error':None,'updated_at':now(),
        'prompt_snapshot':{**session['prompt_snapshot'],'corpus_tree_outline_review':PROMPTS['corpus_tree_outline_review']},
        'outline_history':[*session.get('outline_history',[]),audit]}


class Strict(BaseModel):model_config=ConfigDict(extra='forbid',strict=True)
class Basis(Strict):
    paper_ref:int=Field(ge=0)
    card_refs:list[int]=Field(default_factory=list,max_length=30)
    logic_refs:list[int]=Field(default_factory=list,max_length=30)
class Direction(Strict):
    id:str=Field(min_length=1,max_length=80)
    parent_id:str|None
    level:int=Field(ge=1,le=6)
    facets:list[Literal['object','question','mechanism','method','context']]=Field(default_factory=list,max_length=5)
    title:str=Field(min_length=1,max_length=160)
    description:str=Field(min_length=1,max_length=1600)
    basis:list[Basis]=Field(min_length=1,max_length=12)
class Outline(Strict):
    nodes:list[Direction]=Field(min_length=1,max_length=400)
    summary:str=Field(min_length=1,max_length=5000)
class Placement(Strict):
    direction_id:str
    reason:str=Field(min_length=1,max_length=1200)
    card_refs:list[int]=Field(min_length=1,max_length=30)
    logic_refs:list[int]=Field(default_factory=list,max_length=30)
class Assignment(Strict):
    paper_ref:int=Field(ge=0)
    status:Literal['assigned','uncertain']
    reason:str=Field(min_length=1,max_length=1200)
    placements:list[Placement]=Field(max_length=12)
    uncertain_card_refs:list[int]=Field(default_factory=list,max_length=30)
class Assignments(Strict):papers:list[Assignment]=Field(min_length=1,max_length=20)


def corpus_output_schema(model):
    """Wire-only strict export; Pydantic submission defaults remain compatible."""
    schema=model.model_json_schema()
    def strict(value):
        if isinstance(value,list):
            for child in value:strict(child)
        elif isinstance(value,dict):
            value.pop('default',None)
            if value.get('type')=='object':
                value['required']=list(value.get('properties',{}))
                value['additionalProperties']=False
            for child in value.values():strict(child)
    strict(schema)
    return schema


def write_json(path,value):
    path.parent.mkdir(parents=True,exist_ok=True);temp=path.with_suffix('.tmp')
    temp.write_text(json.dumps(value,ensure_ascii=False,separators=(',',':')),encoding='utf-8');temp.replace(path)


def summary_snapshot(snapshot):
    """Retain the complete navigable tree while loading evidence on demand."""
    result={key:deepcopy(value) for key,value in snapshot.items() if key not in {'papers','directions'}}
    result['papers']=[{key:deepcopy(value) for key,value in paper.items()
        if key not in {'direction_evidence','uncertain_evidence'}} for paper in snapshot['papers']]
    result['directions']=[{key:deepcopy(value) for key,value in node.items() if key!='basis'} for node in snapshot['directions']]
    result['lazy_evidence']=True
    return result


def logic_nodes(layers):
    result=[]
    def walk(value,path):
        if isinstance(value,dict):
            text='\n'.join(str(value[k]) for k in ('title','overview','summary','description','text') if isinstance(value.get(k),str))
            if text:result.append({'logic_ref':len(result),'path':path,'text':text,
                'card_ids':value.get('card_ids',[]),'node_ids':value.get('node_ids',[])})
            for key,child in value.items():
                if key not in {'card_ids','node_ids','title','overview','summary','description','text'}:walk(child,path+'.'+key)
        elif isinstance(value,list):
            for index,child in enumerate(value):walk(child,path+f'[{index}]')
    for level in ('L0','L1','L2','L3','L4'):walk(layers.get(level,{}),level)
    return result


def references(paper,card_refs,logic_refs=(),*,require_card=False,location=''):
    cards={c['card_ref'] for c in paper['cards']};logic={n['logic_ref'] for n in paper['logic']}
    context=f"paper_ref={paper['paper_ref']}; title={paper.get('title','')[:200]!r}; location={location or 'evidence'}"
    if (require_card and not card_refs) or not(card_refs or logic_refs):
        raise ValueError(f'CORPUS_EVIDENCE_REQUIRED: {context}; select actual evidence from this paper')
    invalid_cards=sorted(set(card_refs)-cards);invalid_logic=sorted(set(logic_refs)-logic)
    duplicate_cards=sorted({ref for ref in card_refs if card_refs.count(ref)>1})
    duplicate_logic=sorted({ref for ref in logic_refs if logic_refs.count(ref)>1})
    if invalid_cards or duplicate_cards or invalid_logic or duplicate_logic:
        code='CORPUS_CARD_REF_MISMATCH' if invalid_cards or duplicate_cards else 'CORPUS_LOGIC_REF_MISMATCH'
        raise ValueError(f'{code}: {context}; invalid_card_refs={invalid_cards}; duplicate_card_refs={duplicate_cards}; '
            f'allowed_card_refs={sorted(cards)}; invalid_logic_refs={invalid_logic}; duplicate_logic_refs={duplicate_logic}; '
            f'allowed_logic_refs={sorted(logic)}. Reassess the claim and every placement against this paper\'s own cards/logic; '
            'do not borrow another paper\'s references or infer a replacement index.')


class CorpusTasks(ResearchTasks):
    def retry_outline(self, task, bundle, prior, executor):
        """Recheck a bad selector without regenerating unrelated, already valid references."""
        if not prior or not prior.get('validation_error') or not isinstance(prior.get('result'),dict):
            return None
        try:
            old=self.task(prior['task_id'])
        except KeyError:
            return None
        # Resume may have a new lease, epoch and task id. Require identical evidence,
        # prompt, review context, profile and proposal window, even across that boundary.
        if (old['stage']!='corpus_tree_outline' or old['session_id']!=task['session_id']
                or old['input_hash']!=prior.get('input_hash') or old['inputs']!=task['inputs']
                or old['profile_snapshot']!=task['profile_snapshot']
                or old['guard']['snapshot_hash']!=task['guard']['snapshot_hash']):
            return None
        proposal=deepcopy(prior['result'])
        try:
            self.flow.validate_task(task,proposal)
            return None
        except ValueError as exc:
            if not str(exc).startswith(('CORPUS_CARD_REF_MISMATCH','CORPUS_LOGIC_REF_MISMATCH')):
                return None
        papers={p['paper_ref']:p for p in task['inputs']['papers']}
        affected={}; targets={}
        for node in proposal['nodes']:
            for i,basis in enumerate(node['basis']):
                paper=papers.get(basis['paper_ref'])
                if paper is None:return None
                try:
                    references(paper,basis.get('card_refs',[]),basis.get('logic_refs',[]))
                except ValueError:
                    key=f'reference_{len(affected)}'
                    affected[key]={'direction':{k:v for k,v in node.items() if k!='basis'},
                                   'paper':paper,'rejected':deepcopy(basis)}
                    targets[key]=(node['id'],i,basis)
        if not 1<=len(affected)<=12:return None
        # The correction is a model decision over the original paper's selectors.
        # Never substitute a nearby index or drop unsupported evidence in code.
        from .corpus_tree_transport import outline_correction_schema
        correction={**bundle,'output_schema':outline_correction_schema(affected),
                    'instructions':('仅复核下列方向代表依据。根据对应论文的知识卡和逻辑，判断是否直接支持该方向。'
                        '每处分别返回 supported、有效的 card_refs 和 logic_refs 及原因。只选本项 paper 里明列的编号，'
                        '不能按位置猜编号；不是要求复述被拒的选择。若没有支持，返回 supported=false。'),
                    'inputs':{'reference_review':affected,'previous_submission':prior['submission_id'],
                              'original_result_hash':digest(prior['result']),'snapshot_hash':task['guard']['snapshot_hash']}}
        correction.pop('validation_feedback',None)
        decision=executor.generate(correction)
        if set(decision)!=set(affected):return None
        for key,(node_id,index,basis) in targets.items():
            item=decision[key]
            if not item.get('supported') or not item.get('reason','').strip():return None
            basis.update(card_refs=item['card_refs'],logic_refs=item['logic_refs'])
        try:
            self.flow.validate_task(task,proposal)
        except ValueError:
            return None
        trace={'kind':'corpus_outline_reference_review','original_submission':prior['submission_id'],
               'original_result_hash':digest(prior['result']),'decision':decision,
               'locations':{k:[n,i] for k,(n,i,_) in targets.items()},
               'run_id':(getattr(executor,'last_run',None) or {}).get('id')}
        return proposal,trace

    def bundle(self,tid):
        task=self.task(tid);stage=task['stage'];profile=task['profile_snapshot']
        schema=corpus_output_schema(Outline if stage=='corpus_tree_outline' else Assignments)
        if stage=='corpus_tree_assign':
            schema['$defs']['Assignment']['properties']['paper_ref']['enum']=[p['paper_ref'] for p in task['inputs']['papers']]
            schema['properties']['papers'].update(minItems=len(task['inputs']['papers']),maxItems=len(task['inputs']['papers']))
            schema['$defs']['Placement']['properties']['direction_id']['enum']=[n['id'] for n in task['inputs']['directions']]
        instructions=task['inputs']['prompt_snapshot'][stage]
        if task['inputs'].get('purpose')=='semantic_outline_review':
            instructions+='\n'+task['inputs']['prompt_snapshot']['corpus_tree_outline_review']
        if task['inputs'].get('window'):
            instructions+=('\n全库材料分批送入。window 给出本批的起止索引，papers 中还包含上一版依据所对应的材料。'
                           '逐一审阅当前批次，结合 previous_outline 返回截至本批的完整累积目录，保留此前有依据的独立方向和支持编号。'
                           '每个节点只选本批输入中可核对的代表性依据。不得把批次编号作为分类，也不得将本批等同于全库。')
        return {'task_id':tid,'stage':stage,'revision':task['revision'],'input_hash':task['input_hash'],
            'inputs':task['inputs'],'profile_snapshot':profile,'profile_hash':profile['hash'],
            'instructions':instructions,'output_schema':schema}


class CorpusTreeService:
    def __init__(self,service):
        self.service=service;self.lab=service.lab;self.store=self.lab.store;self.tasks=CorpusTasks(self)
        self.root=service.root/'.state/reader/corpus_trees';self.lock=threading.RLock()
        self._snapshot_cache=OrderedDict()
        with self.store.tx() as db:
            db.execute("CREATE INDEX IF NOT EXISTS reader_corpus_tree_queue ON records(kind,json_extract(data,'$.execution_status')) WHERE kind='reader_corpus_trees'")
    def head(self):
        try:return self.store.get(HEAD,'current')
        except KeyError:return {'id':'current','revision':0,'job_id':None,'published_id':None}
    @staticmethod
    def _read_record(db,kind,key):
        row=db.execute('SELECT data FROM records WHERE kind=? AND id=?',(kind,key)).fetchone()
        if row is None:raise KeyError(key)
        return json.loads(row[0])
    @staticmethod
    def _write_record(db,kind,value):
        db.execute('INSERT OR REPLACE INTO records VALUES(?,?,?)',(kind,value['id'],dumps(value)))
    def get(self,sid):return self.store.get(KIND,sid)
    def task_profile(self,s):return s['profile_snapshot']
    def save(self,sid,expected_revision=None,**changes):
        with self.service.lock:
            s=self.get(sid)
            if expected_revision is not None and s['revision']!=expected_revision:raise ValueError('STALE_CORPUS_TREE_REVISION')
            s.update(changes,updated_at=now());return self.store.put(KIND,s)
    def commit(self,s,**changes):
        with self.service.lock:
            current=self.get(s['id'])
            if current['epoch']!=s['epoch'] or current['revision']!=s['revision']:raise ValueError('STALE_CORPUS_TREE_CONTROL')
            return self.save(s['id'],s['revision'],**changes)
    def runnable(self):
        with self.store.tx() as db:
            return [json.loads(r[0]) for r in db.execute("SELECT data FROM records WHERE kind=? AND json_extract(data,'$.execution_status') IN ('queued','running')",(KIND,))]
    def create(self,expected_revision,request_id,*,summary=False):
        if not request_id or len(request_id)>200:raise ValueError('CORPUS_TREE_REQUEST_ID_REQUIRED')
        with self.service.lock:
            # Load and verify the immutable previous publication outside the
            # write transaction. It is a structural aid only: old numerical
            # selectors, memberships and counts must never enter the new task.
            with self.store.tx() as db:
                existing=db.execute("SELECT id FROM records WHERE kind=? AND json_extract(data,'$.request_id')=?",(KIND,request_id)).fetchone()
            seed=None;seed_provenance=None;prepared_head=None
            if existing is None:
                prepared_head=self.head()
                if prepared_head['revision']!=expected_revision:raise ValueError('STALE_CORPUS_TREE_REVISION')
                if prepared_head.get('job_id') and self.get(prepared_head['job_id'])['execution_status'] in {'queued','running','paused'}:
                    raise ValueError('CORPUS_TREE_BUILD_ACTIVE')
                if prepared_head.get('published_id'):
                    previous=self._load_published(prepared_head['published_id'])
                    seed={'nodes':[{key:deepcopy(node[key]) for key in ('id','parent_id','level','title','description')}
                        for node in previous['full']['directions']]}
                    seed_provenance={'snapshot_id':prepared_head['published_id'],'result_hash':previous['result_hash'],
                        'corpus_hash':previous['full']['corpus_hash'],'structure_hash':digest(seed)}
            with self.store.tx() as db:
                db.execute('BEGIN IMMEDIATE')
                prior=db.execute("SELECT id FROM records WHERE kind=? AND json_extract(data,'$.request_id')=?",(KIND,request_id)).fetchone()
                if prior is None:
                    try:head=self._read_record(db,HEAD,'current')
                    except KeyError:head={'id':'current','revision':0,'job_id':None,'published_id':None}
                    if head['revision']!=expected_revision:raise ValueError('STALE_CORPUS_TREE_REVISION')
                    if head!=prepared_head:raise ValueError('STALE_CORPUS_TREE_HEAD')
                    if seed_provenance:
                        published=self._read_record(db,KIND,seed_provenance['snapshot_id'])
                        if (published['execution_status']!='completed' or published['phase']!='completed'
                                or published['result_hash']!=seed_provenance['result_hash']
                                or published['snapshot_hash']!=seed_provenance['corpus_hash']):
                            raise ValueError('CORPUS_TREE_SEED_PUBLICATION_CHANGED')
                    if head['job_id']:
                        current=self._read_record(db,KIND,head['job_id'])
                        if current['execution_status'] in {'queued','running','paused'}:raise ValueError('CORPUS_TREE_BUILD_ACTIVE')
                    sid='corpus_tree_'+uuid.uuid4().hex[:20]
                    self._write_record(db,KIND,{'id':sid,'revision':1,'epoch':0,'phase':'collecting','execution_status':'queued',
                        'request_id':request_id,'created_at':now(),'updated_at':now(),'profile_snapshot':self.service.profiles.get(),
                        'prompt_snapshot':deepcopy(PROMPTS),'task_id':None,'snapshot_hash':None,'total':0,'completed':0,
                        'outline':None,'draft_outline':None,'outline_review_task':None,'outline_review_completed':False,
                        'outline_history':[],'assignment_tasks':[],'seed_outline':seed,'seed_provenance':seed_provenance,'error':None})
                    self._write_record(db,HEAD,{**head,'revision':head['revision']+1,'job_id':sid})
        self.service.scheduler.wake();return self.public(summary=summary)
    def control(self,sid,action,expected_revision,*,summary=False):
        with self.service.lock:
            s=self.get(sid)
            if s['revision']!=expected_revision:raise ValueError('STALE_CORPUS_TREE_REVISION')
            if s['execution_status']=='cancelled':
                if action=='cancel':return self.public(summary=summary)
                raise ValueError('CORPUS_TREE_CANCELLED')
            if action=='resume' and self.head()['job_id']!=sid:raise ValueError('CORPUS_TREE_NOT_CURRENT')
            if action in {'pause','cancel'}:
                if s['execution_status']=='completed':return self.public(summary=summary)
                state='paused' if action=='pause' else 'cancelled'
                s=self.commit(s,execution_status=state,revision=s['revision']+1,epoch=s['epoch']+1)
                if getattr(self.service.scheduler,'active_corpus_tree_id',None)==sid:
                    cancel=getattr(self.service.executor,'cancel',None)
                    if cancel:cancel()
            elif action=='resume':
                if s['execution_status'] not in {'paused','failed'}:return self.public(summary=summary)
                if s.get('task_id'):self.service.scheduler.recover_task(self.tasks,s['task_id'])
                s=self.commit(s,execution_status='queued',revision=s['revision']+1,epoch=s['epoch']+1,error=None)
            elif action=='review_outline':
                head=self.head()
                if head['job_id']!=sid:raise ValueError('CORPUS_TREE_NOT_CURRENT')
                if head['published_id']==sid:raise ValueError('CORPUS_REVIEW_PUBLISHED_BUILD')
                if s.get('task_id') and self.tasks.task(s['task_id'])['status']=='leased':raise ValueError('CORPUS_REVIEW_WAIT_FOR_LEASE_RELEASE')
                s=self.store.put(KIND,outline_review_transition(s))
            else:raise ValueError('INVALID_CORPUS_TREE_ACTION')
        self.service.scheduler.wake();return self.public(summary=summary)
    def recover(self,scheduler):
        for s in self.runnable():
            if s.get('task_id'):scheduler.recover_task(self.tasks,s['task_id'])
            self.save(s['id'],execution_status='paused',epoch=s['epoch']+1,error='服务重启，已保存整体归纳断点，可继续。')
    def guard_valid(self,task):
        s=self.get(task['session_id'])
        return s['execution_status'] in {'queued','running'} and s['revision']==task['guard']['revision'] and s['epoch']==task['guard']['epoch'] and s['snapshot_hash']==task['guard']['snapshot_hash']
    def validate_task(self,task,result):
        inputs=task['inputs'];papers={p['paper_ref']:p for p in inputs['papers']};reference_errors=[]
        def check_references(paper,card_refs,logic_refs=(),**kwargs):
            try:references(paper,card_refs,logic_refs,**kwargs)
            except ValueError as exc:reference_errors.append(str(exc))
        def require_references():
            if reference_errors:
                suffix=f' | {len(reference_errors)-12} further reference errors' if len(reference_errors)>12 else ''
                raise ValueError(' | '.join(reference_errors[:12])+suffix)
        if task['stage']=='corpus_tree_outline':
            value=Outline.model_validate(result).model_dump()
            # Optional navigation metadata must not change legacy receipts or frozen outlines.
            for raw,node in zip(result['nodes'],value['nodes']):
                if 'facets' not in raw:node.pop('facets',None)
            nodes={n['id']:n for n in value['nodes']}
            if len(nodes)!=len(value['nodes']):raise ValueError('CORPUS_DIRECTION_IDS_DUPLICATED')
            if 1 not in {n['level'] for n in value['nodes']}:raise ValueError('CORPUS_ROOT_LEVEL_REQUIRED')
            hierarchy_errors=[]
            for node in value['nodes']:
                parent=nodes.get(node['parent_id'])
                if (node['level']==1 and node['parent_id'] is not None) or (node['level']>1 and (not parent or parent['level']!=node['level']-1)):
                    reason = ('roots require level=1 and parent_id=null; a child needs an existing parent'
                              if not parent else f"parent_level={parent['level']}; child level must be {parent['level']+1} "
                              "for this parent, within the six-level limit")
                    hierarchy_errors.append(f"node={node['id']!r}, level={node['level']}, parent_id={node['parent_id']!r}, {reason}")
                for index,basis in enumerate(node['basis']):
                    paper=papers.get(basis['paper_ref'])
                    if paper is None:
                        reference_errors.append(f"CORPUS_PAPER_REF_MISMATCH: nodes[{node['id']}].basis[{index}] "
                                                f"paper_ref={basis['paper_ref']} is not in this input window")
                        continue
                    check_references(paper,basis['card_refs'],basis['logic_refs'],location=f"nodes[{node['id']}].basis[{index}]")
            if hierarchy_errors:
                reference_errors.insert(0, 'CORPUS_DIRECTION_HIERARCHY_INVALID: '+'; '.join(hierarchy_errors[:8]))
            require_references()
            return value
        value=Assignments.model_validate(result).model_dump();refs=[r['paper_ref'] for r in value['papers']]
        if len(refs)!=len(set(refs)) or set(refs)!=set(papers):raise ValueError('CORPUS_COMPLETE_PAPER_COVERAGE_REQUIRED')
        directions={n['id'] for n in inputs['directions']}
        for row in value['papers']:
            paper=papers[row['paper_ref']]
            if row['status']=='uncertain':
                if row['placements']:raise ValueError('CORPUS_UNCERTAIN_PLACEMENT_CONFLICT')
                check_references(paper,row['uncertain_card_refs'],require_card=True,location='uncertain_card_refs')
            else:
                if not row['placements'] or row['uncertain_card_refs']:raise ValueError('CORPUS_ASSIGNMENT_REQUIRED')
                placed=[p['direction_id'] for p in row['placements']]
                if len(placed)!=len(set(placed)):raise ValueError('CORPUS_PLACEMENT_DUPLICATED')
                for index,placement in enumerate(row['placements']):
                    if placement['direction_id'] not in directions:raise ValueError('CORPUS_DIRECTION_REF_MISMATCH')
                    check_references(paper,placement['card_refs'],placement['logic_refs'],require_card=True,
                        location=f"placements[{index}]/direction_id={placement['direction_id']}")
        require_references()
        return value
    def read_snapshot(self,s):
        snapshot=json.loads((self.root/s['id']/'corpus.json').read_text(encoding='utf-8'))
        if digest(snapshot)!=s['snapshot_hash']:raise ValueError('CORPUS_FROZEN_SNAPSHOT_CHANGED')
        return snapshot
    def collect(self):
        search=self.service.search_engine
        search.ensure_index(include_embeddings=False)
        with search._db() as db:
            accepted=[dict(r) for r in db.execute('SELECT p.* FROM papers p JOIN packages v ON v.reading_id=p.reading_id AND v.stamp=p.stamp WHERE v.valid=1')]
            rejected=[dict(r) for r in db.execute('SELECT reading_id,error FROM packages WHERE valid=0')]
        with self.store.tx() as db:
            aliases=dict(db.execute('SELECT alias,paper_id FROM aliases'))
            ready=[dict(r) for r in db.execute("SELECT id,json_extract(data,'$.paper_id') AS paper_id FROM records WHERE kind='readings' AND json_extract(data,'$.status')='ready'")]
            from .library_classification import source_projection,tag_labels,_WORKFLOW
            tags,_,_=source_projection(db)
        canonical=lambda p:aliases.get(p,p);tagmap={}
        for pid,value,source,source_id in tags:
            tagmap.setdefault(canonical(pid),set()).update(label for label in tag_labels(value) if not _WORKFLOW.search(label))
        papers=[];excluded=[];seen=set()
        for item in sorted(accepted,key=lambda r:r['paper_id']):
            record=json.loads(item['reading']);metadata=json.loads(item['metadata']);pid=canonical(item['paper_id'])
            if pid in seen:continue
            if search._stamp(record,metadata)!=item['stamp']:
                excluded.append({'paper_id':pid,'reading_id':record['id'],'reason':'publication_changed_during_snapshot'});continue
            path=Path(record['package_path']);knowledge=json.loads((path/'knowledge.json').read_text(encoding='utf-8-sig'))
            source=json.loads((path/'source_map.json').read_text(encoding='utf-8-sig'));nodes={n['node_id']:n for n in source['nodes']}
            cards=[]
            for card in knowledge.get('cards',[]):
                anchors=[]
                for e in card.get('evidence',[]):
                    node=nodes.get(e.get('node_id'));span=e.get('node_char_span');quote=e.get('source_exact_span')
                    if not node or not isinstance(span,list) or len(span)!=2 or node.get('content','')[span[0]:span[1]]!=quote:raise ValueError('CORPUS_CARD_ANCHOR_CHANGED')
                    anchors.append({'reading_id':record['id'],'card_id':card['id'],'node_id':node['node_id'],
                        'page':e.get('page') or (node.get('source_locations') or [{}])[0].get('pdf_page'),
                        'quote':quote,'node_char_span':span,'source_version_id':record['source_version_id']})
                if not anchors:raise ValueError('CORPUS_CARD_WITHOUT_EVIDENCE')
                cards.append({'card_ref':len(cards),'card_id':card['id'],'title':card.get('title',''),
                    'claim':card.get('claim',''),'conditions':card.get('conditions',{}),'origin':card.get('origin'),
                    'evidence':anchors})
            if not cards:
                excluded.append({'paper_id':pid,'reading_id':record['id'],'reason':'no_validated_knowledge_cards'});continue
            papers.append({'paper_ref':len(papers),'id':pid,'title':metadata.get('title') or pid,'year':metadata.get('year'),
                'doi':metadata.get('doi'),'reading_id':record['id'],'pdf_available':True,
                'binding':{k:record.get(k) for k in ('id','paper_id','package_path','reading_paper_id','pdf_sha256','source_version_id','source_map_sha256','knowledge_sha256','processing_version')},
                'metadata':metadata,'publication_stamp':item['stamp'],'cards':cards,
                'logic':logic_nodes(knowledge.get('layers',{})),'existing_tags':sorted(tagmap.get(pid,()))})
            if search._stamp(record,metadata)!=item['stamp']:raise ValueError('CORPUS_PUBLICATION_CHANGED_DURING_SNAPSHOT')
            seen.add(pid)
        ready_ids={canonical(r['paper_id']) for r in ready}
        for pid in ready_ids-seen-{e['paper_id'] for e in excluded}:
            excluded.append({'paper_id':pid,'reason':'no_current_validated_publication'})
        return {'created_at':now(),'papers':papers,'coverage':{'ready_records':len(ready),'ready_papers':len(ready_ids),
            'eligible':len(papers),'excluded':len(excluded)},'excluded':excluded,'validation_errors':rejected}
    def outline_input(self,snapshot):
        # All papers and all card references remain present. Detailed claims,
        # conditions and logical prose are read in the assignment stage.
        for chars in (600,300,150,60,30):
            values=[{'paper_ref':p['paper_ref'],'title':p['title'],
                'cards':[{'card_ref':c['card_ref'],'title':c['title']} for c in p['cards']],
                'logic':[{'logic_ref':n['logic_ref'],'path':n['path'],'text_excerpt':n['text'][:chars]}
                    for prefix in ('L0','L1','L2') for n in [next((v for v in p['logic'] if v['path'].startswith(prefix)),None)] if n]} for p in snapshot['papers']]
            if len(json.dumps(values,ensure_ascii=False).encode())<OUTLINE_BUDGET:return values
        # Even the shortest projection may need more than one model request.
        return values

    def outline_window(self,s,snapshot):
        """Cover each frozen paper once per pass and carry forward validated basis selectors."""
        rows=self.outline_input(snapshot)
        cursor=s.get('outline_cursor',0)
        reviewing=s['phase']=='outline_review'
        previous=s.get('outline_working') or (s['draft_outline'] if reviewing else None)
        inputs={'scope':'all_validated_completed_readings',
                'projection':{'all_papers':True,'all_card_titles':True,
                    'logic':'first_summary_per_L0_L1_L2, bounded excerpts',
                    'full_claims_conditions_and_all_logic_are_read_in_assignment':True}}
        if reviewing:
            inputs['purpose']='semantic_outline_review'
        if previous:
            inputs['previous_outline']=previous
        elif s.get('seed_outline') is not None:
            inputs['seed_outline']=s['seed_outline']
        if not cursor and len(dumps({**inputs,'papers':rows}).encode())<=OUTLINE_BUDGET:
            return {**inputs,'papers':rows},len(rows)

        # A carried direction must have its actual papers and local selectors
        # available for verification even if those papers lie outside this window.
        support={}
        for node in (previous or {}).get('nodes',[]):
            for basis in node['basis']:
                cards,logic=support.setdefault(basis['paper_ref'],(set(),set()))
                cards.update(basis['card_refs']);logic.update(basis['logic_refs'])
        carried={}
        for row in rows:
            ref=row['paper_ref']
            if ref not in support:continue
            cards,logic=support[ref]
            carried[ref]={**row,'cards':[c for c in row['cards'] if c['card_ref'] in cards],
                          'logic':[n for n in row['logic'] if n['logic_ref'] in logic]}
        inputs['projection']['all_papers']=False
        inputs['window']={'start':cursor,'stop':len(rows),'total':len(rows)}
        used=len(dumps({**inputs,'papers':list(carried.values())}).encode())
        end=cursor
        for row in rows[cursor:]:
            ref=row['paper_ref']
            extra=len(dumps(row).encode())+1
            if ref in carried:
                extra-=len(dumps(carried[ref]).encode())+1
            if used+extra>OUTLINE_BUDGET:break
            used+=extra
            end+=1
            carried.pop(ref,None)
        if end==cursor:
            raise ValueError(f'CORPUS_OUTLINE_INPUT_TOO_LARGE: 第 {cursor+1} 篇与上批依据超出单批预算，已保留归纳断点。')
        inputs['window']['stop']=end
        inputs['papers']=rows[cursor:end]+list(carried.values())
        return inputs,end
    def generate(self,s,stage,inputs):
        frozen={**inputs,'prompt_snapshot':s['prompt_snapshot']}
        if s.get('task_id'):
            old=self.tasks.task(s['task_id'])
            if old['status']=='completed' and old['stage']==stage and old['inputs']==frozen and old['guard']['snapshot_hash']==s['snapshot_hash']:
                return old
        task=self.tasks.create(s,stage,frozen,
            {'revision':s['revision'],'epoch':s['epoch'],'snapshot_hash':s['snapshot_hash']})
        self.commit(s,task_id=task['id'],execution_status='running')
        if task['status']=='awaiting_generation':
            self.service.scheduler._generate(self.tasks,task,session_id=s['id'],session_api=self)
            task=self.tasks.task(task['id'])
        return task if task['status']=='completed' else None
    def step(self,s):
        try:self._step(s)
        except Exception as exc:
            current=self.get(s['id'])
            if current['epoch']==s['epoch'] and current['execution_status'] in {'queued','running'}:
                self.commit(current,execution_status='failed',error=str(exc))
    def _step(self,s):
        if s['phase']=='collecting':
            snapshot=self.collect()
            if not snapshot['papers']:raise ValueError('CORPUS_NO_VALIDATED_READINGS')
            write_json(self.root/s['id']/'corpus.json',snapshot)
            self.commit(s,snapshot_hash=digest(snapshot),total=len(snapshot['papers']),phase='outline',execution_status='queued');return
        snapshot=self.read_snapshot(s)
        if s['phase'] in ('outline','outline_review'):
            inputs,end=self.outline_window(s,snapshot)
            task=self.generate(s,'corpus_tree_outline',inputs)
            if not task:return
            progress={'execution_status':'queued','outline_cursor':0,'outline_working':None}
            if 'window' in inputs:
                progress['outline_windows']=[*s.get('outline_windows',[]),
                    {**inputs['window'],'phase':s['phase'],'task_id':task['id']}]
            if end<len(snapshot['papers']):
                self.commit(s,**{**progress,'outline_cursor':end,'outline_working':task['result']})
            elif s['phase']=='outline':
                self.commit(s,**progress,draft_outline=task['result'],outline_task=task['id'],phase='outline_review')
            else:
                self.commit(s,**progress,outline=task['result'],outline_review_task=task['id'],
                            outline_review_completed=True,phase='assigning')
            return
        if s['phase']=='assigning':
            start=s['completed'];papers=snapshot['papers'][start:start+20]
            if not papers:self.commit(s,phase='publishing',execution_status='queued');return
            wire=[{k:v for k,v in p.items() if k in {'paper_ref','title','logic','existing_tags'}}|
                {'cards':[{k:v for k,v in c.items() if k!='evidence'} for c in p['cards']]} for p in papers]
            directions=[{k:v for k,v in n.items() if k!='basis'} for n in s['outline']['nodes']]
            while len(json.dumps({'papers':wire,'directions':directions},ensure_ascii=False).encode())>750000 and len(wire)>1:wire.pop()
            if len(json.dumps({'papers':wire,'directions':directions},ensure_ascii=False).encode())>750000:raise ValueError('CORPUS_PAPER_INPUT_TOO_LARGE')
            task=self.generate(s,'corpus_tree_assign',{'papers':wire,'directions':directions})
            if task:self.commit(s,completed=start+len(wire),assignment_tasks=[*s['assignment_tasks'],task['id']],execution_status='queued')
            return
        if s['phase']=='publishing':
            result=self.publish_snapshot(s,snapshot)
            write_json(self.root/s['id']/'tree.json',result)
            with self.service.lock:
                # The completed job and visible tree head are one commit. A
                # crash can leave a staged file, but never a completed job with
                # an unpublished head or an orphan queued build.
                with self.store.tx() as db:
                    db.execute('BEGIN IMMEDIATE')
                    current=self._read_record(db,KIND,s['id']);head=self._read_record(db,HEAD,'current')
                    if (current['revision']!=s['revision'] or current['epoch']!=s['epoch']
                            or current['snapshot_hash']!=s['snapshot_hash'] or current['phase']!='publishing'
                            or current['execution_status'] not in {'queued','running'}):
                        raise ValueError('STALE_CORPUS_TREE_CONTROL')
                    if head['job_id']!=s['id']:raise ValueError('CORPUS_HEAD_CHANGED')
                    self._write_record(db,KIND,{**current,'phase':'completed','execution_status':'completed',
                        'result_hash':digest(result),'completed_at':now(),'updated_at':now()})
                    self._write_record(db,HEAD,{**head,'published_id':s['id'],'revision':head['revision']+1})
    def publish_snapshot(self,s,snapshot):
        search=self.service.search_engine
        if not s.get('outline_review_completed'):raise ValueError('CORPUS_OUTLINE_REVIEW_REQUIRED')
        rows={}
        for tid in s['assignment_tasks']:
            for row in self.tasks.task(tid)['result']['papers']:
                if row['paper_ref'] in rows:raise ValueError('CORPUS_DUPLICATE_ASSIGNMENT')
                rows[row['paper_ref']]=row
        if set(rows)!={p['paper_ref'] for p in snapshot['papers']}:raise ValueError('CORPUS_COMPLETE_PAPER_COVERAGE_REQUIRED')
        directions={n['id']:deepcopy(n) for n in s['outline']['nodes']};members={key:set() for key in directions};papers=[]
        for p in snapshot['papers']:
            current=self.lab.reading.get(p['reading_id'])
            if current['status']!='ready' or search._stamp(current,p['metadata'])!=p['publication_stamp']:raise ValueError('CORPUS_PUBLICATION_CHANGED: '+p['reading_id'])
            row=rows[p['paper_ref']];evidence=[]
            for placement in row['placements']:
                refs=[anchor for index in placement['card_refs'] for anchor in p['cards'][index]['evidence']]
                evidence.append({**placement,'card_refs':refs,'logic_refs':[p['logic'][index] for index in placement['logic_refs']]})
                key=placement['direction_id']
                while key:
                    members[key].add(p['id']);key=directions[key]['parent_id']
            papers.append({**{k:p[k] for k in ('id','title','year','doi','reading_id','pdf_available')},
                'authors':p['metadata'].get('authors',[]),
                'direction_ids':[v['direction_id'] for v in row['placements']],'direction_evidence':evidence,
                'uncertain_reason':row['reason'] if row['status']=='uncertain' else None,
                'uncertain_evidence':[anchor for index in row['uncertain_card_refs'] for anchor in p['cards'][index]['evidence']]})
        for key,node in directions.items():
            node.update(count=len(members[key]),share=len(members[key])/len(papers))
            node['basis']=[{'paper_id':snapshot['papers'][b['paper_ref']]['id'],
                'reading_id':snapshot['papers'][b['paper_ref']]['reading_id'],
                'title':snapshot['papers'][b['paper_ref']]['title'],
                'card_refs':[e for ref in b['card_refs'] for e in snapshot['papers'][b['paper_ref']]['cards'][ref]['evidence']],
                'logic_refs':[snapshot['papers'][b['paper_ref']]['logic'][ref] for ref in b['logic_refs']]} for b in node['basis']]
        classified=sum(bool(p['direction_ids']) for p in papers)
        return {'id':s['id'],'created_at':now(),'model':s['profile_snapshot']['profile']['defaults']['model'],
            'profile_hash':s['profile_snapshot']['hash'],'corpus_hash':s['snapshot_hash'],
            'publication_bindings':[{'paper_id':p['id'],'reading_id':p['reading_id'],'stamp':p['publication_stamp']} for p in snapshot['papers']],
            'summary':s['outline']['summary'],'coverage':{**snapshot['coverage'],'classified':classified,'uncertain':len(papers)-classified},
            'directions':list(directions.values()),'papers':papers,'excluded':snapshot['excluded'],
            'density_note':'数量和占比只描述本次冻结的本地已完成阅读语料；跨方向归属不重复计总量，稀疏不等于学科空白。'}
    @staticmethod
    def _file_stamp(path):
        stat=path.stat()
        return stat.st_size,stat.st_mtime_ns,stat.st_ctime_ns,stat.st_ino
    def _load_published(self,snapshot_id):
        """Verify once per immutable publication/hash/file-stat, cache at most two."""
        published=self.get(snapshot_id)
        if (published.get('execution_status')!='completed' or published.get('phase')!='completed'
                or not published.get('result_hash')):raise ValueError('CORPUS_SNAPSHOT_NOT_PUBLISHED')
        path=self.root/published['id']/'tree.json'
        with self.lock:
            try:stamp=self._file_stamp(path)
            except OSError as exc:
                for key in list(self._snapshot_cache):
                    if key[0]==snapshot_id:self._snapshot_cache.pop(key)
                raise ValueError('CORPUS_SNAPSHOT_MISSING') from exc
            key=(snapshot_id,published['result_hash'],stamp)
            if key in self._snapshot_cache:
                self._snapshot_cache.move_to_end(key);return self._snapshot_cache[key]
            # Invalidate an old same-ID entry before attempting revalidation.
            for previous in list(self._snapshot_cache):
                if previous[0]==snapshot_id:self._snapshot_cache.pop(previous)
            try:
                value=json.loads(path.read_text(encoding='utf-8'))
                if self._file_stamp(path)!=stamp:raise ValueError('CORPUS_SNAPSHOT_CHANGED_WHILE_READING')
                if digest(value)!=published['result_hash']:raise ValueError('CORPUS_SNAPSHOT_HASH_MISMATCH')
                if value.get('id')!=snapshot_id or value.get('corpus_hash')!=published.get('snapshot_hash'):
                    raise ValueError('CORPUS_SNAPSHOT_BINDING_MISMATCH')
                entry={'full':value,'summary':summary_snapshot(value),'result_hash':published['result_hash'],
                    'papers':{p['id']:p for p in value['papers']},'directions':{n['id']:n for n in value['directions']}}
            except (OSError,TypeError,KeyError,json.JSONDecodeError) as exc:
                raise ValueError('CORPUS_SNAPSHOT_INVALID') from exc
            self._snapshot_cache[key]=entry
            while len(self._snapshot_cache)>2:self._snapshot_cache.popitem(last=False)
            return entry
    def evidence(self,snapshot_id,*,paper_id=None,direction_id=None):
        if not snapshot_id or bool(paper_id)==bool(direction_id):raise ValueError('CORPUS_EVIDENCE_SELECTOR_REQUIRED')
        entry=self._load_published(snapshot_id)
        kind,identifier=('paper',paper_id) if paper_id else ('direction',direction_id)
        collection=entry['papers' if paper_id else 'directions']
        if identifier not in collection:raise KeyError('CORPUS_SNAPSHOT_ITEM_NOT_FOUND')
        return {'snapshot_id':snapshot_id,kind:deepcopy(collection[identifier])}
    def public(self,summary=False):
        head=self.head();job=self.get(head['job_id']) if head['job_id'] else None;snapshot=None
        if head['published_id']:
            entry=self._load_published(head['published_id'])
            snapshot=deepcopy(entry['summary' if summary else 'full'])
        with self.service.knowledge.db() as db:
            current={r['paper_id']:(r['reading_id'],r['stamp']) for r in db.execute('SELECT paper_id,reading_id,stamp FROM publications')}
        eligible=len(current)
        if snapshot:
            frozen={r['paper_id']:(r['reading_id'],r['stamp']) for r in snapshot['publication_bindings']}
            snapshot['stale']=frozen!=current
            snapshot['new_or_changed_papers']=sum(frozen.get(pid)!=binding for pid,binding in current.items())
            snapshot['removed_or_changed_papers']=sum(current.get(pid)!=binding for pid,binding in frozen.items())
        return {'revision':head['revision'],'snapshot':snapshot,'coverage':{'eligible':eligible},
            'job':None if not job else {'id':job['id'],'revision':job['revision'],'status':job['execution_status'],
                'stage':job['phase'],'completed':job['completed'],'total':job['total'],'error':job.get('error'),
                'outline_cursor':job.get('outline_cursor',0),
                'outline_review_completed':job.get('outline_review_completed',False),
                'created_at':job['created_at'],'updated_at':job['updated_at'],
                'model':job['profile_snapshot']['profile']['defaults']['model']}}
