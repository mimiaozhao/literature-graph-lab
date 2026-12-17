"""Review commands using the single service instance owned by litgraph CLI."""
from __future__ import annotations

import json
from pathlib import Path


def configure_review_parser(parser):
    commands = parser.add_subparsers(dest="review_command", required=True)

    def command(name, help_text):
        item = commands.add_parser(name, help=help_text)
        item.add_argument("--json", action="store_true", help="以 JSON 输出")
        return item

    def file_argument(item):
        item.add_argument("--file", required=True, help="操作请求 JSON 文件（与 HTTP 请求体一致）")

    command("list", "列出综述项目")
    file_argument(command("create", "从契约和指定阅读版本创建项目"))
    for name, help_text in (("get", "读取项目"), ("artifacts", "读取冻结产物"),
                            ("evidence", "读取证据，或用文件显式取证"),
                            ("templates", "读取项目模板，或用文件导入并创建新版本"),
                            ("decide", "独立确认或驳回契约、计划、判断"),
                            ("revise", "显式创建新项目版本"), ("export", "导出当前或历史版本")):
        item = command(name, help_text)
        item.add_argument("project_id")
        if name in {"decide", "revise"}:
            file_argument(item)
        elif name in {"evidence", "templates"}:
            item.add_argument("--file", help="操作请求 JSON；不提供时仅读取")
        elif name in {"artifacts", "export"}:
            item.add_argument("--version", type=int)
            if name == "export":
                item.add_argument("--require-reviewed", action="store_true", help="不允许草稿导出")
    item = command("expand-gap", "为一个缺口显式发起有预算的一轮扩充")
    item.add_argument("project_id")
    item.add_argument("gap_id")
    file_argument(item)
    item = command("trace", "追溯某句的冻结原文证据")
    item.add_argument("project_id")
    item.add_argument("sentence_id")
    item.add_argument("--version", type=int)
    item = command("tasks", "读取任务或按项目、状态列出")
    item.add_argument("task_id", nargs="?")
    item.add_argument("--project-id")
    item.add_argument("--status")
    item = command("claim", "领取一个生成阶段")
    item.add_argument("task_id", nargs="?")
    item.add_argument("--owner", default="codex")
    item.add_argument("--lease-seconds", type=int, default=1800)
    item = command("submit", "提交含租约和 input_hash 的完整 JSON 信封")
    item.add_argument("task_id")
    file_argument(item)
    for name in ("resume", "cancel"):
        item = command(name, "恢复任务" if name == "resume" else "取消任务")
        item.add_argument("task_id")


def _request(path, model):
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("无法读取请求 JSON 文件：" + str(exc)) from exc
    return model.model_validate(value).model_dump()


def dispatch_review_command(lab, args):
    from .api import (ClaimReviewTaskRequest, CreateReviewRequest, DecisionRequest,
                      EvidenceRequest, ExpandGapRequest, ExportReviewRequest,
                      RevisionRequest, SubmitReviewTaskRequest, TemplatesRequest, TraceReviewRequest)

    review, command = lab.review, args.review_command
    if hasattr(type(lab),"reader") and (command in {"create","list"} or str(getattr(args,"project_id","")).startswith("dualrag_review_")):
        import urllib.request
        from urllib.parse import quote
        conf=json.loads((lab.root/".state/server.json").read_text(encoding="utf-8-sig"))
        base="http://127.0.0.1:"+str(int(conf["port"]))
        with urllib.request.urlopen(base+"/api/v1/health",timeout=10) as response:
            if Path(json.load(response)["root"]).resolve()!=lab.root.resolve():raise ValueError("READER_LIBRARY_MISMATCH")
        pid=quote(str(getattr(args,"project_id","")),safe="")
        route="/api/v1/review-projects" if command in {"create","list"} else "/api/v1/reader/dual-reviews/"+pid
        if command=="export":
            if args.version is not None:raise ValueError("新版综述导出只支持当前交付版本。")
            restriction="&allow_draft=false" if args.require_reviewed else ""
            if args.require_reviewed:
                with urllib.request.urlopen(base+route,timeout=10) as response:
                    if json.load(response)["execution_status"]!="completed":
                        raise ValueError("仅可导出已审核完成的综述。")
            return {fmt:base+route+"/export?format="+fmt+restriction for fmt in ("docx","md","html","json")}
        if command not in {"create","list","get","artifacts"}:raise ValueError("新版综述请在阅读器确认目录")
        data=json.dumps(_request(args.file,CreateReviewRequest),ensure_ascii=False).encode() if command=="create" else None
        req=urllib.request.Request(base+route,data=data,headers={"Content-Type":"application/json"})
        with urllib.request.urlopen(req,timeout=90) as response:return json.load(response)
    if command == "list":
        return {"projects": review.list()}
    if command == "create":
        return review.create(**_request(args.file, CreateReviewRequest))
    if command == "get":
        return review.get(args.project_id)
    if command == "artifacts":
        # Reuse the export version validator to keep CLI/HTTP integer bounds equal.
        body = ExportReviewRequest(version=args.version)
        return review.artifacts(args.project_id, version=body.version)
    if command == "evidence":
        return review.evidence(args.project_id, **(_request(args.file, EvidenceRequest) if args.file else {}))
    if command == "templates":
        return review.templates(args.project_id, **(_request(args.file, TemplatesRequest) if args.file else {}))
    if command in {"decide", "revise"}:
        model = DecisionRequest if command == "decide" else RevisionRequest
        return getattr(review, command)(args.project_id, **_request(args.file, model))
    if command == "expand-gap":
        return review.expand_gap(args.project_id, args.gap_id, **_request(args.file, ExpandGapRequest))
    if command == "trace":
        body = TraceReviewRequest(sentence_id=args.sentence_id, version=args.version)
        return review.trace(args.project_id, **body.model_dump())
    if command == "export":
        body = ExportReviewRequest(version=args.version, allow_draft=not args.require_reviewed)
        return review.export(args.project_id, **body.model_dump())
    if command == "tasks":
        if args.task_id:
            if args.project_id or args.status:
                raise ValueError("指定 task_id 时不能同时按项目或状态过滤")
            return review.task(args.task_id)
        return {"tasks": review.tasks(project_id=args.project_id, status=args.status)}
    if command == "claim":
        body = ClaimReviewTaskRequest(task_id=args.task_id, owner=args.owner, lease_seconds=args.lease_seconds)
        return review.claim(**body.model_dump())
    if command == "submit":
        return review.submit(args.task_id, **_request(args.file, SubmitReviewTaskRequest))
    if command in {"resume", "cancel"}:
        return getattr(review, command)(args.task_id)
    raise ValueError("未知综述命令：" + command)
