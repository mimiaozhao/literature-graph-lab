"""Idle-only reload of a fixed set of stateless generation components.

No model is called, no browser is connected, and no task/result is modified.
The existing scheduler continues after the same application lock is released.
"""
import hashlib,importlib,json,os,sqlite3,time
from pathlib import Path

MODULES=('prose_output','model_inputs','review_plan_bindings','plan_feedback','review_part_feedback',
         'review_plan_transport','review_repair_proposal','review_prior_resolution','coverage_batches','review_partition',
         'review_plan_recovery','review_plan_amendment','review_quality_audit','review_quality_progress')


def _apply_source(module, code):
    # Use exactly the precompiled bytes. A timestamp-based cache can be
    # stale after a same-size edit, and a read-only installation cannot unlink it.
    exec(code,module.__dict__)


def reload_sources():
    package=Path(__file__).resolve().parent
    sources={name:package/(name+'.py') for name in MODULES}
    payloads={name:path.read_bytes() for name,path in sources.items()}
    compiled={name:compile(raw,str(sources[name]),'exec',dont_inherit=True) for name,raw in payloads.items()}
    hashes={name:hashlib.sha256(raw).hexdigest() for name,raw in payloads.items()}
    modules={name:importlib.import_module('litreader.'+name) for name in MODULES}
    snapshots={name:dict(module.__dict__) for name,module in modules.items()}
    try:
        for name,module in modules.items():
            if Path(module.__file__).resolve()!=sources[name]:raise ValueError('GENERATION_SOURCE_PATH_MISMATCH')
            _apply_source(module,compiled[name])
        if any(hashlib.sha256(path.read_bytes()).hexdigest()!=hashes[name] for name,path in sources.items()):
            raise ValueError('GENERATION_SOURCE_CHANGED_DURING_RELOAD')
    except BaseException:
        for name,module in modules.items():module.__dict__.clear();module.__dict__.update(snapshots[name])
        raise
    return hashes


def reload_generation(service):
    lock=service.scheduler.maintenance_lock
    if not lock.acquire(blocking=False):raise ValueError('GENERATION_RELOAD_BUSY: 当前步骤尚未保存，请稍后重载生成组件')
    try:
        with service.lock:
            for filename,expected in getattr(service.lab.review,'runtime_source_hashes',{}).items():
                if hashlib.sha256(Path(filename).read_bytes()).hexdigest()!=expected:
                    raise ValueError('GENERATION_CORE_RELOAD_REQUIRED: 核心校验代码已变化，不能仅热重载生成组件')
            if service.scheduler.workflow_workers.busy():
                raise ValueError('GENERATION_RELOAD_BUSY: 综述或扩充步骤仍在运行')
            workers=service.scheduler.paper_workers
            if workers and any(slot.get('work') or (slot.get('future') and not slot['future'].done()) for slot in workers.slots):
                raise ValueError('GENERATION_RELOAD_BUSY: 文献处理模型仍在运行')
            current=time.time()
            with service.lab.store.tx() as db:
                leases=db.execute("SELECT id FROM records WHERE kind IN ('reading_tasks','reader_generation_tasks') AND json_extract(data,'$.status')='leased' AND json_extract(data,'$.lease.expires_at')>? LIMIT 1",(current,)).fetchall()
            with service.lab.review.store.tx() as db:
                review_lease=db.execute("SELECT id FROM records WHERE kind='tasks' AND json_extract(data,'$.status')='leased' AND json_extract(data,'$.lease.expires_at')>? LIMIT 1",(current,)).fetchall()
            if leases or review_lease:raise ValueError('GENERATION_RELOAD_BUSY: 仍有有效生成租约')
            hashes=reload_sources()
            report={'status':'reloaded','server_pid':os.getpid(),'source_sha256':hashes,
                    'model_started':False,'browser_touched':False,'tasks_changed':False,'at':time.time()}
            path=Path(service.root)/'.state/reader/generation_reload.json';path.parent.mkdir(parents=True,exist_ok=True)
            temporary=path.with_suffix('.tmp');temporary.write_text(json.dumps(report,indent=2),encoding='utf8');os.replace(temporary,path)
    finally:lock.release()
    service.scheduler.wake()
    return report
