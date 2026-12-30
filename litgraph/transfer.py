"""A slow valid PDF can outlive a metadata probe. A stalled or cancelled one cannot."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import time

from .pmc_transfer import cache_file
from .public_pdf import partial_dir, partial_progress


def _window(job,folder,old,new,default_seconds,limit):
    """Bound extra time to a growing, known-length file at least halfway through.

    A touched file, an old partial, another work, an explicit deadline or a
    metadata request cannot by itself extend this worker's budget.
    """
    settings=job.get("config",{})
    if ("transfer_timeout" in settings or "total_timeout" in settings or
            not (job.get("paper",{}).get("_repair") or {}).get("historical")):
        return default_seconds
    for name,(size,_) in new.items():
        if size<=old.get(name,(0,0))[0] or size<65536:
            continue
        marker=(folder/name).with_suffix(".json")
        try:
            if marker.is_symlink() or marker.stat().st_size>8192:
                continue
            total=json.loads(marker.read_text("utf8")).get("total")
        except (OSError,ValueError,AttributeError):
            continue
        if type(total) is int and size<=total<=limit and 2*size>=total:
            return min(2*default_seconds,1440)
    return default_seconds


def run_transfer(command, job, env, cwd, wait_for_start, stop=None, progress=None):
    output = Path(job["output_path"])
    partial = output.with_suffix(output.suffix + ".part")
    settings = job.get("config", {})
    stream = max(0, min(1200, float(settings.get("transfer_timeout", 720 if "total_timeout" not in settings else 0))))
    idle = max(4, min(65, float(settings.get("timeout", 20)) + 2))
    limit = int(settings.get("max_pdf_bytes", 200 * 1024 * 1024))
    started = time.monotonic()
    deadline = started + wait_for_start
    window=stream
    size, sent = 0, 0
    resumed = cache_file(job["state_dir"], job["paper"].get("doi", ""))
    restart = job["source"] in {"openalex_oa", "europepmc", "pmc"}
    prior = resumed.stat().st_size if restart and resumed.is_file() else 0
    public=partial_dir(job["state_dir"],job["paper"].get("doi") or job["paper"].get("id") or "")
    sizes=partial_progress(public)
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
                    current=partial_progress(public)
                    advanced=[item[0] for key,item in current.items() if item[0]>sizes.get(key,(0,0))[0]]
                    if advanced and stream and window==stream and now-started>stream*.6:
                        window=_window(job,public,sizes,current,stream,limit)
                    sizes=current
                    if advanced:
                        written=max(written,max(advanced))
                    if written > limit:
                        return {"success": False, "error": "file_too_large"}
                    if (written > size or advanced) and stream:
                        size = written
                        deadline = min(started + wait_for_start + window, max(deadline, now + idle))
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
