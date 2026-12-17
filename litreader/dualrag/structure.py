"""Independent structure recall over existing layer documents; no model or index rebuild."""
from contextlib import closing
import json
import re
import sqlite3
from hashlib import sha256
from pathlib import Path

from litreading.rag_engine import search_terms
from ..selection_evidence import reading_binding


def original_sections(service,meta,records):
    """Preserve native section paths or PDF bookmarks for the cited pages."""
    if not records:return []
    first=records[0]
    if first.get("file_id"):
        import pymupdf
        from ..evidence_sources import file_version
        _,path=file_version(service.lab,first["file_id"],first["pdf_sha256"])
        with pymupdf.open(path) as pdf:toc=pdf.get_toc()
        chain=[];anchors=[]
        for depth,title,page in toc:
            chain=chain[:max(0,depth-1)]+[title]
            if page>0:anchors.append((page," → ".join(chain)))
        pairs=[(r,next((title for page,title in reversed(anchors) if page<=r["page"]),"")) for r in records]
    else:
        reading=service.lab.reading.get(first["reading_id"])
        data=(Path(reading["package_path"])/"source_map.json").read_bytes()
        if sha256(data).hexdigest()!=first["source_map_sha256"]:raise ValueError("原文映射版本已变化")
        paths={n["node_id"]:n.get("section_path") for n in json.loads(data)["nodes"]}
        pairs=[]
        for r in records:
            path=paths.get(r["node_id"])
            pairs.append((r," → ".join(map(str,path)) if isinstance(path,list) else str(path or "")))
    seen=set();out=[]
    for r,title in pairs:
        if not title or title in seen:continue
        seen.add(title)
        out.append({"level":"source","path":title,"title":title,"text":r["source_exact_span"],
                    "card_ids":[],"node_ids":[r["node_id"]] if r.get("node_id") else [],"page":r["page"],"origin":"original_section"})
    return out


def structure_search(service,query,snapshot,limit=6):
    path=getattr(service.search_engine,"database",None)
    terms=list(dict.fromkeys(x for x in search_terms(query) if len(x)>1))[:45]
    if not path or not path.is_file() or not terms:return []
    expr=" OR ".join('"'+t.replace('"','""')+'"' for t in terms)
    found={}
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True)) as db:
        for pid,rid,meta,reading,payload in db.execute("""
            SELECT c.paper_id,c.reading_id,p.metadata,p.reading,c.payload FROM chunks_fts
            JOIN chunks c ON c.id=chunks_fts.id JOIN papers p ON p.paper_id=c.paper_id
            WHERE chunks_fts MATCH ? AND c.kind='layer' ORDER BY rank LIMIT 150""",(expr,)):
            version=snapshot["readings"].get(pid)
            if not version or version["reading_id"]!=rid:continue
            hit=json.loads(payload)
            if hit.get("level") not in {"L2","L3","L4"} or not (hit.get("node_id") or hit.get("card_id")):continue
            if pid not in found and len(found)>=limit:continue
            row=found.setdefault(pid,{"paper_id":pid,"reading_id":rid,"paper":json.loads(meta),
                                      "reading_binding":reading_binding(json.loads(reading)),"matches":[]})
            if len(row["matches"])<2:row["matches"].append(hit)
    return list(found.values())


def reference_gaps(service,pool):
    cited={}
    with service.lab.store.tx() as db:
        known={str(row[0]).strip().lower() for row in db.execute("SELECT json_extract(data,'$.doi') FROM papers") if row[0]}
    for pid,p in pool.items():
        rid=next((r.get("reading_id") for r in p["records"].values() if not r.get("file_id")),None)
        if not rid:continue
        from pathlib import Path
        root=Path(service.lab.reading.get(rid)["package_path"])
        source=json.loads((root/"source_map.json").read_text(encoding="utf-8"))
        for node in source.get("nodes",[]):
            if node.get("node_type")!="reference":continue
            for raw in re.findall(r"10\.\d{4,9}/[^\s<>\"]+",node.get("content",""),re.I):
                doi=raw.rstrip(".,;)]。").lower()
                if doi not in known:cited.setdefault(doi,set()).add(p["key"])
    return [{"doi":doi,"cited_by":sorted(refs)} for doi,refs in sorted(cited.items(),key=lambda item:(-len(item[1]),item[0]))]
