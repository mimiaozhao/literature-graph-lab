"""Explicit resume of interrupted operations. Merely opening the reader is read-only."""
import json
from pathlib import Path
import uuid


def recover_items(service,batch):
    """Fence in-flight calls whose results cannot be verified after a restart."""
    for item in batch.get('items',[]):
        gen=item.get('generation') or {}
        tid=item.get('task_id')
        if not tid or gen.get('status')!='running' or item.get('status') in ('completed','skipped','failed'):
            continue
        task=service.lab.reading.task(tid)
        if task['stage']!=gen.get('stage') or task.get('status')=='completed':
            continue
        if service.lab.reading.get(item['reading_id']).get('status')=='ready':
            item.update(status='completed',stage='done')
            continue
        prior=verified_result(service,item,task)
        if prior is not None:
            item['restore_result']=True
        else:
            item.update(status='failed',failure_kind='uncertain',error='中断时无法确认模型是否返回，未自动重发。请核对后单篇重试。')
    return batch['items']


def verified_result(service,item,task):
    path=(item.get('generation') or {}).get('receipt_path') or item.get('last_submission')
    if not path:
        return None
    try:
        path=Path(path).resolve()
        if not path.is_relative_to((service.root/'.state/reader/submissions').resolve()):
            return None
        data=json.loads(path.read_text(encoding='utf-8'))
        reading=service.lab.reading.get(item['reading_id'])
        if (data.get('task_id')==task['id'] and data.get('stage')==task['stage']
                and data.get('pdf_sha256')==reading['pdf_sha256']
                and data.get('profile_hash')==reading.get('profile_hash')
                and isinstance(data.get('result'),dict) and not data.get('validation_error')):
            return data['result']
    except (KeyError,ValueError,OSError,TypeError):
        return None


def pending(service):
    with service.lab.store.tx() as db:
        rows=db.execute("""SELECT kind,id FROM records WHERE kind IN ('reader_batches','reader_expansions','jobs')
            AND json_extract(data,'$.restart_prompt') AND
            coalesce(json_extract(data,'$.status'),json_extract(data,'$.phase'))='paused'""").fetchall()
    for kind,ident in rows:
        data=service.lab.store.get(kind,ident)
        if kind=='jobs':
            title='单篇或引文图下载'
            total=len(data['params']['paper_ids'])
            finished=data['state'].get('index',0)
            summary=f'共 {total} 篇 · 已检查 {finished} · 剩余 {max(0,total-finished)}'
        elif kind=='reader_batches':
            items=data.get('items',[])
            total=len(data['paper_ids'])
            done=sum(i['status'] in ('completed','skipped') for i in items)
            held=sum(i['status']=='failed' for i in items)
            title='文献处理' if data['kind']=='process' else '下载任务'
            summary=f'共 {total} 篇 · 已完成 {done} · 可继续 {max(0,total-done-held)} · 待核对或失败 {held}'
        else:
            title='文献扩充 · '+data['prompt'][:65]
            done=sum(v.get('status') in ('success','existing') for v in data['ledger'].values())
            summary=f'已取得正文 {done} 篇 · 第 {data["round"]} 轮'
        yield kind, data, dict(token=data['restart_token'],title=title,summary=summary)


def resolve(service,tokens,resume):
    count=0
    with service.lock:
        for kind,state,row in list(pending(service)):
            if row['token'] not in tokens:
                continue
            sid=state['id']
            if kind=='jobs':
                if resume:
                    service.lab.resume(sid)
                else:
                    with service.lab._lock:
                        job=service.lab.job(sid)
                        if job['status']=='paused':
                            service.lab.store.put('jobs',{**job,'restart_prompt':False})
            elif kind=='reader_batches':
                if resume:
                    service.control(sid,'resume_pending')
                else:
                    service.save_batch(sid,restart_prompt=False)
            elif resume:
                service.expansion.control(sid,'resume',state['revision'])
            else:
                service.expansion.commit(state,restart_prompt=False)
            count+=int(resume)
    return {'resumed':count}
