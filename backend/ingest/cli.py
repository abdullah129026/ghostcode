"""GhostCode ingest CLI: parse a repo checkout, print its dependency graph.

Usage:
    python -m ingest.cli /path/to/repo [--symbols|--ghosts|--report]

Prints the versioned graph JSON to stdout (the contract the dashboard and
auto-PR consume). --symbols prints the raw per-file symbol records instead.

Exit codes (the CI contract): 0 clean, 3 ghosts found (with --report,
ghosts at or above --min-confidence / [tool.ghostcode] min_confidence),
2 bad input or bad config. Graph and --symbols modes always exit 0 on
success: they are data dumps, not verdicts.
"""

import argparse
import json
import sys

from .config import ConfigError, load_config
from .extract import extract_file
from .ghosts import detect_ghosts
from .graph import add_resolved_edges, build_graph, graph_json
from .walk import walk_repo, WalkError
from .workspaces import detect_workspaces
from . import schema

from engines import SourceTooLargeError, read_sources
from engines.report import build_report


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="Parse a repo and print its dependency graph as JSON.")
    parser.add_argument("repo", help="path to a local repo checkout")
    parser.add_argument("--symbols", action="store_true",
                        help="print raw symbol records instead of graph JSON")
    parser.add_argument("--ghosts", action="store_true",
                        help="print the ghost report (dead files and symbols)")
    parser.add_argument("--report", action="store_true",
                        help="print the full analysis report "
                             "(scored ghosts, debt, cost model)")
    parser.add_argument("--previous", metavar="REPORT_JSON",
                        help="with --report: a previous report JSON for the "
                             "same repo; the printed report carries a "
                             "\"diff\" section against it")
    parser.add_argument("--exclude", action="append", default=[],
                        metavar="GLOB",
                        help="path glob never reported as ghost "
                             "(repeatable; adds to [tool.ghostcode] exclude)")
    parser.add_argument("--ignore-name", action="append", default=[],
                        metavar="GLOB",
                        help="symbol name glob never reported "
                             "(repeatable; adds to ignore_names)")
    parser.add_argument("--min-confidence", type=float, default=None,
                        metavar="0..1",
                        help="with --report: only ghosts at or above "
                             "this deletion confidence are reported "
                             "and gate the exit code")
    args = parser.parse_args(argv)
    if (args.min_confidence is not None
            and not 0.0 <= args.min_confidence <= 1.0):
        parser.error("--min-confidence must be between 0 and 1")
    return args


def analyze(root):
    records = []
    for relpath, abspath, _language in walk_repo(root):
        with open(abspath, "rb") as handle:
            records.append(extract_file(relpath, handle.read()))
    return records


def main(argv=None):
    args = parse_args(argv)
    try:
        records = analyze(args.repo)
    except WalkError as exc:
        print(f"ghostcode: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"ghostcode: cannot read repo: {exc}", file=sys.stderr)
        return 2
    try:
        config = load_config(args.repo)
    except ConfigError as exc:
        print(f"ghostcode: {exc}", file=sys.stderr)
        return 2
    if args.exclude:
        config["exclude"] = config.get("exclude", []) + args.exclude
    if args.ignore_name:
        config["ignore_names"] = (config.get("ignore_names", [])
                                  + args.ignore_name)
    min_confidence = (args.min_confidence if args.min_confidence
                      is not None else config.get("min_confidence"))
    if args.report:
        graph = build_graph(records)
        add_resolved_edges(graph, records, args.repo)
        try:
            sources = read_sources(args.repo, records)
        except SourceTooLargeError as exc:
            print(f"ghostcode: {exc}", file=sys.stderr)
            return 2
        previous = None
        if args.previous:
            try:
                with open(args.previous, encoding="utf-8") as handle:
                    previous = json.load(handle)
            except (OSError, ValueError) as exc:
                print(f"ghostcode: cannot read previous report: {exc}",
                      file=sys.stderr)
                return 2
        payload = build_report(records, graph, sources,
                               repo_label=args.repo,
                               previous_report=previous,
                               workspaces=detect_workspaces(args.repo),
                               root=args.repo, config=config,
                               min_confidence=min_confidence)
        print(json.dumps(payload))
        return 3 if payload["ghosts"] else 0
    elif args.ghosts:
        graph = build_graph(records)
        add_resolved_edges(graph, records, args.repo)
        payload = detect_ghosts(records, graph, root=args.repo,
                                config=config)
        print(json.dumps(payload))
        return 3 if payload["files"] or payload["symbols"] else 0
    elif args.symbols:
        payload = {"schema": schema.SCHEMA_VERSION, "files": records}
    else:
        payload = graph_json(build_graph(records))
    print(json.dumps(payload))
    return 0


if __name__ == "__main__":
    sys.exit(main())
