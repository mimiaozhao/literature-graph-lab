"""Incremental, publication-aware search over managed reading packages.

The graph store owns paper identity and publication state. This index only caches
searchable copies; it never rewrites a reading package or its single-paper index.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import threading
import time
import copy
from collections import OrderedDict
from contextlib import contextmanager

from litreading import rag_engine as rag
from litreading.validation import validate_package
from litgraph.search_text import author_matches, authors_of, doi_query, fold, words
from .selection_evidence import reading_binding


INDEX_VERSION = "reader-corpus-1"


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _hash(value):
    return hashlib.sha256(_json(value).encode("utf-8")).hexdigest()


def _read(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


class SearchService:
    def __init__(self, lab):
        self.lab = lab
        self.root = Path(lab.root) / ".state" / "reader" / "index"
        self.root.mkdir(parents=True, exist_ok=True)
        self.database = self.root / "corpus.sqlite3"
        self.lock = threading.RLock()
        self.refresh_lock=threading.RLock();self.live=False;self._stop=threading.Event();self._wake=threading.Event()
        self._query_cache=OrderedDict()
        self._lookup_cache = None
        from .resident_worker import ResidentWorker
        self.worker=ResidentWorker()
        self._last_error = None
        self._refreshing = False
        self._building_vectors = False
        with self._db() as db:
            db.executescript("""
                PRAGMA foreign_keys=ON;
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS packages(reading_id TEXT PRIMARY KEY, stamp TEXT NOT NULL,
                    valid INTEGER NOT NULL, error TEXT, updated REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS papers(paper_id TEXT PRIMARY KEY, reading_id TEXT NOT NULL,
                    stamp TEXT NOT NULL, metadata TEXT NOT NULL, reading TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS chunks(id TEXT PRIMARY KEY, paper_id TEXT NOT NULL
                    REFERENCES papers(paper_id) ON DELETE CASCADE, reading_id TEXT NOT NULL,
                    chunk_id TEXT NOT NULL, kind TEXT NOT NULL, text TEXT NOT NULL, payload TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS chunks_paper ON chunks(paper_id);
                CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(id UNINDEXED,
                    search_text, tokenize='porter unicode61 remove_diacritics 2');
                CREATE TABLE IF NOT EXISTS vectors(id TEXT PRIMARY KEY REFERENCES chunks(id)
                    ON DELETE CASCADE, vector BLOB NOT NULL, dimensions INTEGER NOT NULL);
            """)

    def start_background(self):
        if self.live:return
        self.live=True
        def loop():
            while not self._stop.is_set():
                try:self.ensure_index()
                except Exception:pass  # status exposes the diagnostic, existing index remains readable.
                self._wake.wait(60);self._wake.clear()
        self.thread=threading.Thread(target=loop,name='reader-corpus-index',daemon=True);self.thread.start()

    def request_refresh(self):self._wake.set()

    def close(self):
        self._stop.set();self._wake.set();self.worker.close()

    @contextmanager
    def _db(self):
        db = sqlite3.connect(self.database, timeout=120)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def _stamp(self, record, metadata):
        package=os.fspath(record['package_path'])
        entries={}
        for name in ('source_map.json','knowledge.json','layers.json','visual_review.json',os.path.join('index','manifest.json')):
            try:
                stat=os.stat(os.path.join(package,name))
                entries[name]=(name,stat.st_size,stat.st_mtime_ns)
            except OSError:
                entries[name]=(name,'missing')
        def scan(directory):
            # DirEntry reuses directory metadata on Windows. Preserve exactly
            # the old stamp, including optional and nested assets and sort order.
            try:
                with os.scandir(os.path.join(package,directory)) as files:
                    for item in files:
                        relative=os.path.join(directory,item.name)
                        if item.is_dir(follow_symlinks=False):
                            scan(relative)
                        elif item.is_file():
                            try:
                                stat=item.stat()
                                entries[relative]=(relative,stat.st_size,stat.st_mtime_ns)
                            except OSError:entries[relative]=(relative,'missing')
            except (FileNotFoundError,NotADirectoryError):pass
        for directory in ('source','assets','layers'):scan(directory)
        stats=[entries[k] for k in sorted(entries,key=Path)]
        publication={k:record.get(k) for k in ('id','paper_id','pdf_sha256','source_version_id','source_map_sha256','knowledge_sha256','processing_version')}
        searchable={k:metadata.get(k) for k in ('title','abstract','authors','doi','year')}
        return _hash([INDEX_VERSION, publication, searchable, stats])

    def _valid(self, db, record, stamp):
        cached = db.execute("SELECT * FROM packages WHERE reading_id=?", (record["id"],)).fetchone()
        if cached and cached["stamp"] == stamp:
            return bool(cached["valid"])
        error = None
        try:
            package = Path(record["package_path"])
            report = validate_package(package)
            source = _read(package / "source_map.json")
            if not report.get("ok"):
                raise ValueError("PACKAGE_INVALID: package validation failed")
            for key, expected in (("sha256", record.get("pdf_sha256")),
                                  ("version_id", record.get("source_version_id")),
                                  ("paper_id", record.get("reading_paper_id"))):
                if expected is not None and source["paper"].get(key) != expected:
                    raise ValueError("SOURCE_VERSION_MISMATCH: publication identity differs from package")
            for name in ("source_map", "knowledge"):
                digest = record.get(name + "_sha256")
                if digest and rag.sha_file(package / (name + ".json")) != digest:
                    raise ValueError("PUBLICATION_CHANGED: " + name)
            valid = True
        except (OSError, ValueError, KeyError, TypeError) as exc:
            valid, error = False, str(exc)
        db.execute("INSERT OR REPLACE INTO packages VALUES(?,?,?,?,?)",
                   (record["id"], stamp, int(valid), error, time.time()))
        return valid

    def _publication_metadata(self, records):
        """Resolve the same identities with one metadata snapshot, not N connections."""
        store = getattr(self.lab, "store", None)
        if store is None or not hasattr(store, "tx"):
            result = {}
            for record in records:
                try:
                    pid = self.lab.canonical_paper_id(record["paper_id"])
                    result[record["paper_id"]] = (pid, self.lab.paper(pid))
                except (KeyError, ValueError):
                    continue
            return result
        keys = list(dict.fromkeys(r["paper_id"] for r in records))
        def rows(db, sql, values):
            out = []
            for start in range(0, len(values), 500):
                part = values[start:start + 500]
                out.extend(db.execute(sql.format(",".join("?" for _ in part)), part).fetchall())
            return out
        with store.tx() as db:
            aliases = dict(rows(db, "SELECT alias,paper_id FROM aliases WHERE alias IN ({})", keys))
            canonical = {key: aliases.get(key, key) for key in keys}
            ids = list(dict.fromkeys(canonical.values()))
            # lab.paper(canonical_id) performs a second canonical lookup.
            paper_aliases = dict(rows(db, "SELECT alias,paper_id FROM aliases WHERE alias IN ({})", ids))
            paper_ids = list(dict.fromkeys(paper_aliases.get(pid, pid) for pid in ids))
            metadata = {}
            for pid, value in rows(db, "SELECT id,data FROM papers WHERE id IN ({})", paper_ids):
                try: metadata[pid] = json.loads(value)
                except (ValueError, TypeError): continue
        return {key: (pid, metadata[paper_aliases.get(pid, pid)]) for key, pid in canonical.items()
                if paper_aliases.get(pid, pid) in metadata}

    @staticmethod
    def _documents(record, metadata):
        package = Path(record["package_path"])
        source = _read(package / "source_map.json")
        knowledge = _read(package / "knowledge.json")
        nodes = {n["node_id"]: n for n in source["nodes"]}
        cards = {c["id"]: c for c in knowledge["cards"]}

        def payload(text, node_ids=None, card_id=None, kind="source", level=None):
            locations = []
            for node_id in node_ids or []:
                node = nodes.get(node_id)
                if node is None:
                    continue
                for location in node.get("source_locations", []):
                    locations.append({"page": location["pdf_page"], "bbox": location.get("bbox"),
                                      "node_id": node_id})
            first = locations[0] if locations else {"page": None, "bbox": None, "node_id": None}
            return {"text": text, **first, "locations": locations, "card_id": card_id,
                    "kind": kind, "level": level,
                    "node_types": list(dict.fromkeys(nodes[n].get("node_type") for n in node_ids or [] if n in nodes))}

        result = []
        for chunk in rag.make_chunks(source, knowledge):
            text = chunk.get("retrieval_text") or chunk.get("source_text") or chunk.get("derived_text")
            if not text or not text.strip():
                continue
            result.append((chunk["chunk_id"], chunk["kind"], text,
                           payload(text, chunk.get("node_ids"), chunk.get("card_id"), chunk["kind"])))
        # Metadata is kept as its own search document; no invented source location.
        text = "\n".join(str(metadata.get(key) or source["paper"].get(key) or "")
                         for key in ("title", "abstract", "doi"))
        if text.strip():
            result.append(("metadata", "metadata", text, payload(text, kind="metadata")))

        def walk(value, inherited_nodes=(), inherited_cards=(), path="", level=None):
            if isinstance(value, dict):
                node_ids = list(dict.fromkeys([*inherited_nodes, *value.get("node_ids", []),
                                              *value.get("evidence_node_ids", [])]))
                card_ids = list(dict.fromkeys([*inherited_cards, *value.get("card_ids", [])]))
                for card_id in card_ids:
                    card = cards.get(card_id, {})
                    node_ids.extend(n for n in card.get("evidence_node_ids", []) if n not in node_ids)
                for key, child in value.items():
                    if key.endswith("_ids") or key in {"id", "origin", "source_version_id", "paper_id"}:
                        continue
                    walk(child, node_ids, card_ids, path + "." + key, key if key in rag.LEVELS else level)
            elif isinstance(value, list):
                for index, child in enumerate(value):
                    walk(child, inherited_nodes, inherited_cards, path + "." + str(index), level)
            elif isinstance(value, str) and value.strip():
                cid = "layer-" + _hash([path, value])[:20]
                result.append((cid, "layer", value,
                               payload(value, inherited_nodes, next(iter(inherited_cards), None), "layer", level)))

        walk(knowledge.get("layers", {}))
        return result

    def _settings(self):
        backend = self.lab.reading.backend
        from litreading.backend import ReadingBackend
        # Test adapters may replace heavy indexing without providing runtime settings.
        if not hasattr(backend, "python"):
            backend = ReadingBackend(self.lab.root, self.lab.config)
        return backend

    def _model_signature(self, backend):
        if backend.lexical_only:
            return "lexical-only"
        if backend.model_path is None:
            raise ValueError("MODEL_NOT_FOUND: configure reading.model_path with a local multilingual model")
        from litreading.backend import _model_snapshot, ReadingBackendError
        try:
            snapshot = _model_snapshot(backend.model_path)
        except ReadingBackendError as exc:
            raise ValueError(exc.code + ": " + str(exc)) from exc
        stats = []
        for path in sorted(snapshot.rglob("*")):
            if path.is_file() and (path.suffix.lower() in {".onnx", ".json", ".model", ".txt"} or path.name.endswith(".onnx_data")):
                stat = path.stat()
                stats.append((str(path.relative_to(snapshot)), stat.st_size, stat.st_mtime_ns))
        return _hash([INDEX_VERSION, str(snapshot), stats])

    def _worker(self, operation, **params):
        backend = self._settings()
        if not backend.python.is_file():
            raise ValueError("PYTHON_NOT_FOUND: reading runtime does not exist")
        from litreading.backend import _model_snapshot, ReadingBackendError
        try:
            if backend.model_path is None:
                raise ValueError("MODEL_NOT_FOUND: configure reading.model_path with a local multilingual model")
            model = _model_snapshot(backend.model_path)
        except ReadingBackendError as exc:
            raise ValueError(exc.code + ": " + str(exc)) from exc
        request = {"op": operation, "database": str(self.database), "root": str(self.root),
                   "dependency_path": str(backend.dependency_path) if backend.dependency_path else None,
                   "model_path": str(model),"model_signature":self._model_signature(backend), **params}
        environment = os.environ.copy()
        environment.update(PYTHONPATH=str(Path(__file__).resolve().parents[1]), PYTHONIOENCODING="utf-8",
                           PYTHONUTF8="1", HF_HUB_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1")
        try:
            response=self.worker.call([str(backend.python),'-m','litreader.search_worker','--serve'],request,
                env=environment,cwd=str(self.lab.root),timeout=backend.timeout,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name=='nt' else 0,log_path=self.root/'worker.log')
        except subprocess.TimeoutExpired as exc:
            raise ValueError("SEARCH_TIMEOUT: corpus worker timed out") from exc
        except OSError as exc:
            raise ValueError("SEARCH_WORKER_FAILED: " + str(exc)) from exc
        if not response.get("ok"):
            error = response.get("error", {})
            raise ValueError(error.get("code", "SEARCH_WORKER_FAILED") + ": " + error.get("message", 'worker failed'))
        return response["result"]

    def ensure_index(self, force=False, *, include_embeddings=True):
        """Validate changed packages, then update only affected paper documents."""
        from litgraph.reading_bridge import package_lock
        with self.refresh_lock, package_lock(self.root / ".build.lock"):
            self._refreshing = True
            try:
                selected = {}
                with self._db() as db:
                    ready = [r for r in self.lab.reading.list()
                             if r.get("status") == "ready" and r.get("validation", {}).get("ok") is True]
                    from litreading.publication import publication_key
                    ready.sort(key=publication_key,reverse=True)
                    publication_metadata = self._publication_metadata(ready)
                    for record in ready:
                        resolved = publication_metadata.get(record["paper_id"])
                        if resolved is None:
                            continue
                        pid, metadata = resolved
                        if pid in selected:
                            continue
                        try:
                            stamp = self._stamp(record, metadata)
                        except (OSError, KeyError, ValueError):
                            continue
                        if force:
                            db.execute("DELETE FROM packages WHERE reading_id=?", (record["id"],))
                        if self._valid(db, record, stamp):
                            selected[pid] = record, metadata, stamp
                        # Persist validation progress independently. Long PDF
                        # checks must not hold the corpus write lock throughout.
                        db.commit()
                    old = {r["paper_id"]: dict(r) for r in db.execute("SELECT * FROM papers")}
                    changed = []
                    for pid in set(old) | set(selected):
                        current = selected.get(pid)
                        if current and not force and pid in old and old[pid]["stamp"] == current[2]:
                            continue
                        db.execute("DELETE FROM chunks_fts WHERE id IN (SELECT id FROM chunks WHERE paper_id=?)", (pid,))
                        db.execute("DELETE FROM papers WHERE paper_id=?", (pid,))
                        if not current:
                            continue
                        record, metadata, stamp = current
                        documents = self._documents(record, metadata)
                        if self._stamp(record, metadata) != stamp:
                            raise ValueError("PUBLICATION_CHANGED: reading package changed while indexing")
                        db.execute("INSERT INTO papers VALUES(?,?,?,?,?)",
                                   (pid, record["id"], stamp, _json(metadata), _json(record)))
                        for cid, kind, text, payload in documents:
                            chunk_id = record["id"] + ":" + cid
                            db.execute("INSERT INTO chunks VALUES(?,?,?,?,?,?,?)",
                                       (chunk_id, pid, record["id"], cid, kind, text, _json(payload)))
                            db.execute("INSERT INTO chunks_fts VALUES(?,?)", (chunk_id, " ".join(rag.search_terms(text))))
                        changed.append(record["id"])
                    # Add source type provenance to caches made by the first
                    # reader revision without revalidating unchanged packages.
                    for reading_id, in db.execute("SELECT DISTINCT reading_id FROM chunks WHERE json_type(payload,'$.node_types') IS NULL").fetchall():
                        record = next((r for r, _, _ in selected.values() if r["id"] == reading_id), None)
                        if record is None:
                            continue
                        nodes = {n["node_id"]: n.get("node_type") for n in _read(Path(record["package_path"]) / "source_map.json")["nodes"]}
                        for row in db.execute("SELECT id,payload FROM chunks WHERE reading_id=?", (reading_id,)).fetchall():
                            payload = json.loads(row["payload"])
                            payload["node_types"] = list(dict.fromkeys(nodes.get(loc["node_id"]) for loc in payload.get("locations", [])))
                            db.execute("UPDATE chunks SET payload=? WHERE id=?", (_json(payload), row["id"]))
                    if changed or set(old)!=set(selected) or force:
                        db.execute("INSERT OR REPLACE INTO settings VALUES('updated',?)", (str(time.time()),))
                backend = self._settings()
                if include_embeddings and not backend.lexical_only and selected:
                    signature = self._model_signature(backend)
                    with self._db() as db:
                        previous = db.execute("SELECT value FROM settings WHERE key='model_signature'").fetchone()
                        if force or previous is None or previous[0] != signature:
                            self._building_vectors = True
                            db.execute("DELETE FROM vectors")
                        db.execute("INSERT OR REPLACE INTO settings VALUES('model_signature',?)", (signature,))
                    # This also fills missing vectors after an interrupted build.
                    with self._db() as db:
                        missing = db.execute("SELECT 1 FROM chunks c LEFT JOIN vectors v ON v.id=c.id WHERE v.id IS NULL LIMIT 1").fetchone()
                    if missing:
                        self._building_vectors = True
                        self._worker("build", reading_ids=changed)
                if changed or force or self._building_vectors:
                    with self.lock:self._query_cache.clear()
                self._last_error = None
                if callable(getattr(self,'on_index',None)):self.on_index(selected)
                return self.status()
            except Exception as exc:
                self._last_error = str(exc)
                raise
            finally:
                self._building_vectors = False
                self._refreshing = False

    def status(self):
        with self._db() as db:
            counts = {name: db.execute("SELECT COUNT(*) FROM " + name).fetchone()[0]
                      for name in ("papers", "chunks", "vectors")}
            invalid = [{"reading_id": row["reading_id"], "error": row["error"]}
                       for row in db.execute("SELECT reading_id,error FROM packages WHERE valid=0")]
            updated = db.execute("SELECT value FROM settings WHERE key='updated'").fetchone()
        return {"version": INDEX_VERSION, **counts, "invalid_readings": invalid,
                "updated_at": float(updated[0]) if updated else None,
                "refreshing": self._refreshing, "error": self._last_error,
                "lexical_only": self._settings().lexical_only}

    @staticmethod
    def _readable_text(text, kind):
        """Present derived prose while retaining its richer retrieval document.

        Older corpus entries intentionally store the RAG card's JSON fields for
        embedding and keyword search. Decode only derived records at response
        time; source extraction and cached vectors remain untouched.
        """
        if kind not in {"card", "layer"}:
            return text
        try:
            value = json.loads(text)
        except (ValueError, TypeError):
            return text

        def prose(item):
            if isinstance(item, str):
                return [item.strip()] if item.strip() else []
            if isinstance(item, list):
                return [line for child in item for line in prose(child)]
            if not isinstance(item, dict):
                return []
            lines = []
            for key in ("review_summary", "claim", "summary", "text", "overview", "review_sentence"):
                lines.extend(prose(item.get(key)))
            return lines or prose(item.get("title"))

        lines = list(dict.fromkeys(prose(value)))
        return "\n".join(lines)

    @staticmethod
    def _snippet(text, query, length=460):
        normalized = text.casefold()
        terms = [term for term in rag.search_terms(query) if len(term) > 1]
        hits = [normalized.find(term) for term in terms if term in normalized]
        start = max(0, min(hits, default=0) - 100)
        end = min(len(text), start + length)
        return ("…" if start else "") + text[start:end] + ("…" if end < len(text) else "")

    def search_many(self, queries, limit=20, *, screening='section'):
        """One index check/model load for a proposition's multilingual expressions."""
        if not isinstance(queries,list) or len(queries)>64 or any(not isinstance(q,str) or len(q)>20000 for q in queries):
            raise ValueError('INVALID_QUERY_BATCH')
        queries=list(dict.fromkeys(queries))
        if not queries:return {}
        with self.lock:
            if not self.live:self.ensure_index(include_embeddings=any(q.strip() for q in queries))
            with self._db() as db:count=db.execute('SELECT COUNT(*) FROM papers').fetchone()[0]
            semantic={q:{'ranking':[],'metadata_ranking':[]} for q in queries}
            active=[q for q in queries if q.strip()]
            if count and active and not self._settings().lexical_only and not self._building_vectors:
                response=self._worker('query_many',queries=active,limit=max(200,count*8))
                if len(response.get('results',[]))!=len(active):raise ValueError('SEARCH_BATCH_RESPONSE_MISMATCH')
                semantic.update(zip(active,response['results']))
            return {q:self.search(q,limit=limit,screening=screening,_rankings=semantic[q],_index_ready=True) for q in queries}

    def keyword_search_many(self,queries,limit=20):
        """Use the extant FTS index when the embedding worker is temporarily unavailable."""
        empty={"ranking":[],"metadata_ranking":[],"lexical_fallback":True}
        return {q:self.search(q,limit=limit,screening="section",_rankings=empty,_index_ready=True) for q in queries}

    @staticmethod
    def _publication(row, matches=None):
        reading = json.loads(row['reading'])
        return {"paper_id": row["paper_id"], "reading_id": row["reading_id"],
                "paper": json.loads(row["metadata"]), "score": 0.0, "matches": matches or [],
                "pdf_url": "/api/v1/readings/" + row["reading_id"] + "/assets/source/original.pdf",
                "source_version_id": reading.get("source_version_id"), "reading_binding": reading_binding(reading)}

    def _lookup(self, db, query, field, offset, limit):
        """Use the current published versions, without queuing behind a model query."""
        doi = doi_query(query)
        norm = words(query)
        if field == 'auto' and not doi and len(norm) < 6 and re.search(r'\w', query):
            return None
        generation = db.execute("SELECT value FROM settings WHERE key='updated'").fetchone()
        stamp = generation[0] if generation else None
        cached = self._lookup_cache
        if not cached or stamp is None or cached[0] != stamp:
            entries = []
            for row in db.execute("SELECT paper_id,metadata FROM papers ORDER BY paper_id"):
                meta = json.loads(row['metadata'])
                entry_doi = doi_query(meta.get('doi') or (meta.get('ids') or {}).get('doi') or row['paper_id'])
                entries.append((row['paper_id'], entry_doi, words(meta.get('title')),
                                tuple(authors_of(meta.get('authors')))))
            self._lookup_cache = (stamp, entries)
        else:
            entries = cached[1]
        parts = norm.split()
        if field == 'doi' or (field == 'auto' and doi):
            mode = 'doi'
            ids = [pid for pid,d,_,_ in entries if doi and d == doi]
        elif field == 'title':
            mode = 'title'
            ids = [pid for pid,_,title,_ in entries if parts and all(t in title for t in parts)]
        elif field == 'author':
            mode = 'author'
            ids = [pid for pid,_,_,authors in entries if any(author_matches(parts,a) for a in authors)]
        elif not norm and not re.search(r'\w',query):
            ids, mode = [], 'empty'
        else:
            mode = 'exact_title'
            ids = [pid for pid,_,title,_ in entries if title and norm == title]
            if not ids and 2 <= len(parts) <= 6:
                mode = 'author'
                ids = [pid for pid,_,_,authors in entries
                       if any(len(parts)==len(a.split()) and author_matches(parts,a) for a in authors)]
            if not ids:
                return None
        rows = [self._publication(db.execute("SELECT * FROM papers WHERE paper_id=?", (pid,)).fetchone())
                for pid in ids[offset:offset+limit]]
        return {"results":rows,"total":len(ids),"screened_out":[],"screened_out_total":0,
                "offset":offset,"limit":limit,"search_mode":mode,"index_refreshing":self._refreshing,
                "page_key":_hash([stamp,mode,ids])}

    def search(self, query, offset=0, limit=20, *, screening="topic", field="auto", operator="all", _rankings=None, _index_ready=False):
        if screening not in {"topic", "section"}:
            raise ValueError("INVALID_SEARCH_SCREENING")
        if not isinstance(query, str) or len(query) > 20000:
            raise ValueError("INVALID_QUERY: provide a topic up to 20000 characters")
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 200:
            raise ValueError("INVALID_PAGINATION: offset >= 0 and limit in 1..200 are required")
        from .field_search import FIELDS,scoped
        if field not in {'auto','title','author','doi','phrase',*FIELDS} or operator not in {'all','any'}:
            raise ValueError("INVALID_SEARCH_FIELD")
        query = query.strip()
        if screening == 'topic' and field == 'auto' and query and (query[0],query[-1]) in {('"','"'),('“','”')}:
            field, query = 'phrase', query[1:-1].strip() or '""'
        if not _index_ready and not self.live:
            self.ensure_index(include_embeddings=bool(query) and field=='auto' and not doi_query(query))
        if query and field in FIELDS:
            with self.lock:return scoped(self,query,field,operator,offset,limit)
        if screening == 'topic' and query and field != 'phrase':
            with self._db() as db:
                db.execute('BEGIN')
                direct = self._lookup(db,query,field,offset,limit)
                if direct is not None:return direct
        with self.lock:
            with self._db() as db:
                paper_count = db.execute("SELECT COUNT(*) FROM papers").fetchone()[0]
                generation=db.execute("SELECT value FROM settings WHERE key='updated'").fetchone()
                cache_key=(query,screening,field,generation[0] if generation else None,bool((_rankings or {}).get("lexical_fallback")))
                if query.strip() and cache_key in self._query_cache:
                    cached=self._query_cache[cache_key].copy()
                    cached['results']=copy.deepcopy(cached['results'][offset:offset+limit])
                    cached.update(offset=offset,limit=limit,index_refreshing=self._refreshing)
                    cached['screened_out']=[] if offset else copy.deepcopy(cached['screened_out'])
                    return cached
                if not query.strip():
                    rows = db.execute("SELECT * FROM papers ORDER BY json_extract(reading,'$.created_at') DESC,paper_id LIMIT ? OFFSET ?",
                                      (limit, offset)).fetchall()
                    return {"results": [self._publication(row) for row in rows],
                        "total": paper_count, "offset": offset, "limit": limit,"index_refreshing":self._refreshing,
                        "page_key":_hash([cache_key,paper_count])}
                ranking_limit = max(200, paper_count * 8)
                terms = list(dict.fromkeys(rag.search_terms(query)))
                if field != "phrase":
                    terms = [term for term in terms if not (len(term) == 1 and re.fullmatch(r"[\u3400-\u9fff]",term))]
                    if screening == 'topic':
                        stop = {'a','an','the','for','of','is','and','with','to','in','by','on','from','as','are'}
                        terms = [t for t in terms if t not in stop] or terms
                phrase = rag.normalize(fold(query)) if field == "phrase" else None
                expression = (" AND " if phrase else " OR ").join('"' + t.replace('"','""') + '"' for t in terms[:100])
                lexical = []
                if terms:
                    # A long paper must not consume the entire candidate pool
                    # and hide other matching papers from pagination.
                    seen_papers = {}
                    for row in db.execute("SELECT chunks_fts.id,c.paper_id,bm25(chunks_fts) score,c.kind,"
                            "CASE WHEN ? THEN c.text END AS body "
                            "FROM chunks_fts JOIN chunks c ON c.id=chunks_fts.id "
                            "WHERE chunks_fts MATCH ? ORDER BY score, chunks_fts.id", (bool(phrase),expression)):
                        count = seen_papers.get(row["paper_id"], 0)
                        if count < 5 or phrase:
                            if phrase and phrase not in rag.normalize(fold(self._readable_text(row['body'],row['kind']))):
                                continue
                            lexical.append((row["id"], row["score"]))
                            seen_papers[row["paper_id"]] = count + 1
            semantic = []
            metadata_ranking = []
            # A scheduled file check does not invalidate the live vector index.
            # Only skip the model when it is actually replacing the vectors.
            fallback = self._building_vectors and not phrase
            if not phrase and not self._settings().lexical_only and paper_count and not fallback:
                try:
                    response = _rankings if _rankings is not None else self._worker("query", query=query, limit=ranking_limit)
                except ValueError as exc:
                    if screening != 'topic' or not str(exc).startswith(('SEARCH_WORKER_', 'SEARCH_TIMEOUT', 'MODEL_NOT_FOUND',
                            'PYTHON_NOT_FOUND','DEPENDENCY_NOT_FOUND','VECTOR_MODEL_MISMATCH','MODEL_LOAD_FAILED')):
                        raise
                    fallback = True
                    response = {}
                semantic = response.get("ranking", [])
                metadata_ranking = response.get("metadata_ranking", [])
            scores = {}
            for ranking, weight in ((lexical, 1.0), (semantic, 1.5)):
                for rank, (cid, raw) in enumerate(ranking, 1):
                    if ranking is semantic and raw < 0.50:
                        continue
                    scores[cid] = scores.get(cid, 0.0) + weight / (60 + rank)
            grouped = {}
            with self._db() as db:
                db.execute('BEGIN')
                ranked = sorted(scores, key=scores.get, reverse=True)
                def chunks():
                    for start in range(0,len(ranked),400):
                        ids=ranked[start:start+400]
                        placeholders=','.join('?' for _ in ids)
                        found={r['id']:r for r in db.execute('SELECT id,paper_id,payload FROM chunks WHERE id IN ('+placeholders+')',ids)}
                        for key in ids:
                            if key in found:yield key,found[key]
                for cid,row in chunks():
                    pid = row["paper_id"]
                    if pid in grouped and len(grouped[pid]["matches"])>=3:
                        continue
                    payload = json.loads(row["payload"])
                    kinds = payload.get("node_types", [])
                    if kinds and all(kind == "reference" for kind in kinds):
                        continue
                    if pid not in grouped:
                        paper = db.execute("SELECT * FROM papers WHERE paper_id=?", (pid,)).fetchone()
                        grouped[pid] = self._publication(paper)
                        grouped[pid]["score"] = scores[cid]
                    item = grouped[pid]
                    if len(item["matches"]) < 3:
                        match = payload
                        match["source_kind"] = "published_reading"
                        match["text"] = self._snippet(self._readable_text(match["text"], match.get("kind")), query)
                        item["matches"].append(match)
                for rank, (cid, cosine) in enumerate(metadata_ranking, 1):
                    if cosine < 0.50:
                        continue
                    row = db.execute("SELECT paper_id FROM chunks WHERE id=?", (cid,)).fetchone()
                    if row and row["paper_id"] in grouped:
                        grouped[row["paper_id"]]["score"] += 1.5 / (60 + rank)
                results = sorted(grouped.values(), key=lambda item: (-item["score"], item["paper_id"]))
            from .relevance import screen_results
            results, held = screen_results(query, results,include_uncertain=True) if screening == "topic" else (results, [])
            extra = {"search_mode":"phrase"} if phrase else ({"search_mode":"keyword_fallback"} if fallback else {})
            extra['page_key']=_hash([cache_key,[r['reading_id'] for r in results]])
            if not self._refreshing and not fallback:
                self._query_cache[cache_key]={'results':results,'total':len(results),'screened_out':held[:200],'screened_out_total':len(held),**extra}
            while len(self._query_cache)>32:self._query_cache.popitem(last=False)
            return {**extra,"results": copy.deepcopy(results[offset:offset + limit]), "total": len(results),
                    "screened_out": copy.deepcopy(held[:200]) if offset == 0 else [], "screened_out_total": len(held),
                    "offset": offset, "limit": limit,"index_refreshing":self._refreshing}
