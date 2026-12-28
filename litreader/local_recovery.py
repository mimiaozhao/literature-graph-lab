"""User-initiated, local-only recheck of previously quarantined downloads."""
from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field

from litgraph.providers import normalize_doi
from litgraph.books import book_isbns, work_kind
from review_writing.store import digest


class Files(BaseModel):
    model_config=ConfigDict(extra="forbid")
    ids:list[str]=Field(min_length=1,max_length=20)


class Choice(BaseModel):
    model_config=ConfigDict(extra="forbid")
    id:str=Field(min_length=1,max_length=220)
    snapshot:str=Field(min_length=64,max_length=64)


class Selection(BaseModel):
    model_config=ConfigDict(extra="forbid")
    rows:list[Choice]=Field(min_length=1,max_length=10)


def identifier(row,paper):
    return digest([row["id"], row["sha256"], paper["id"], paper.get("doi"),
                   (paper.get("ids") or {}).get("doi"), paper.get("title"), paper.get("type"),
                   book_isbns(paper), paper.get("edition"), paper.get("authors"), paper.get("editors")])


def available(lab):
    """Return only receipt IDs, never filesystem paths or user attachment names."""
    with lab.store.tx() as db:
        rows=db.execute("""SELECT f.id FROM records f
            WHERE f.kind='files'
              AND json_extract(f.data,'$.status') IN ('identity_mismatch','identity_unverified')
              AND json_extract(f.data,'$.path') IS NOT NULL AND json_extract(f.data,'$.sha256') IS NOT NULL
              AND json_extract(f.data,'$.primary_eligible') IS NOT 0
              AND COALESCE(json_extract(f.data,'$.provider'),'')!='zotero'
              AND f.id NOT IN (SELECT json_extract(data,'$.rechecked_file_id') FROM records WHERE kind='files'
                   AND json_extract(data,'$.rechecked_file_id') IS NOT NULL
                   AND json_extract(data,'$.identity_status')='verified')
            ORDER BY f.rowid DESC""")
        return [r[0] for r in rows]


def check_one(lab,file_id,snapshot=None):
    """Repeat eligibility, file digest, publication and title checks at commit."""
    try:
        row=lab.store.get("files",file_id)
        paper=lab.store.paper(row["paper_id"])
    except KeyError:
        return None
    pid=paper["id"]
    doi=normalize_doi(paper.get("doi") or (paper.get("ids") or {}).get("doi"))
    numbers = book_isbns(paper) if work_kind(paper) in {"book","chapter"} else []
    if (not (doi or numbers) or not row.get("sha256") or row.get("paper_id")!=pid
            or row.get("status") not in {"identity_mismatch","identity_unverified"}
            or not paper.get("title") or lab.primary_file(pid,force_hash=True)):
        return None
    tag=identifier(row,paper)
    if snapshot is not None and snapshot!=tag:
        return None
    result=lab.downloader.recover_staged(paper,lab.root/"downloads",[row],preview=snapshot is None)
    if not result:return None
    if snapshot is not None:
        if result["status"]!="success":
            return None
        record=lab._save_download(result)
        return {"id":file_id,"paper_id":pid,"pdf_url":lab.file_view(record)["pdf_url"]}
    return dict(id=file_id,paper_id=pid,doi=doi,isbns=numbers,title=paper["title"],year=paper.get("year"),
                pages=result["page_count"],proof=(result.get("identity_evidence") or {}).get("kind","front"),
                snapshot=tag)


def mount(router:APIRouter,service):
    lab=service.lab

    @router.get("/local-recovery")
    def find():
        if not callable(getattr(type(lab.downloader),"recover_staged",None)):
            return {"ids":[]}
        return {"ids":available(lab)}

    @router.post("/local-recovery/inspect")
    def inspect(data:Files):
        return {"items":[item for key in dict.fromkeys(data.ids) if (item:=check_one(lab,key))]}

    @router.post("/local-recovery/restore")
    def restore(data:Selection):
        items=[]
        # A network download may keep its lock for minutes. Do not block the reader.
        if not lab.downloader._download_lock.acquire(blocking=False):
            raise ValueError("当前有文件正在下载，请待本篇结束后再找回")
        try:
            for pick in data.rows:
                with lab._lock:
                    item=check_one(lab,pick.id,pick.snapshot)
                if item:items.append(item)
        finally:
            lab.downloader._download_lock.release()
        return {"items":items,"skipped":len(data.rows)-len(items)}
