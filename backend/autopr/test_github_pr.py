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
    authed_clone_url,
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


def test_authed_clone_url_splices_token():
    url = authed_clone_url("https://github.com/o/r.git", TOKEN)
    assert url == f"https://{TOKEN}@github.com/o/r.git"
    assert "github.com/o/r.git" in url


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
    def boom(*a, **k):
        raise subprocess.TimeoutExpired("git", 1)

    monkeypatch.setattr(subprocess, "run", boom)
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

    def fake_run(*a, **k):
        return subprocess.CompletedProcess(
            a[0] if a else [], 1, stdout="",
            stderr=f"fatal: authentication failed for {TOKEN}\n",
        )

    monkeypatch.setattr(subprocess, "run", fake_run)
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

    def fake_run(*a, **k):
        return subprocess.CompletedProcess(
            a[0] if a else [], 1, stdout="",
            stderr=(f"fatal: could not read Password for "
                    f"'http://{encoded}@127.0.0.1:1': "
                    f"terminal prompts disabled\n"),
        )

    monkeypatch.setattr(subprocess, "run", fake_run)
    with pytest.raises(GitError) as exc:
        github_pr._git(["clone", "x"], cwd="/tmp", token=token)
    assert exc.value.code == "git_failed"
    assert token not in exc.value.message
    assert encoded not in exc.value.message
    assert "[redacted]" in exc.value.message
