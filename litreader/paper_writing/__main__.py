"""Run with the library's Python, from the literature_graph_lab directory."""
import argparse
import json
import sys

from . import ROOT, Busy, exclusive, load, save, settings, state_dir
from .close_reading import LearningFailure
from .editions import read_edition, rollback
from .learning import process


def report(data):
    print(json.dumps(data, ensure_ascii=False, indent=None), flush=True)


def status(state):
    current = read_edition(state)
    cfg = settings(state)
    return {"edition": current["id"], "published_at": current.get("created"),
            "topics": {k: len(v) for k, v in current["topics"].items()},
            "coverage": current.get("counts", {}), "learning": load(state / "job.json"),
            "automatic": {k: cfg[k] for k in ("enabled", "threshold", "poll_seconds", "revision_limit")},
            "background": load(state / "background.json", {})}


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="原创论文写作指导的本地学习与发布")
    parser.add_argument("action", choices=("status", "prepare", "learn", "publish", "enable", "disable", "rollback", "check-updates"))
    parser.add_argument("--full", action="store_true", help="覆盖当前全部可用原文")
    parser.add_argument("--restart", action="store_true", help="封存未完成任务，重新取样，已完成结果按内容复用")
    parser.add_argument("--force-small", action="store_true", help="手动增量时可低于篇数阈值")
    parser.add_argument("--staged", action="store_true", help="保留候选版本，暂不发布")
    parser.add_argument("--limit", type=int, help="本次最多调用几次 Codex")
    parser.add_argument("--threshold", type=int)
    parser.add_argument("--rounds", type=int)
    args = parser.parse_args()
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be positive")
    state = state_dir()
    if args.action == "status":
        report(status(state))
    elif args.action == "check-updates":
        # Same threshold, publication checks and cooldowns as the reader.
        # Run once for setups in which the reader already has other jobs.
        report(process(ROOT, auto=True, limit=args.limit, on_progress=report))
    elif args.action in {"enable", "disable"}:
        with exclusive(state / "settings.lock"):
            cfg = settings(state)
            cfg["enabled"] = args.action == "enable"
            if cfg["enabled"] and read_edition(state)["id"] == "base":
                parser.error("请先发布首版写作指导")
            if args.threshold is not None:
                if not 1 <= args.threshold <= 10000:
                    parser.error("阈值必须在 1 到 10000 之间")
                cfg["threshold"] = args.threshold
            if args.rounds is not None:
                if not 1 <= args.rounds <= 5:
                    parser.error("轮数必须在 1 到 5 之间")
                cfg["revision_limit"] = args.rounds
            save(state / "settings.json", cfg)
        report(status(state))
    elif args.action == "rollback":
        with exclusive(state / "learn.lock"):
            from .report import refresh
            edition = rollback(state)
            report({"edition": edition, "report_ready": refresh(ROOT)})
    else:
        if args.action == "publish":
            if load(state / "job.json", {}).get("phase") != "ready" or args.restart:
                parser.error("当前没有可供发布的完整候选版本")
        report(process(ROOT, prepare=args.action == "prepare", publish_only=args.action == "publish",
                       full=args.full, restart=args.restart,
                       force=args.force_small, limit=args.limit, publish_ready=not args.staged, on_progress=report))


if __name__ == "__main__":
    try:
        main()
    except (Busy, LearningFailure) as exc:
        report({"error": str(exc)})
        sys.exit(2)
