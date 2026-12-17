"""Compatibility between review role selectors and independent, verified PDF sources."""
from types import SimpleNamespace
from litreader.evidence_sources import EvidenceSources,file_version
from .schemas import PdfEvidenceRecord,PdfSnapshot


def selector(file_id,sha):
    return f"pdf:{file_id}@{sha}"


def snapshot_pdf(lab,rid):
    fid,_,sha=rid.removeprefix("pdf:").partition("@")
    file,_=file_version(lab,fid,sha)
    pid=lab.store.canonical(file["paper_id"])
    meta=lab.paper(pid)
    authors=[a if isinstance(a,str) else a.get("name") or a.get("display_name","") for a in meta.get("authors") or []]
    year=str(meta.get("year") or "")
    return PdfSnapshot(source_kind="pdf",reading_id=rid,file_id=fid,paper_id=pid,pdf_sha256=sha,
                       source_version_id="sha256:"+sha,index_fingerprint="pdf-blocks-v1:"+sha,
                       processing_version="pdf-blocks-v1",title=meta.get("title") or pid,authors=authors,
                       year=int(year) if year.isdigit() else None,doi=meta.get("doi"),metadata=meta).model_dump()


def for_review(frozen,raw):
    row={**raw,"reading_id":frozen["reading_id"],"source_version_id":frozen["source_version_id"],
         "index_fingerprint":frozen["index_fingerprint"],"node_id":raw["id"]}
    return PdfEvidenceRecord.model_validate(row).model_dump()


def verify_pdf(lab,frozen,records):
    if any(r.get("file_id")!=frozen["file_id"] or r.get("pdf_sha256")!=frozen["pdf_sha256"] or
           r["reading_id"]!=frozen["reading_id"] or r.get("paper_id")!=frozen["paper_id"] for r in records):
        raise ValueError("PDF_SOURCE_BINDING_MISMATCH")
    EvidenceSources(SimpleNamespace(lab=lab,root=lab.root)).verify(records)


def collect_pdf(lab,frozen,request):
    items=[]
    for eid in request.get("node_ids",[]):
        r=lab.store.get("review_pdf_evidence",eid)
        items.append(r)
    if request.get("question") and not items:
        sources=EvidenceSources(SimpleNamespace(lab=lab,root=lab.root))
        pid=frozen["paper_id"]
        version={"file_id":frozen["file_id"],"sha256":frozen["pdf_sha256"]}
        for _,pages in sources.raw_candidates(request["question"],{"pdfs":{pid:version}},1):
            packet=sources.raw_packet(pid,version,pages,request["question"])
            for r in packet["records"]:
                row=for_review(frozen,r)
                lab.store.put("review_pdf_evidence",row)
                items.append(row)
    verify_pdf(lab,frozen,items)
    return items
