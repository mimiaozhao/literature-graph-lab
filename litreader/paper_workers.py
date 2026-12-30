"""Configurable independent paper workers sharing the existing reading state machine.

Only the coordinator assigns slots. Each slot holds one paper through cards,
layers and indexing; every write merges one item under the service lock.
"""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import logging
import time

from litgraph.store import now
from litgraph.reading_bridge import claimable
from .codex_executor import MODEL

ACTIVE = {'queued', 'running'}
SETTLED = {'completed', 'failed', 'skipped'}


class PaperWorkers:
    def __init__(self, scheduler, executor_factory, capacity=None):
        self.scheduler, self.service = scheduler, scheduler.service
        self.executor_factory = executor_factory
        self.limit = capacity or self.service.profiles.get()['profile']['defaults']['concurrency']
        self.capacity = self.limit
        self.cooldown = self.ramp_at = self.strikes = 0
        self.pool = ThreadPoolExecutor(max_workers=32, thread_name_prefix='reader-paper')
        self.batches = set()
        self.last_started = {}
        self.slots = []
        self.resize(self.limit)

    def resize(self, limit):
        with self.service.lock:
            if type(limit) is not int or not 1 <= limit <= 32:
                raise ValueError('并发上限为 1–32')
            self.limit = limit
            self.capacity = min(limit, self.capacity) if self.ramp_at else limit
            while len(self.slots) < limit:
                self.slots.append(dict(slot=len(self.slots)+1,executor=self.executor_factory(),future=None,work=None))

    def throttle(self):
        with self.service.lock:
            stamp = time.monotonic()
            if stamp >= self.cooldown:
                self.strikes = min(6, self.strikes+1)
                self.capacity = max(1, self.capacity//2)
                self.cooldown = stamp + min(300, 10 * 2**(self.strikes-1))
                self.ramp_at = self.cooldown + 30

    def recovered(self):
        with self.service.lock:
            if self.ramp_at and time.monotonic() >= self.ramp_at:
                self.capacity = min(self.limit, self.capacity + 1)
                self.ramp_at = time.monotonic()+30 if self.capacity < self.limit else 0
                self.strikes = 0

    def add(self, batch_id):
        with self.service.lock:
            self.batches.add(batch_id)
            from .profiles import model_settings
            batch = self.service.batch(batch_id)
            policy = {**model_settings(batch), 'paper_concurrency': self.limit}
            if batch.get('execution_policy') != policy:
                self.service.save_batch(batch_id, execution_policy=policy)
        self.pump()

    def owns_task(self, task_id):
        with self.service.lock:
            return any(s['work'] and s['work']['task_id'] == task_id for s in self.slots)

    def managed(self, batch_id):
        with self.service.lock:
            return batch_id in self.batches

    def snapshot(self):
        with self.service.lock:
            workers = []
            self.default_model = self.service.profiles.get()['profile']['defaults']['model']
            for slot in self.slots:
                if slot['slot'] > self.capacity and not slot['work']:
                    continue
                row = {'slot': slot['slot'], 'model': self.default_model, 'state': 'idle', **deepcopy(slot['work'] or {})}
                if slot['work']:
                    task = self.service.lab.reading.task(row['task_id'])
                    row.update(state=task['status'], stage=task['stage'], updated_at=task.get('updated_at'))
                workers.append(row)
            return {'capacity': self.capacity, 'limit':self.limit, 'cooldown':max(0, round(self.cooldown-time.monotonic())), 'model':self.default_model, 'workers': workers}

    def cancel_batch(self, batch_id):
        # Never cancel the shared expansion/review executor or another batch.
        with self.service.lock:
            for slot in self.slots:
                if slot['work'] and slot['work']['batch_id'] == batch_id:
                    slot['executor'].cancel()

    def _item(self, batch_id, task_id, **changes):
        with self.service.lock:
            batch = self.service.update_batch_item(batch_id, task_id, **changes)
            done = sum(i['status'] == 'completed' for i in batch['items'])
            finished = len(batch['items']) == len(batch['paper_ids']) and all(i['status'] in SETTLED for i in batch['items'])
            state = batch['status']
            if state in ACTIVE:
                state = ('partial' if any(i['status'] == 'failed' for i in batch['items']) else 'completed') if finished else 'running'
            batch = self.service.save_batch(batch_id, status=state, progress=round(100 * done / len(batch['paper_ids'])),
                errors=[{'paper_id': i['paper_id'], 'error': i.get('error')} for i in batch['items'] if i['status'] == 'failed'])
        if finished and batch.get('session_id'):
            with self.service.lock:
                self.service.reviews.include_ready(batch['session_id'], [i['reading_id'] for i in batch['items'] if i['status'] == 'completed'])
        return batch

    def pump(self):
        with self.service.lock:
            if self.scheduler.stop.is_set():
                return
            for slot in self.slots:
                if slot['future'] and slot['future'].done():
                    try:
                        slot['future'].result()
                    except Exception:
                        logging.getLogger(__name__).exception('Paper worker exited unexpectedly')
                    slot.update(future=None, work=None)
            busy = [s['work'] for s in self.slots if s['work']]
            if time.monotonic() < self.cooldown:
                return
            occupied = {self.service.lab.canonical_paper_id(w['paper_id']) for w in busy}
            task_ids = {w['task_id'] for w in busy}
            for batch_id in sorted(self.batches, key=lambda b: self.last_started.get(b, 0)):
                batch = self.service.batch(batch_id)
                if batch['status'] not in ACTIVE:
                    if batch['status'] in {'completed','partial','cancelled'} and not any(w['batch_id']==batch_id for w in busy):
                        self.batches.discard(batch_id)
                    continue
                if len(batch['items']) < len(batch['paper_ids']):
                    self.batches.discard(batch_id)
                if any(i['status'] not in SETTLED and not i.get('task_id') for i in batch['items']):
                    # A retry after replacing or supplying a PDF needs reading
                    # initialization before this worker pool can claim it.
                    self.batches.discard(batch_id)
                    self.scheduler.wake()
                    continue
                if len(batch['items']) == len(batch['paper_ids']) and all(i['status'] in SETTLED for i in batch['items']):
                    failed = any(i['status'] == 'failed' for i in batch['items'])
                    self.service.save_batch(batch_id, status='partial' if failed else 'completed',
                        progress=round(100 * sum(i['status']=='completed' for i in batch['items'])/len(batch['items'])))
                    continue
                for item in batch['items']:
                    if sum(s['future'] is not None for s in self.slots) >= self.capacity:
                        return
                    slot = next((s for s in self.slots[:self.capacity] if s['future'] is None), None)
                    if slot is None:
                        return
                    pid = self.service.lab.canonical_paper_id(item['paper_id'])
                    tid = item.get('task_id')
                    if item['status'] in SETTLED or not tid or pid in occupied or tid in task_ids:
                        continue
                    try:
                        task = self.service.lab.reading.task(tid)
                    except KeyError:
                        self._item(batch_id, tid, status='failed', error='阅读任务记录缺失，请检查该篇任务。')
                        continue
                    # Respect leases held by other executors, including a paused
                    # worker still finishing its current validated stage.
                    if task['status'] == 'leased' and (task.get('lease') or {}).get('expires_at', 0) > time.time():
                        continue
                    from .profiles import model_settings
                    work = {'slot': slot['slot'], **model_settings(task if task.get('profile_snapshot') else batch), 'state': 'running', 'batch_id': batch_id,
                            'paper_id': pid, 'reading_id': item['reading_id'], 'task_id': tid,
                            'stage': task['stage'], 'started_at': now()}
                    self.service.update_batch_item(batch_id, tid, worker=work, error=None)
                    slot['work'] = work
                    slot['future'] = self.pool.submit(self._run, slot, dict(work))
                    occupied.add(pid); task_ids.add(tid)
                    self.last_started[batch_id] = time.monotonic()

    def _run(self, slot, work):
        bid, tid = work['batch_id'], work['task_id']
        reading = self.service.lab.reading
        try:
            while not self.scheduler.stop.is_set():
                if self.service.batch(bid)['status'] not in ACTIVE:
                    return
                record, task = reading.get(work['reading_id']), reading.task(tid)
                if record['status'] == 'ready':
                    self._item(bid, tid, status='completed', stage='done', error=None)
                    return
                if task['status'] in {'failed', 'needs_attention', 'sync_failed', 'cancelled'}:
                    self._item(bid, tid, status='failed', stage=task['stage'], error=task.get('error') or task['status'])
                    return
                with self.service.lock:
                    if (slot['work']['stage'], slot['work']['state']) != (task['stage'], task['status']):
                        slot['work'].update(stage=task['stage'], state=task['status'])
                        self.service.update_batch_item(bid, tid, stage=task['stage'], worker=slot['work'])
                if claimable(task):
                    self.scheduler._generate(reading, task, batch_id=bid, executor=slot['executor'], worker_id=slot['slot'])
                    self.recovered()
                elif task['status'] == 'leased':
                    # A different executor acquired it after selection. Release
                    # our slot, leaving that executor's lease untouched.
                    return
                else:
                    self.scheduler.stop.wait(.5)
        except Exception as exc:
            code = getattr(exc, 'code', '')
            with self.service.lock:
                batch = self.service.batch(bid)
                if batch['status'] == 'cancelled':
                    return
                if code in ('CODEX_USAGE_LIMIT','CODEX_RATE_LIMIT') and batch['status'] in ACTIVE:
                    self.throttle()
                    item = next(i for i in batch['items'] if i.get('task_id') == tid)
                    count = item.get('rate_retries',0)+1
                    self.service.update_batch_item(bid,tid,rate_retries=count,error='账号限流，已自动降速',generation={})
                    if count >= 6:
                        self.service.save_batch(bid,status='waiting_user',error='持续限流，请检查账号额度后继续')
                elif any(k in code for k in ('LOGIN', 'LOGGED_IN', 'USAGE_LIMIT')):
                    self.service.update_batch_item(bid, tid, error=str(exc))
                    if batch['status'] in ACTIVE:
                        self.service.save_batch(bid, status='waiting_user', error=str(exc))
                elif code == 'CODEX_CANCELLED' and (self.scheduler.stop.is_set() or batch['status'] == 'paused'):
                    return
                elif any(k in str(exc).upper() for k in ('LEASE', 'STALE', 'IDEMPOTENCY')):
                    self.service.update_batch_item(bid, tid, error=str(exc))
                    if batch['status'] in ACTIVE:
                        self.service.save_batch(bid, status='waiting_user', error=str(exc))
                else:
                    item = next(i for i in batch['items'] if i.get('task_id') == tid)
                    self._item(bid, tid, status='failed', error=str(exc),
                        generation={**(item.get('generation') or {}), 'status': 'failed'},
                        failure_kind='validation' if isinstance(exc, ValueError) else 'execution')
        finally:
            with self.service.lock:
                self.service.update_batch_item(bid, tid, worker={**work, 'state': 'stopped', 'finished_at': now()})
            self.scheduler.wake()

    def close(self):
        with self.service.lock:
            for slot in self.slots:
                if slot['work']:
                    slot['executor'].cancel()
        self.pool.shutdown(wait=True, cancel_futures=True)
