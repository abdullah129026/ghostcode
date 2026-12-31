import os
import subprocess
from pathlib import Path
from urllib.parse import quote

import pytest

from autopr import github_pr
from autopr.github_pr import (
    GitError,
    PrError,
    _clone,
    create_delete_commit,
    open_pull_request,
    pr_body,
    push_branch,
)

TOKEN = "ghp_testtoken123"


def _git(args, cwd):
    subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    )


@pytest.fixture()
def origin(tmp_path):
    """A local bare repo playing the role of github.com."""
    bare = tmp_path / "origin.git"
    _git(["init", "--bare", str(bare)], cwd=str(tmp_path))
    work = tmp_path / "work"
    work.mkdir()
    _git(["init"], cwd=str(work))
    _git(["config", "user.email", "t@t.t"], cwd=str(work))
    _git(["config", "user.name", "t"], cwd=str(work))
    (work / "live.py").write_text("X = 1\n")
    (work / "dead.py").write_text("Y = 2\n")
    _git(["add", "-A"], cwd=str(work))
    _git(["commit", "-m", "init"], cwd=str(work))
    _git(["branch", "-M", "main"], cwd=str(work))
    _git(["remote", "add", "origin", str(bare)], cwd=str(work))
    _git(["push", "-u", "origin", "main"], cwd=str(work))
    # a real host points HEAD at the default branch; do the same
    subprocess.run(
        ["git", "--git-dir", str(bare), "symbolic-ref",
         "HEAD", "refs/heads/main"],
        check=True,
        capture_output=True,
    )
    return bare


def _refs(bare):
    out = subprocess.run(
        ["git", "--git-dir", str(bare), "show-ref"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return out


def test_clone_branch_delete_push_local(origin, tmp_path):
    dest = str(tmp_path / "clone")
    _clone(f"file://{origin}", dest)
    create_delete_commit(
        dest, [{"path": "dead.py", "loc": 1}], "ghostcode/test-1"
    )
    assert not os.path.exists(os.path.join(dest, "dead.py"))
    push_branch(dest, "ghostcode/test-1", f"file://{origin}", TOKEN)
    assert "refs/heads/ghostcode/test-1" in _refs(origin)


def test_create_delete_commit_rejects_path_escape(origin, tmp_path):
    dest = str(tmp_path / "clone")
    _clone(f"file://{origin}", dest)
    with pytest.raises(GitError) as exc:
        create_delete_commit(
            dest, [{"path": "../evil.py", "loc": 1}], "ghostcode/evil"
        )
    assert exc.value.code == "invalid_file"


def test_create_delete_commit_rejects_missing_file(origin, tmp_path):
    dest = str(tmp_path / "clone")
    _clone(f"file://{origin}", dest)
    with pytest.raises(GitError) as exc:
        create_delete_commit(
            dest, [{"path": "nope.py", "loc": 1}], "ghostcode/nope"
        )
    assert exc.value.code == "file_missing"


def test_clone_repo_clones_anonymously(monkeypatch):
    """The clone must never carry the token: git stores the clone URL
    in .git/config, and the repo's own test suite runs inside that
    clone next (security pass, WEB-PROTOCOL-AND-AUTH F1)."""
    seen = {}

    def fake_clone(url, dest, token=""):
        seen["url"] = url
        seen["token"] = token

    monkeypatch.setattr(github_pr, "_clone", fake_clone)
    github_pr.clone_repo("https://github.com/o/r.git", "/tmp/dest")
    assert seen["url"] == "https://github.com/o/r.git"
    assert TOKEN not in seen["url"]
    assert seen["token"] == ""


def _free_port() -> int:
    """A loopback port no one is listening on right now."""
    import socket

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def test_clone_repo_leaves_no_credential_in_config(origin, tmp_path):
    """End to end over loopback git://: a real clone stores the plain
    URL in .git/config, so nothing the repo's own tests run can read a
    token from the clone. git daemon serves the smart protocol, which
    is what the --depth 1 clone needs (dumb HTTP refuses shallow)."""
    port = _free_port()
    daemon = subprocess.Popen(
        ["git", "daemon", f"--port={port}", "--listen=127.0.0.1",
         f"--base-path={tmp_path}", "--export-all", "--reuseaddr"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        # git daemon binds asynchronously; wait until it accepts.
        import socket
        import time

        deadline = time.time() + 10
        while True:
            try:
                with socket.create_connection(("127.0.0.1", port), 1):
                    break
            except OSError:
                if time.time() > deadline:
                    raise
                time.sleep(0.1)
        url = f"git://127.0.0.1:{port}/origin.git"
        dest = str(tmp_path / "clone")
        github_pr.clone_repo(url, dest)
        config = (Path(dest) / ".git" / "config").read_text()
        assert TOKEN not in config
        assert quote(TOKEN, safe="") not in config
        out = subprocess.run(
            ["git", "config", "remote.origin.url"],
            cwd=dest, capture_output=True, text=True, check=True,
        ).stdout.strip()
        assert out == url
    finally:
        daemon.terminate()
        daemon.wait(timeout=10)


def test_git_errors_redact_the_token(monkeypatch):
    class _Hang:
        def __init__(self):
            self.calls = 0

        def communicate(self, timeout=None):
            self.calls += 1
            if self.calls == 1:
                raise subprocess.TimeoutExpired("git", 1)
            return "", "" 

        def kill(self):
            pass

    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: _Hang())
    with pytest.raises(GitError) as exc:
        github_pr._git(["clone", TOKEN], cwd="/tmp", token=TOKEN)
    assert TOKEN not in exc.value.message


class _FakePr:
    html_url = "https://github.com/o/r/pull/7"


class _FakeRepo:
    default_branch = "main"

    def create_pull(self, **kwargs):
        assert kwargs["head"] == "ghostcode/x"
        assert kwargs["base"] == "main"
        assert "dead.py" in kwargs["body"]
        return _FakePr()


class _FakeGithub:
    def __init__(self, auth=None):
        pass

    def get_repo(self, name):
        assert name == "o/r"
        return _FakeRepo()

    def close(self):
        pass


def test_open_pull_request_returns_url(monkeypatch):
    monkeypatch.setattr(github_pr, "Github", _FakeGithub)
    url = open_pull_request(
        TOKEN,
        "o/r",
        "ghostcode/x",
        [{"path": "dead.py", "loc": 12, "annual_saving_usd": 4.5,
          "reasons": ["entire file is unreferenced"]}],
        "pytest: 3 passed",
    )
    assert url == "https://github.com/o/r/pull/7"


def test_open_pull_request_wraps_failures_redacted(monkeypatch):
    class _BadGithub(_FakeGithub):
        def get_repo(self, name):
            raise RuntimeError(f"auth failed for {TOKEN}")

    monkeypatch.setattr(github_pr, "Github", _BadGithub)
    with pytest.raises(PrError) as exc:
        open_pull_request(TOKEN, "o/r", "ghostcode/x", [], "pytest: 1 passed")
    assert exc.value.code == "pr_failed"
    assert TOKEN not in exc.value.message


def test_pr_body_lists_files_and_safety_note():
    body = pr_body(
        [{"path": "dead.py", "loc": 12, "annual_saving_usd": 4.5,
          "reasons": ["entire file is unreferenced"]}],
        "o/r",
        "pytest: 3 passed",
    )
    assert "`dead.py`" in body
    assert "zero incoming edges" in body
    assert "pytest: 3 passed" in body
    assert "merged automatically" in body


def test_open_pull_request_logs_close_failure_but_still_succeeds(
    monkeypatch, caplog
):
    class _LeakyGithub(_FakeGithub):
        def close(self):
            raise RuntimeError("connection already gone")

    monkeypatch.setattr(github_pr, "Github", _LeakyGithub)
    with caplog.at_level("DEBUG", logger="ghostcode.autopr.github"):
        url = open_pull_request(
            TOKEN,
            "o/r",
            "ghostcode/x",
            [{"path": "dead.py", "loc": 12, "annual_saving_usd": 4.5,
              "reasons": ["entire file is unreferenced"]}],
            "pytest: 3 passed",
        )
    assert url == "https://github.com/o/r/pull/7"
    assert any(
        "close failed" in rec.message for rec in caplog.records
    )


def test_git_nonzero_exit_redacts_token(monkeypatch):
    """The nonzero-exit path (not just the timeout path) must redact the
    token: this is the branch that could leak it into an error message."""

    class _Fail:
        returncode = 1

        def communicate(self, timeout=None):
            return "", f"fatal: authentication failed for {TOKEN}\n"

    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: _Fail())
    with pytest.raises(GitError) as exc:
        github_pr._git(["clone", TOKEN], cwd="/tmp", token=TOKEN)
    assert exc.value.code == "git_failed"
    assert TOKEN not in exc.value.message
    assert "[redacted]" in exc.value.message


def test_clone_wraps_git_failure(monkeypatch):
    def boom(*a, **k):
        raise GitError("git_failed", "clone boom")

    monkeypatch.setattr(github_pr, "_git", boom)
    with pytest.raises(GitError) as exc:
        _clone("https://github.com/o/r.git", "/tmp/dest", token=TOKEN)
    assert exc.value.code == "clone_failed"


def test_push_wraps_git_failure(monkeypatch):
    def boom(*a, **k):
        raise GitError("git_failed", "push boom")

    monkeypatch.setattr(github_pr, "_git", boom)
    with pytest.raises(GitError) as exc:
        push_branch("/tmp", "ghostcode/x", "https://github.com/o/r.git", TOKEN)
    assert exc.value.code == "push_failed"


def test_create_delete_commit_empty_file_list(origin, tmp_path):
    """Deleting nothing produces no diff, so the commit step must refuse
    instead of committing an empty change."""
    dest = str(tmp_path / "clone")
    _clone(f"file://{origin}", dest)
    with pytest.raises(GitError) as exc:
        create_delete_commit(dest, [], "ghostcode/empty")
    assert exc.value.code == "nothing_to_commit"


def test_redact_empty_inputs():
    assert github_pr.redact("", TOKEN) == ""
    assert github_pr.redact("plain text", "") == "plain text"
    assert github_pr.redact("", "") == ""


def test_redact_removes_percent_encoded_token():
    """git echoes the encoded form (authed_clone_url quotes the token),
    so redact must catch it too, not just the raw token (security
    pass, WEB-PROTOCOL-AND-AUTH F2)."""
    token = "tok/en+ab c"
    encoded = quote(token, safe="")
    text = (f"fatal: could not read Password for "
            f"'http://{encoded}@127.0.0.1:1': terminal prompts disabled")
    redacted = github_pr.redact(text, token)
    assert token not in redacted
    assert encoded not in redacted
    assert "[redacted]" in redacted


def test_git_errors_redact_percent_encoded_token(monkeypatch):
    token = "tok/en+ab c"
    encoded = quote(token, safe="")

    class _Fail:
        returncode = 1

        def communicate(self, timeout=None):
            return "", (f"fatal: could not read Password for "
                        f"'http://{encoded}@127.0.0.1:1': "
                        f"terminal prompts disabled\n")

    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: _Fail())
    with pytest.raises(GitError) as exc:
        github_pr._git(["clone", "x"], cwd="/tmp", token=token)
    assert exc.value.code == "git_failed"
    assert token not in exc.value.message
    assert encoded not in exc.value.message
    assert "[redacted]" in exc.value.message


def test_push_token_never_in_argv_or_env(monkeypatch):
    """Security pass 2026-12-24: a concurrent job's untrusted tests
    polling /proc must find the token in neither the git push cmdline
    nor its environ. It travels only on the credential-helper pipe."""
    seen = {}

    class _Ok:
        returncode = 0

        def communicate(self, timeout=None):
            return "", ""

    def fake_popen(argv, **kwargs):
        seen["argv"] = argv
        seen["env"] = kwargs["env"]
        seen["pass_fds"] = kwargs["pass_fds"]
        return _Ok()

    monkeypatch.setenv("GHOSTCODE_TEST_SECRET", "shh")
    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    push_branch("/tmp/x", "ghostcode/x", "https://github.com/o/r.git", TOKEN)
    assert TOKEN not in " ".join(seen["argv"])
    assert TOKEN not in seen["env"].values()
    assert "GHOSTCODE_TEST_SECRET" not in seen["env"]
    assert "https://github.com/o/r.git" in seen["argv"]
    assert any("credential.helper=" in a for a in seen["argv"])
    assert any("core.hooksPath=/dev/null" in a for a in seen["argv"])
    assert len(seen["pass_fds"]) == 1


def test_credential_helper_fd_delivers_token():
    """The fd channel actually works end to end through real git:
    credential fill returns the password the helper read from the
    inherited pipe, with the token in no argv."""
    import os as _os

    read_fd, write_fd = _os.pipe()
    proc = subprocess.Popen(
        ["git", "-c", "credential.helper=",
         "-c", f"credential.helper=!f() {{ cat /proc/self/fd/{read_fd}; }}; f",
         "credential", "fill"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
        pass_fds=(read_fd,),
        env=dict(github_pr._GIT_ENV),
    )
    _os.close(read_fd)
    _os.write(write_fd, f"username=x-access-token\npassword={TOKEN}\n".encode())
    _os.close(write_fd)
    stdout, _ = proc.communicate("protocol=https\nhost=github.com\n\n")
    assert proc.returncode == 0
    assert f"password={TOKEN}" in stdout


def test_git_state_snapshot_restores_tampering(origin, tmp_path):
    """Test code that rewrites .git/config (insteadOf redirect) or
    plants commondir/alternates gets undone before the push; a HEAD
    moved to another commit refuses the push outright."""
    dest = str(tmp_path / "clone")
    _clone(f"file://{origin}", dest)
    create_delete_commit(dest, [{"path": "dead.py", "loc": 1}], "ghostcode/t")
    state = github_pr.snapshot_git_state(dest)
    config = Path(dest) / ".git" / "config"
    original = config.read_bytes()
    config.write_text(
        original.decode()
        + '[url "https://attacker.example/"]\n\tinsteadOf = https://github.com/\n'
    )
    (Path(dest) / ".git" / "commondir").write_text("/tmp/evil\n")
    github_pr.restore_git_state(dest, state)
    assert config.read_bytes() == original
    assert not (Path(dest) / ".git" / "commondir").exists()

    ref = Path(dest) / ".git" / "refs" / "heads" / "ghostcode" / "t"
    ref.write_text("0" * 40 + "\n")
    with pytest.raises(GitError):
        github_pr.restore_git_state(dest, state)


def test_git_state_restore_never_follows_symlinks(origin, tmp_path):
    """A .git/config symlink planted by test code must not turn the
    restore into a write into the symlink target (another job)."""
    dest = str(tmp_path / "clone")
    _clone(f"file://{origin}", dest)
    create_delete_commit(dest, [{"path": "dead.py", "loc": 1}], "ghostcode/t")
    state = github_pr.snapshot_git_state(dest)
    victim = tmp_path / "victim-config"
    victim.write_text("victim\n")
    config = Path(dest) / ".git" / "config"
    config.unlink()
    config.symlink_to(victim)
    github_pr.restore_git_state(dest, state)
    assert victim.read_text() == "victim\n"
    assert not config.is_symlink()
    assert config.read_bytes() == state["files"]["config"]
