"""A slow valid PDF can outlive a metadata probe. A stalled or cancelled one cannot."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import time

from .pmc_transfer import cache_file


def run_transfer(command, job, env, cwd, wait_for_start, stop=None, progress=None):
    output = Path(job["output_path"])
    partial = output.with_suffix(output.suffix + ".part")
    settings = job.get("config", {})
    stream = max(0, min(1200, float(settings.get("transfer_timeout", 720 if "total_timeout" not in settings else 0))))
    idle = max(4, min(65, float(settings.get("timeout", 20)) + 2))
    limit = int(settings.get("max_pdf_bytes", 200 * 1024 * 1024))
    started = time.monotonic()
    deadline = started + wait_for_start
    size, sent = 0, 0
    resumed = cache_file(job["state_dir"], job["paper"].get("doi", ""))
    restart = job["source"] in {"openalex_oa", "europepmc", "pmc"}
    prior = resumed.stat().st_size if restart and resumed.is_file() else 0
    payload = json.dumps(job, ensure_ascii=False)
    try:
        with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              text=True, encoding="utf8", cwd=cwd, env=env,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as proc:
            try:
                while True:
                    try:
                        stdout, _ = proc.communicate(payload, timeout=max(.02, min(2, deadline-time.monotonic())))
                        if proc.returncode:
                            return {"success": False, "error": "worker_failed"}
                        reply = json.loads(stdout)
                        if not isinstance(reply, dict):
                            return {"success": False, "error": "worker_failed"}
                        if output.exists() and output.stat().st_size > limit:
                            output.unlink(missing_ok=True)
                            return {"success": False, "error": "file_too_large"}
                        return reply
                    except subprocess.TimeoutExpired:
                        payload = None
                    now = time.monotonic()
                    if stop and stop():
                        return {"success": False, "status": "interrupted", "error": "interrupted"}
                    try:
                        written = (partial if partial.is_file() else output).stat().st_size
                    except OSError:
                        written = 0
                    if restart:
                        try:
                            current = resumed.stat().st_size
                            if current != prior:
                                written = max(written, current)
                        except OSError:
                            pass
                    if written > limit:
                        return {"success": False, "error": "file_too_large"}
                    if written > size and stream:
                        size = written
                        deadline = min(started + wait_for_start + stream, max(deadline, now + idle))
                        if progress and (not sent or now-sent >= 3):
                            progress(job["paper"].get("id"), job["source"], size)
                            sent = now
                    if now >= deadline:
                        return {"success": False, "error": "timeout", "received_bytes": size}
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.communicate()
    finally:
        try:
            partial.unlink(missing_ok=True)
        except OSError:
            pass
