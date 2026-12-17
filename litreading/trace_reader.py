"""Batch card/node lookup using the existing index and source-evidence helpers.

Kept outside rag_engine: adding a read adapter must not invalidate persisted
document vectors through the index implementation fingerprint.
"""
import contextlib
import json

from . import rag_engine as rag


def check_source_index(root, db):
    """Validate indexed source content; vector model files are not read here."""
    manifest = json.loads(db.execute("SELECT value FROM metadata WHERE key='manifest'").fetchone()[0])
    source, _ = rag.load_inputs(root)
    expected = manifest["inputs"]
    if (rag.sha_bytes(rag.dumps(expected).encode()) != manifest["fingerprint"]
            or expected["index_config"] != manifest["config"]):
        raise ValueError("STALE_INDEX: index manifest binding changed")
    actual = {"source_map_sha256": rag.sha_file(root / "source_map.json"),
              "knowledge_sha256": rag.sha_file(root / "knowledge.json") if (root / "knowledge.json").exists() else None,
              "source_pdf_sha256": rag.sha_file(rag.source_file(root, source["paper"])),
              "implementation_sha256": rag.sha_file(rag.HERE / "rag_engine.py"),
              "worker_sha256": rag.sha_file(rag.HERE / "worker.py") if (rag.HERE / "worker.py").exists() else None}
    changed = [key for key, value in actual.items() if expected.get(key) != value]
    if changed:
        raise ValueError("STALE_INDEX: " + ", ".join(changed) + " changed; run build before retrieval.")
    return manifest


def trace_many(root, identifiers, saved_cards=False):
    if (type(saved_cards) is not bool or not isinstance(identifiers, list) or not (0 if saved_cards else 1) <= len(identifiers) <= 200
            or any(not isinstance(item, str) or not item.strip() for item in identifiers)):
        raise ValueError("INVALID_PARAMETERS: provide 1–200 trace identifiers")
    traces, errors = {}, {}
    with contextlib.closing(rag.connect_db(root)) as db:
        manifest = check_source_index(root, db)
        nodes = {row["node_id"]: json.loads(row["json"]) for row in db.execute("SELECT node_id,json FROM nodes")}
        card_ids = [row[0] for row in db.execute("SELECT card_id FROM cards ORDER BY rowid")] if saved_cards else []
        identifiers = list(dict.fromkeys(identifiers + card_ids))
        common = {"paper": manifest["paper"], "fingerprint": manifest["fingerprint"]}
        def node_trace(nid):
            traces.setdefault(nid, {**common, "type": "source_node", "node": nodes[nid],
                                    "evidence": [rag.source_evidence(root, nodes[nid])]})
        for identifier in dict.fromkeys(identifiers):
            row = db.execute("SELECT json FROM cards WHERE card_id=?", (identifier,)).fetchone()
            if row:
                card = json.loads(row["json"])
                ids = list(dict.fromkeys(card.get("evidence_node_ids", []) + [e["node_id"] for e in card.get("evidence", [])]))
                evidence = []
                for item in card.get("evidence", []):
                    node = nodes.get(item["node_id"])
                    if node is None:
                        continue
                    span = item.get("node_char_span")
                    span = {"start": span[0], "end": span[1]} if isinstance(span, (list, tuple)) and len(span) == 2 else span if isinstance(span, dict) else None
                    value = rag.source_evidence(root, node, span=span, quote=item.get("source_exact_span", item.get("quote")))
                    value.update(source_exact_span=item.get("source_exact_span", value["quote"]),
                                 source_version_id=item.get("source_version_id", manifest["paper"].get("version_id")))
                    evidence.append(value)
                represented = {item["node_id"] for item in evidence}
                evidence.extend(rag.source_evidence(root, nodes[nid]) for nid in ids if nid in nodes and nid not in represented)
                traces[identifier] = {**common, "type": "card", "card": card, "evidence": evidence}
                for item in evidence:
                    node_trace(item["node_id"])
            elif identifier in nodes:
                node_trace(identifier)
            else:
                errors[identifier] = "Unknown card/node identifier: " + identifier
        if check_source_index(root, db)["fingerprint"] != manifest["fingerprint"]:
            raise ValueError("STALE_INDEX: reading changed during evidence lookup")
        result = {**common, "traces": traces, "errors": errors, "card_ids": card_ids,
                  "source_map_sha256": manifest["inputs"]["source_map_sha256"],
                  "knowledge_sha256": manifest["inputs"]["knowledge_sha256"]}
    result["audit_path"] = rag.audit(root, "trace_many", result)
    return result
