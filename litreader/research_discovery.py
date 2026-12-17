"""Section discovery composes graph expansion and provider caches, without downloading."""
from litgraph.store import now
from review_writing.store import digest


class ResearchDiscovery:
    def __init__(self, service):
        self.service, self.lab = service, service.lab

    def graph_candidates(self, section, seeds, round_number, is_active=None):
        all_papers, logs, pending = {}, [], False
        for pid in seeds[:3]:
            if is_active and not is_active():break
            # Read existing graph neighbors before scheduling network expansion.
            reused = {}
            for graph in self.lab.list_graphs():
                if graph.get("title", "").startswith("reader-section:"):
                    continue
                data = self.lab.graph(graph["id"])
                neighbors = set()
                for edge in data.get("edges", []):
                    if edge.get("source") == pid:
                        neighbors.add(edge["target"])
                    if edge.get("target") == pid:
                        neighbors.add(edge["source"])
                for paper in data.get("nodes", []):
                    if paper["id"] in neighbors and paper["id"] not in section.get("seen_candidates", []):
                        reused[paper["id"]] = paper
            if reused:
                all_papers.update(reused)
                logs.append({"kind": "graph", "seed": pid, "status": "existing_graph", "found": len(reused), "download_limit": 0, "at": now()})
                continue
            marker = "reader-section:" + digest([section["id"], section.get("revision",0), round_number, pid])
            try:
                receipt = self.lab.store.get("reader_discovery", marker)
            except KeyError:
                # A dedicated discovery graph prevents taking over another user's
                # interactive expansion job and its download settings.
                graphs = [g for g in self.lab.list_graphs() if g.get("title") == marker]
                graph = graphs[0] if graphs else self.lab.create_graph(pid, title=marker, topic=section["query"])
                receipt = {"id": marker, "graph_id": graph["id"], "paper_id": pid, "status": "new"}
                self.lab.store.put("reader_discovery", receipt)
            gid = receipt["graph_id"]
            job = next((j for j in self.lab.jobs(gid) if j.get("params", {}).get("reader_request_id") == marker), None)
            if job is None and receipt["status"] == "new":
                receipt["status"] = "dispatching"
                self.lab.store.put("reader_discovery", receipt)
                job = self.lab.expand(gid, paper_id=pid, backward_depth=1, forward_depth=1, download_limit=0,
                                      max_nodes=120, max_requests=12, max_seconds=90, topic=section["query"], reader_request_id=marker)
                receipt.update(status="dispatched", job_id=job["id"])
                self.lab.store.put("reader_discovery", receipt)
            if job is None:
                raise ValueError("DISCOVERY_DISPATCH_UNKNOWN: 扩展请求需检查，避免重复派发")
            pending |= job["status"] in {"queued", "running", "pausing"}
            graph = self.lab.graph(gid)
            for paper in graph["nodes"]:
                if self.lab.canonical_paper_id(paper["id"]) != self.lab.canonical_paper_id(pid):
                    all_papers[self.lab.canonical_paper_id(paper["id"])] = paper
            logs.append({"kind": "graph", "seed": pid, "graph_id": gid, "job_id": job["id"],
                         "status": job["status"], "download_limit": 0, "at": now()})
        return list(all_papers.values()), logs, pending

    def topic_candidates(self, section, round_number, limit=20):
        queries = section["requirement"]["queries_en"] or section["requirement"]["queries_zh"]
        if callable(getattr(self.lab.providers,'search_topic_page',None)):
            from .discovery_pages import next_page
            return next_page(self.lab,section,queries,limit)
        query = queries[(round_number - 1) % len(queries)]
        found = self.lab.providers.search_topic(query, limit=20)
        return found["candidates"], [{"kind": "topic", "query": query, "warnings": found.get("warnings", []), "at": now()}]

    def candidates(self, papers, seen=(), limit=20, is_active=None):
        result, known = [], set(seen)
        for paper in papers:
            if is_active and not is_active():break
            paper = self.lab.store.upsert_paper(paper)
            pid = self.lab.canonical_paper_id(paper["id"])
            if pid in known:
                continue
            known.add(pid)
            if not paper.get("abstract"):
                try:
                    resolved = self.lab.providers.resolve(paper.get("doi") or pid)
                    if resolved.get("status") == "resolved":
                        paper = self.lab.store.upsert_paper(resolved["paper"])
                except Exception:
                    pass  # Absence is retained as uncertainty for screening.
            row = {"paper_id": paper["id"], "title": paper.get("title", ""), "abstract": paper.get("abstract", ""),
                   "doi": paper.get("doi"), "year": paper.get("year")}
            try:
                row["translated_title"] = self.service.translation.translate(row["title"])["translated_text"]
                if row["abstract"]:
                    row["translated_abstract"] = self.service.translation.translate(row["abstract"])["translated_text"]
            except Exception as exc:
                row["translation_error"] = str(exc)
            result.append(row)
            if len(result) == limit:
                break
        return result
