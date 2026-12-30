"""Attach one user-selected PDF to a previously attempted expansion paper."""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path
import tempfile

from fastapi import HTTPException

from litgraph.downloads import validate_pdf
from litgraph.sciencedirect import article_url
from litgraph.providers import normalize_doi
from litgraph.books import work_kind
from litgraph.store import now


def _target(flow, sid, revision, paper_id):
    s = flow.get(sid)
    if revision != s["revision"]:
        raise ValueError("任务已更新，请重新选择文献。")
    pid = flow.lab.canonical_paper_id(paper_id)
    aliases = flow.alias_map()
    selected = [key for key in s["ledger"] if aliases.get(key,key)==pid]
    if len(selected) != 1 or not s.get("confirmed_revision"):
        raise ValueError("请选择本次扩充已尝试获取的论文。")
    key = selected[0]
    row = s["ledger"][key]
    paper = flow.store.paper(pid)
    if not article_url(paper):
        from .platform_access import allowed
        candidate=s["candidates"].get(key) or s["candidates"].get(pid)
        if (not normalize_doi(paper.get("doi")) or work_kind(paper) in {"book","chapter","thesis"}
                or not candidate or not allowed(s,candidate) or
                not (row.get("verified_recheck") or row.get("manual_imported"))):
            raise ValueError("请先在已确认范围内复查该论文，并核对 DOI。")
    if row.get("manual_imported") and flow.lab.primary_file(pid,force_hash=True):
        return s, key, paper, True
    if s["phase"] not in {"waiting_user","round_review","partial","paused"}:
        raise ValueError("请先暂停扩充或等待本轮结束，再补充 PDF。")
    if row["status"] not in {"failed","waiting_user"}:
        raise ValueError("仅能为未取得有效正文的条目补充 PDF。")
    if flow.counts(s)["success"] >= s["target_count"]:
        raise ValueError("本轮已达到目标，其他 PDF 可通过文献库导入。")
    return s, key, paper, False


def open_publication(flow,sid,expected_revision,paper_id,browser):
    """An explicit user click on a rechecked, still incomplete paper."""
    from litgraph.sciencedirect import open_publication as open_doi
    with flow.service.lock:
        s,key,paper,done=_target(flow,sid,expected_revision,paper_id)
        row=s["ledger"][key]
        if done or not row.get("verified_recheck") or row["status"]!="failed":
            raise ValueError("请选择已复查且未取得有效正文的论文。")
        return open_doi(paper,browser)


def attach(flow, sid, revision, paper_id, upload):
    lab = flow.lab
    with flow.service.lock:
        s, key, paper, done = _target(flow,sid,revision,paper_id)
        if done:
            return flow.public(s)
        epoch = s["epoch"]
    limit = 100 * 1024 * 1024
    with tempfile.TemporaryDirectory(prefix="manual-",dir=lab.root/"uploads") as folder:
        path = Path(folder)/"paper.pdf"
        with path.open("wb") as out:
            while block := upload.file.read(1024*1024):
                if out.tell()+len(block) > limit:
                    raise HTTPException(413,"PDF 不能超过 100 MB。")
                out.write(block)
        # Validate against the selected record, with no web lookup, filename
        # inference, global library search, or change to the active selection.
        check = validate_pdf(path,paper)
        if not check["valid"]:
            reason = {"title_mismatch":"PDF 题名不符", "doi_mismatch":"PDF 的 DOI 不符",
                      "doi_not_found_in_front_matter":"首页没有找到可核实的 DOI",
                      "not_a_pdf":"所选文件不是 PDF", "unreadable_pdf":"无法读取 PDF"}.get(check["error"],"未核实 PDF 的题名与 DOI")
            raise ValueError(reason+"，请检查是否为所选论文的完整正文。原任务已保留。")
        with flow.service.lock:
            s, key, current, done = _target(flow,sid,revision,paper_id)
            if done:
                return flow.public(s)
            if epoch != s["epoch"] or any(paper.get(k)!=current.get(k) for k in ("id","title","doi")):
                raise ValueError("题录或任务已变化，请重新核对。")
            pid = current["id"]
            file = lab.primary_file(pid,force_hash=True)
            existing = bool(file)
            if not file:
                result = lab.downloader.import_pdf(path,current,lab.root/"downloads")
                if result.get("identity_status") != "verified" or result.get("sha256") != check["sha256"]:
                    raise ValueError("文件核验失败，原任务已保留。")
                file = lab._save_download({**result,"provider":"manual_pdf","paper_id":pid})
            ledger = deepcopy(s["ledger"])
            old = ledger.pop(key)
            ledger[pid] = {"paper_id":pid,"file_id":file["id"],"manual_imported":True,
                           "provider":file.get("provider"),"status":"existing" if existing else "success",
                           "job_id":old.get("job_id"),"page_count":file.get("page_count"),
                           "identity_status":"verified","sha256":file["sha256"],"error":"",
                           "previous_error":old.get("error"),"imported_at":now()}
            changes = {}
            if old["status"]=="waiting_user" and s["phase"]=="waiting_user":
                changes["error"]="本篇 PDF 已核验。继续原任务时将复用它。"
                changes["manual_resume_pending"]=True
            if (s["phase"] in {"partial","round_review"} and all(r["done"] for r in s["receipts"])
                    and flow.counts({**s,"ledger":ledger})["success"] >= s["target_count"]):
                changes.update(phase="completed",execution_status="completed",stop_reason="target_reached",error=None)
            updated = flow.commit(s,ledger=ledger,epoch=epoch+1,**changes)
            return flow.public(updated)
