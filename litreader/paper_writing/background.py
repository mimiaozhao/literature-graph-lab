"""A cooperating reader worker. No separate service, OS job or model in an MCP request."""
from __future__ import annotations

import logging
import threading
import time
from pathlib import Path

from . import Busy, save, settings, state_dir, utc


class PaperLearningWorker:
    """One idle slot, at most one model turn before yielding to other work."""

    def __init__(self, scheduler):
        self.scheduler = scheduler
        self.state = state_dir(Path(scheduler.service.root))
        self.thread = None
        self.next_check = 0
        self.log = logging.getLogger(__name__)

    def _other_work(self):
        owner = self.scheduler
        if owner.workflow_workers.busy():
            return True
        return bool(owner.paper_workers and any(slot["work"] for slot in owner.paper_workers.slots))

    def pump(self):
        if self.thread is not None and self.thread.is_alive():
            return
        if self.scheduler.stop.is_set() or time.monotonic() < self.next_check:
            return
        self.next_check = time.monotonic() + 60
        # Missing settings = no learning and no capture of a newly installed
        # plugin's papers. Only explicit setup after a validated first release
        # can opt this particular library in.
        if not (self.state / "settings.json").is_file() or not (self.state / "active.json").is_file():
            return
        try:
            config = settings(self.state)
            if not config["enabled"] or self._other_work():
                return
            self.next_check = time.monotonic() + config["poll_seconds"]
            self.thread = threading.Thread(target=self._step, name="paper-writing-update", daemon=True)
            self.thread.start()
        except (OSError, ValueError):
            self.log.exception("Invalid paper writing update configuration")

    def _step(self):
        from .close_reading import LearningFailure
        from .learning import process
        try:
            base = self.scheduler.service.executor
            if not hasattr(base, "_command") or not callable(getattr(base, "fork", None)):
                return
            def cancel():
                return self.scheduler.stop.is_set() or not settings(self.state)["enabled"]

            if cancel() or self._other_work():
                self.next_check = time.monotonic() + 60
                return
            result = process(Path(self.scheduler.service.root), auto=True, limit=1,
                             cancel=cancel, executor=base.fork())
            if result["phase"] == "running":
                self.next_check = time.monotonic() + 8
            save(self.state / "background.json", {"last_check": utc(), **result})
        except Busy:
            self.next_check = time.monotonic() + 120
        except LearningFailure as exc:
            save(self.state / "background.json", {"last_check": utc(), "phase": "paused", "error": exc.code})
        except Exception as exc:
            self.log.exception("Writing update failed. Active guidance is unchanged.")
            save(self.state / "background.json", {"last_check": utc(), "phase": "failed",
                                                  "error": type(exc).__name__})

    def close(self):
        if self.thread:
            self.thread.join()
