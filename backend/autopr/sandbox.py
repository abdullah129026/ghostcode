"""Sandboxed test runs: the gate an auto-PR never skips.

Untrusted repo code runs here, so this module is paranoid on purpose:

- fresh scrubbed environment: only PATH, HOME (a throwaway dir), LANG,
  CI and a few build-tool flags survive. Every *TOKEN*, *SECRET*,
  *KEY* and GHOSTCODE_* variable is gone by construction.
- resource limits via setrlimit: CPU time, address space, max file
  size, process count. A fork bomb or a memory hog dies in the child,
  not on the host.
- no shell, argv only, cwd pinned to the clone, wall-clock timeout on
  every command.
- the API never sees raw test output (assertion diffs can contain
  source lines); it gets a one-line verdict, counts only.

- per-job UID boundary (security pass 2026-12-24): in the Docker
  image, GHOSTCODE_SANDBOX_LAUNCHER points at a setuid launcher
  (sandbox_launch.c) that drops every untrusted command to its own
  UID (20000-20063, one slot per running job), no supplementary
  groups, no_new_privs, env re-scrubbed, extra fds closed. Untrusted
  code therefore cannot read the API process's /proc environ or
  cmdline, another job's clone, or a concurrent job's git push. If
  the launcher is configured but fails, the gate fails closed; it
  never falls back to running tests as the API user. Outside the
  image (dev/CI, no launcher configured) commands run as the current
  user, which is a dev convenience, not the deployed boundary.

Known residual risk, stated plainly: the sandbox does not isolate the
network (no netns without privileges on the free tier), so dependency
installs and test runs can reach the internet and the API on
localhost. A detached grandchild that setsid()s keeps its job UID
until the launcher reaps every process of that UID at job end; the
UID slot is released only after a successful reap, so a survivor
cannot inherit the next job that reuses the UID. The
upgrade path is a real container boundary (Docker/gVisor) when the
project outgrows $0. See docs/adr/0001-auto-pr-sandbox.md.
"""

import logging
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading

from api.security import env_int

log = logging.getLogger("ghostcode.autopr.sandbox")

# ponytail: reuse api.security.env_int (stdlib-only, no import cycle):
# a mistyped operator value used to raise ValueError at import and take
# the whole API down at boot; now it logs a warning and uses the default.
SANDBOX_TIMEOUT = env_int("GHOSTCODE_SANDBOX_TIMEOUT", 600)
SANDBOX_MEM_MB = env_int("GHOSTCODE_SANDBOX_MEM_MB", 2048)
LOG_TAIL_LINES = 40
# Bytes of child output the parent keeps per stream. A printing test
# can otherwise grow the API worker without bound (security pass
# 2026-12-04, F1); the tail contract below only needs the end of it.
_CAPTURE_LIMIT = 1024 * 1024

# Per-job sandbox UIDs, allocated for the duration of one run_tests
# call so concurrent jobs never share an identity (a shared sandbox
# UID would let one job's tests read or tamper with another's clone).
_SANDBOX_UIDS = range(20000, 20064)
_uid_lock = threading.Lock()
_uids_in_use: set = set()


def _launcher() -> str:
    return os.environ.get("GHOSTCODE_SANDBOX_LAUNCHER", "")


def _acquire_uid() -> int:
    with _uid_lock:
        for uid in _SANDBOX_UIDS:
            if uid not in _uids_in_use:
                _uids_in_use.add(uid)
                return uid
    raise SandboxError(
        "sandbox_unavailable", "all sandbox UID slots are in use"
    )


def _release_uid(uid) -> None:
    if uid is None:
        return
    with _uid_lock:
        _uids_in_use.discard(uid)


def _reap_uid(ctx) -> bool:
    """Kill surviving job-UID processes via the launcher (the API user
    cannot signal another UID). False means the slot stays allocated:
    leaking a slot is safe, reusing a live UID is not."""
    try:
        proc = subprocess.run(
            [ctx["launcher"], str(ctx["uid"]), ctx["root"], ctx["home"],
             "--reap", "--", "/bin/true"],
            check=False, capture_output=True, timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        log.warning("sandbox reap failed uid=%s", ctx["uid"])
        return False
    if proc.returncode != 0:
        log.warning("sandbox reap failed uid=%s rc=%s",
                    ctx["uid"], proc.returncode)
        return False
    return True


def _wrap(argv: list, ctx, prepare: bool = False) -> list:
    """Prefix argv with the setuid launcher when one is configured."""
    if not ctx:
        return argv
    wrapped = [ctx["launcher"], str(ctx["uid"]), ctx["root"], ctx["home"]]
    if prepare:
        wrapped.append("--prepare")
    return [*wrapped, "--", *argv]


_PYTEST_MARKERS = (
    "pytest.ini",
    "tox.ini",
    "setup.cfg",
    "pyproject.toml",
    "tests",
    "test",
)
_PY_REQUIREMENTS = (
    "requirements.txt",
    "requirements-test.txt",
    "requirements_test.txt",
    "dev-requirements.txt",
)
_PASSED_RE = re.compile(r"(\d+)\s+passed")


class SandboxError(Exception):
    """A sandbox failure, with an API-facing code and message."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _wanted_runner(root: str) -> str | None:
    """Which test runner the repo looks like it wants, config-only."""
    if any(os.path.exists(os.path.join(root, m)) for m in _PYTEST_MARKERS):
        return "pytest"
    pkg = os.path.join(root, "package.json")
    if os.path.exists(pkg):
        return "npm"
    return None


def detect_runner(root: str) -> str | None:
    """Runner name whose config exists AND whose binary is on PATH."""
    wanted = _wanted_runner(root)
    if wanted == "pytest" and shutil.which(sys.executable):
        return "pytest"
    if wanted == "npm" and shutil.which("npm"):
        return "npm"
    return None


def _child_limits():
    """preexec_fn: clamp the child before it execs. Fail closed."""
    def _inner():
        import resource

        try:
            resource.setrlimit(
                resource.RLIMIT_CPU, (SANDBOX_TIMEOUT, SANDBOX_TIMEOUT + 30)
            )
            mem = SANDBOX_MEM_MB * 1024 * 1024
            resource.setrlimit(resource.RLIMIT_AS, (mem, mem))
            resource.setrlimit(
                resource.RLIMIT_FSIZE, (512 * 1024 * 1024, 512 * 1024 * 1024)
            )
            if hasattr(resource, "RLIMIT_NPROC"):
                resource.setrlimit(resource.RLIMIT_NPROC, (256, 256))
        except (OSError, ValueError) as exc:
            os.write(2, f"sandbox limits failed: {exc}\n".encode())
            os._exit(127)

    return _inner


def _scrubbed_env(home: str) -> dict:
    # ponytail: build the env from scratch instead of filtering
    # os.environ; allowlisting beats denylisting for secrets.
    return {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "HOME": home,
        "LANG": "C.UTF-8",
        "CI": "true",
        "GIT_TERMINAL_PROMPT": "0",
        "PIP_NO_CACHE_DIR": "1",
        "PIP_DISABLE_PIP_VERSION_CHECK": "1",
        "NPM_CONFIG_AUDIT": "false",
        "NPM_CONFIG_FUND": "false",
    }


def _drain(stream, sink: bytearray) -> None:
    """Drain one pipe, keeping only the last _CAPTURE_LIMIT bytes.

    The head is discarded, not the tail: _tail() and the pass-count
    summary only ever read the end of the output."""
    try:
        while True:
            chunk = stream.read(65536)
            if not chunk:
                break
            sink.extend(chunk)
            if len(sink) > _CAPTURE_LIMIT:
                del sink[:len(sink) - _CAPTURE_LIMIT]
    finally:
        stream.close()


def _run(argv: list, root: str, env: dict, timeout: int,
         ctx=None, prepare: bool = False) -> subprocess.CompletedProcess:
    """Run a sandboxed command with bounded output capture.

    The child runs in its own process group (start_new_session), so a
    timeout kills the whole group: a test that backgrounds a child
    must not outlive the job (security pass 2026-12-04, F4). A
    grandchild that calls setsid() itself still escapes the group
    kill; that needs a cgroup, which the $0 host does not offer.
    """
    try:
        proc = subprocess.Popen(
            _wrap(argv, ctx, prepare),
            cwd=root,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
            preexec_fn=_child_limits(),
        )
    except OSError as exc:
        if ctx:
            # Fail closed: a configured launcher that cannot run must
            # never degrade into tests running as the API user.
            raise SandboxError(
                "sandbox_unavailable",
                "sandbox launcher could not start; refusing to run "
                "untrusted tests as the API user",
            ) from exc
        raise
    out, err = bytearray(), bytearray()
    readers = [
        threading.Thread(target=_drain, args=(proc.stdout, out),
                         daemon=True),
        threading.Thread(target=_drain, args=(proc.stderr, err),
                         daemon=True),
    ]
    for reader in readers:
        reader.start()
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass  # the child (and its group) already died
        proc.wait()
        raise
    for reader in readers:
        reader.join()
    return subprocess.CompletedProcess(
        argv, proc.returncode,
        out.decode("utf-8", "replace"), err.decode("utf-8", "replace"))


def _tail(proc: subprocess.CompletedProcess) -> str:
    out = (proc.stdout or "") + (proc.stderr or "")
    return "\n".join(out.splitlines()[-LOG_TAIL_LINES:])


def _install(argv: list, root: str, env: dict, label: str,
             ctx=None) -> subprocess.CompletedProcess:
    """One dependency install, with its wall-clock timeout converted to
    a gate verdict: a hung install is a failed gate, not a crash."""
    try:
        return _run(argv, root, env, SANDBOX_TIMEOUT, ctx)
    except subprocess.TimeoutExpired:
        raise SandboxError(
            "deps_install_failed",
            f"{label} timed out after {SANDBOX_TIMEOUT}s",
        )


def _install_deps(root: str, runner: str, env: dict, ctx=None) -> None:
    """Best-effort dependency install inside the sandbox.

    A repo whose deps cannot install cannot produce a trustworthy
    green run, so an install failure fails the gate instead of being
    skipped over.
    """
    if runner == "pytest":
        reqs = [
            os.path.join(root, name)
            for name in _PY_REQUIREMENTS
            if os.path.exists(os.path.join(root, name))
        ]
        for req in reqs:
            proc = _install(
                [sys.executable, "-m", "pip", "install", "-r", req],
                root,
                env,
                f"pip install for {os.path.basename(req)}",
                ctx,
            )
            if proc.returncode != 0:
                raise SandboxError(
                    "deps_install_failed",
                    f"pip install failed for {os.path.basename(req)}",
                )
    else:
        lock = os.path.join(root, "package-lock.json")
        argv = (
            ["npm", "ci", "--no-audit", "--no-fund"]
            if os.path.exists(lock)
            else ["npm", "install", "--no-audit", "--no-fund"]
        )
        proc = _install(argv, root, env, "npm install", ctx)
        if proc.returncode != 0:
            raise SandboxError("deps_install_failed", "npm install failed")


def _summarize(runner: str, proc: subprocess.CompletedProcess) -> str:
    match = _PASSED_RE.search(proc.stdout or "")
    if match:
        return f"{runner}: {match.group(1)} passed"
    return f"{runner}: exit code {proc.returncode}"


def run_tests(root: str) -> tuple[bool, str, str]:
    """Run the repo's test suite in the sandbox.

    Returns (passed, summary, log_tail). summary is API-safe (counts
    only); log_tail stays server-side. Raises SandboxError when the
    gate cannot run or times out.
    """
    wanted = _wanted_runner(root)
    runner = detect_runner(root)
    if runner is None:
        if wanted == "npm":
            raise SandboxError(
                "runner_unavailable",
                "repo has a JS test script but node/npm is not installed",
            )
        raise SandboxError(
            "no_test_suite",
            "no pytest or npm test suite found; the auto-PR gate needs "
            "a runnable test suite",
        )
    home = tempfile.mkdtemp(prefix="ghostcode-sandbox-home-")
    env = _scrubbed_env(home)
    ctx = None
    uid = None
    try:
        launcher = _launcher()
        if launcher:
            uid = _acquire_uid()
            ctx = {"launcher": launcher, "uid": uid,
                   "root": root, "home": home}
            # Hand the fresh clone + home to the job UID once, before
            # any untrusted code runs. A nonzero exit fails the gate.
            prep = _run(["/bin/true"], root, env, SANDBOX_TIMEOUT,
                        ctx, prepare=True)
            if prep.returncode != 0:
                raise SandboxError(
                    "sandbox_unavailable",
                    "sandbox launcher could not prepare the workspace; "
                    "refusing to run untrusted tests as the API user",
                )
        log.info("sandbox installing deps runner=%s", runner)
        _install_deps(root, runner, env, ctx)
        if runner == "pytest":
            argv = [
                sys.executable,
                "-m",
                "pytest",
                "-q",
                "-p",
                "no:cacheprovider",
            ]
        else:
            argv = ["npm", "test", "--silent"]
        log.info("sandbox running tests runner=%s", runner)
        try:
            proc = _run(argv, root, env, SANDBOX_TIMEOUT, ctx)
        except subprocess.TimeoutExpired:
            raise SandboxError(
                "tests_timeout",
                f"test suite ran longer than {SANDBOX_TIMEOUT}s",
            )
        tail = _tail(proc)
        summary = _summarize(runner, proc)
        log.info("sandbox finished runner=%s passed=%s", runner, proc.returncode == 0)
        return proc.returncode == 0, summary, tail
    finally:
        if ctx is None or _reap_uid(ctx):
            _release_uid(uid)
        shutil.rmtree(home, ignore_errors=True)
