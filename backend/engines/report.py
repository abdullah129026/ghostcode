"""The report: one versioned JSON the dashboard and auto-PR both read.

Prompt 0.2 baked in now: the schema is versioned, per-ghost risk
reasons ride along with the scores, and the cost params used are
recorded so a dollar figure stays auditable. Day 4's API serves this;
the CLI prints it.
"""

from datetime import datetime, timezone

from ingest.ghosts import detect_ghosts
from ingest.graph import file_id

from . import cost, deadcode, debt, llm_pricing
from .diff import compare_reports

REPORT_SCHEMA = 2

GRAPH_NODE_CAP = 500  # the dashboard graph view renders at most this many

TREND_CAP = 20  # summary points kept per repo for the trend view


def trend_point(report):
    """One trend point: the headline numbers of one analysis run.

    Every field traces to the report summary, so a trend bar never
    shows a number the run itself did not produce.
    """
    summary = report["summary"]
    return {
        "generated_at": report["generated_at"],
        "ghost_files": summary["ghost_files"],
        "ghost_symbols": summary["ghost_symbols"],
        "ghost_loc": summary["ghost_loc"],
        "annual_burn_usd": summary["annual_burn_usd"],
    }


def _history_points(history, previous_report):
    """Prior trend points, oldest first.

    An explicit history (the API job store) wins. Without one, a
    previous report contributes its own trend, or a single point
    seeded from its summary when it predates the trend section.
    Malformed points are dropped instead of failing the analysis.
    """
    if history is None and previous_report is not None:
        history = previous_report.get("trend")
        if not history:
            try:
                history = [trend_point(previous_report)]
            except (KeyError, TypeError):
                history = []
    points = []
    for point in history or []:
        if isinstance(point, dict) and all(
            isinstance(point.get(k), (int, float))
            for k in ("ghost_files", "ghost_symbols", "ghost_loc",
                      "annual_burn_usd")
        ):
            points.append(point)
    return points


def _export_graph(graph, records, ghost_paths):
    """File-level dependency graph for the dashboard graph view.

    Nodes carry path, loc and the ghost flag; edges are resolved imports.
    Capped at the 500 largest files so the canvas stays usable; edges that
    touch a dropped node are dropped with it.
    """
    # ponytail: one sort plus one edge pass, fine for in-memory graphs
    ranked = sorted(records, key=lambda r: -r.get("loc", 0))[:GRAPH_NODE_CAP]
    kept = {file_id(r["path"]) for r in ranked}
    nodes = [
        {
            "id": file_id(r["path"]),
            "path": r["path"],
            "loc": r.get("loc", 0),
            "ghost": r["path"] in ghost_paths,
        }
        for r in ranked
    ]
    edges = [
        {"source": src, "target": dst}
        for src, dst, data in graph.edges(data=True)
        if data.get("type") == "imports_resolved"
        and src in kept
        and dst in kept
    ]
    return {
        "nodes": nodes,
        "edges": edges,
        "truncated": len(records) > GRAPH_NODE_CAP,
    }


def build_report(records, graph, sources, repo_label="local",
                 previous_report=None, workspaces=None, history=None,
                 root=None, config=None, min_confidence=None):
    """Assemble the full analysis report from pipeline outputs.

    previous_report, when given, is the last report for the same repo:
    the returned report carries a "diff" section naming what moved
    (see engines/diff.py). A previous report with a different schema
    or repo is not comparable; the diff is then None instead of failing
    the fresh analysis. With no previous report there is no "diff" key.

    workspaces is the detected package list for a monorepo checkout
    (ingest.workspaces.detect_workspaces, v2 item 6 slice 1); the
    report always carries it, empty for a plain single-root repo.
    Detection only for now: resolution still treats the repo as one
    root, so no ghost verdict depends on this list yet.
    """
    ghosts = detect_ghosts(records, graph, root=root, config=config)
    scored = deadcode.score_ghosts(ghosts, records, sources)
    if min_confidence is not None:
        scored = [g for g in scored
                  if g["confidence"] >= min_confidence]
    cost_summary = cost.summarize(scored, records, graph, sources)
    debt_report = debt.analyze_debt(records, graph, sources)
    enriched = cost_summary["ghosts"]
    ghost_paths = {g["path"] for g in enriched if g["ghost_kind"] == "file"}
    report = {
        "schema": REPORT_SCHEMA,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "repo": repo_label,
        "summary": {
            "files": len(records),
            "total_loc": sum(r["loc"] for r in records),
            "ghost_files": sum(1 for g in enriched
                               if g["ghost_kind"] == "file"),
            "ghost_symbols": sum(1 for g in enriched
                                 if g["ghost_kind"] == "symbol"),
            "chain_dead_symbols": len(ghosts.get("chain_dead", [])),
            "ghost_loc": cost_summary["ghost_loc"],
            "annual_burn_usd": cost_summary["annual_burn_usd"],
            "debt": {
                "circular_imports": len(debt_report["circular_imports"]["cycles"]),
                "duplicate_groups": len(debt_report["duplicates"]),
                "huge_files": len(debt_report["huge_files"]),
            },
        },
        "ghosts": enriched,
        # Separate lower-confidence tier, never scored or auto-PR'd:
        # only reachable from dead code (see ingest.ghosts).
        "chain_dead": ghosts.get("chain_dead", []),
        "workspaces": list(workspaces or []),
        "debt": debt_report,
        "graph": _export_graph(graph, records, ghost_paths),
        "cost_model": {
            "params": cost_summary["params"],
            "llm_pricing": llm_pricing.estimate_llm_cost(
                cost_summary["ghost_loc"]),
        },
    }
    if previous_report is not None:
        try:
            report["diff"] = compare_reports(previous_report, report)
        except ValueError:
            report["diff"] = None
    # Ghost trend across runs (v2 item 8): prior summary points plus
    # this run, capped so the report stays small however often a repo
    # is re-analyzed. One point on a first analysis; the dashboard
    # only draws the trend from two points up.
    trend = _history_points(history, previous_report)
    trend.append(trend_point(report))
    report["trend"] = trend[-TREND_CAP:]
    return report
