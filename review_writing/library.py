"""Writing-to-reading gateway. All package access goes through the reading service."""
from __future__ import annotations

import copy
import hashlib
import json

from .schemas import CorpusSnapshot, EvidenceRecord, ReadingSnapshot, SCHEMA_VERSION


_VERSION_FIELDS = ("reading_paper_id", "pdf_sha256", "source_version_id", "source_map_sha256",
                   "knowledge_sha256", "processing_version")
_EVIDENCE_FIELDS = ("reading_id", "paper_id", "reading_paper_id", "pdf_sha256", "source_version_id",
                    "source_map_sha256", "knowledge_sha256")
_ORIGINS = {"author_report", "author_hypothesis", "system_synthesis", "system_inference"}


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def _conditions(value):
    if isinstance(value, dict):
        return [str(key) + ": " + (item if isinstance(item, str) else json.dumps(item, ensure_ascii=False, sort_keys=True))
                for key, item in value.items()]
    if isinstance(value, list):
        return [item if isinstance(item, str) else json.dumps(item, ensure_ascii=False, sort_keys=True)
                for item in value if item not in (None, "")]
    return [value] if isinstance(value, str) and value else []


def _source_record(frozen,node_id,span,quote,page,bbox,fingerprint,source_type,card=None):
    card=card or {}
    value={key:frozen[key] for key in _EVIDENCE_FIELDS}
    value.update(node_id=node_id,card_id=card.get('id'),node_char_span=span,source_exact_span=quote,page=page,bbox=bbox,
                 index_fingerprint=fingerprint,source_type=source_type,
                 origin=card.get('origin') if card.get('origin') in _ORIGINS else None,conditions=_conditions(card.get('conditions')))
    value['id']='evidence_'+_digest(value)[:24]
    return EvidenceRecord.model_validate(value).model_dump()


class LibraryGateway:
    """Freeze explicit reading versions and collect local, traceable source excerpts.

    Retrieval scores remain per-paper candidate rankings. This gateway neither
    synthesizes conclusions nor marks scientific claims as confirmed.
    """

    def __init__(self, lab):
        self.lab = lab

    def _canonical(self, paper_id):
        return self.lab.canonical_paper_id(paper_id)

    def snapshot(self, reading_ids, graph_id=None, allow_multiple_versions=False):
        if (not isinstance(reading_ids, list) or not reading_ids
                or any(not isinstance(rid, str) or not rid.strip() for rid in reading_ids)):
            raise ValueError("reading_ids must explicitly select at least one reading version")
        if len(set(reading_ids)) != len(reading_ids):
            raise ValueError("reading_ids must not contain duplicates")
        if type(allow_multiple_versions) is not bool:
            raise ValueError("allow_multiple_versions must be boolean")
        allowed = None if graph_id is None else {r["id"] for r in self.lab.reading.list(graph_id=graph_id)}
        rows, seen = [], set()
        for rid in reading_ids:
            if rid.startswith("pdf:"):
                from .pdf_sources import snapshot_pdf
                row = snapshot_pdf(self.lab, rid)
                if graph_id is not None and row["paper_id"] not in self.lab.store.node_ids(graph_id):
                    raise ValueError(f"PDF {rid} is outside the selected graph")
                if row["paper_id"] in seen and not allow_multiple_versions:
                    raise ValueError("Multiple versions of one paper require explicit opt-in")
                seen.add(row["paper_id"])
                rows.append(row)
                continue
            if allowed is not None and rid not in allowed:
                raise ValueError(f"Reading {rid} is outside the selected graph")
            reading = self.lab.reading.get(rid)
            if reading.get("status") != "ready":
                raise ValueError(f"Reading {rid} is not ready")
            # Cards also checks the source hash, publication state and index freshness.
            payload = self.lab.reading.cards(rid, limit=1)
            paper_id = payload["canonical_paper_id"]
            canonical = self._canonical(paper_id)
            if canonical in seen and not allow_multiple_versions:
                raise ValueError("Multiple reading versions for one paper require explicit opt-in")
            seen.add(canonical)
            metadata = {**self.lab.paper(canonical), **payload.get("paper", {}), **payload.get("metadata", {})}
            authors = metadata.get("authors") or []
            if not isinstance(authors, list):
                authors = []
            authors = [a if isinstance(a, str) else a.get("name", a.get("display_name", ""))
                       for a in authors if isinstance(a, (str, dict))]
            year = metadata.get("year")
            if isinstance(year, str) and year.isdigit():
                year = int(year)
            row = {"reading_id": rid, "paper_id": paper_id,
                   **{key: payload[key] for key in _VERSION_FIELDS},
                   "index_fingerprint": payload["fingerprint"], "metadata": metadata,
                   "title": metadata.get("title") or "", "authors": [a for a in authors if a],
                   "year": year if type(year) is int else None, "doi": metadata.get("doi") or None}
            rows.append(ReadingSnapshot.model_validate(row).model_dump())
        return CorpusSnapshot(schema_version=SCHEMA_VERSION, readings=rows).model_dump()

    def _check(self, frozen, payload):
        if payload.get("reading_id") != frozen["reading_id"]:
            raise ValueError("READING_VERSION_CHANGED: response belongs to a different reading")
        for key in _VERSION_FIELDS:
            if payload.get(key) != frozen.get(key):
                raise ValueError(f"READING_VERSION_CHANGED: {key} differs from the frozen corpus")
        if self._canonical(payload.get("canonical_paper_id")) != self._canonical(frozen["paper_id"]):
            raise ValueError("READING_VERSION_CHANGED: paper identity differs from the frozen corpus")
        if not payload.get("fingerprint"):
            raise ValueError("INDEX_VERSION_MISSING: reading response has no index fingerprint")

    def collect_local_context(self,snapshot,reading_id,packet):
        """Trace checked local source nodes without querying or rebuilding an index."""
        frozen=next((r for r in snapshot['readings'] if r['reading_id']==reading_id),None)
        if frozen is None:raise ValueError('READING_UNKNOWN')
        reading=packet['reading'];fingerprint='local-source:'+reading['source_map_sha256']
        self._check(frozen,{'reading_id':reading['id'],'canonical_paper_id':self._canonical(reading['paper_id']),
                            'fingerprint':fingerprint,**{key:reading[key] for key in _VERSION_FIELDS}})
        rows=[];gaps=[]
        for node in packet['nodes']:
            text=node.get('content','');locations=node.get('source_locations',[])
            if not text.strip() or not locations:continue
            if node['node_id'] not in packet['node_ids']:raise ValueError('LOCAL_CONTEXT_NODE_SCOPE')
            source_type='reference' if node.get('node_type')=='reference' else 'abstract' if any(str(v).casefold() in {'abstract','摘要'} for v in node.get('section_path',[])) else 'full_text'
            if source_type=='reference':continue
            location=locations[0]
            rows.append(_source_record(frozen,node['node_id'],[0,len(text)],text,location['pdf_page'],location['bbox'],fingerprint,source_type))
        return {'records':rows,'gaps':gaps,'queries':[{'reading_id':reading_id,'operation':'local_source_context','source_policy':'local_only'}]}

    def verify_local_sources(self,corpus,evidence,sentences):
        """Final export check of current local bytes and exact original anchors."""
        used={eid for sentence in sentences for eid in sentence['evidence_ids']}
        groups={};snapshots={r['reading_id']:r for r in corpus['readings']}
        for record in evidence:
            if record['id'] in used:groups.setdefault(record['reading_id'],[]).append(record)
        if {r['id'] for rows in groups.values() for r in rows}!=used:
            raise ValueError('EXPORT_SOURCE_RECORD_MISSING')
        verified=[]
        for rid,records in groups.items():
            if snapshots[rid].get("source_kind") == "pdf":
                from .pdf_sources import verify_pdf
                verify_pdf(self.lab, snapshots[rid], records)
                verified.append({"source_kind":"pdf","file_id":snapshots[rid]["file_id"],
                                 "pdf_sha256":snapshots[rid]["pdf_sha256"],"anchors":len(records)})
                continue
            packet=self.lab.reading.source_context(rid,list(dict.fromkeys(e['node_id'] for e in records)),adjacent_pages=0)
            reading=packet['reading'];frozen=snapshots[rid]
            if self._canonical(reading['paper_id'])!=self._canonical(frozen['paper_id']):
                raise ValueError('EXPORT_SOURCE_IDENTITY_CHANGED: '+rid)
            for key in _VERSION_FIELDS:
                if reading.get(key)!=frozen.get(key):raise ValueError('EXPORT_SOURCE_VERSION_CHANGED: '+rid)
            nodes={n['node_id']:n for n in packet['nodes']}
            for record in records:
                node=nodes.get(record['node_id']);start,end=record['node_char_span']
                if node is None or node['content'][start:end]!=record['source_exact_span']:
                    raise ValueError('EXPORT_ORIGINAL_ANCHOR_MISMATCH: '+record['id'])
                if record['page'] not in {x['pdf_page'] for x in node.get('source_locations',[])}:
                    raise ValueError('EXPORT_SOURCE_PAGE_MISMATCH: '+record['id'])
            verified.append({'reading_id':rid,'pdf_sha256':reading['pdf_sha256'],'source_map_sha256':reading['source_map_sha256'],
                             'knowledge_sha256':reading['knowledge_sha256'],'anchors':len(records)})
        return {'source_policy':'local_only','verified':True,'readings':verified,'anchor_count':len(used)}

    def collect(self, snapshot, requests, *, on_progress=None):
        corpus = CorpusSnapshot.model_validate(snapshot).model_dump()
        by_id = {row["reading_id"]: row for row in corpus["readings"]}
        if len(by_id) != len(corpus["readings"]):
            raise ValueError("Frozen corpus contains duplicate reading versions")
        if not isinstance(requests, list):
            raise ValueError("Evidence requests must be a list")
        # Validate all requests first: an out-of-corpus target never causes any read.
        for request in requests:
            if not isinstance(request, dict) or set(request) - {"reading_id", "question", "card_ids", "node_ids", "top_k", "saved_cards"}:
                raise ValueError("Invalid evidence request fields")
            if type(request.get("saved_cards", False)) is not bool:
                raise ValueError("saved_cards must be boolean")
            if not isinstance(request.get("reading_id"), str) or request["reading_id"] not in by_id:
                raise ValueError("Evidence requests must stay inside the frozen corpus")
            question = request.get("question")
            if question is not None and (not isinstance(question, str) or not question.strip() or len(question) > 20000):
                raise ValueError("question must be nonempty text")
            for key in ("card_ids", "node_ids"):
                ids = request.get(key, [])
                if not isinstance(ids, list) or len(ids) > 200 or any(not isinstance(v, str) or not v.strip() for v in ids):
                    raise ValueError(f"{key} must contain at most 200 nonempty identifiers")
            top_k = request.get("top_k", 5)
            if type(top_k) is not int or not 1 <= top_k <= 50:
                raise ValueError("top_k must be an integer in 1..50")
            if not question and not request.get("card_ids") and not request.get("node_ids") and not request.get("saved_cards"):
                raise ValueError("An evidence request needs question, card_ids or node_ids")
        records, queries, gaps = {}, [], []
        trace_cache, trace_errors = {}, {}

        def gap(request, reason, kind="missing_evidence"):
            gaps.append({"reading_id": request["reading_id"], "question": request.get("question"),
                         "reason": str(reason), "kind": kind})

        def trace(frozen, identifier):
            key = (frozen["reading_id"], identifier)
            if key in trace_errors:
                raise ValueError(trace_errors[key])
            if key not in trace_cache:
                trace_cache[key] = self.lab.reading.trace(frozen["reading_id"], identifier)
            result = trace_cache[key]
            self._check(frozen, result)
            return result

        def cache_traces(frozen, result):
            self._check(frozen, result)
            for key, value in result["traces"].items():
                self._check(frozen, value)
                trace_cache[(frozen["reading_id"], key)] = value
            trace_errors.update({(frozen["reading_id"], key): value for key, value in result.get("errors", {}).items()})

        def prefetch(frozen, identifiers):
            bulk = getattr(self.lab.reading, "trace_many", None)
            if not callable(bulk):
                return
            identifiers = [key for key in dict.fromkeys(identifiers) if (frozen["reading_id"], key) not in trace_cache]
            for offset in range(0, len(identifiers), 200):
                result = bulk(frozen["reading_id"], identifiers[offset:offset + 200])
                cache_traces(frozen, result)

        def add_trace(request, frozen, identifier, kind=None):
            result = trace(frozen, identifier)
            if kind == "card" and (result.get("type") != "card" or result.get("card", {}).get("id") != identifier):
                raise ValueError(f"CARD_NOT_FOUND: {identifier} did not resolve to the requested card")
            if kind == "node" and (result.get("type") != "source_node" or result.get("node", {}).get("node_id") != identifier):
                raise ValueError(f"NODE_NOT_FOUND: {identifier} did not resolve to the requested node")
            card = result.get("card", {})
            evidence = result.get("evidence", [])
            if not evidence:
                gap(request, f"No source excerpt for {identifier}")
            for item in evidence:
                node_id = item.get("node_id")
                node_result = result if result.get("type") == "source_node" and result["node"]["node_id"] == node_id else trace(frozen, node_id)
                node = node_result.get("node")
                if not node or node.get("node_id") != node_id:
                    raise ValueError("SOURCE_NODE_MISSING: trace did not return the original source node")
                raw = node.get("content", "")
                start, end = item.get("char_start"), item.get("char_end")
                quote = item.get("source_exact_span", item.get("quote"))
                if type(start) is not int or type(end) is not int or not 0 <= start < end <= len(raw) or raw[start:end] != quote:
                    gap(request, f"INVALID_SOURCE_SPAN: {node_id} has no matching nonempty raw-text span", "invalid_evidence")
                    continue
                source_type = "reference" if node.get("node_type") == "reference" else "abstract" if any(
                    str(v).casefold() in {"abstract", "摘要"} for v in node.get("section_path", [])) else "full_text"
                normalized=_source_record(frozen,node_id,[start,end],quote,item.get('page'),item.get('bbox'),result['fingerprint'],source_type,card)
                records[normalized["id"]] = normalized
                # A legacy card may anchor only a word inside a real paragraph.
                # Keep that immutable narrow record, and additionally collect the
                # complete verified source node through the same trace checks.
                # Do not replace its ID/span or count the card's prose as evidence.
                if (result.get('type')=='card' and source_type!='reference'
                        and len(quote.strip())<80 and len(raw)>120):
                    add_trace(request,frozen,node_id,'node')

        for number, request in enumerate(requests, 1):
            frozen = by_id[request["reading_id"]]
            before = set(records)
            try:
                if frozen.get("source_kind") == "pdf":
                    from .pdf_sources import collect_pdf
                    items = collect_pdf(self.lab, frozen, request)
                    records.update({r["id"]:r for r in items})
                    queries.append({"reading_id":frozen["reading_id"],"mode":"selected_hits","source_kind":"pdf"})
                    if not items:
                        gap(request,"所选 PDF 缺少可核对的正文")
                    continue
                card_ids = list(request.get("card_ids", []))
                saved = getattr(self.lab.reading, "saved_card_evidence", None)
                if request.get("saved_cards") and callable(saved):
                    packet = saved(frozen["reading_id"])
                    cache_traces(frozen, packet)
                    card_ids.extend(packet["card_ids"])
                    if not card_ids:
                        gap(request, "No saved knowledge cards are available")
                elif request.get("saved_cards"):
                    offset = 0
                    while True:
                        page = self.lab.reading.cards(frozen["reading_id"], offset=offset, limit=200)
                        self._check(frozen, page)
                        card_ids.extend(card["id"] for card in page.get("cards", []))
                        if page.get("next_offset") is None:
                            break
                        offset = page["next_offset"]
                    if not card_ids:
                        gap(request, "No saved knowledge cards are available")
                request = {**request, "card_ids": list(dict.fromkeys(card_ids))}
                prefetch(frozen, request["card_ids"] + request.get("node_ids", []))
                for field, kind in (("card_ids", "card"), ("node_ids", "node")):
                    for identifier in dict.fromkeys(request.get(field, [])):
                        try:
                            add_trace(request, frozen, identifier, kind)
                        except (KeyError, ValueError) as exc:
                            if "VERSION_CHANGED" in str(exc):
                                raise
                            gap(request, exc, "invalid_evidence")
                if request.get("question"):
                    for source_only in (False, True):
                        result = self.lab.reading.query(frozen["reading_id"], request["question"],
                                                       top_k=request.get("top_k", 5), source_only=source_only)
                        self._check(frozen, result)
                        queries.append({"reading_id": frozen["reading_id"], "question": request["question"],
                                        "source_only": source_only, "index_fingerprint": result["fingerprint"],
                                        "current_paper_id": result["canonical_paper_id"], "result": copy.deepcopy(result)})
                        for limitation in result.get("limitations", []):
                            gap(request, limitation)
                        for candidate in result.get("candidates", []):
                            if candidate.get("card_id"):
                                add_trace(request, frozen, candidate["card_id"], "card")
                            elif candidate.get("chunk_id"):
                                add_trace(request, frozen, candidate["chunk_id"])
                            else:
                                for item in candidate.get("evidence", []):
                                    add_trace(request, frozen, item["node_id"], "node")
                        if result.get("candidates"):
                            break
                    if not result.get("candidates"):
                        gap(request, "Both local card and source searches returned no candidates")
            except Exception as exc:
                # A failed request must not leave a partially collected evidence set.
                for key in set(records) - before:
                    del records[key]
                code = getattr(exc, "code", "")
                reason = f"{code}: {exc}" if code else str(exc)
                kind = "reading_version_changed" if "VERSION_CHANGED" in reason else "reading_unavailable"
                gap(request, reason, kind)
            finally:
                if on_progress:
                    on_progress(number)
        return {"records": list(records.values()), "queries": queries, "gaps": gaps}
