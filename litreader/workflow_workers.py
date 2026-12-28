"""Independent workflow lanes with scoped executors, cancellation and leases."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import logging
import threading
import time

from litgraph.store import now


class WorkflowWorkers:
    LANES = ('review', 'proposals', 'expansion', 'suggestions', 'background')

    def __init__(self, scheduler):
        self.scheduler = scheduler
        self.lock = threading.RLock()
        self.local = threading.local()
        self.generating_tasks = set()
        base = scheduler.service.executor
        fork = getattr(base, 'fork', None)
        self.executors = {lane: fork() if lane != 'background' and callable(fork) else base for lane in self.LANES}
        self.pool = ThreadPoolExecutor(max_workers=len(self.LANES), thread_name_prefix='reader-work')
        self.slots = {lane: {'work': None, 'future': None} for lane in self.LANES}

    @staticmethod
    def lane(kind):
        if kind=="dual_review":return "review"
        return kind if kind in {'review','proposals','expansion','suggestions'} else 'background'

    def active(self):
        with self.lock:
            return [dict(slot['work'], lane=lane) for lane, slot in self.slots.items() if slot['work']]

    def busy(self):
        with self.lock:
            return bool(self.generating_tasks or any(slot['future'] is not None for slot in self.slots.values()))

    def owns_task(self, task_id):
        with self.lock:
            return task_id in self.generating_tasks

    def work_for(self, kind):
        with self.lock:
            work = self.slots[self.lane(kind)]['work']
            return dict(work) if work else None

    def cancel(self, kind, session_id):
        # A caller must identify the owning workflow; no global executor cancel.
        with self.lock:
            slot = self.slots[self.lane(kind)]
            if not slot['work'] or (slot['work']['kind'], slot['work']['id']) != (kind, session_id):
                return False
            executor = self.executors[self.lane(kind)]
            cancel = getattr(executor, 'cancel', None)
            if cancel:
                cancel()
        return True

    @contextmanager
    def generating(self, task_id):
        # Also protects the interval before claim() writes its durable lease.
        with self.scheduler.maintenance_lock, self.lock:
            if task_id in self.generating_tasks:
                raise ValueError('TASK_ALREADY_EXECUTING: ' + task_id)
            self.generating_tasks.add(task_id)
        try:
            yield
        finally:
            with self.lock:
                self.generating_tasks.discard(task_id)

    def current_executor(self):
        return getattr(self.local, 'executor', self.scheduler.service.executor)

    def _run(self, lane, unit):
        self.local.executor = self.executors[lane]
        try:
            return self.scheduler._run_unit(unit)
        finally:
            del self.local.executor

    def pump(self):
        # This is a short dispatch barrier, not a lock held during a model call.
        with self.scheduler.maintenance_lock:
            with self.lock:
                for lane, slot in self.slots.items():
                    future = slot['future']
                    if future is not None and future.done():
                        try:
                            future.result()
                        except Exception:
                            logging.getLogger(__name__).exception('Workflow lane %s step failed', lane)
                        finally:
                            slot.update(work=None, future=None)
            if self.scheduler.stop.is_set():
                return
            waiting = self.scheduler.queue_state()['waiting']
            with self.lock:
                for lane, slot in self.slots.items():
                    if slot['future'] is not None:
                        continue
                    candidates = [u for u in waiting if self.lane(u['kind']) == lane]
                    if not candidates:
                        continue
                    unit = min(candidates, key=lambda u: self.scheduler.last_started.get(u['id'], 0))
                    self.scheduler.last_started[unit['id']] = time.monotonic()
                    slot['work'] = {**unit, 'started_at': now()}
                    slot['future'] = self.pool.submit(self._run, lane, unit)

    def close(self):
        for executor in {id(e): e for e in self.executors.values()}.values():
            cancel = getattr(executor, 'cancel', None)
            if cancel:
                cancel()
        self.pool.shutdown(wait=True, cancel_futures=True)
