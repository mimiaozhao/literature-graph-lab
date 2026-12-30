"""Reuse existing card vectors; no model download and no corpus/index writes."""
import contextlib
import json
from pathlib import Path
import site
import sqlite3
import sys

embedder = None
cache = None
model_key = None


def query(request):
    global embedder, cache, model_key
    sys.path.insert(0, request["root"]) if request["root"] not in sys.path else None
    dependency = request.get("dependency_path")
    if dependency and dependency not in sys.path:
        sys.path.insert(0, dependency)
        site.addsitedir(dependency)
    import numpy as np
    from litreading.rag_engine import Embedder, DEFAULT_MODEL
    key = request["model_signature"]
    path = Path(request["database"])
    with contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        settings = dict(db.execute("SELECT key,value FROM settings"))
        if settings.get("model_signature") != key:
            raise ValueError("MODEL_SIGNATURE_MISMATCH: semantic index needs refresh in reader")
        generation = (str(path), settings.get("updated"), key)
        if embedder is None or model_key != key:
            embedder = Embedder(Path(request["root"]), DEFAULT_MODEL, allow_download=False, specific_model_path=request["model_path"])
            model_key = key
        if cache is None or cache[0] != generation:
            rows = db.execute("SELECT c.reading_id,json_extract(c.payload,'$.card_id') AS card_id,v.vector,v.dimensions,json_extract(p.reading,'$.knowledge_sha256') AS knowledge_sha256 FROM vectors v JOIN chunks c ON c.id=v.id JOIN papers p ON p.paper_id=c.paper_id WHERE c.kind='card'").fetchall()
            matrix = np.stack([np.frombuffer(r["vector"], dtype="<f4") for r in rows]) if rows else None
            cache = (generation, rows, matrix)
    _, rows, matrix = cache
    if not rows:
        return {"results": []}
    vector = np.asarray(embedder.embed([request["query"]])[0][0], dtype=np.float32)
    if request.get("reading_ids") is not None:
        allowed = set(request["reading_ids"])
        indices = [i for i,row in enumerate(rows) if row["reading_id"] in allowed]
        if not indices:
            return {"results": []}
        rows = [rows[i] for i in indices]
        matrix = matrix[indices]
    scores = matrix @ vector
    return {"results": [{"reading_id": rows[i]["reading_id"], "card_id": rows[i]["card_id"],
                          "knowledge_sha256": rows[i]["knowledge_sha256"], "cosine": float(scores[i])}
                         for i in np.argsort(-scores)[:500]]}


for line in sys.stdin:
    try:
        with contextlib.redirect_stdout(sys.stderr):
            result = query(json.loads(line))
    except Exception as exc:
        result = {"error": str(exc)}
    print(json.dumps(result, ensure_ascii=False), flush=True)
