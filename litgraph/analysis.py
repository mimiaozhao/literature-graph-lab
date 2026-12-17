"""Evidence-aware analysis of directed citation graphs.

Every citation points from the citing work to the cited work. Similarity edges
are derived views of the fetched subgraph, never evidence of a direct citation.
"""
from __future__ import annotations

import copy
import math
import re
from collections import Counter
from itertools import combinations
from typing import Any

import networkx as nx
from sklearn.feature_extraction.text import TfidfVectorizer

_PROVIDER_PRIORITY = {"openalex": 0, "semantic_scholar": 1, "semanticscholar": 1, "s2": 1, "crossref": 2}
_SIMILARITY_METHODS = {"bibliographic_coupling", "co_citation"}
_RRF_K = 60


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) and value >= 0 else None


def _year(paper: dict) -> int | None:
    value = paper.get("year")
    if isinstance(value, str) and value.isdigit():
        value = int(value)
    return int(value) if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def _text(paper: dict) -> str:
    return " ".join(str(paper.get(key) or "") for key in ("title", "abstract"))


def _citation_graph(graph: dict) -> tuple[nx.DiGraph, dict[str, dict]]:
    papers = {str(p["id"]): p for p in graph.get("nodes", []) if p.get("id") is not None}
    directed = nx.DiGraph()
    directed.add_nodes_from(papers)
    for edge in graph.get("edges", []):
        if edge.get("kind", "citation") != "citation":
            continue
        source, target = str(edge.get("source", "")), str(edge.get("target", ""))
        if source in papers and target in papers and source != target:
            directed.add_edge(source, target)
    return directed, papers


def _provider_metric(paper: dict, metric: str) -> tuple[float | None, str | None]:
    providers = paper.get("metrics") or {}
    if not isinstance(providers, dict):
        return None, None
    for provider in sorted(providers, key=lambda p: (_PROVIDER_PRIORITY.get(p.lower().replace("-", "_"), 99), p)):
        values = providers[provider]
        if not isinstance(values, dict):
            continue
        value = _number(values.get(metric))
        if value is not None:
            return value, provider
    return None, None


def _relevance(papers: dict[str, dict], query: str) -> dict[str, float | None]:
    result: dict[str, float | None] = {paper_id: None for paper_id in papers}
    available = [(paper_id, _text(paper).strip()) for paper_id, paper in papers.items() if _text(paper).strip()]
    if not query.strip() or not available:
        return result
    # Character n-grams accommodate English and CJK without downloading a model.
    # This is lexical similarity: it is not translation or semantic verification.
    try:
        matrix = TfidfVectorizer(
            analyzer="char_wb", ngram_range=(2, 5), max_features=25000,
            sublinear_tf=True, strip_accents="unicode",
        ).fit_transform([query] + [text for _, text in available])
        similarities = (matrix[1:] @ matrix[0].T).toarray().ravel()
        result.update({paper_id: max(0.0, min(1.0, float(value))) for (paper_id, _), value in zip(available, similarities)})
    except ValueError:
        pass
    return result


def _similarity_edges(directed: nx.DiGraph, maximum: int = 500) -> tuple[list[dict], dict]:
    outgoing = {node: set(directed.successors(node)) for node in directed}
    incoming = {node: set(directed.predecessors(node)) for node in directed}
    maximum_neighborhood = 150
    pair_budget = 50000
    edges = []
    truncated = False
    comparisons = {}
    for method, groups, lengths in (
        ("bibliographic_coupling", incoming, outgoing),
        ("co_citation", outgoing, incoming),
    ):
        shared: Counter = Counter()
        inspected = 0
        for group_id in sorted(groups):
            group = sorted(groups[group_id], key=lambda node: (-directed.in_degree(node), node))
            if len(group) > maximum_neighborhood:
                truncated = True
                group = group[:maximum_neighborhood]
            for left, right in combinations(sorted(group), 2):
                if inspected >= pair_budget:
                    truncated = True
                    break
                shared[left, right] += 1
                inspected += 1
            if inspected >= pair_budget:
                break
        comparisons[method] = inspected
        for left, right in shared:
            # Budgets restrict candidate generation, never the reported weight
            # or shared-reference evidence for a pair we do retain.
            shared_ids = sorted(lengths[left] & lengths[right])
            count = len(shared_ids)
            denominator = math.sqrt(len(lengths[left]) * len(lengths[right]))
            weight = count / denominator if denominator else 0.0
            if count < 2 or weight < 0.1:
                continue
            edges.append({
                "source": left, "target": right, "kind": "similarity",
                "method": method, "weight": weight, "shared_count": count,
                "provider": "local", "generated_by": "litgraph.analysis",
                "evidence": {"shared_paper_ids": shared_ids, "scope": "fetched_subgraph"},
            })
    edges.sort(key=lambda e: (-e["weight"], -e["shared_count"], e["method"], e["source"], e["target"]))
    if len(edges) > maximum:
        truncated = True
    return edges[:maximum], {
        "max_edges": maximum, "min_shared": 2, "min_weight": 0.1,
        "neighborhood_limit": maximum_neighborhood, "pair_budget_per_method": pair_budget,
        "pair_contributions_processed": comparisons, "truncated": truncated,
        "scope": "fetched_subgraph",
    }


def enrich_graph(graph: dict) -> dict:
    """Return a copy with source-specific metrics and bounded similarity edges."""
    result = copy.deepcopy(graph)
    directed, papers = _citation_graph(result)
    result["nodes"] = list(papers.values())
    if directed:
        try:
            pagerank = nx.pagerank(directed, alpha=0.85, max_iter=1000, tol=1e-10)
        except nx.PowerIterationFailedConvergence:
            pagerank = {node: None for node in directed}
    else:
        pagerank = {}
    seed = str(result.get("seed_id", ""))
    query = str(result.get("topic") or _text(papers.get(seed, {})))
    relevance = _relevance(papers, query)
    for paper_id, paper in papers.items():
        citations, provider = _provider_metric(paper, "citation_count")
        fwci, fwci_provider = _provider_metric(paper, "fwci")
        paper["graph_metrics"] = {
            "local_citations": directed.in_degree(paper_id),
            "pagerank": pagerank.get(paper_id),
            "total_citations": int(citations) if citations is not None and citations.is_integer() else citations,
            "fwci": fwci, "metric_source": provider, "fwci_source": fwci_provider,
            "relevance": relevance.get(paper_id),
        }
    generated, similarity_info = _similarity_edges(directed)
    original_edges = [
        e for e in result.get("edges", [])
        if not (e.get("kind") == "similarity" and e.get("generated_by") == "litgraph.analysis")
    ]
    existing = {
        (min(str(e.get("source")), str(e.get("target"))), max(str(e.get("source")), str(e.get("target"))), e.get("method"))
        for e in original_edges if e.get("kind") == "similarity"
    }
    result["edges"] = original_edges + [
        e for e in generated if (e["source"], e["target"], e["method"]) not in existing
    ]
    info = result.setdefault("analysis", {})
    info.update({
        "version": 1, "citation_direction": "citing_to_cited",
        "node_count": directed.number_of_nodes(),
        "unique_citation_edges": directed.number_of_edges(),
        "similarity": similarity_info,
        "relevance_method": "character_tfidf_cosine",
        "metric_policy": "first_available_provider_openalex_then_semantic_scholar_then_crossref; never_sum",
    })
    return result


def _ranks(values: dict[str, float | None], descending: bool) -> dict[str, int]:
    known = [(paper_id, value) for paper_id, value in values.items() if value is not None]
    known.sort(key=lambda pair: ((-pair[1] if descending else pair[1]), pair[0]))
    result = {}
    previous = None
    rank = 0
    for position, (paper_id, value) in enumerate(known, 1):
        if position == 1 or value != previous:
            rank = position
        result[paper_id] = rank
        previous = value
    return result


def _coverage_for(graph: dict, paper_id: str) -> dict:
    # complete means provider pagination exhausted, not all-world completeness.
    records = [
        copy.deepcopy(row) for row in graph.get("coverage", [])
        if str(row.get("paper_id", "")) == paper_id
        and row.get("direction") in {"references", "reference", "outgoing", "backward"}
    ]
    return {
        "records": records,
        "status": "provider_complete" if records and any(row.get("complete") is True for row in records)
        else "partial" if records else "unknown",
    }


def _path_evidence(graph: dict, paths: list[list[str]]) -> list[dict]:
    pairs = set()
    ordered_pairs = []
    for path in paths:
        for pair in zip(path, path[1:]):
            if pair not in pairs:
                pairs.add(pair)
                ordered_pairs.append(pair)
    indexed: dict[tuple[str, str], list[dict]] = {}
    for edge in graph.get("edges", []):
        pair = str(edge.get("source", "")), str(edge.get("target", ""))
        if edge.get("kind", "citation") == "citation" and pair in pairs:
            indexed.setdefault(pair, []).append({
                "provider": edge.get("provider"), "fetched_at": edge.get("fetched_at"),
                "evidence": copy.deepcopy(edge.get("evidence")),
            })
    return [{"source": source, "target": target, "assertions": indexed.get((source, target), [])}
            for source, target in ordered_pairs]


def trace_candidates(
    graph: dict, mode: str = "foundation", topic: str = "", exclude: str = "",
    metric: str = "citations", limit: int = 20,
) -> dict:
    """Rank reachable cited ancestors; all outputs require evidence review.

    Foundation uses equal reciprocal-rank fusion (k=60) of lexical relevance,
    seed-branch support, local PageRank, and earlier publication year.
    """
    if mode not in {"foundation", "earliest", "classic"}:
        raise ValueError("mode must be foundation, earliest, or classic")
    if metric not in {"citations", "pagerank", "fwci"}:
        raise ValueError("metric must be citations, pagerank, or fwci")
    if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
        raise ValueError("limit must be a positive integer")
    enriched = enrich_graph(graph)
    directed, papers = _citation_graph(enriched)
    seed = str(enriched.get("seed_id", ""))
    limitations = [
        "仅分析已获取的引用子图；数据库缺边、分页截断和探索预算都会影响排序，局部 PageRank 不是全球影响力。",
        "所有结果均为待核实候选；早发表、高被引、综述身份或没有已知参考文献均不能单独证明首创。",
        "引用边证明书目引用关系，不自动证明概念传承或首提；需核对原文及后继论文的引用语境。",
        "TF-IDF 表示词面相关性，不能翻译语言或验证语义；来源计数独立保存，不跨数据库相加。",
    ]
    base = {"mode": mode, "metric": metric, "topic": topic or enriched.get("topic", ""),
            "candidates": [], "summary": "", "limitations": limitations}
    if seed not in directed:
        base["summary"] = "种子论文未在图谱中，无法形成可验证的溯源路径。"
        return base
    reachable = nx.descendants(directed, seed) - {seed}
    exclusions = [term.casefold().strip() for term in re.split(r"[,;，；\n]+", exclude) if term.strip()]
    candidates = [
        paper_id for paper_id in reachable
        if not any(term in (_text(papers[paper_id]) + " " + str(papers[paper_id].get("type") or "")).casefold()
                   for term in exclusions)
    ]
    if not candidates:
        base["summary"] = "没有已获取且符合筛选条件的上游文献；这不证明种子论文是领域源头。"
        return base
    subgraph = directed.subgraph(set(directed) - {seed})
    branches = sorted(directed.successors(seed))
    branch_reach = {
        branch: ({branch} | nx.descendants(subgraph, branch))
        for branch in branches if branch in subgraph
    }
    supports = {paper_id: [branch for branch in branches if paper_id in branch_reach.get(branch, set())]
                for paper_id in candidates}
    query = topic.strip() or str(enriched.get("topic") or _text(papers[seed]))
    relevance = _relevance(papers, query)
    metrics = {paper_id: papers[paper_id]["graph_metrics"] for paper_id in candidates}
    rankings = {
        "relevance": _ranks({p: relevance.get(p) for p in candidates}, True),
        "branch_support": _ranks({p: float(len(supports[p])) for p in candidates}, True),
        "pagerank": _ranks({p: metrics[p].get("pagerank") for p in candidates}, True),
        "earliness": _ranks({p: _year(papers[p]) for p in candidates}, False),
    }
    rrf = {p: sum(1.0 / (_RRF_K + ranks[p]) for ranks in rankings.values() if p in ranks)
           for p in candidates}
    metric_key = {"citations": "total_citations", "pagerank": "pagerank", "fwci": "fwci"}[metric]
    if mode == "foundation":
        candidates.sort(key=lambda p: (-rrf[p], -len(supports[p]), p))
    elif mode == "earliest":
        candidates.sort(key=lambda p: (
            _year(papers[p]) is None, _year(papers[p]) or 99999, -len(supports[p]), p,
        ))
    else:
        candidates.sort(key=lambda p: (
            metrics[p].get(metric_key) is None,
            -(metrics[p].get(metric_key) or 0), -len(supports[p]), p,
        ))
    partial = [
        row for row in enriched.get("coverage", [])
        if str(row.get("paper_id", "")) in reachable | {seed} and row.get("complete") is not True
    ]
    if partial:
        limitations.append("存在 %d 条未完成的抓取记录；候选排序和路径覆盖仍可能变化。" % len(partial))
    if not enriched.get("coverage"):
        limitations.append("没有抓取覆盖记录，无法判断参考文献或被引列表是否已完整分页。")
    if not nx.is_directed_acyclic_graph(directed.subgraph(reachable | {seed})):
        limitations.append("已获取引用网络包含环；保留原始关系并用无重复节点路径展示，不强行将它解释为历史先后。")
    for position, paper_id in enumerate(candidates[:limit], 1):
        paper = papers[paper_id]
        path = nx.shortest_path(directed, seed, paper_id)
        paths = [path]
        for branch in supports[paper_id]:
            branch_path = [seed] + nx.shortest_path(subgraph, branch, paper_id)
            if branch_path not in paths:
                paths.append(branch_path)
            if len(paths) >= 3:
                break
        coverage = _coverage_for(enriched, paper_id)
        review_notes = ["待阅读原文并核对关键后继论文的引用语境。"]
        is_review = bool(re.search(r"review|survey|综述|meta.?analysis", str(paper.get("type") or ""), re.I))
        if is_review:
            review_notes.append("此文类型为综述或汇总研究，可作为入口，不能据此认定概念或方法首提。")
        if directed.out_degree(paper_id) == 0:
            review_notes.append("当前没有已获取的上游引用，不能据此认定为根文献。")
        if coverage["status"] != "provider_complete":
            review_notes.append("此文参考文献覆盖尚未确认完整。")
        selected_metric = metrics[paper_id].get(metric_key)
        base["candidates"].append({
            "id": paper_id, "rank": position, "title": paper.get("title"),
            "doi": paper.get("doi"), "year": _year(paper),
            "authors": copy.deepcopy(paper.get("authors") or []), "type": paper.get("type"),
            "status": "pending_review", "score": rrf[paper_id] if mode == "foundation"
            else _year(paper) if mode == "earliest" else selected_metric,
            "graph_metrics": {**copy.deepcopy(metrics[paper_id]), "relevance": relevance.get(paper_id)},
            "ranking_signals": {
                "relevance": relevance.get(paper_id), "branch_support": len(supports[paper_id]),
                "seed_reference_branches": len(branches), "supporting_branches": supports[paper_id],
                "pagerank": metrics[paper_id].get("pagerank"), "year": _year(paper),
                "rrf_k": _RRF_K, "rrf_score": rrf[paper_id],
                "ranks": {name: ranks.get(paper_id) for name, ranks in rankings.items()},
            },
            "path": path, "paths": paths,
            "source_evidence": _path_evidence(enriched, paths),
            "reference_coverage": coverage, "review_notes": review_notes,
            "urls": copy.deepcopy(paper.get("urls") or {}),
        })
    labels = {"foundation": "奠基候选", "earliest": "早期文献", "classic": "经典文献候选"}
    base["summary"] = "从 %d 篇可达上游文献中，按%s方式返回 %d 篇；所有候选均待原文核实。" % (
        len(reachable), labels[mode], len(base["candidates"]),
    )
    base["ranking"] = {"method": "equal_rrf" if mode == "foundation" else mode,
                       "k": _RRF_K if mode == "foundation" else None,
                       "signals": list(rankings) if mode == "foundation" else ["year" if mode == "earliest" else metric_key],
                       "candidate_pool": len(candidates), "direction": "seed_to_cited_ancestors"}
    return base
