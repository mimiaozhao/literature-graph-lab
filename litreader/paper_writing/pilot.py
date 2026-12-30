"""Small end-to-end pilot, independent of the active edition and application jobs."""
from __future__ import annotations

import argparse
import re
import sys

from . import ROOT, digest, load, save, settings, state_dir, utc
from .analysis import summary
from .catalog import snapshot
from .close_reading import study
from .sampling import packet, scan, select


def pilot(root=ROOT, *, run=False, size=16):
    state = state_dir(root)
    cfg = settings(state)
    sources, totals = snapshot(root, cfg)
    # Prefer the example domain from the author's workflow. No requirement that
    # the full library, or an incremental batch, cover this particular subject.
    candidates = sorted(sources.values(), key=lambda s: (
        not bool(s.reading),
        not bool(re.search(r"crashworth|energy absorption|^high-performance reusable|compressive behavior|吸能|变形", s.meta["title"], re.I)),
        not bool(re.search(r"(?:10\.3901/|10\.1360/)|[\u3400-\u9fff]", s.meta["doi"] + s.meta["title"], re.I)),
        digest(s.pid)))
    path = state / "pilot.json"
    old = load(path, {})
    ids = old.get("papers") or [s.pid for s in candidates[:size]]
    subset = {pid: sources[pid] for pid in ids if pid in sources}
    rows = scan(state, subset)
    chosen = select(rows, "results", min(8, size))
    items, anchors = packet(chosen, rows, subset, "results")
    report = {"papers": list(subset), "generated": utc(), "examined": len(rows),
              "summary": summary(rows), "selected": len(items), "sample_digest": digest(items)}
    if run:
        result, cached = study(state, "results", items, anchors, cfg["model"])
        report.update(key=result["key"], usage=result["usage"], cached=cached,
                      lessons=len(result["result"]["lessons"]))
    elif old.get("sample_digest") == report["sample_digest"] and old.get("key"):
        report.update({k: old[k] for k in ("key", "usage", "lessons")})
    save(path, report)
    return {k: v for k, v in report.items() if k not in ("papers", "summary")} | {
        "usable": report["summary"]["status"].get("usable", 0),
        "strata": [s["stratum"] for s in chosen], "total_sources": totals["sources"]}


if __name__ == "__main__":
    import json
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", action="store_true", help="Send only the selected passages and their context to Codex.")
    print(json.dumps(pilot(run=parser.parse_args().run), ensure_ascii=False))
