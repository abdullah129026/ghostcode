"""Tests for the shared engine helpers in engines/__init__.py."""

import pytest


def test_read_sources_skips_unreadable_file(tmp_path):
    """A record pointing at a file that no longer exists is skipped,
    not fatal: engines degrade, they don't crash the run."""
    from engines import read_sources

    records = [
        {"path": "live.py"},
        {"path": "gone.py"},
    ]
    (tmp_path / "live.py").write_text("def run():\n    pass\n")
    sources = read_sources(str(tmp_path), records)
    assert set(sources) == {"live.py"}


def test_read_sources_refuses_aggregate_over_budget(tmp_path, monkeypatch):
    """Security pass 2026-12-04 (F2): the walk caps each file at 1 MB
    but nothing bounds the total, so a repo of many 1 MB files can
    OOM the worker. Past the aggregate budget the read fails cleanly
    instead of accumulating."""
    import engines
    from engines import SourceTooLargeError, read_sources

    monkeypatch.setattr(engines, "MAX_TOTAL_SOURCE_BYTES", 1024)
    (tmp_path / "a.py").write_bytes(b"x" * 600)
    (tmp_path / "b.py").write_bytes(b"y" * 600)
    with pytest.raises(SourceTooLargeError):
        read_sources(str(tmp_path), [{"path": "a.py"}, {"path": "b.py"}])
