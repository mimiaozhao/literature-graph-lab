"""Turn saved selection anchors into existing review evidence requests."""
from review_writing.store import digest


BINDING_FIELDS = ("reading_id", "pdf_sha256", "source_version_id", "source_map_sha256",
                  "knowledge_sha256", "processing_version")


def reading_binding(reading):
    return {key: reading.get("id") if key == "reading_id" and "reading_id" not in reading else reading.get(key)
            for key in BINDING_FIELDS}


def selected_request(reading, result):
    """Snippets are display text. Only verified stored IDs enter collection."""
    request = {"reading_id": reading["reading_id"]}
    binding = (result or {}).get("reading_binding")
    if binding and binding != reading_binding(reading):
        raise ValueError("STALE_SELECTION: 选文结果的阅读版本已变化，请重新选择该文献")
    if not binding:
        # Older saved sessions have no complete binding; read their frozen cards
        # instead of interpreting possibly stale node/card identifiers.
        return {**request, "saved_cards": True}
    cards, nodes = [], []
    for hit in result.get("matches", []):
        if hit.get("card_id"):
            cards.append(hit["card_id"])
        else:
            nodes.extend(location["node_id"] for location in hit.get("locations", []) if location.get("node_id"))
            if hit.get("node_id"):
                nodes.append(hit["node_id"])
    cards, nodes = list(dict.fromkeys(cards)), list(dict.fromkeys(nodes))
    if not cards and not nodes:
        return {**request, "saved_cards": True}
    if len(cards) > 200 or len(nodes) > 200:
        return {**request, "saved_cards": True}
    return {**request, "card_ids": cards, "node_ids": nodes}


class SelectionEvidence:
    def __init__(self, service):
        self.service = service

    @staticmethod
    def binding(project):
        return digest([project["heads"][key]["sha256"] for key in ("contract", "corpus")])

    def _receipt_ids(self, project, batches):
        done = set()
        with self.service.lab.review.store.tx() as db:
            for batch in batches:
                key = "evidence_" + digest([project["id"], batch["request_id"]])
                row = db.execute("SELECT json_extract(data,'$.status') FROM records WHERE kind='requests' AND id=?", (key,)).fetchone()
                if row and row[0] == "completed":
                    done.update(r["reading_id"] for r in batch["requests"])
        return done

    def completed_ids(self, session, project):
        review = self.service.lab.review
        corpus = review._data(project, "corpus")["readings"]
        allowed = {r["reading_id"] for r in corpus}
        state = session.get("selection_evidence")
        if state and state["binding"] == self.binding(project):
            return allowed & (set(state["reused_ids"]) | self._receipt_ids(project, state["batches"]))
        done = set()
        if state and state["contract_hash"] == project["heads"]["contract"]["sha256"]:
            old_done = set(state["reused_ids"]) | self._receipt_ids(project, state["batches"])
            done.update(r["reading_id"] for r in corpus if r["reading_id"] in old_done
                        and state["readings"].get(r["reading_id"]) == reading_binding(r))
        # Reuse already committed legacy collection, including explicit gaps.
        evidence = review._data(project, "evidence")
        question = review._data(project, "contract")["question"]
        done.update(q["reading_id"] for q in evidence["queries"] if q.get("reading_id") in allowed
                    and (q.get("question") == question or q.get("mode") in {"selected_hits", "saved_cards"}))
        done.update(g["reading_id"] for g in evidence["gaps"] if g.get("reading_id") in allowed and g.get("question") == question)
        if not evidence["queries"] and not state:
            done.update(r["reading_id"] for r in evidence["records"])
        return (done & allowed) - set(session.get("pending_evidence_ids", []))

    def progress(self, session, project):
        total = len(self.service.lab.review._data(project, "corpus")["readings"])
        done = len(self.completed_ids(session, project))
        return {"completed": done, "total": total, "complete": done == total}

    def step(self, session, project):
        review = self.service.lab.review
        state = session.get("selection_evidence")
        binding = self.binding(project)
        if not state or state["binding"] != binding:
            corpus = review._data(project, "corpus")["readings"]
            reused = self.completed_ids(session, project)
            results = {r["reading_id"]: r for r in session.get("results", [])}
            requests = [selected_request(r, results.get(r["reading_id"])) for r in corpus if r["reading_id"] not in reused]
            batches = []
            for offset in range(0, len(requests), 10):
                batch = requests[offset:offset + 10]
                batches.append({"requests": batch, "request_id": "reader-selection:" + digest([binding, batch])})
            state = {"binding": binding, "contract_hash": project["heads"]["contract"]["sha256"],
                     "readings": {r["reading_id"]: reading_binding(r) for r in corpus},
                     "reused_ids": sorted(reused), "batches": batches}
            session = self.service.reviews.save(session["id"], selection_evidence=state)
        completed = self.completed_ids(session, project)
        batch = next((b for b in state["batches"] if any(r["reading_id"] not in completed for r in b["requests"])), None)
        if batch is None:
            return False
        total = len(state["readings"])
        self.service.reviews.save(session["id"], execution_status="running", error=None)
        def update(count):
            self.service.reviews.save(session["id"], evidence_progress={"completed": len(completed) + count,
                "total": total, "version": project["version"]})
        review.evidence(project["id"], batch["requests"], batch["request_id"], on_progress=update)
        project = review.get(project["id"])
        done = self.completed_ids(session, project)
        self.service.reviews.save(session["id"], execution_status="queued", pending_evidence_ids=[],
            evidence_progress={"completed": len(done), "total": total, "complete": len(done) == total, "version": project["version"]})
        return True
