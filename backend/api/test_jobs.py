"""Job worker tests: the pipeline runs on a fixture checkout, clones are
always cleaned up, and failures settle as job errors instead of raising."""

import os
import shutil
import subprocess
from unittest import mock

import pytest

from api import jobs
from api.jobs import JobFailed, JobStore, run_job
from ingest.walk import WalkError

FIXTURE = os.path.join(
    os.path.dirname(__file__), "..", "ingest", "fixtures", "py_app"
)


def _fake_clone_from_fixture(monkeypatch, record):
    def fake_clone(repo_url, dest):
        record["dest"] = dest
        for name in os.listdir(FIXTURE):
            src = os.path.join(FIXTURE, name)
            dst = os.path.join(dest, name)
            if os.path.isdir(src):
                shutil.copytree(src, dst)
            else:
                shutil.copy2(src, dst)

    monkeypatch.setattr(jobs, "_clone", fake_clone)


def test_successful_job_serves_fixture_report(monkeypatch):
    record = {}
    _fake_clone_from_fixture(monkeypatch, record)
    store = JobStore()
    job = store.create("https://github.com/acme/widgets.git")
    run_job(store, job.id)
    assert job.status == "done"
    assert job.report["schema"] == 2
    assert job.report["repo"] == "acme/widgets"
    assert job.report["summary"]["files"] > 0
    assert job.finished_at is not None
    # the clone never survives the job
    assert not os.path.exists(record["dest"])


def test_second_job_for_same_repo_carries_diff(monkeypatch):
    """V2 item 3: re-analyzing the same repo diffs against the last
    finished report for that repo label. The second clone drops the
    fixture's only file ghost, so the diff names exactly that file
    resolved and nothing else; the first job has no diff section."""
    calls = {"n": 0}

    def varying_clone(repo_url, dest):
        calls["n"] += 1
        for name in os.listdir(FIXTURE):
            src = os.path.join(FIXTURE, name)
            dst = os.path.join(dest, name)
            if os.path.isdir(src):
                shutil.copytree(src, dst)
            else:
                shutil.copy2(src, dst)
        if calls["n"] == 2:
            os.unlink(os.path.join(dest, "truly_dead.py"))

    monkeypatch.setattr(jobs, "_clone", varying_clone)
    store = JobStore()
    first = store.create("https://github.com/acme/widgets.git")
    run_job(store, first.id)
    assert first.status == "done"
    assert "diff" not in first.report
    second = store.create("https://github.com/acme/widgets.git")
    run_job(store, second.id)
    assert second.status == "done"
    diff = second.report["diff"]
    # truly_dead.py holds one unused def, so its deletion resolves the
    # file ghost and that symbol ghost, and nothing else.
    assert {(g["ghost_kind"], g["path"], g.get("name"))
            for g in diff["resolved_ghosts"]} == {
                ("file", "truly_dead.py", None),
                ("symbol", "truly_dead.py", "gone")}
    assert diff["new_ghosts"] == []
    assert diff["risk_moves"] == []
    assert diff["old_generated_at"] == first.report["generated_at"]


def test_reanalysis_trend_grows_across_jobs(monkeypatch):
    """V2 item 8: each finished analysis appends one trend point for
    the repo, so the second report's trend shows both runs and the
    ghost LOC drop from deleting the dead file."""
    calls = {"n": 0}

    def varying_clone(repo_url, dest):
        calls["n"] += 1
        for name in os.listdir(FIXTURE):
            src = os.path.join(FIXTURE, name)
            dst = os.path.join(dest, name)
            if os.path.isdir(src):
                shutil.copytree(src, dst)
            else:
                shutil.copy2(src, dst)
        if calls["n"] == 2:
            os.unlink(os.path.join(dest, "truly_dead.py"))

    monkeypatch.setattr(jobs, "_clone", varying_clone)
    store = JobStore()
    first = store.create("https://github.com/acme/widgets.git")
    run_job(store, first.id)
    assert len(first.report["trend"]) == 1
    second = store.create("https://github.com/acme/widgets.git")
    run_job(store, second.id)
    trend = second.report["trend"]
    assert len(trend) == 2
    assert trend[0]["ghost_loc"] == first.report["summary"]["ghost_loc"]
    assert trend[1]["ghost_loc"] == second.report["summary"]["ghost_loc"]
    assert trend[1]["ghost_loc"] < trend[0]["ghost_loc"]
    assert len(store.report_history(second.repo)) == 2


def test_history_is_capped_per_repo():
    from engines.report import TREND_CAP

    store = JobStore()
    for day in range(TREND_CAP + 5):
        store.remember_report("acme/widgets", {
            "generated_at": f"2026-01-01T00:00:{day:02d}+00:00",
            "summary": {"ghost_files": day, "ghost_symbols": 0,
                        "ghost_loc": day, "annual_burn_usd": day},
        })
    history = store.report_history("acme/widgets")
    assert len(history) == TREND_CAP
    assert history[-1]["ghost_files"] == TREND_CAP + 4


def test_clone_failure_settles_as_job_error(monkeypatch):
    def boom(repo_url, dest):
        raise JobFailed("clone_failed", "nope")

    monkeypatch.setattr(jobs, "_clone", boom)
    store = JobStore()
    job = store.create("https://github.com/acme/widgets.git")
    run_job(store, job.id)
    assert job.status == "error"
    assert job.error == {"code": "clone_failed", "message": "nope",
                         "phase": "ingest"}
    assert job.finished_at is not None


def test_unknown_job_id_is_noop():
    run_job(JobStore(), "0" * 32)  # must not raise


def test_store_evicts_oldest_first():
    store = JobStore(max_jobs=2)
    first = store.create("https://github.com/a/1.git")
    store.create("https://github.com/a/2.git")
    store.create("https://github.com/a/3.git")
    assert store.get(first.id) is None


def test_store_never_evicts_running_job():
    store = JobStore(max_jobs=2)
    running = store.create("https://github.com/a/1.git")
    running.status = "running"
    settled = store.create("https://github.com/a/2.git")
    store.create("https://github.com/a/3.git")
    assert store.get(running.id) is not None
    assert store.get(settled.id) is None


def test_store_grows_when_every_job_running():
    store = JobStore(max_jobs=1)
    first = store.create("https://github.com/a/1.git")
    first.status = "running"
    second = store.create("https://github.com/a/2.git")
    assert store.get(first.id) is first
    assert store.get(second.id) is second
    assert len(store._jobs) == 2


def test_clone_timeout_maps_to_clone_timeout(monkeypatch):
    monkeypatch.setattr(
        "subprocess.run",
        mock.Mock(side_effect=subprocess.TimeoutExpired("git clone", 120)),
    )
    with pytest.raises(JobFailed) as exc_info:
        jobs._clone("https://github.com/acme/widgets.git", "/tmp/nope")
    assert exc_info.value.code == "clone_timeout"
    assert "120" in exc_info.value.message


def test_clone_failure_truncates_stderr_to_300_chars(monkeypatch):
    proc = mock.Mock(returncode=128, stdout="", stderr="fatal: boom\n" * 100)
    monkeypatch.setattr("subprocess.run", mock.Mock(return_value=proc))
    with pytest.raises(JobFailed) as exc_info:
        jobs._clone("https://github.com/acme/widgets.git", "/tmp/nope")
    assert exc_info.value.code == "clone_failed"
    assert len(exc_info.value.message) <= 300
    assert exc_info.value.message.startswith("fatal: boom")


def test_pipeline_walk_error_maps_to_repo_too_large(monkeypatch):
    monkeypatch.setattr(
        jobs, "analyze", mock.Mock(side_effect=WalkError("cap exceeded"))
    )
    with pytest.raises(JobFailed) as exc_info:
        jobs._run_pipeline("/tmp/nope", "acme/widgets")
    assert exc_info.value.code == "repo_too_large"


def test_pipeline_oversize_sources_maps_to_repo_too_large(monkeypatch):
    """Security pass 2026-12-04 (F2): a repo whose total source passes
    the aggregate budget fails the job as repo_too_large, the same
    verdict as the walk cap, instead of a generic analysis failure."""
    from engines import SourceTooLargeError

    monkeypatch.setattr(
        jobs, "read_sources",
        mock.Mock(side_effect=SourceTooLargeError(
            "total source size exceeds 1024 bytes")),
    )
    with pytest.raises(JobFailed) as exc_info:
        jobs._run_pipeline(FIXTURE, "acme/widgets")
    assert exc_info.value.code == "repo_too_large"


def test_pipeline_oserror_maps_to_unreadable_checkout(monkeypatch):
    monkeypatch.setattr(
        jobs, "analyze", mock.Mock(side_effect=OSError("disk gone"))
    )
    with pytest.raises(JobFailed) as exc_info:
        jobs._run_pipeline("/tmp/nope", "acme/widgets")
    assert exc_info.value.code == "unreadable_checkout"


def test_pipeline_unexpected_error_settles_as_analysis_failed(monkeypatch):
    record = {}
    _fake_clone_from_fixture(monkeypatch, record)
    monkeypatch.setattr(
        jobs, "_run_pipeline", mock.Mock(side_effect=RuntimeError("boom"))
    )
    store = JobStore()
    job = store.create("https://github.com/acme/widgets.git")
    run_job(store, job.id)
    assert job.status == "error"
    assert job.error["code"] == "analysis_failed"
    assert job.error["message"] == "analysis failed unexpectedly"
    assert "boom" not in job.error["message"]
    assert job.finished_at is not None


def test_failed_job_names_the_phase_that_failed(monkeypatch):
    """V2 item 5: a failed job records which pipeline phase failed
    (ingest, graph, analyze, deliver), on the job and in its error."""
    record = {}
    _fake_clone_from_fixture(monkeypatch, record)
    monkeypatch.setattr(
        jobs, "build_graph", mock.Mock(side_effect=RuntimeError("boom"))
    )
    store = JobStore()
    job = store.create("https://github.com/acme/widgets.git")
    run_job(store, job.id)
    assert job.status == "error"
    assert job.phase == "graph"
    assert job.error["phase"] == "graph"


def test_clone_failure_is_an_ingest_phase_failure(monkeypatch):
    def boom(repo_url, dest):
        raise JobFailed("clone_failed", "nope")

    monkeypatch.setattr(jobs, "_clone", boom)
    store = JobStore()
    job = store.create("https://github.com/acme/widgets.git")
    run_job(store, job.id)
    assert job.phase == "ingest"
    assert job.error == {
        "code": "clone_failed", "message": "nope", "phase": "ingest",
    }


def test_successful_job_ends_in_deliver_phase(monkeypatch):
    record = {}
    _fake_clone_from_fixture(monkeypatch, record)
    store = JobStore()
    job = store.create("https://github.com/acme/widgets.git")
    run_job(store, job.id)
    assert job.status == "done"
    assert job.phase == "deliver"
