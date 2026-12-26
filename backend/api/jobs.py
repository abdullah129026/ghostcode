"""Analysis jobs: clone a repo, run the pipeline, always clean up.

POST /analyze returns 202 immediately and the work happens on a daemon
thread (0.2 baked in now: analysis outgrows request timeouts). Job state
is in-memory, so a restart drops running jobs; finished jobs are capped
and the oldest are evicted. The clone lives in a tempdir that is removed
when the job settles, success or failure.
"""

import logging
import os
import subprocess
import tempfile
import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone

from engines import SourceTooLargeError, read_sources
from engines.report import TREND_CAP, build_report, trend_point
from ingest.cli import analyze
from ingest.graph import add_resolved_edges, build_graph
from ingest.walk import WalkError
from ingest.workspaces import detect_workspaces

from .security import env_int, repo_label

log = logging.getLogger("ghostcode.jobs")

CLONE_TIMEOUT = env_int("GHOSTCODE_CLONE_TIMEOUT", 120)
MAX_JOBS = env_int("GHOSTCODE_MAX_JOBS", 100)


class JobFailed(Exception):
    """A job-settling failure with an API-facing code and message."""

    def __init__(self, code: str, message: str, phase: str | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.phase = phase


@dataclass
class Job:
    id: str
    repo_url: str  # canonical https URL, credential-free by construction
    repo: str  # "owner/repo" label, safe for logs and the UI
    status: str = "queued"
    created_at: datetime = field(
        default_factory=lambda: datetime.now(timezone.utc)
    )
    started_at: datetime | None = None
    finished_at: datetime | None = None
    report: dict | None = None
    error: dict | None = None
    # Pipeline phase last entered: ingest, graph, analyze, deliver
    # (v2 item 5). A failed job names the phase that failed instead of
    # settling as a bare error.
    phase: str | None = None


class JobStore:
    """Thread-safe in-memory job registry with oldest-first eviction."""

    def __init__(self, max_jobs: int = MAX_JOBS):
        self._jobs: dict[str, Job] = {}
        self._lock = threading.Lock()
        self._max_jobs = max_jobs
        # Last finished report per repo label, so a re-analysis can carry
        # a "diff" section (v2 item 3). Bounded like the job registry:
        # one entry per distinct repo, oldest dropped past the cap.
        self._latest_by_repo: dict[str, dict] = {}
        # Summary trend points per repo label (v2 item 8), oldest
        # first, capped per repo and evicted with the latest report.
        self._history_by_repo: dict[str, list[dict]] = {}

    def latest_report(self, repo: str) -> dict | None:
        """The last finished report for this repo label, if any."""
        with self._lock:
            return self._latest_by_repo.get(repo)

    def report_history(self, repo: str) -> list[dict]:
        """Prior trend points for this repo label, oldest first."""
        with self._lock:
            return list(self._history_by_repo.get(repo, []))

    def remember_report(self, repo: str, report: dict) -> None:
        with self._lock:
            self._latest_by_repo[repo] = report
            history = self._history_by_repo.setdefault(repo, [])
            history.append(trend_point(report))
            del history[:-TREND_CAP]
            while len(self._latest_by_repo) > self._max_jobs:
                oldest = next(iter(self._latest_by_repo))
                del self._latest_by_repo[oldest]
                self._history_by_repo.pop(oldest, None)

    def create(self, repo_url: str) -> Job:
        job = Job(
            id=uuid.uuid4().hex, repo_url=repo_url, repo=repo_label(repo_url)
        )
        with self._lock:
            self._jobs[job.id] = job
            while len(self._jobs) > self._max_jobs:
                # never evict a running job: its poll URL is live and its
                # report is being computed. If every job is running, the
                # store grows until one settles (bounded by the clone
                # timeout and the walk caps, so this is temporary).
                candidates = [
                    j
                    for j in self._jobs.values()
                    if j.status != "running" and j.id != job.id
                ]
                if not candidates:
                    break
                oldest = min(candidates, key=lambda j: j.created_at)
                del self._jobs[oldest.id]
        return job

    def get(self, job_id: str) -> Job | None:
        with self._lock:
            return self._jobs.get(job_id)


def _clone(repo_url: str, dest: str) -> None:
    """Shallow single-branch clone. Raises JobFailed on any failure."""
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
    try:
        proc = subprocess.run(
            [
                "git", "clone", "--depth", "1", "--single-branch",
                "--no-tags", "--", repo_url, dest,
            ],
            capture_output=True,
            text=True,
            timeout=CLONE_TIMEOUT,
            env=env,
        )
    except subprocess.TimeoutExpired:
        raise JobFailed(
            "clone_timeout", f"clone took longer than {CLONE_TIMEOUT}s"
        )
    if proc.returncode != 0:
        # stderr can echo the URL; ours never carries credentials, and the
        # message is still truncated before it reaches the client.
        detail = "; ".join((proc.stderr or "git clone failed").splitlines())
        raise JobFailed("clone_failed", detail[:300] or "git clone failed")


def _run_pipeline(root: str, label: str, previous_report=None,
                  on_phase=None, history=None) -> dict:
    def enter(phase):
        if on_phase is not None:
            on_phase(phase)

    enter("ingest")
    try:
        records = analyze(root)
    except WalkError as exc:
        raise JobFailed("repo_too_large", str(exc))
    except OSError as exc:
        raise JobFailed(
            "unreadable_checkout", f"could not read cloned repo: {exc}"
        )
    enter("graph")
    graph = build_graph(records)
    add_resolved_edges(graph, records, root)
    enter("analyze")
    try:
        sources = read_sources(root, records)
    except SourceTooLargeError as exc:
        raise JobFailed("repo_too_large", str(exc))
    enter("deliver")
    return build_report(
        records, graph, sources, repo_label=label,
        previous_report=previous_report,
        workspaces=detect_workspaces(root),
        history=history,
        root=root,
    )


def run_job(store: JobStore, job_id: str) -> None:
    """Worker entrypoint: settle one job. Never raises, never leaks a clone."""
    job = store.get(job_id)
    if job is None:
        return
    job.status = "running"
    job.started_at = datetime.now(timezone.utc)
    log.info("job started job_id=%s repo=%s", job.id, job.repo)
    try:
        # ponytail: the clone download itself is uncapped (a partial clone
        # would starve the analysis of file contents); the walk's file caps
        # bound the analysis and the clone timeout bounds the download.
        # Revisit if giant repos show up in practice.
        job.phase = "ingest"
        with tempfile.TemporaryDirectory(prefix="ghostcode-") as tmp:
            _clone(job.repo_url, tmp)
            previous = store.latest_report(job.repo)
            job.report = _run_pipeline(
                tmp, job.repo, previous,
                on_phase=lambda phase: setattr(job, "phase", phase),
                history=store.report_history(job.repo),
            )
        job.status = "done"
        store.remember_report(job.repo, job.report)
        log.info("job done job_id=%s repo=%s", job.id, job.repo)
    except JobFailed as exc:
        job.status = "error"
        job.error = {
            "code": exc.code,
            "message": exc.message,
            "phase": exc.phase or job.phase,
        }
        log.info(
            "job error job_id=%s repo=%s code=%s", job.id, job.repo, exc.code
        )
    except Exception:
        log.exception("job crashed job_id=%s repo=%s", job.id, job.repo)
        job.status = "error"
        job.error = {
            "code": "analysis_failed",
            "message": "analysis failed unexpectedly",
            "phase": job.phase,
        }
    finally:
        job.finished_at = datetime.now(timezone.utc)
