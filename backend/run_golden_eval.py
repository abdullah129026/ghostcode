"""Run the golden-repo evaluation harness (v2 item 4).

Usage (from backend/): python run_golden_eval.py [--json] [--write-results]

Prints precision and recall per golden repo, file level and symbol
level, plus micro-averaged totals. Exits 1 when any false positive or
false negative appears, so CI or a release check can gate on it.
"""

import argparse
import json
import sys

from engines.evaluate import format_report, run_golden, write_results


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true",
                        help="print the full report as JSON")
    parser.add_argument("--write-results", action="store_true",
                        help="refresh engines/golden-results.json")
    args = parser.parse_args(argv)
    report = run_golden()
    if args.write_results:
        print(f"wrote {write_results(report)}")
    print(json.dumps(report, indent=2) if args.json else format_report(report))
    imperfect = any(
        report["totals"][level]["false_positives"]
        or report["totals"][level]["false_negatives"]
        for level in ("files", "symbols"))
    return 1 if imperfect else 0


if __name__ == "__main__":
    sys.exit(main())
