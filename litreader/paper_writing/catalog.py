"""Read-only snapshot of the library. Work on exact, verified local originals."""
from __future__ import annotations

from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import dataclass
import hashlib
import json
import math
from pathlib import Path
import sqlite3

from litgraph.jobs import SUCCESS
from litreader.citation_map import JOURNALS, citation_count, factor_key
from . import digest, file_hash, local_path, valid_hash


@dataclass(frozen=True)
class Source:
    pid: str
    version: str
    pdf: Path
    meta: dict
    reading: str = ""
    mapping: Path | None = None
    mapping_sha: str = ""
    bonus: float = 0

    def stamp(self):
        files = [self.pdf] + ([self.mapping] if self.mapping else [])
        return digest([self.pid, self.version, self.reading, self.mapping_sha, self.bonus,
                       self.meta, [(f.stat().st_size, f.stat().st_mtime_ns, f.stat().st_ctime_ns)
                                   for f in files]])

    def open_nodes(self):
        if file_hash(self.pdf) != self.version:
            raise ValueError("pdf_hash_changed")
        if self.mapping:
            data = self.mapping.read_bytes()
            if hashlib.sha256(data).hexdigest() != self.mapping_sha:
                raise ValueError("source_map_hash_changed")
            raw = json.loads(data)
            if raw["paper"].get("sha256") != self.version:
                raise ValueError("source_map_wrong_pdf")
            return raw["nodes"], int(raw["paper"].get("page_count") or len(raw.get("pages", [])))
        # No published reading package. Extract the primary PDF without changing
        # the reader's task queue, files, publication flags, or reading cache.
        import pymupdf
        nodes = []
        with pymupdf.open(self.pdf) as doc:
            if doc.needs_pass:
                raise ValueError("encrypted_pdf")
            for page in doc:
                for b in page.get_text("blocks", sort=False):
                    if b[6] or not b[4].strip():
                        continue
                    n = page.number + 1
                    nodes.append({"node_id": f"p{n}b{b[5]}", "node_type": "paragraph",
                                  "order": len(nodes), "content": b[4],
                                  "source_locations": [{"pdf_page": n, "bbox": list(b[:4])}]})
            return nodes, len(doc)


def _number(x, default=0):
    return float(x) if isinstance(x, (int, float)) and math.isfinite(x) else default


def _metadata(pid, paper, factors, preferred):
    title = str(paper.get("title") or "")[:600].strip()
    doi = str(paper.get("doi") or "").strip().casefold()
    venue = str(paper.get("venue") or paper.get("journal") or "")[:300]
    count, _, _ = citation_count(paper)
    journal = factors.get(factor_key(paper.get("issn"), "")) or factors.get(factor_key("", venue))
    jif = _number(journal.get("value")) if journal else None
    liked = pid.casefold() in preferred or (bool(doi) and doi in preferred)
    # Only a small, bounded tie-break. Missing fields are neutral.
    bonus = .02 * min(math.log1p(count or 0) / math.log(301), 1)
    bonus += .02 * min(max(jif or 0, 0) / 15, 1) + .04 * liked
    return {"title": title, "doi": doi, "venue": venue, "type": str(paper.get("type") or ""),
            "preferred": liked, "citations": count, "journal_factor": jif}, round(bonus, 5)


def snapshot(root: Path, config: dict):
    """Resolve aliases, then prefer the latest published reading per paper.

    No new files are fetched. An explicit primary PDF can override an older
    reading only if verified by the library. Hashes are checked at extraction.
    """
    root = root.resolve()
    uri = (root / ".state/literature.sqlite3").as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=15)) as db:
        db.execute("BEGIN")
        aliases = dict(db.execute("SELECT alias, paper_id FROM aliases"))

        def identity(pid):
            seen = set()
            while pid in aliases and pid not in seen:
                seen.add(pid)
                pid = aliases[pid]
            return pid

        def records(kind, fields):
            columns = ",".join(f"json_extract(data,'$.{k}')" for k in fields)
            for row in db.execute(f"SELECT {columns} FROM records WHERE kind=? ORDER BY rowid DESC", (kind,)):
                yield dict(zip(fields, row))

        primaries = {identity(r["paper_id"]): r["file_id"]
                     for r in records("primary_pdfs", ("paper_id", "file_id"))}
        reads, files = defaultdict(list), defaultdict(list)
        for r in records("readings", ("id", "paper_id", "package_path", "pdf_sha256",
                                      "source_map_sha256", "status", "validation.ok", "created_at", "updated_at")):
            if r["status"] == "ready" and r["validation.ok"] == 1:
                reads[identity(r["paper_id"])].append(r)
        for f in records("files", ("id", "paper_id", "path", "sha256", "identity_status", "status", "primary_eligible")):
            if f["status"] in SUCCESS and f["identity_status"] == "verified" and f["path"]:
                pid = identity(f["paper_id"])
                if f["primary_eligible"] != 0 or primaries.get(pid) == f["id"]:
                    files[pid].append(f)
        factors = {}
        for row in records(JOURNALS, ("rows",)):
            for info in json.loads(row["rows"] or "[]"):
                for name in (factor_key(info.get("issn"), ""), factor_key(None, info.get("journal"))):
                    if name and (name not in factors or info["year"] > factors[name]["year"]):
                        factors[name] = info
        papers = {k: json.loads(v) for k, v in db.execute("SELECT id, data FROM papers")}
    preferred = set(map(str.casefold, config["preferred_papers"]))
    blocked = set(map(str.casefold, config["blocked_papers"]))
    issued, skipped = {}, {}
    identifiers = {identity(p) for p in papers} | set(files) | set(reads)
    for pid in sorted(identifiers - {None}):
        paper = papers.get(pid, {})
        if pid.casefold() in blocked or str(paper.get("doi") or "").casefold() in blocked:
            skipped[pid] = "blocked_by_owner"
            continue
        if pid not in reads and pid not in files:
            skipped[pid] = "no_verified_fulltext"
            continue
        meta, bonus = _metadata(pid, paper, factors, preferred)
        sources = []
        for r in sorted(reads.get(pid, []), key=lambda x: (x["created_at"] or "", x["updated_at"] or ""), reverse=True):
            if not (r["package_path"] and valid_hash(r["source_map_sha256"]) and valid_hash(r["pdf_sha256"])):
                continue
            try:
                base = local_path(root / "readings", r["package_path"])
                mapping = local_path(base, base / "source_map.json")
                pdf = local_path(base, base / "source/original.pdf")
                if pdf.is_file() and mapping.is_file():
                    sources.append(Source(pid, r["pdf_sha256"], pdf, meta, r["id"], mapping,
                                          r["source_map_sha256"], bonus))
                    break
            except (OSError, ValueError):
                continue
        for f in files.get(pid, []):
            selected = f["id"] == primaries.get(pid)
            if (sources and not selected) or not valid_hash(f["sha256"]):
                continue
            try:
                pdf = local_path(root / "downloads", f["path"])
                if pdf.is_file() and (not sources or f["sha256"] != sources[0].version):
                    sources.insert(0, Source(pid, f["sha256"], pdf, meta, bonus=bonus))
            except (OSError, ValueError):
                continue
        if sources:
            issued[pid] = sources[0]
        else:
            skipped[pid] = "missing_or_outside_library"
    # Repeated versions of one PDF must not amplify its stylistic influence.
    seen = set()
    result = {}
    for s in sorted(issued.values(), key=lambda x: (not x.meta["preferred"], not bool(x.reading), x.pid)):
        if s.version in seen:
            skipped[s.pid] = "same_pdf"
            continue
        seen.add(s.version)
        result[s.pid] = s
    return result, {"catalogue": len(papers), "unique_papers": len(identifiers), "sources": len(result),
                    "reading_packages": sum(bool(s.reading) for s in result.values()),
                    "verified_pdfs": sum(not s.reading for s in result.values()),
                    "excluded": dict(Counter(skipped.values())), "excluded_ids": skipped}
