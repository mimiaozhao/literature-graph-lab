"""Reuse stored reading artifacts through the existing validated gateway, without queries."""
from pathlib import Path
from review_writing.store import digest
from .selection_evidence import reading_binding, selected_request


class SectionEvidence:
    def __init__(self, service):
        self.service = service

    def stamp(self, rid):
        if rid.startswith("pdf:"):
            from review_writing.pdf_sources import snapshot_pdf
            return snapshot_pdf(self.service.lab,rid)["pdf_sha256"]
        reading = self.service.lab.reading.get(rid)
        if reading["status"] != "ready":
            raise ValueError("READING_NOT_READY")
        files = []
        for name in ("source_map.json", "knowledge.json", "index/manifest.json", "source/original.pdf"):
            path = Path(reading["package_path"]) / name
            try:
                stat = path.stat()
                files.append((name, stat.st_size, stat.st_mtime_ns))
            except FileNotFoundError:
                files.append((name, "missing"))  # The existing gateway remains the validity authority.
        return digest([reading_binding(reading), files])

    def get(self, match):
        if match.get("section_cache_key"):
            item = self.load(match["section_cache_key"])
            if item["reading_id"] != match["reading_id"]:
                raise ValueError("SECTION_SOURCE_MISMATCH")
            return item
        rid = match["reading_id"]
        stamp = self.stamp(rid)
        signature = [stamp, match.get("matches", []), match.get("reading_binding")]
        if match.get("with_layers"):
            signature.extend(["explicit-layer-links-v2",match.get("evidence_question","")])
        key = digest(signature)
        store = self.service.lab.store
        try:
            return store.get("reader_section_evidence", key)
        except KeyError:
            pass
        gateway = self.service.lab.review.gateway
        corpus = gateway.snapshot([rid])
        reading = corpus["readings"][0]
        request = selected_request(reading, match)
        if match.get("with_layers") and match.get("matches"):
            nodes=[loc["node_id"] for h in match["matches"] for loc in h.get("locations",[]) if loc.get("node_id")]
            if nodes:
                request["node_ids"]=list(dict.fromkeys(request.get("node_ids",[])+nodes))[:200]
        collected = gateway.collect(corpus, [request])
        records = [r for r in collected["records"] if r["source_type"] != "reference"]
        if match.get("with_layers"):
            from litreading.rag_engine import search_terms
            vocabulary=set(search_terms(match.get("evidence_question","")))
            def rank(record):
                text=record["source_exact_span"]
                return (len(vocabulary.intersection(search_terms(text))),int(len(text)>=100))
            records.sort(key=rank,reverse=True)
            # Include more than one claim and prefer full original nodes when a card excerpt ends mid-sentence.
            representatives={}
            for r in records:
                if len(r["source_exact_span"])<=10000:
                    representatives.setdefault(r["card_id"] or r["node_id"],r)
            records=list(representatives.values())+[r for r in records if r not in representatives.values()]
        # Whole excerpts only. Prefer the saved section search's matching cards.
        selected = []
        for record in records:
            if len(record["source_exact_span"]) <= 10000:
                selected.append(record)
            if len(selected) == (10 if match.get("with_layers") else 5):
                break
        ids = list(dict.fromkeys(r["card_id"] for r in selected if r.get("card_id")))
        cards = self.service.lab.reading.cards(rid, card_ids=ids, limit=50).get("cards", []) if ids else []
        cards = [{k: c.get(k) for k in ("id", "title", "claim", "review_summary", "conditions")} for c in cards if c["id"] in ids]
        if self.stamp(rid) != stamp:
            raise ValueError("READING_VERSION_CHANGED")
        value = {"id": key, "reading_id": rid, "stamp": stamp, "snapshot": reading, "records": selected,
                 "cards": cards, "request": request, "gaps": collected.get("gaps", [])}
        if match.get("with_layers"):
            value["layers"] = self.service.evidence_trace.sources.layers(
                {**match,"reading_binding":reading_binding(reading)},selected)
        store.put("reader_section_evidence", value)
        return value

    def load(self, key):
        value = self.service.lab.store.get("reader_section_evidence", key)
        if self.stamp(value["reading_id"]) != value["stamp"]:
            raise ValueError("READING_VERSION_CHANGED: 请重新筛选受影响的章节")
        return value
