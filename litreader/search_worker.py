"""Isolated local-model operations for the reader's corpus cache."""
from __future__ import annotations

import contextlib
import json
from pathlib import Path
import re
import site
import sqlite3
import struct
import sys

_embedders={}
_matrices={}


def dispatch(request):
    dependency = request.get("dependency_path")
    if dependency:
        path = Path(dependency)
        if not path.is_dir():
            raise ValueError("DEPENDENCY_NOT_FOUND: configured reading dependencies are absent")
        if str(path) not in sys.path:
            sys.path.insert(0,str(path));site.addsitedir(str(path))
    from litreading.rag_engine import DEFAULT_MODEL, Embedder
    import numpy as np
    db = sqlite3.connect(request["database"], timeout=120)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    try:
        missing = list(db.execute("SELECT c.* FROM chunks c LEFT JOIN vectors v ON v.id=c.id WHERE v.id IS NULL")) if request['op']=='build' else []
        if request["op"] == "build" and not missing:
            return {"embedded": 0, "reused": 0}
        model_key=(request['root'],request['model_path'],request.get('model_signature'))
        if model_key not in _embedders:
            _matrices.clear()
            _embedders.clear();_embedders[model_key]=Embedder(Path(request["root"]), DEFAULT_MODEL,
                allow_download=False,specific_model_path=request["model_path"])
        embedder=_embedders[model_key]
        if request["op"] == "build":
            reused = {}
            records = {r["reading_id"]: json.loads(r["reading"]) for r in db.execute("SELECT reading_id,reading FROM papers")}
            by_reading = {}
            for row in missing:
                by_reading.setdefault(row["reading_id"], {})[row["chunk_id"]] = row["id"]
            for rid, wanted in by_reading.items():
                package = Path(records[rid]["package_path"])
                manifest_file = package / "index" / "manifest.json"
                if not manifest_file.is_file():
                    continue
                manifest = json.loads(manifest_file.read_text(encoding="utf-8-sig"))
                config = manifest.get("config", {})
                model_path = Path(config.get("model_snapshot_directory", "."))
                model_path = model_path if model_path.is_absolute() else package / model_path
                if (config.get("embedding_model") != DEFAULT_MODEL or not manifest.get("vector_directory") or
                        model_path.resolve() != Path(request["model_path"]).resolve()):
                    continue
                from qdrant_client import QdrantClient
                from litgraph.reading_bridge import package_lock
                # Shares the publication/query lock used by ReadingService.
                with package_lock(package / ".worker.lock"):
                    client = QdrantClient(path=str(package / manifest["vector_directory"]))
                    try:
                        cursor = None
                        while True:
                            points, cursor = client.scroll("evidence", limit=256, offset=cursor,
                                                           with_payload=True, with_vectors=True)
                            for point in points:
                                cid = (point.payload or {}).get("chunk_id")
                                if cid in wanted and isinstance(point.vector, list) and len(point.vector) == embedder.dim:
                                    reused[wanted[cid]] = point.vector
                            if cursor is None:
                                break
                    finally:
                        client.close()
            remaining = [r for r in missing if r["id"] not in reused]
            for row in missing:
                vector = reused.get(row["id"])
                if vector is not None:
                    db.execute("INSERT OR REPLACE INTO vectors VALUES(?,?,?)",
                               (row["id"], struct.pack("<" + "f" * len(vector), *vector), len(vector)))
            embedded = 0
            for start in range(0, len(remaining), 128):
                batch = remaining[start:start + 128]
                vectors, _ = embedder.embed([r["text"] for r in batch])
                for row, vector in zip(batch, vectors):
                    db.execute("INSERT OR REPLACE INTO vectors VALUES(?,?,?)",
                               (row["id"], struct.pack("<" + "f" * len(vector), *vector), len(vector)))
                embedded += len(batch)
                db.commit()
            db.commit()
            _matrices.clear()
            return {"embedded": embedded, "reused": len(reused)}
        if request["op"] not in {"query","query_many"}:
            raise ValueError("INVALID_OPERATION: unsupported corpus operation")
        texts=request['queries'] if request['op']=='query_many' else [request['query']]
        if not isinstance(texts,list) or not 1<=len(texts)<=64 or any(not isinstance(q,str) for q in texts):
            raise ValueError('INVALID_QUERY_BATCH')
        queries=np.asarray(embedder.embed(texts)[0],dtype=np.float32)
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='settings'").fetchone():
            generation=db.execute("SELECT value FROM settings WHERE key='updated'").fetchone()
        else:generation=(Path(request['database']).stat().st_mtime_ns,)
        cache_key=(request['database'],tuple(generation) if generation else None)
        cached=_matrices.get(cache_key)
        if cached:rows,matrix,reference_only=cached
        else:
            rows=list(db.execute("SELECT v.id,v.vector,v.dimensions,c.kind,c.payload FROM vectors v JOIN chunks c ON c.id=v.id"))
            matrix=np.stack([np.frombuffer(r['vector'],dtype='<f4') for r in rows]) if rows else None
            reference_only=[]
            for row in rows:
                kinds=json.loads(row['payload']).get('node_types',[])
                reference_only.append(row['kind']=='source' and bool(kinds) and all(k=='reference' for k in kinds))
            rows=[{k:r[k] for k in ('id','dimensions','kind')} for r in rows]
            _matrices.clear();_matrices[cache_key]=(rows,matrix,reference_only)
        if not rows:
            result={'ranking':[],'metadata_ranking':[]}
            return {'results':[result for _ in texts]} if request['op']=='query_many' else result
        if any(row["dimensions"] != len(queries[0]) for row in rows):
            raise ValueError("VECTOR_MODEL_MISMATCH: rebuild corpus index with the current model")
        results=[]
        for query in queries:
            scores=matrix @ query
            indices=np.argsort(-scores);eligible=[];metadata=[]
            for i in indices:
                row=rows[i]
                if row['kind']=='metadata':metadata.append([row['id'],float(scores[i])])
                if reference_only[i]:continue
                eligible.append(i)
            results.append({'ranking':[[rows[i]['id'],float(scores[i])] for i in eligible[:request.get('limit',200)]],
                            'metadata_ranking':metadata})
        return {'results':results} if request['op']=='query_many' else results[0]
    finally:
        db.close()


def main():
    try:
        with contextlib.redirect_stdout(sys.stderr):
            result = dispatch(json.load(sys.stdin))
        response, code = {"ok": True, "result": result}, 0
    except Exception as exc:
        match = re.match(r"([A-Z][A-Z0-9_]+):", str(exc))
        response = {"ok": False, "error": {"code": match[1] if match else "SEARCH_WORKER_FAILED", "message": str(exc)}}
        code = 2
    print(json.dumps(response, ensure_ascii=False, allow_nan=False))
    return code

def serve():
    for line in sys.stdin:
        try:
            with contextlib.redirect_stdout(sys.stderr):result=dispatch(json.loads(line))
            response={'ok':True,'result':result}
        except Exception as exc:response={'ok':False,'error':{'code':'SEARCH_WORKER_FAILED','message':str(exc)}}
        print(json.dumps(response,ensure_ascii=False,allow_nan=False),flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(serve() if '--serve' in sys.argv else main())
