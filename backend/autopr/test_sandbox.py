import json
import os
import subprocess

import pytest

from autopr import sandbox
from autopr.sandbox import SandboxError, detect_runner, run_tests


def _fixture_repo(root, failing=False):
    os.makedirs(os.path.join(root, "pkg"))
    with open(os.path.join(root, "pkg", "__init__.py"), "w") as f:
        f.write("")
    with open(os.path.join(root, "pkg", "live.py"), "w") as f:
        f.write("def add(a, b):\n    return a + b\n")
    with open(os.path.join(root, "pkg", "dead.py"), "w") as f:
        f.write("def unused():\n    return 1\n")
    os.makedirs(os.path.join(root, "tests"))
    body = "def test_add():\n    from pkg.live import add\n    assert add(1, 2) == 3\n"
    if failing:
        body += "\ndef test_broken():\n    assert 1 == 2\n"
    # the scrubbed env must not leak the parent process's secrets
    body += (
        "\ndef test_no_secret_leak():\n"
        "    import os\n"
        "    assert 'GHOSTCODE_TEST_SECRET' not in os.environ\n"
    )
    with open(os.path.join(root, "tests", "test_live.py"), "w") as f:
        f.write(body)


def test_detect_runner_pytest(tmp_path):
    _fixture_repo(str(tmp_path))
    assert detect_runner(str(tmp_path)) == "pytest"


def test_detect_runner_none_for_empty_dir(tmp_path):
    assert detect_runner(str(tmp_path)) is None


def test_detect_runner_npm_when_binary_present(tmp_path, monkeypatch):
    pkg = {"name": "x", "scripts": {"test": "jest"}}
    with open(tmp_path / "package.json", "w") as f:
        json.dump(pkg, f)
    # wanted is npm and the binary is on PATH: the npm gate is the answer
    monkeypatch.setattr(
        sandbox.shutil, "which", lambda name: "/usr/bin/npm" if name == "npm" else None
    )
    assert detect_runner(str(tmp_path)) == "npm"


def test_detect_runner_npm_config_only(tmp_path):
    pkg = {"name": "x", "scripts": {"test": "jest"}}
    with open(tmp_path / "package.json", "w") as f:
        json.dump(pkg, f)
    # wanted is npm; binary presence decides the final answer
    assert sandbox._wanted_runner(str(tmp_path)) == "npm"


def test_run_tests_green(tmp_path, monkeypatch):
    monkeypatch.setenv("GHOSTCODE_TEST_SECRET", "shh")
    monkeypatch.setattr(sandbox, "SANDBOX_TIMEOUT", 120)
    _fixture_repo(str(tmp_path))
    passed, summary, tail = run_tests(str(tmp_path))
    assert passed is True
    assert "passed" in summary
    # raw output stays server-side: the summary is counts only
    assert "shh" not in summary


def test_run_tests_red(tmp_path, monkeypatch):
    monkeypatch.setattr(sandbox, "SANDBOX_TIMEOUT", 120)
    _fixture_repo(str(tmp_path), failing=True)
    passed, summary, _tail = run_tests(str(tmp_path))
    assert passed is False
    assert "exit code" in summary or "passed" in summary


def test_install_deps_failure_fails_the_gate(tmp_path, monkeypatch):
    # The pip-install branch of _install_deps was the only untested
    # branch in the gate: a repo whose deps cannot install must fail
    # the gate, never silently run against missing deps.
    (tmp_path / "requirements.txt").write_text("no-such-package-xyz\n")
    monkeypatch.setattr(
        sandbox,
        "_run",
        lambda argv, root, env, timeout, ctx=None: subprocess.CompletedProcess(
            argv, 1, stdout="", stderr="ERROR: no matching distribution"
        ),
    )
    with pytest.raises(SandboxError) as exc:
        sandbox._install_deps(str(tmp_path), "pytest", {})
    assert exc.value.code == "deps_install_failed"


def test_install_deps_timeout_fails_the_gate(tmp_path, monkeypatch):
    # A dependency install that hangs past SANDBOX_TIMEOUT used to raise
    # raw subprocess.TimeoutExpired out of run_tests, so the PR job
    # landed on the generic "pr_failed" code instead of a precise
    # deps_install_failed verdict. Both runners share the install path.
    (tmp_path / "requirements.txt").write_text("requests\n")
    (tmp_path / "package.json").write_text('{"name": "x"}')

    def _hang(argv, root, env, timeout, ctx=None):
        raise subprocess.TimeoutExpired(argv, timeout)

    monkeypatch.setattr(sandbox, "_run", _hang)
    for runner in ("pytest", "npm"):
        with pytest.raises(SandboxError) as exc:
            sandbox._install_deps(str(tmp_path), runner, {})
        assert exc.value.code == "deps_install_failed"
        assert "timed out" in exc.value.message


def test_install_deps_npm_failure_fails_the_gate(tmp_path, monkeypatch):
    # Mirror of the pip-install branch: a repo whose npm deps cannot
    # install must fail the gate, never silently run against missing deps.
    (tmp_path / "package.json").write_text('{"name": "x"}')
    monkeypatch.setattr(
        sandbox,
        "_run",
        lambda argv, root, env, timeout, ctx=None: subprocess.CompletedProcess(
            argv, 1, stdout="", stderr="npm ERR! 404 Not Found"
        ),
    )
    with pytest.raises(SandboxError) as exc:
        sandbox._install_deps(str(tmp_path), "npm", {})
    assert exc.value.code == "deps_install_failed"


def test_run_tests_npm_green(tmp_path, monkeypatch):
    # The npm gate had zero coverage: pin the install + test argv path
    # end to end (npm install, then npm test) without needing a real node.
    pkg = {"name": "x", "scripts": {"test": "jest"}}
    with open(tmp_path / "package.json", "w") as f:
        json.dump(pkg, f)
    monkeypatch.setattr(sandbox, "detect_runner", lambda root: "npm")
    monkeypatch.setattr(sandbox, "SANDBOX_TIMEOUT", 120)

    def _fake_run(argv, root, env, timeout, ctx=None):
        if argv[1] in ("ci", "install"):
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
        return subprocess.CompletedProcess(
            argv, 0, stdout="3 passed\n", stderr="")

    monkeypatch.setattr(sandbox, "_run", _fake_run)
    passed, summary, _tail = run_tests(str(tmp_path))
    assert passed is True
    assert summary == "npm: 3 passed"


def test_run_tests_no_suite(tmp_path):
    with pytest.raises(SandboxError) as exc:
        run_tests(str(tmp_path))
    assert exc.value.code == "no_test_suite"


def test_summarize_falls_back_to_exit_code_without_pass_count():
    # A run whose output has no "N passed" line (collection error, crash
    # before any test ran) still needs a summary: the exit code, not a
    # crash in the summarizer.
    proc = subprocess.CompletedProcess(
        ["pytest"], 1, stdout="ERROR: collection failed\n", stderr=""
    )
    assert sandbox._summarize("pytest", proc) == "pytest: exit code 1"


def test_run_tests_runner_unavailable_when_npm_missing(tmp_path, monkeypatch):
    # A JS repo on a host without node/npm must get the precise
    # runner_unavailable code, not the generic no_test_suite one: the
    # suite exists, the binary does not.
    (tmp_path / "package.json").write_text('{"name": "x"}')
    monkeypatch.setattr(sandbox.shutil, "which", lambda name: None)
    with pytest.raises(SandboxError) as exc:
        run_tests(str(tmp_path))
    assert exc.value.code == "runner_unavailable"


def test_run_tests_timeout_fails_the_gate(tmp_path, monkeypatch):
    # A test suite that runs past SANDBOX_TIMEOUT must surface as
    # tests_timeout, the same precise verdict the install path already
    # has, instead of raw TimeoutExpired escaping run_tests.
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_live.py").write_text(
        "def test_ok():\n    assert True\n"
    )
    monkeypatch.setattr(sandbox, "SANDBOX_TIMEOUT", 120)

    def _hang(argv, root, env, timeout, ctx=None):
        raise subprocess.TimeoutExpired(argv, timeout)

    monkeypatch.setattr(sandbox, "_run", _hang)
    with pytest.raises(SandboxError) as exc:
        run_tests(str(tmp_path))
    assert exc.value.code == "tests_timeout"


def test_sandbox_env_caps_fall_back_and_read(monkeypatch):
    """Garbage GHOSTCODE_SANDBOX_* must not crash the import (cf. api
    env tolerance, commit 3cc9d09, which missed this module). Reloading
    re-reads the env; the last block restores the pristine defaults so
    later tests see the same constants a fresh import would."""
    import importlib

    from autopr import sandbox as sb

    monkeypatch.setenv("GHOSTCODE_SANDBOX_TIMEOUT", "abc")
    monkeypatch.setenv("GHOSTCODE_SANDBOX_MEM_MB", "")
    importlib.reload(sb)
    assert (sb.SANDBOX_TIMEOUT, sb.SANDBOX_MEM_MB) == (600, 2048)
    monkeypatch.setenv("GHOSTCODE_SANDBOX_TIMEOUT", "30")
    monkeypatch.setenv("GHOSTCODE_SANDBOX_MEM_MB", "512")
    importlib.reload(sb)
    assert (sb.SANDBOX_TIMEOUT, sb.SANDBOX_MEM_MB) == (30, 512)
    monkeypatch.setenv("GHOSTCODE_SANDBOX_TIMEOUT", "600")
    monkeypatch.setenv("GHOSTCODE_SANDBOX_MEM_MB", "2048")
    importlib.reload(sb)
    assert (sb.SANDBOX_TIMEOUT, sb.SANDBOX_MEM_MB) == (600, 2048)


def test_run_caps_captured_output(tmp_path):
    """Security pass 2026-12-04 (F1): a printing test must not grow the
    API worker without bound. _run keeps only the tail of each stream
    (1 MB), so a ~2 MB flood is truncated to its end, not held whole."""
    import sys

    code = (
        "for i in range(20000): print(f'line {i} ' + 'x' * 100)"
    )
    proc = sandbox._run(
        [sys.executable, "-c", code], str(tmp_path),
        sandbox._scrubbed_env(str(tmp_path)), timeout=120)
    assert proc.returncode == 0
    assert len(proc.stdout.encode()) <= 1024 * 1024
    assert "line 19999" in proc.stdout  # the tail survives
    assert "line 0 " not in proc.stdout  # the head is discarded


def test_run_kills_detached_grandchild_on_timeout(tmp_path):
    """Security pass 2026-12-04 (F4): a test that backgrounds a child
    must not leave it running after the sandbox timeout kills the job.
    The grandchild shares the job's process group, so killing the
    group on timeout takes it too."""
    import sys
    import time

    (tmp_path / "grandchild.py").write_text(
        "import os, time\n"
        "here = os.path.dirname(os.path.abspath(__file__))\n"
        "open(os.path.join(here, 'grandchild.pid'), 'w').write(str(os.getpid()))\n"
        "for _ in range(300):\n"
        "    with open(os.path.join(here, 'beat'), 'a') as f:\n"
        "        f.write('beat\\n')\n"
        "    time.sleep(0.2)\n")
    (tmp_path / "spawner.py").write_text(
        "import subprocess, sys, time\n"
        "subprocess.Popen([sys.executable, 'grandchild.py'])\n"
        "time.sleep(30)\n")
    with pytest.raises(subprocess.TimeoutExpired):
        sandbox._run(
            [sys.executable, "spawner.py"], str(tmp_path),
            sandbox._scrubbed_env(str(tmp_path)), timeout=2)
    pid = int((tmp_path / "grandchild.pid").read_text())
    time.sleep(1)
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)
    size_then = (tmp_path / "beat").stat().st_size
    time.sleep(1)
    assert (tmp_path / "beat").stat().st_size == size_then


def test_child_limits_apply_rlimits_in_subprocess():
    """_child_limits is the sandbox's core isolation guarantee, so it
    must be proven in a real child process, never in-process (it would
    clamp the test runner itself). The child reports its own RLIMIT_AS
    soft cap; it must be the configured 2048 MB."""
    import sys

    code = (
        "import resource;"
        "print(resource.getrlimit(resource.RLIMIT_AS)[0])"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True,
        preexec_fn=sandbox._child_limits(),
    )
    assert proc.returncode == 0, proc.stderr
    assert int(proc.stdout.strip()) == sandbox.SANDBOX_MEM_MB * 1024 * 1024


def test_launcher_failure_fails_closed(tmp_path, monkeypatch):
    """Security pass 2026-12-24: with a launcher configured, a launcher
    that cannot start must fail the gate, never fall back to running
    untrusted tests as the API user."""
    _fixture_repo(str(tmp_path))
    monkeypatch.setenv(
        "GHOSTCODE_SANDBOX_LAUNCHER", "/nonexistent/ghostcode-sandbox-launch"
    )
    with pytest.raises(sandbox.SandboxError) as exc:
        run_tests(str(tmp_path))
    assert exc.value.code == "sandbox_unavailable"


def test_sandbox_uid_slots_are_unique_and_released():
    first = sandbox._acquire_uid()
    second = sandbox._acquire_uid()
    try:
        assert first != second
        assert 20000 <= first <= 20063
        assert 20000 <= second <= 20063
    finally:
        sandbox._release_uid(first)
        sandbox._release_uid(second)
    # released slots are reusable, none leak
    again = sandbox._acquire_uid()
    sandbox._release_uid(again)


@pytest.mark.skipif(
    os.geteuid() != 0,
    reason="real UID-drop proof needs root to install the setuid "
           "launcher; CI runs unprivileged and covers the wrap/fail-"
           "closed paths instead",
)
def test_launcher_drops_to_per_job_uid(tmp_path, monkeypatch):
    """End to end with the real C launcher through sandbox._run:
    untrusted code runs as a per-job UID, cannot read a 0600 canary
    owned by the API side, cannot read the parent process environ,
    and sees a scrubbed env. (Direct _run, not run_tests: the venv
    python under $HOME is not traversable by the sandbox UID, while
    the image python at /usr/local/bin is.)"""
    import shutil as _shutil
    import tempfile

    if not _shutil.which("gcc"):
        pytest.skip("gcc not available to build the launcher")
    launcher = str(tmp_path / "ghostcode-sandbox-launch")
    subprocess.run(
        ["gcc", "-O2", "-Wall", "-Wextra", "-Werror", "-o", launcher,
         os.path.join(os.path.dirname(__file__), "sandbox_launch.c")],
        check=True, capture_output=True, text=True,
    )
    os.chmod(launcher, 0o4755)

    workspace = tempfile.mkdtemp(prefix="ghostcode-pr-")
    home = tempfile.mkdtemp(prefix="ghostcode-sandbox-home-")
    canary = "/tmp/ghostcode-canary-test"
    uid = sandbox._acquire_uid()
    try:
        with open(canary, "w") as f:
            f.write("CANARY")
        os.chmod(canary, 0o600)
        with open(os.path.join(workspace, "app.py"), "w") as f:
            f.write("X = 1\n")
        monkeypatch.setenv("GHOSTCODE_TEST_SECRET", "shh")
        ctx = {"launcher": launcher, "uid": uid,
               "root": workspace, "home": home}
        script = (
            "set -e; "
            "u=$(id -u); [ \"$u\" -ge 20000 ] && [ \"$u\" -le 20063 ]; "
            "[ \"$u\" != \"" + str(os.getuid()) + "\" ]; "
            "if cat /tmp/ghostcode-canary-test 2>/dev/null; then exit 3; fi; "
            "if cat /proc/" + str(os.getpid()) + "/environ >/dev/null 2>&1; "
            "then exit 4; fi; "
            "[ -z \"$GHOSTCODE_TEST_SECRET\" ]; "
            "echo made > made.txt; echo uid=$u"
        )
        proc = sandbox._run(
            ["/bin/sh", "-c", script], workspace,
            sandbox._scrubbed_env(home), timeout=30,
            ctx=ctx, prepare=True,
        )
        assert proc.returncode == 0, proc.stderr
        assert "uid=" in proc.stdout
        made = os.stat(os.path.join(workspace, "made.txt"))
        assert made.st_uid == uid
        assert made.st_gid == 10001  # API group keeps push/delete access
        assert made.st_mode & 0o007 == 0  # world gets nothing
    finally:
        sandbox._release_uid(uid)
        _shutil.rmtree(workspace, ignore_errors=True)
        _shutil.rmtree(home, ignore_errors=True)
        if os.path.exists(canary):
            os.remove(canary)


def test_reap_uid_invokes_launcher_and_reports_failure(monkeypatch):
    calls = []

    class _Proc:
        returncode = 0

    def fake_run(argv, **kwargs):
        calls.append(argv)
        return _Proc()

    monkeypatch.setattr(sandbox.subprocess, "run", fake_run)
    ctx = {"launcher": "/launcher", "uid": 20000,
           "root": "/tmp/ghostcode-pr-x", "home": "/tmp/ghostcode-sandbox-home-x"}
    assert sandbox._reap_uid(ctx) is True
    assert calls == [["/launcher", "20000", "/tmp/ghostcode-pr-x",
                      "/tmp/ghostcode-sandbox-home-x",
                      "--reap", "--", "/bin/true"]]

    _Proc.returncode = 126
    assert sandbox._reap_uid(ctx) is False
