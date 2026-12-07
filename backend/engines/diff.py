"""Report diffing (v2 item 3): what changed between two analyses.

A report is a snapshot; re-analyzing the same repo should say what
moved instead of making the dashboard rebuild the story from two
full reports. compare_reports takes two build_report outputs for the
same repo and returns only the movement: new ghosts, resolved ghosts,
files whose risk tier moved, and the burn figure delta.

Identity is the stable part of a ghost: a file ghost is its path, a
symbol ghost is its graph node id (sym:<path>::<kind>:<name>, stable
across runs). Confidence, risk, loc, and savings are compared values,
never identity: a ghost that only got cheaper is not a new ghost.
"""

from __future__ import annotations


def _ghost_key(ghost):
    """Stable identity for one ghost entry in a report."""
    if ghost.get("ghost_kind") == "file":
        return ("file", ghost.get("path"))
    return ("symbol", ghost.get("id"))


def _sort_key(ghost):
    return (ghost.get("path") or "", ghost.get("name") or "",
            ghost.get("ghost_kind") or "")


def compare_reports(old, new):
    """Diff two build_report outputs for the same repo.

    Returns a dict with new_ghosts and resolved_ghosts (full ghost
    entries, sorted by path then name), risk_moves (one entry per
    ghost present in both reports whose risk tier changed), and the
    annual_burn_usd and ghost_loc deltas (new minus old). Raises
    ValueError when the reports cannot be compared: different report
    schemas, or different repos.
    """
    if old.get("schema") != new.get("schema"):
        raise ValueError(
            f"cannot diff reports with different schemas: "
            f"{old.get('schema')} vs {new.get('schema')}")
    if (old.get("repo") is not None and new.get("repo") is not None
            and old["repo"] != new["repo"]):
        raise ValueError(
            f"cannot diff reports for different repos: "
            f"{old.get('repo')!r} vs {new.get('repo')!r}")
    old_by_key = {_ghost_key(g): g for g in old.get("ghosts", [])}
    new_by_key = {_ghost_key(g): g for g in new.get("ghosts", [])}
    new_ghosts = sorted(
        (g for k, g in new_by_key.items() if k not in old_by_key),
        key=_sort_key)
    resolved_ghosts = sorted(
        (g for k, g in old_by_key.items() if k not in new_by_key),
        key=_sort_key)
    risk_moves = []
    for key in sorted(old_by_key, key=lambda k: _sort_key(old_by_key[k])):
        if key not in new_by_key:
            continue
        before, after = old_by_key[key], new_by_key[key]
        if before.get("risk") != after.get("risk"):
            risk_moves.append({
                "ghost_kind": before.get("ghost_kind"),
                "path": before.get("path"),
                "name": before.get("name"),
                "old_risk": before.get("risk"),
                "new_risk": after.get("risk"),
            })
    old_summary = old.get("summary", {})
    new_summary = new.get("summary", {})
    return {
        "repo": new.get("repo"),
        "old_generated_at": old.get("generated_at"),
        "new_generated_at": new.get("generated_at"),
        "new_ghosts": new_ghosts,
        "resolved_ghosts": resolved_ghosts,
        "risk_moves": risk_moves,
        "annual_burn_usd_delta": round(
            new_summary.get("annual_burn_usd", 0)
            - old_summary.get("annual_burn_usd", 0), 2),
        "ghost_loc_delta": (
            new_summary.get("ghost_loc", 0)
            - old_summary.get("ghost_loc", 0)),
    }
