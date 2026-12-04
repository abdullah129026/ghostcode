"""Shared helpers for the GhostCode analysis engines."""

import os

# Aggregate cap on the source bytes read_sources holds at once (security
# pass 2026-12-04, F2): the walk caps each file at 1 MB, but 20,000
# such files would be ~20 GB in the API worker. 32 MB is far above any
# normal repo's source text and far below the host's memory.
MAX_TOTAL_SOURCE_BYTES = 32 * 1024 * 1024


class SourceTooLargeError(ValueError):
    """The repo's total source exceeds MAX_TOTAL_SOURCE_BYTES."""


def read_sources(root, records):
    """Map repo-relative path -> file bytes for every record we can read.

    Engines work off records, but a few checks (string references, body
    hashing) need the raw text. Missing files are skipped, never fatal.
    Raises SourceTooLargeError when the running total would pass the
    aggregate budget: the caller fails the analysis as repo_too_large
    instead of accumulating the whole repo in memory.
    """
    sources = {}
    total = 0
    for record in records:
        path = os.path.join(root, record["path"])
        try:
            with open(path, "rb") as handle:
                data = handle.read()
        except OSError:
            continue
        total += len(data)
        if total > MAX_TOTAL_SOURCE_BYTES:
            raise SourceTooLargeError(
                f"total source size exceeds {MAX_TOTAL_SOURCE_BYTES} bytes")
        sources[record["path"]] = data
    return sources
