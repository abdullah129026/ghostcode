"""Golden-repo evaluation harness (v2 item 4).

Scores the analyzer against pinned repos with hand-verified ghost sets
(golden.json) so precision and recall are numbers that can be quoted
per version, not a single dogfood anecdote. File-level and symbol-level
flags are scored separately; symbols are a multiset because two ghosts
can share a path and name (two non-component `render` methods).

Precision is undefined when nothing is flagged and recall is undefined
when nothing is expected; both report 1.0 in that case only when the
other side is also empty, so a silent analyzer cannot score perfect on
a repo with real ghosts.
"""

import json
import os
from collections import Counter

GOLDEN_PATH = os.path.join(os.path.dirname(__file__), "golden.json")
RESULTS_PATH = os.path.join(os.path.dirname(__file__), "golden-results.json")
BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_golden(path=GOLDEN_PATH):
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def score(expected, actual):
    """Precision/recall for one level, as multisets of string ids."""
    expected, actual = Counter(expected), Counter(actual)
    true_pos = sum((expected & actual).values())
    false_pos = sum((actual - expected).values())
    false_neg = sum((expected - actual).values())
    precision = true_pos / (true_pos + false_pos) if true_pos + false_pos else (
        1.0 if not false_neg else 0.0)
    recall = true_pos / (true_pos + false_neg) if true_pos + false_neg else (
        1.0 if not false_pos else 0.0)
    return {
        "precision": precision,
        "recall": recall,
        "true_positives": true_pos,
        "false_positives": sorted((actual - expected).elements()),
        "false_negatives": sorted((expected - actual).elements()),
    }


def score_repo(expected, ghosts):
    """Score one repo: expected manifest entry vs detect_ghosts output."""
    files = [f["path"].replace(os.sep, "/") for f in ghosts["files"]]
    symbols = [f"{s['path'].replace(os.sep, '/')}::{s['name']}"
               for s in ghosts["symbols"]]
    return {
        "name": expected["name"],
        "files": score(expected["files"], files),
        "symbols": score(expected["symbols"], symbols),
    }


def run_golden(golden=None, base_dir=BACKEND_DIR):
    """Analyze every golden repo and score it. Returns per-repo results
    plus micro-averaged totals across the set."""
    # Imported here so score() stays usable without the ingest pipeline.
    from ingest.cli import analyze
    from ingest.ghosts import detect_ghosts
    from ingest.graph import add_resolved_edges, build_graph

    golden = golden if golden is not None else load_golden()
    results = []
    for entry in golden["repos"]:
        root = os.path.join(base_dir, entry["path"])
        records = analyze(root)
        graph = build_graph(records)
        add_resolved_edges(graph, records, root)
        results.append(score_repo(entry, detect_ghosts(records, graph, root=root)))

    totals = {}
    for level in ("files", "symbols"):
        tp = sum(r[level]["true_positives"] for r in results)
        fp = sum(len(r[level]["false_positives"]) for r in results)
        fn = sum(len(r[level]["false_negatives"]) for r in results)
        totals[level] = {
            "precision": tp / (tp + fp) if tp + fp else 1.0,
            "recall": tp / (tp + fn) if tp + fn else 1.0,
            "true_positives": tp,
            "false_positives": fp,
            "false_negatives": fn,
        }
    return {"version": golden["version"], "repos": results, "totals": totals}


def format_report(report):
    lines = [f"Golden evaluation (manifest v{report['version']})"]
    for repo in report["repos"]:
        for level in ("files", "symbols"):
            s = repo[level]
            lines.append(
                f"{repo['name']:14s} {level:7s} "
                f"precision {s['precision']:.3f} recall {s['recall']:.3f} "
                f"(tp {s['true_positives']}, "
                f"fp {len(s['false_positives'])}, "
                f"fn {len(s['false_negatives'])})")
            for fp in s["false_positives"]:
                lines.append(f"  false positive: {fp}")
            for fn in s["false_negatives"]:
                lines.append(f"  false negative: {fn}")
    for level in ("files", "symbols"):
        t = report["totals"][level]
        lines.append(
            f"{'TOTAL':14s} {level:7s} "
            f"precision {t['precision']:.3f} recall {t['recall']:.3f} "
            f"(tp {t['true_positives']}, fp {t['false_positives']}, "
            f"fn {t['false_negatives']})")
    return "\n".join(lines)


def write_results(report, path=RESULTS_PATH):
    """Write the checked-in results file (updated per release).

    Deterministic on purpose: no timestamp, so a refresh only diffs
    when the numbers actually move. A test pins the checked-in file
    to a fresh run, so stale numbers cannot ship quietly.
    """
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(report, handle, indent=2)
        handle.write("\n")
    return path
