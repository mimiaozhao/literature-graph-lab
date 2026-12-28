"""Read existing publications and PDF pages through two disposable SQLite indexes."""
from __future__ import annotations

import json
import re
import sqlite3
from collections import defaultdict
from contextlib import closing
from pathlib import Path
from urllib.parse import quote

import pymupdf as fitz

from litreading.rag_engine import search_terms
from review_writing.store import digest


def unique(items):
    return list(dict.fromkeys(items))


def literature_role(metadata):
    from litgraph.books import work_kind
    if work_kind(metadata) in {"book","chapter"}:
        return "book"
    values=[]
    for key in ("type","itemType","work_type","document_type","publication_types","publicationTypes"):
        value=metadata.get(key)
        values.extend(value if isinstance(value,list) else [value])
    kinds={re.sub(r"[\s_-]+","",v.casefold()) for v in values if isinstance(v,str)}
    for role,names in (("review",{"review","reviewarticle","systematicreview","metaanalysis","综述"}),
                       ("book",{"book","bookchapter","booksection","monograph","专著","书籍"}),
                       ("research",{"originalresearch","researcharticle","originalarticle","原始研究"}),
                       ("article",{"article","journalarticle","conferencearticle","proceedingsarticle"})):
        if kinds & names:return role
    return "unknown"


def source_url(record):
    if record.get("file_id"):
        return "/api/v1/files/" + quote(record["file_id"], safe="") + "#page=" + str(record["page"])
    return "/api/v1/readings/" + quote(record["reading_id"], safe="") + "/assets/source/original.pdf#page=" + str(record["page"])


def frozen_sources(lab):
    """Freeze identities only. Selection verifies the corresponding source bytes."""
    with lab.store.tx() as db:
        db.execute("BEGIN")
        aliases = dict(db.execute("SELECT alias,paper_id FROM aliases"))
        def canonical(key):
            visited = set()
            while key in aliases and key not in visited:
                visited.add(key)
                key = aliases[key]
            return key
        readings = {}
        sql = """SELECT id,json_extract(data,'$.paper_id'),json_extract(data,'$.pdf_sha256'),
                 json_extract(data,'$.knowledge_sha256'),json_extract(data,'$.source_map_sha256')
                 FROM records WHERE kind='readings' AND json_extract(data,'$.status')='ready'
                 AND json_extract(data,'$.validation.ok')=1
                 ORDER BY json_extract(data,'$.created_at') DESC,json_extract(data,'$.updated_at') DESC,id DESC"""
        for rid, pid, pdf, knowledge, source in db.execute(sql):
            pid = canonical(pid)
            if pid not in readings:
                readings[pid] = dict(reading_id=rid, pdf_sha256=pdf, knowledge_sha256=knowledge, source_map_sha256=source)
        files = defaultdict(list)
        for row in db.execute("SELECT data FROM records WHERE kind='files' ORDER BY rowid DESC"):
            file = json.loads(row[0])
            pid = canonical(file.get("paper_id"))
            if pid not in readings and file.get("path") and file.get("sha256"):
                files[pid].append(file)
        primaries = {canonical(row["paper_id"]): row for row in
                     (json.loads(v[0]) for v in db.execute("SELECT data FROM records WHERE kind='primary_pdfs'"))}
    pdfs = {}
    for pid, candidates in files.items():
        file = lab._primary_from_records(pid, candidates, primaries.get(pid))
        if file:
            pdfs[pid] = {"file_id": file["id"], "sha256": file["sha256"]}
    return {"readings": readings, "pdfs": pdfs}


def file_version(lab, file_id, expected_hash=None):
    file = lab.store.get("files", file_id)
    path = lab.verified_file_path(file, force_hash=True)
    if not path or (expected_hash and expected_hash != file.get("sha256")):
        raise ValueError("PDF_VERSION_CHANGED: " + file_id)
    return file, Path(path)


def _linked_ids(value):
    cards, nodes = [], []
    if isinstance(value, dict):
        for key, child in value.items():
            if key in {"card_id", "card_ids"}:
                cards.extend(child if isinstance(child, list) else [child])
            elif key in {"node_id", "node_ids", "source_node_ids", "evidence_node_ids", "figure_ids", "formula_ids", "table_ids"}:
                nodes.extend(child if isinstance(child, list) else [child])
            elif isinstance(child, (dict, list)):
                c, n = _linked_ids(child)
                cards.extend(c)
                nodes.extend(n)
    elif isinstance(value, list):
        for child in value:
            c, n = _linked_ids(child)
            cards.extend(c)
            nodes.extend(n)
    return unique(str(i) for i in cards if i), unique(str(i) for i in nodes if i)


def layer_items(levels):
    paths = {"L1": "groups", "L2": "modules", "L3": "entries"}
    for level in ("L0", "L1", "L2", "L3", "L4"):
        data = levels.get(level) or {}
        if level == "L0":
            entries, prefix = [data], level
        elif level in paths:
            entries, prefix = data.get(paths[level], []), level + "." + paths[level]
        else:
            entries = (data.get("full_review") or {}).get("sections", [])
            prefix = "L4.full_review.sections"
        for index, entry in enumerate(entries):
            if not isinstance(entry, dict):
                continue
            cards, nodes = _linked_ids(entry)
            prose = entry.get("summary") or entry.get("description") or entry.get("text") or entry.get("overview") or ""
            if prose and (cards or nodes):
                yield dict(level=level, path=prefix if level == "L0" else f"{prefix}[{index}]",
                           title=entry.get("title") or entry.get("heading") or level,
                           text=prose, card_ids=cards, node_ids=nodes)


class EvidenceSources:
    def __init__(self, service):
        self.service = service
        self.lab = service.lab
        self.path = Path(service.root) / ".state/reader/index/corpus.sqlite3"

    def db(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE IF NOT EXISTS trace_layers (version TEXT PRIMARY KEY, items TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS trace_pdf_versions (file_id TEXT PRIMARY KEY, sha TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS trace_pdf_coverage (file_id TEXT PRIMARY KEY, empty_pages TEXT NOT NULL);
            CREATE VIRTUAL TABLE IF NOT EXISTS trace_pdf_pages USING fts5(
                file_id UNINDEXED,page UNINDEXED,terms, tokenize='porter unicode61');
        """)
        return db

    def layers(self, row, evidence):
        rid = row["reading_id"]
        binding = row.get("reading_binding") or {}
        version = digest([rid, binding.get("knowledge_sha256"), binding.get("source_map_sha256")])
        with closing(self.db()) as db:
            stored = db.execute("SELECT items FROM trace_layers WHERE version=?", (version,)).fetchone()
            if stored:
                items = json.loads(stored[0])
            else:
                actual = self.lab.reading.layers(rid)
                if any(binding.get(key) and actual.get(key) != binding[key] for key in ("knowledge_sha256","source_map_sha256")):
                    raise ValueError("READING_VERSION_CHANGED: " + rid)
                items = list(layer_items(actual.get("levels", {})))
                with db:
                    db.execute("INSERT OR REPLACE INTO trace_layers VALUES(?,?)", (version,json.dumps(items,ensure_ascii=False)))
        cards = {e.get("card_id") for e in evidence if e.get("card_id")}
        nodes = {e["node_id"] for e in evidence}
        return [i for i in items if cards.intersection(i["card_ids"]) or nodes.intersection(i["node_ids"])]

    def published(self, match, snapshot, question=""):
        from .section_evidence import SectionEvidence
        expected = snapshot["readings"].get(match["paper_id"])
        binding = match.get("reading_binding") or {}
        if not expected or any(expected[k] != binding.get(k) for k in expected):
            return None
        anchored = any(hit.get("card_id") or hit.get("node_id") or hit.get("locations") for hit in match.get("matches", []))
        if not anchored:
            return None
        packet = SectionEvidence(self.service).get({**match,"with_layers":True,"evidence_question":question})
        if any(packet["snapshot"].get(k) != v for k, v in expected.items()):
            raise ValueError("READING_VERSION_CHANGED: " + match["reading_id"])
        records = list(packet["records"])
        gaps=list(packet["gaps"])
        if any(set(hit.get("node_types",[])) & {"figure","table","formula","equation","image"} for hit in match.get("matches",[])):
            gaps.append("本次使用原页文本；仅由图形、示意线条或公式排版表达的细节待核对原页。")
        layers = packet["layers"] if "layers" in packet else self.layers(match, records)
        # L0 may cite every card. Follow only explicit links in a focused entry.
        tokens = set(search_terms(question))
        focused = sorted((i for i in layers if i["level"] in {"L2","L3"}),
                         key=lambda i:-len(tokens.intersection(search_terms(str(i["title"])+" "+str(i["text"])))))
        known = {r["node_id"] for r in records}
        nodes = unique(n for item in focused[:2] for n in item["node_ids"] if n not in known)[:4]
        if nodes:
            gateway = self.lab.review.gateway
            result = gateway.collect({"readings":[packet["snapshot"]]},[{"reading_id":match["reading_id"],"node_ids":nodes}])
            records.extend(r for r in result["records"] if r["source_type"]!="reference" and len(r["source_exact_span"])<=10000)
        return {"paper_id": match["paper_id"], "reading_id": match["reading_id"], "paper": match.get("paper", {}),
                "records": records, "layers": layers, "cards": packet["cards"], "gaps": gaps}

    def prepare_pages(self, pid, frozen):
        fid, sha = frozen["file_id"], frozen["sha256"]
        index_stamp = digest(["native-page-text-v3",sha])
        with closing(self.db()) as db:
            if db.execute("SELECT 1 FROM trace_pdf_versions WHERE file_id=? AND sha=?", (fid,index_stamp)).fetchone():
                cached=db.execute("SELECT empty_pages FROM trace_pdf_coverage WHERE file_id=?",(fid,)).fetchone()
                if cached:return json.loads(cached[0])
            file, path = file_version(self.lab, fid, sha)
            try:
                cached = self.lab.store.get("texts", file["paper_id"])
            except KeyError:
                cached = {}
            if cached.get("sha256") == sha and cached.get("file_id") == fid:
                pages = [(int(p["page"]), p["text"]) for p in cached["pages"]]
            else:
                with fitz.open(path) as document:
                    pages = [(i+1, page.get_text()) for i,page in enumerate(document)]
            tokens=[]
            in_references=False
            for page,text in pages:
                if in_references and not re.search(r"(?im)^\s*(?:appendix\b|附录)",text):continue
                in_references=False
                heading=re.search(r"(?im)^\s*(?:\d+\.?\s+)?(?:references|bibliography|参考文献)\s*$",text)
                if heading:
                    text=text[:heading.start()]
                    in_references=True
                if text.strip():
                    tokens.append((fid,page," ".join(search_terms(text))))
            with db:
                db.execute("DELETE FROM trace_pdf_pages WHERE file_id=?", (fid,))
                db.executemany("INSERT INTO trace_pdf_pages VALUES(?,?,?)", tokens)
                db.execute("INSERT OR REPLACE INTO trace_pdf_versions VALUES(?,?)", (fid,index_stamp))
                empty_pages=[page for page,text in pages if not text.strip()]
                db.execute("INSERT OR REPLACE INTO trace_pdf_coverage VALUES(?,?)",(fid,json.dumps(empty_pages)))
            return empty_pages

    def raw_candidates(self, query, frozen, limit, warnings=None):
        if not frozen["pdfs"]:
            return []
        ids={}
        for pid, version in frozen["pdfs"].items():
            try:
                empty_pages=self.prepare_pages(pid, version)
            except (OSError,KeyError,ValueError) as exc:
                if warnings is None:raise
                warnings.append(f"{pid} 的原件不可用，未纳入本轮证据：{exc}")
                continue
            ids[version["file_id"]]=pid
            if empty_pages and warnings is not None:
                message=f"{pid} 的 {len(empty_pages)} 页没有文本层，需在原页核对；页码 "+", ".join(map(str,empty_pages[:12]))
                if message not in warnings:warnings.append(message)
        keys = unique(search_terms(query))[:64]
        if not keys or not ids:
            return []
        expr = " OR ".join('"' + k.replace('"','""') + '"' for k in keys)
        by_file = {}
        with closing(self.db()) as db:
            for row in db.execute("SELECT file_id,page FROM trace_pdf_pages WHERE trace_pdf_pages MATCH ? ORDER BY rank", (expr,)):
                fid = row["file_id"]
                if fid in ids and (fid in by_file or len(by_file) < limit):
                    pages = by_file.setdefault(fid, [])
                    if len(pages) < 4:
                        pages.append(int(row["page"]))
        return [(ids[fid], pages) for fid,pages in by_file.items()]

    def raw_packet(self, pid, frozen, pages, query):
        file, path = file_version(self.lab, frozen["file_id"], frozen["sha256"])
        q = set(search_terms(query))
        ranked = []
        with fitz.open(path) as doc:
            for n in unique(pages):
                if not 1 <= n <= len(doc):
                    continue
                page = doc[n-1]
                blocks = page.get_text("blocks", sort=True)
                # Bibliography entries only describe publications. They cannot substantiate a finding.
                reference_start = next((b[1] for b in blocks if b[6]==0 and re.match(
                    r"\s*(?:\d+\.?\s+)?(?:references|bibliography|参考文献)[ \t]*[:：]?[ \t]*(?:\n|$)",b[4],re.I)), float("inf"))
                for block in blocks:
                    content = block[4]
                    if block[1]>=reference_start or block[6] != 0 or len(content.strip()) < 24:
                        continue
                    if re.match(r"^\s*(?:\[\d+\]|\d+[.)])\s+", content) and re.search(r"doi|10\.\d{4,9}/|(?:19|20)\d\d",content,re.I):
                        continue
                    for start in range(0,len(content),10000):
                        excerpt=content[start:start+10000]
                        score = len(q.intersection(search_terms(excerpt)))
                        if not score:continue
                        rec = dict(source_kind="pdf", paper_id=pid, file_id=file["id"], pdf_sha256=file["sha256"],
                                   page=n,bbox=list(block[:4]),block=int(block[5]),node_char_span=[start,start+len(excerpt)],
                                   source_exact_span=excerpt, source_type="full_text", conditions=[])
                        rec["id"] = "pdf_evidence_" + digest(rec)[:24]
                        ranked.append((score,rec))
        ranked.sort(key=lambda item: -item[0])
        return {"paper_id":pid,"paper":self.lab.paper(pid),"file_id":file["id"],"cards":[],"layers":[],
                "records":[r for _,r in ranked[:5]],"gaps":[] if ranked else ["候选页缺少可定位的正文，图表或扫描页需核对原页。"]}

    def verify(self, records):
        by_file, by_reading = defaultdict(list), defaultdict(list)
        for r in records:
            if r.get("source_kind") == "pdf":
                by_file[r["file_id"]].append(r)
            else:
                by_reading[r["reading_id"]].append(r)
        for fid, rows in by_file.items():
            file, path = file_version(self.lab, fid, rows[0]["pdf_sha256"])
            with fitz.open(path) as doc:
                for r in rows:
                    if file["sha256"] != r["pdf_sha256"] or self.lab.store.canonical(file["paper_id"]) != self.lab.store.canonical(r["paper_id"]):
                        raise ValueError("PDF_SOURCE_IDENTITY_CHANGED")
                    if type(r.get("page")) is not int or not 1<=r["page"]<=len(doc):
                        raise ValueError("PDF_SOURCE_PAGE_CHANGED: "+r["id"])
                    span=r.get("node_char_span")
                    if not isinstance(span,list) or len(span)!=2 or any(type(v) is not int for v in span):
                        raise ValueError("PDF_SOURCE_ANCHOR_CHANGED: "+r["id"])
                    start,end=span
                    page = doc[r["page"]-1]
                    if not any(b[5] == r["block"] and list(b[:4]) == r["bbox"] and 0<=start<end<=len(b[4])
                               and b[4][start:end] == r["source_exact_span"]
                               for b in page.get_text("blocks",sort=True)):
                        raise ValueError("PDF_SOURCE_ANCHOR_CHANGED: "+r["id"])
        for rid,rows in by_reading.items():
            gateway = self.lab.review.gateway
            corpus = gateway.snapshot([rid])
            for r in rows:
                if any(r[k] != corpus["readings"][0][k] for k in ("pdf_sha256","knowledge_sha256","source_map_sha256")):
                    raise ValueError("READING_VERSION_CHANGED: " + rid)
            gateway.verify_local_sources(corpus,rows,[{"evidence_ids":[r["id"] for r in rows]}])
