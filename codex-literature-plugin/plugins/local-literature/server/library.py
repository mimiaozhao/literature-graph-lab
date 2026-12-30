"""Read-only published literature adapter; only disposable process caches are used."""
from __future__ import annotations

from collections import Counter, OrderedDict
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import threading
import unicodedata
from urllib.parse import quote


def dumps(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def terms(text):
    text = unicodedata.normalize("NFKC", str(text)).lower()
    result = re.findall(r"[a-z0-9]+(?:\.[0-9]+)?", text)
    for run in re.findall(r"[\u3400-\u9fff]+", text):
        result.extend([run] if len(run) == 1 else [run[i:i+2] for i in range(len(run)-1)])
    return list(dict.fromkeys(result))


def strings(value):
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        return " ".join(strings(v) for v in value.values())
    if isinstance(value, list):
        return " ".join(strings(v) for v in value)
    return str(value) if value is not None else ""


@contextmanager
def readonly(path):
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=20)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA query_only=ON")
    try:
        yield db
    finally:
        db.close()


def bound(value, low, high, name):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{name} must be an integer in {low}..{high}")


def local_link(path, label):
    return f"[{label.replace('[', '(').replace(']', ')')}](<{path.as_posix()}>)"


class Library:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.database = self.root / ".state/literature.sqlite3"
        self.corpus = self.root / ".state/reader/index/corpus.sqlite3"
        self.lock = threading.RLock()
        self.index = sqlite3.connect(":memory:", check_same_thread=False)
        self.index.row_factory = sqlite3.Row
        self.index.execute("CREATE VIRTUAL TABLE cards USING fts5(key UNINDEXED, title, body, tokenize='porter unicode61 remove_diacritics 2')")
        self.records = {}
        self.current = {}
        self.cards = {}
        self.card_stamps = {}
        self.packages = OrderedDict()
        self.errors = {}
        self.worker = None
        self.worker_key = None
        self.worker_error = None

    def _snapshot(self):
        with readonly(self.database) as db:
            aliases = dict(db.execute("SELECT alias,paper_id FROM aliases"))
            # Exclude generation prompts and task histories from retrieval context.
            fields = ("id", "paper_id", "reading_paper_id", "package_path", "status", "validation",
                      "pdf_sha256", "source_version_id", "source_map_sha256", "knowledge_sha256",
                      "created_at", "updated_at")
            sql = "SELECT " + ",".join("json_extract(data,'$."+f+"') AS "+f for f in fields)
            rows = db.execute(sql + " FROM records WHERE kind='readings'").fetchall()
            metadata = {r[0]: json.loads(r[1]) for r in db.execute("SELECT id,data FROM papers")}
        ready = {}
        for row in rows:
            r = dict(row)
            valid = json.loads(r.get("validation") or "{}")
            if r["status"] != "ready" or valid.get("ok") is not True:
                continue
            pid = aliases.get(r["paper_id"], r["paper_id"])
            pid = aliases.get(pid, pid)
            r["canonical_paper_id"] = pid
            r["metadata"] = metadata.get(pid, {})
            ready[r["id"]] = r
        return ready, len(rows)

    def _path(self, record):
        path = Path(record["package_path"]).resolve()
        # Managed packages are inside this library, not paths supplied by tool callers.
        if not path.is_relative_to(self.root / "readings"):
            raise ValueError("UNSAFE_PACKAGE_PATH: outside managed readings")
        return path

    @staticmethod
    def _stat(path):
        s = path.stat()
        return (s.st_size, s.st_mtime_ns, s.st_ctime_ns)

    def refresh(self):
        records, total = self._snapshot()
        selected = {}
        for r in sorted(records.values(), key=lambda r: (r.get("created_at") or "", r.get("updated_at") or "", r["id"]), reverse=True):
            selected.setdefault(r["canonical_paper_id"], r)
        active = {r["id"] for r in selected.values()}
        for rid in set(self.card_stamps) - active:
            self._remove(rid)
        self.errors = {}
        for r in selected.values():
            rid = r["id"]
            try:
                path = self._path(r) / "knowledge.json"
                stamp = (self._stat(path), r["knowledge_sha256"], dumps(r["metadata"]))
                if self.card_stamps.get(rid) == stamp:
                    continue
                raw = path.read_bytes()
                if not r["knowledge_sha256"] or hashlib.sha256(raw).hexdigest() != r["knowledge_sha256"]:
                    raise ValueError("PUBLICATION_CHANGED: knowledge hash differs from published version")
                knowledge = json.loads(raw.decode("utf-8-sig"))
                if knowledge.get("source_version_id") != r["source_version_id"]:
                    raise ValueError("SOURCE_VERSION_MISMATCH")
                ids = [c["id"] for c in knowledge.get("cards", [])]
                if len(ids) != len(set(ids)):
                    raise ValueError("DUPLICATE_CARD_IDS")
                self._remove(rid)
                for c in knowledge.get("cards", []):
                    key = dumps([rid, c["id"]])
                    body = strings({k: c.get(k) for k in ("claim", "review_summary", "review_sentence", "conditions", "search_terms_zh", "search_terms_en", "evidence")})
                    title = strings([c.get("title"), r["metadata"].get("title"), r["metadata"].get("doi")])
                    self.index.execute("INSERT INTO cards VALUES(?,?,?)", (key, " ".join(terms(title)), " ".join(terms(body))))
                    self.cards[key] = c
                self.card_stamps[rid] = stamp
            except (OSError, ValueError, KeyError, TypeError) as exc:
                self._remove(rid)
                self.errors[rid] = str(exc)
        self.index.commit()
        self.records, self.current, self.total_versions = records, selected, total

    def _remove(self, rid):
        keys = [key for key in self.cards if json.loads(key)[0] == rid]
        for key in keys:
            self.index.execute("DELETE FROM cards WHERE key=?", (key,))
            self.cards.pop(key, None)
        self.card_stamps.pop(rid, None)

    def _record(self, rid):
        records, _ = self._snapshot()
        if rid not in records:
            raise ValueError("READING_NOT_PUBLISHED: unknown or no longer ready reading_id")
        return records[rid]

    def _package(self, rid):
        r = self._record(rid)
        root = self._path(r)
        paths = [root / "source_map.json", root / "knowledge.json", root / "source/original.pdf"]
        stamp = tuple(self._stat(p) for p in paths) + (r["source_map_sha256"], r["knowledge_sha256"], r["pdf_sha256"])
        cached = self.packages.get(rid)
        if cached and cached[0] == stamp:
            self.packages.move_to_end(rid)
            return r, *cached[1:]
        for p, expected in zip(paths, (r["source_map_sha256"], r["knowledge_sha256"], r["pdf_sha256"])):
            if not expected or digest(p) != expected:
                raise ValueError("PUBLICATION_CHANGED: " + p.name + " differs from published hash")
        source, knowledge = [json.loads(p.read_text(encoding="utf-8-sig")) for p in paths[:2]]
        if source["paper"].get("version_id") != r["source_version_id"] or source["paper"].get("paper_id") != r["reading_paper_id"]:
            raise ValueError("SOURCE_VERSION_MISMATCH")
        if knowledge.get("source_version_id") != r["source_version_id"] or knowledge.get("paper_id") != r["reading_paper_id"]:
            raise ValueError("KNOWLEDGE_VERSION_MISMATCH")
        after = tuple(self._stat(p) for p in paths) + stamp[3:]
        if after != stamp:
            raise ValueError("PUBLICATION_CHANGED_DURING_READ")
        self.packages[rid] = (stamp, root, source, knowledge)
        while len(self.packages) > 8:
            self.packages.popitem(last=False)
        return r, root, source, knowledge

    def _citation(self, r, pages=None, card_id=None):
        p = r["metadata"]
        authors = [a if isinstance(a, str) else a.get("name") or " ".join(filter(None, [a.get("given"), a.get("family")])) for a in p.get("authors", [])]
        title = p.get("title") or "Untitled"
        doi = p.get("doi")
        root = self._path(r)
        pdf = root / "source/original.pdf"
        page_numbers = sorted(set(pages or []))
        short = (authors[0] + (" et al." if len(authors) > 1 else "")) if authors else "作者未记录"
        year = str(p.get("year") or "n.d.")
        label = f"{short}, {year}"
        locator = f"，PDF p. {','.join(map(str, page_numbers))}" if page_numbers else ""
        if card_id:
            locator += f"，知识卡 {card_id}"
        return {"paper_id": r["canonical_paper_id"], "reading_id": r["id"], "card_id": card_id,
                "title": title, "authors": authors, "year": p.get("year"), "venue": p.get("venue"), "doi": doi,
                "doi_url": "https://doi.org/" + quote(doi, safe="/()") if doi else None,
                "pdf_path": str(pdf), "knowledge_path": str(root / "knowledge.json"),
                "pdf_pages": page_numbers, "source_version_id": r["source_version_id"],
                "source_map_sha256": r["source_map_sha256"], "knowledge_sha256": r["knowledge_sha256"],
                "markdown": local_link(pdf, label + locator),
                "reference": ". ".join(filter(None, ["; ".join(authors), year, title, p.get("venue"), f"doi:{doi}" if doi else None])),
                "verification": "Published machine-reviewed knowledge; source anchoring does not certify scientific correctness."}

    def status(self):
        with self.lock:
            self.refresh()
            return {"library_root": str(self.root), "published_versions": len(self.records),
                    "all_versions": self.total_versions, "current_papers": len(self.current),
                    "searchable_papers": len(self.card_stamps), "knowledge_cards": len(self.cards),
                    "excluded": self.errors, "read_only": True, "requires_reader_app": False,
                    "semantic_index_available": self.corpus.exists(), "semantic_last_error": self.worker_error,
                    "workflow": "search_knowledge -> read_knowledge_card -> read_fulltext when needed; cite returned version/page."}

    def _semantic(self, query, reading_ids=None):
        # Dependency isolation preserves the MCP server's pydantic/numpy versions.
        from litreading.backend import ReadingBackend, _model_snapshot
        backend = ReadingBackend(self.root)
        if not self.corpus.is_file() or backend.model_path is None:
            raise ValueError("Local semantic corpus/model unavailable")
        model = _model_snapshot(backend.model_path)
        stats = [(str(p.relative_to(model)), p.stat().st_size, p.stat().st_mtime_ns)
                 for p in sorted(model.rglob("*")) if p.is_file()
                 and (p.suffix.lower() in {".onnx", ".json", ".model", ".txt"} or p.name.endswith(".onnx_data"))]
        signature = hashlib.sha256(dumps(["reader-corpus-1", str(model), stats]).encode()).hexdigest()
        request = {"query": query, "database": str(self.corpus), "dependency_path": str(backend.dependency_path) if backend.dependency_path else None,
                   "model_path": str(model), "model_signature": signature, "root": str(self.root)}
        request["reading_ids"] = reading_ids
        key = (str(backend.python), signature)
        if self.worker is None or self.worker.poll() is not None or self.worker_key != key:
            self.close_worker()
            env = os.environ.copy()
            env.update(PYTHONUTF8="1", PYTHONIOENCODING="utf-8", HF_HUB_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1")
            self.worker = subprocess.Popen([str(backend.python), str(Path(__file__).with_name("semantic_worker.py"))],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                encoding="utf-8", env=env, cwd=self.root,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
            self.worker_key = key
        self.worker.stdin.write(dumps(request) + "\n")
        self.worker.stdin.flush()
        # A watchdog bounds model failures without leaving blocked reader threads.
        expired = threading.Event()
        proc = self.worker
        def kill():
            expired.set()
            if proc.poll() is None:
                proc.kill()
        timer = threading.Timer(45, kill)
        timer.start()
        try:
            raw = proc.stdout.readline()
        finally:
            timer.cancel()
        if expired.is_set() or not raw:
            self.close_worker()
            raise ValueError("Local semantic worker unavailable or timed out")
        result = json.loads(raw)
        if "error" in result:
            raise ValueError(result["error"])
        return result["results"]

    def close_worker(self):
        if self.worker is not None:
            if self.worker.poll() is None:
                self.worker.kill()
            self.worker.wait(timeout=5)
            self.worker.stdin.close()
            self.worker.stdout.close()
            self.worker = None

    def search(self, query, limit=8, paper_id=None, semantic=True):
        if not isinstance(query, str) or not query.strip() or len(query) > 2000:
            raise ValueError("query must contain 1..2000 characters")
        bound(limit, 1, 30, "limit")
        with self.lock:
            self.refresh()
            tokens = terms(query)[:100]
            expression = " OR ".join('"' + t.replace('"', '""') + '"' for t in tokens)
            reading_ids = None
            if paper_id:
                reading_ids = [r["id"] for pid,r in self.current.items()
                               if paper_id in (pid,r["paper_id"],r["metadata"].get("doi"))]
            ranks = {}
            if expression:
                sql = "SELECT key,bm25(cards,0,3,1) AS score FROM cards WHERE cards MATCH ?"
                args = [expression]
                if reading_ids is not None:
                    sql += " AND json_extract(key,'$[0]') IN (SELECT value FROM json_each(?))"
                    args.append(dumps(reading_ids))
                for i, row in enumerate(self.index.execute(sql+" ORDER BY score LIMIT 500", args), 1):
                    ranks[row["key"]] = {"score": 1 / (60+i), "lexical_rank": i}
            warnings = []
            semantic_used = False
            if semantic and (reading_ids is None or reading_ids):
                try:
                    candidates = self._semantic(query) if reading_ids is None else self._semantic(query, reading_ids)
                    for i, hit in enumerate(candidates, 1):
                        key = dumps([hit["reading_id"], hit["card_id"]])
                        r = self.records.get(hit["reading_id"])
                        if key not in self.cards or r is None or hit["knowledge_sha256"] != r["knowledge_sha256"] or hit["cosine"] < .50:
                            continue
                        score = ranks.setdefault(key, {"score": 0})
                        score["score"] += 1.5 / (60+i)
                        score["cosine"] = hit["cosine"]
                    semantic_used = True
                    self.worker_error = None
                except Exception as exc:
                    self.worker_error = str(exc)
                    warnings.append("Semantic search unavailable; keyword results returned: " + str(exc))
            hits = []
            per_paper = Counter()
            for key in sorted(ranks, key=lambda k: (-ranks[k]["score"], k)):
                rid, cid = json.loads(key)
                r, c = self.records[rid], self.cards[key]
                pid = r["canonical_paper_id"]
                if paper_id and paper_id not in {pid, r["paper_id"], r["metadata"].get("doi")}:
                    continue
                if not paper_id and per_paper[pid] >= 2:
                    continue
                per_paper[pid] += 1
                pages = [e["page"] for e in c.get("evidence", []) if type(e.get("page")) is int]
                hits.append({"reading_id": rid, "card_id": cid, "title": c.get("title"),
                             "claim": c.get("claim"), "summary": c.get("review_summary"), "conditions": c.get("conditions"),
                             "origin": c.get("origin"), "human_verified": c.get("human_verified", False),
                             "ranking": ranks[key], "citation": self._citation(r, pages, cid)})
                if len(hits) >= limit:
                    break
            return {"query": query, "results": hits, "returned": len(hits), "limit": limit,
                    "searchable_papers": len(self.card_stamps), "semantic_used": semantic_used,
                    "excluded_readings": self.errors, "warnings": warnings,
                    "next_step": "Read selected cards to verify exact evidence before quoting; a retrieval score is not evidential support."}

    def card(self, reading_id, card_id):
        with self.lock:
            r, root, source, knowledge = self._package(reading_id)
            c = next((c for c in knowledge.get("cards", []) if c["id"] == card_id), None)
            if c is None:
                raise ValueError("CARD_NOT_FOUND: card_id must be paired with its reading_id")
            nodes = {n["node_id"]: n for n in source["nodes"]}
            evidence, pages = [], []
            for e in c.get("evidence", []):
                n = nodes.get(e["node_id"])
                if not n:
                    raise ValueError("EVIDENCE_NODE_MISSING")
                exact = e.get("source_exact_span", e.get("quote"))
                span = e.get("node_char_span")
                if isinstance(span, dict):
                    span = [span["start"], span["end"]]
                text = n.get("content") or ""
                if span:
                    a, b = span
                    if not (type(a) is int and type(b) is int and 0 <= a <= b <= len(text)) or text[a:b] != exact:
                        raise ValueError("EVIDENCE_SPAN_MISMATCH")
                elif exact and exact not in text:
                    raise ValueError("EVIDENCE_QUOTE_MISMATCH")
                locations = n.get("source_locations", [])
                pages.extend(loc["pdf_page"] for loc in locations)
                evidence.append({"node_id": n["node_id"], "quote": exact or text,
                                 "node_char_span": span, "locations": locations,
                                 "section_path": n.get("section_path"), "node_type": n.get("node_type")})
            represented = {e["node_id"] for e in evidence}
            for nid in c.get("evidence_node_ids", []):
                if nid in represented:
                    continue
                if nid not in nodes:
                    raise ValueError("EVIDENCE_NODE_MISSING")
                n = nodes[nid]
                pages.extend(loc["pdf_page"] for loc in n.get("source_locations", []))
                evidence.append({"node_id": nid, "quote": n.get("content"), "locations": n.get("source_locations", [])})
            return {"card": c, "evidence": evidence, "citation": self._citation(r, pages, card_id),
                    "source_limitations": source.get("limitations", []), "verified_file_hashes": True,
                    "page_images": self._images(root, source, pages)}

    def _images(self, root, source, pages):
        result = []
        for p in source.get("pages", []):
            if p["pdf_page"] not in pages or not p.get("image_path"):
                continue
            path = (root / p["image_path"]).resolve()
            if path.is_relative_to(root) and path.is_file():
                result.append({"pdf_page": p["pdf_page"], "image_path": str(path), "extraction_status": p.get("extraction_status")})
        return result

    def overview(self, reading_id, level="L0", offset=0, max_chars=16000):
        if level not in {"L0", "L1", "L2", "L3", "L4"}:
            raise ValueError("level must be L0..L4")
        bound(offset, 0, 10000000, "offset")
        bound(max_chars, 1000, 40000, "max_chars")
        with self.lock:
            r, root, source, knowledge = self._package(reading_id)
            content = json.dumps(knowledge.get("layers", {}).get(level), ensure_ascii=False, indent=2)
            end = min(offset + max_chars, len(content))
            return {"level": level, "content": content[offset:end], "offset": offset,
                    "next_offset": end if end < len(content) else None, "total_characters": len(content),
                    "cards": [{"card_id": c["id"], "title": c.get("title")} for c in knowledge.get("cards", [])],
                    "citation": self._citation(r), "kind": "machine_generated_synthesis"}

    def fulltext(self, reading_id, start_page=1, page_count=3, query=None, offset=0, max_chars=20000):
        bound(start_page, 1, 100000, "start_page")
        bound(page_count, 1, 10, "page_count")
        bound(offset, 0, 10000000, "offset")
        bound(max_chars, 1000, 40000, "max_chars")
        if query is not None and (not isinstance(query, str) or len(query) > 2000):
            raise ValueError("query must be at most 2000 characters")
        with self.lock:
            r, root, source, _ = self._package(reading_id)
            total = source["paper"].get("page_count") or len(source["pages"])
            if start_page > total:
                raise ValueError("PAGE_OUT_OF_RANGE")
            if query:
                tokens = terms(query)
                hits = []
                for n in source["nodes"]:
                    content = n.get("content") or ""
                    score = len(set(tokens) & set(terms(content)))
                    if score and n.get("source_locations"):
                        hits.append({"score": score, "node_id": n["node_id"], "content": content,
                                     "locations": n["source_locations"], "node_type": n.get("node_type"),
                                     "section_path": n.get("section_path")})
                hits.sort(key=lambda x: -x["score"])
                content = json.dumps(hits, ensure_ascii=False, indent=2)
                mode = "source_node_search"
                selected = []
            else:
                import pymupdf
                selected = list(range(start_page, min(start_page + page_count, total + 1)))
                with pymupdf.open(root / "source/original.pdf") as pdf:
                    content = "\n\n".join(f"--- PDF page {p} ---\n" + pdf[p-1].get_text(sort=True) for p in selected)
                mode = "pdf_page_text"
            end = min(offset + max_chars, len(content))
            return {"mode": mode, "content": content[offset:end], "offset": offset,
                    "next_offset": end if end < len(content) else None, "total_characters": len(content),
                    "pdf_pages": selected, "total_pages": total,
                    "next_page": selected[-1]+1 if selected and selected[-1] < total and end == len(content) else None,
                    "citation": self._citation(r, selected), "page_images": self._images(root, source, selected),
                    "limitations": source.get("limitations", []),
                    "reading_note": "PDF page numbers are 1-based, not printed page labels. Inspect page images for figures, equations or sparse extracted text."}

    def citation(self, reading_id, card_id=None):
        with self.lock:
            if card_id:
                result = self.card(reading_id, card_id)["citation"]
            else:
                r, _, _, _ = self._package(reading_id)
                result = self._citation(r)
            def escape(value):
                return str(value).replace("\\", "\\textbackslash{} ").replace("{", "\\{").replace("}", "\\}").replace("&", "\\&").replace("%", "\\%")
            key = "lit" + hashlib.sha256(result["paper_id"].encode()).hexdigest()[:12]
            fields = {"title": result["title"], "author": " and ".join(result["authors"]), "year": result["year"], "journal": result["venue"], "doi": result["doi"]}
            result["bibtex_key"] = key
            result["bibtex"] = "@article{" + key + ",\n" + ",\n".join("  " + k + " = {" + escape(v) + "}" for k, v in fields.items() if v) + "\n}"
            return result

    def close(self):
        self.close_worker()
        self.index.close()
