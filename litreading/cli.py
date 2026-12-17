"""Reading subcommands; the caller owns the sole LiteratureLab instance."""
from __future__ import annotations

import json
from pathlib import Path


def configure_reading_parser(parser) -> None:
    commands = parser.add_subparsers(dest="reading_command", required=True)

    def command(name, help_text):
        item = commands.add_parser(name, help=help_text)
        item.add_argument("--json", action="store_true", help="以 JSON 输出结果")
        return item

    item = command("list", "列出已登记阅读产物")
    item.add_argument("--paper-id")
    item.add_argument("--graph-id")
    item = command("get", "读取单个阅读产物")
    item.add_argument("reading_id")
    item = command("cards", "分页读取知识卡与原始书目元数据")
    item.add_argument("reading_id")
    item.add_argument("--card-id", dest="card_ids", action="append")
    item.add_argument("--offset", type=int, default=0)
    item.add_argument("--limit", type=int, default=50)
    item = command("rebuild", "在原文与知识未变时重建过期索引")
    item.add_argument("reading_id")
    item = command("create", "为论文创建阅读任务")
    item.add_argument("paper_ids", nargs="+")
    item.add_argument("--graph-id")
    item.add_argument("--source-job-id")
    item = command("register", "登记已有本地 RAG 阅读目录")
    item.add_argument("path")
    item.add_argument("paper_id")
    item.add_argument("--graph-id")
    item = command("tasks", "列出阅读任务或读取指定任务")
    item.add_argument("task_id", nargs="?")
    item.add_argument("--status")
    item = command("claim", "领取阅读任务和提交租约")
    item.add_argument("task_id", nargs="?")
    item.add_argument("--owner", default="codex")
    item.add_argument("--lease-seconds", type=int, default=1800)
    item = command("submit", "使用 JSON 文件提交完整结果与租约信息")
    item.add_argument("task_id")
    item.add_argument("--file", "--submission-file", dest="submission_file", required=True,
                      help="包含 lease_token、revision、submission_id 和 result 的 JSON 文件")
    for name in ("resume", "cancel"):
        item = command(name, "恢复阅读任务" if name == "resume" else "取消阅读任务")
        item.add_argument("task_id")
    item = command("layers", "读取 RAG 层级")
    item.add_argument("reading_id")
    item.add_argument("--level")
    item = command("query", "检索阅读证据")
    item.add_argument("reading_id")
    item.add_argument("question")
    item.add_argument("--top-k", type=int, default=5)
    item.add_argument("--level", default="auto")
    item.add_argument("--source-only", action="store_true")
    item = command("trace", "沿源节点或引用标识溯源")
    item.add_argument("reading_id")
    item.add_argument("identifier")
    item = command("sync", "把已登记阅读证据同步到指定图谱")
    item.add_argument("graph_id")
    item.add_argument("--reading-id")


def dispatch_reading_command(lab, args):
    """Return the same payloads as HTTP without starting another service."""
    from .api import (ClaimReadingTaskRequest, CreateReadingRequest,
                      QueryReadingRequest, RegisterReadingRequest,
                      SubmitReadingTaskRequest)

    reading = lab.reading
    command = args.reading_command
    if command == "list":
        return {"readings": reading.list(paper_id=args.paper_id, graph_id=args.graph_id)}
    if command == "get":
        return reading.get(args.reading_id)
    if command == "cards":
        return reading.cards(args.reading_id, card_ids=args.card_ids, offset=args.offset, limit=args.limit)
    if command == "rebuild":
        return reading.rebuild(args.reading_id)
    if command == "create":
        body = CreateReadingRequest(paper_ids=args.paper_ids, graph_id=args.graph_id,
                                    source_job_id=args.source_job_id)
        return reading.create(**body.model_dump())
    if command == "register":
        body = RegisterReadingRequest(path=args.path, paper_id=args.paper_id, graph_id=args.graph_id)
        return reading.register(**body.model_dump())
    if command == "tasks":
        if args.task_id:
            if args.status:
                raise ValueError("读取指定任务时不能同时使用 --status")
            return reading.task(args.task_id)
        return {"tasks": reading.tasks(status=args.status)}
    if command == "claim":
        body = ClaimReadingTaskRequest(task_id=args.task_id, owner=args.owner,
                                       lease_seconds=args.lease_seconds)
        return reading.claim(**body.model_dump())
    if command == "submit":
        try:
            payload = json.loads(Path(args.submission_file).read_text(encoding="utf-8-sig"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise ValueError("无法读取提交 JSON 文件：" + str(exc)) from exc
        body = SubmitReadingTaskRequest.model_validate(payload)
        return reading.submit(args.task_id, **body.model_dump())
    if command in ("resume", "cancel"):
        return getattr(reading, command)(args.task_id)
    if command == "layers":
        return reading.layers(args.reading_id, level=args.level)
    if command == "query":
        body = QueryReadingRequest(question=args.question, top_k=args.top_k,
                                   level=args.level, source_only=args.source_only)
        return reading.query(args.reading_id, **body.model_dump())
    if command == "trace":
        return reading.trace(args.reading_id, args.identifier)
    if command == "sync":
        return reading.sync(args.graph_id, reading_id=args.reading_id)
    raise ValueError("未知阅读命令：" + command)
