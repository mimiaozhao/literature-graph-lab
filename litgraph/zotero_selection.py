"""Selective ingestion from a personal Zotero library into the reader queue."""
from __future__ import annotations

import json
import re
import time
import uuid
from contextlib import closing

from .search_text import doi_query, words
from .zotero_client import ZoteroError
from .zotero_import import CHILD_TYPES, mapped_paper


def search(lab, query, offset, limit, snapshot_id=None, *, allow_cached=False):
    # Zotero's title/creator quick search omits DOI. Read top-level metadata
    # only, then apply the same normalization to all three searchable fields.
    doi = doi_query(query)
    needle = (doi, words(query), bool(query.strip()), allow_cached)
    if snapshot_id:
        with lab._lock:
            cached=getattr(lab,'_zotero_search_pages',{}).get(snapshot_id)
        if not cached or cached[0]!=needle or cached[1]<time.monotonic():
            raise ValueError('选文清单已过期，请重新搜索。已勾选的文献仍会保留。')
        matches=cached[2]
        return {"papers":matches[offset:offset+limit],"total":len(matches),"offset":offset,"snapshot_id":snapshot_id,**cached[3]}
    origin = {"source":"zotero"}
    try:
        with closing(lab._new_zotero_client()) as client:
            records, _ = client._pages("items/top", None)
        items = ((r,None) for r in records)
    except ZoteroError:
        if not allow_cached:
            raise
        stored = [r for r in lab.store.list("zotero_items") if r.get('status')=='imported'
                  and r.get('library_id')=='users/0' and r.get('paper_id') and (r.get('raw') or {}).get('data')]
        if not stored:
            raise
        items = ((r['raw'],r['paper_id']) for r in stored)
        origin = {"source":"imported_only","cached_count":len(stored)}
    matches = []
    tokens=needle[1].split()
    for record,pid in items:
        data = record["data"]
        if data.get("deleted") or data.get("itemType") in CHILD_TYPES:
            continue
        paper = mapped_paper(record, "")
        if doi:
            if doi_query(paper["doi"])!=doi:continue
        elif needle[2]:
            haystack=words(' '.join([paper['title'],*paper['authors'],paper['doi'] or '']))
            if not tokens or not all(t in haystack for t in tokens):continue
        result={"key":record["key"], **{k: paper[k] for k in ("title", "authors", "doi", "year")}}
        if pid:result["paper_id"]=pid
        matches.append(result)
    # Page through just the compact matched metadata. Submitting keys still
    # reads each live item and its current attachments before importing it.
    token=uuid.uuid4().hex
    with lab._lock:
        cache=lab.__dict__.setdefault('_zotero_search_pages',{})
        while len(cache)>=4:
            cache.pop(next(iter(cache)))
        cache[token]=(needle,time.monotonic()+900,matches,origin)
    return {"papers": matches[offset:offset + limit], "total": len(matches), "offset": offset, "snapshot_id":token,**origin}


def submit(lab, keys):
    keys = sorted(set(keys))
    if not 1 <= len(keys) <= 100 or not all(re.fullmatch(r"[A-Z0-9]{8}", key) for key in keys):
        raise ValueError("请提交 1–100 个有效 Zotero 条目键。")
    with lab._lock:
        with lab.store.tx() as db:
            row=db.execute("""SELECT id FROM records WHERE kind='jobs'
                AND json_extract(data,'$.kind')='zotero_read'
                AND json_extract(data,'$.status') IN ('queued','running')
                AND json_extract(data,'$.params.keys')=json(?) LIMIT 1""",
                (json.dumps(keys),)).fetchone()
        if row:
            return lab.job(row[0])
        return lab._new_job("zotero_read", None, {"keys": keys}, {"papers": []})


def import_one(lab, client, key, job_id):
    response = client._get("items/" + key, allow_missing=True)
    if response is None:
        raise ValueError("条目已移除，请刷新 Zotero 搜索。")
    raw = response.json()
    if (raw.get("key") != key or raw["data"].get("deleted")
            or raw["data"].get("itemType") in CHILD_TYPES or raw.get("library", {}).get("type") != "user"):
        raise ValueError("请选择个人库中的有效文献。")
    # The item response carries its item version. The children collection
    # carries the library version, which can legitimately be different.
    children, _ = client._pages(f"items/{key}/children", None)
    attachments = [r for r in children if r["data"].get("itemType") == "attachment"
                   and r["data"].get("parentItem") == key and not r["data"].get("deleted")]
    library_id = raw["library"].get("id")
    snapshot = {"source_id": f"zotero:users/{library_id}" if library_id else "zotero:personal",
                "library_id": "users/0", "items": [raw, *attachments], "collections": []}
    _, snapshot["attachment_inventory"] = lab._zotero_inventory(client, snapshot)
    paper = lab._import_zotero_item(raw, snapshot, job_id)
    if paper["action"] == "conflict":
        raise ValueError("条目 DOI 与已有记录冲突，请核对 Zotero 元数据。")
    pid = paper["paper_id"]
    imported = [lab._import_zotero_attachment(a, snapshot, job_id) for a in attachments]
    lab.finalize_zotero_primary(pid)
    result = {"key": key, "paper_id": pid, "title": paper["title"]}
    reader = lab.reader
    with reader.lock:
        preview = reader.selection_preview([pid])["papers"][0]
        state = preview["state"]
        if preview.get("latest_reading_id"):
            return dict(result,status="ready",reading_id=preview["latest_reading_id"],message="已有解读")
        if state == "eligible":
            batch = reader.process([pid])
            return dict(result, status="queued", batch_id=batch["id"], message="已加入解读队列")
        if state == "busy":
            active = next((b for b in reader.batches() if (b["kind"] == "process" or b.get("process"))
                          and b["status"] in {"queued", "running", "paused", "waiting_user"}
                          and pid in {lab.canonical_paper_id(p) for p in b["paper_ids"]}
                          and not any(lab.canonical_paper_id(i["paper_id"]) == pid and i["status"] in {"completed","failed","skipped"}
                                      for i in b.get("items", []))),None)
            if active:
                return dict(result, status="busy", batch_id=active["id"], message="已有处理任务")
            return dict(result, status="busy", message="已有独立阅读任务，请在文献处理页核对进度。")
    if any(a.get("status") == "success" and a.get("role") != "supplement" for a in imported):
        message = "请在文献详情中选择已核验的正文 PDF，再提交解读。"
    elif any(a.get("source_status") == "local" for a in imported):
        message = "缺少通过身份核验的正文，请核对 DOI、题名和 PDF。"
    else:
        message = "请在 Zotero 中添加或同步正文 PDF 到本机，再提交。"
    return dict(result, status="needs_pdf", message=message)


def run_selection(lab, job_id):
    job = lab.job(job_id)
    keys, state = job["params"]["keys"], job["state"]
    with closing(lab._new_zotero_client()) as client:
        for index in range(len(state["papers"]), len(keys)):
            key = keys[index]
            if not lab._checkpoint(job_id, state, progress=index * 100 // len(keys), message=f"正在检查 {key}"):
                return
            try:
                paper = import_one(lab, client, key, job_id)
            except Exception as exc:
                paper = {"key": key, "status": "failed", "message": str(exc)}
            state["papers"].append(paper)
    issues = any(row["status"] in {"failed", "needs_pdf"} for row in state["papers"])
    lab._checkpoint(job_id, state, progress=100, status="partial" if issues else "completed",
                    message="选中文献已检查", result={"papers": state["papers"]})

