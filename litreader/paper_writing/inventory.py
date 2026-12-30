"""First pass and local coverage reports, independent of generation credentials."""
from __future__ import annotations

from collections import Counter
from . import ROOT, digest, exclusive, save, settings, state_dir, utc
from .analysis import ANALYZER, summary
from .catalog import snapshot
from .sampling import scan


def inventory(root=ROOT, *, trace=False):
    state = state_dir(root)
    cfg = settings(state)
    sources, found = snapshot(root, cfg)
    ids = found.pop("excluded_ids")
    if trace:
        print({**found, "started": utc()}, flush=True)

    def tick(current, total, status):
        if trace:
            print(current, total, status, utc(), flush=True)

    rows = scan(state, sources, tick)
    statuses = {r["paper_id"]: {"pdf": r["pdf_sha256"], "status": r["status"],
                                "error": r.get("error"), "read": r.get("reading_id")}
                for r in rows}
    report = {"scanned": utc(), "analyzer": ANALYZER, "found": found, "summary": summary(rows),
              "reasons": dict(Counter(x["error"] for x in rows if x.get("error"))),
              "snapshot": digest(statuses)}
    save(state / "inventory.json", {**report, "records": statuses, "not_available": ids})
    return report


if __name__ == "__main__":
    import json
    with exclusive(state_dir() / "learn.lock"):
        print(json.dumps(inventory(trace=True), ensure_ascii=False))
