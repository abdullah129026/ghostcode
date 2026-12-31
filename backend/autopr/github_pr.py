"""Auto-PR git and GitHub operations.

Owns everything that touches the target repo: clone, branch, delete,
commit, push, and the PyGithub pull-request creation. The token lives
only in this call stack. Nothing here persists it, and every error
path redacts it before it can reach a log line or an API response.

The clone is anonymous: public repos need no token to clone, and git
stores the clone URL in the clone's .git/config, where the repo's own
test suite runs next. The token is never in any argv or environment
(security pass 2026-12-24): `git push` receives it through a
credential helper reading an inherited pipe fd, so a concurrent job's
untrusted tests polling /proc find neither cmdline nor environ with
the credential in it. Before the push, the .git state the tests could
have tampered with (config, HEAD, commondir/gitdir/alternates) is
restored from a pre-test snapshot and HEAD is verified, and hooks are
disabled, so test code cannot redirect the push or execute as the
API user through a planted pre-push hook.
"""

import logging
import os
import subprocess
from urllib.parse import quote

from github import Auth, Github

log = logging.getLogger("ghostcode.autopr.github")

COMMIT_AUTHOR_NAME = "GhostCode"
COMMIT_AUTHOR_EMAIL = "ghostcode@fluxyai.codes"

# Scrubbed git environment, built from scratch: the API process env
# (server secrets included) must not ride into git children, whose
# /proc environ same-UID code could otherwise read. No system/global
# config either: credential helpers and insteadOf rewrites come only
# from the -c flags this module sets explicitly.
_GIT_ENV = {
    "PATH": "/usr/local/bin:/usr/bin:/bin",
    "HOME": "/nonexistent",
    "LANG": "C.UTF-8",
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": "/dev/null",
}
REDACTED = "[redacted]"


class GitError(Exception):
    """A git operation failure, token already redacted."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class PrError(Exception):
    """A pull-request creation failure, token already redacted."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def redact(text: str, token: str) -> str:
    """Remove the token from text, raw and percent-encoded.

    Older code spliced the token into the push URL and git echoed the
    percent-encoded form; redact both forms so no error path can carry
    the credential even if a future change reintroduces a URL token.
    """
    if not text or not token:
        return text or ""
    redacted = text.replace(token, REDACTED)
    return redacted.replace(quote(token, safe=""), REDACTED)


def _git(args: list, cwd: str, token: str = "", timeout: int = 180,
         credential: bool = False) -> str:
    """Run git. Raises GitError with a redacted, truncated message.

    With credential=True the token reaches git only through a
    credential helper reading an inherited pipe fd: never argv, never
    env, never the repo config. The helper is reset first so a
    tampered repo config cannot substitute its own helper.
    """
    read_fd = write_fd = None
    config = []
    if credential:
        read_fd, write_fd = os.pipe()
        config = [
            "-c", "credential.helper=",
            "-c", f"credential.helper=!f() {{ cat /proc/self/fd/{read_fd}; }}; f",
        ]
    try:
        proc = subprocess.Popen(
            ["git", *config, *args],
            cwd=cwd,
            env=dict(_GIT_ENV),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            pass_fds=(read_fd,) if credential else (),
        )
    except OSError as exc:
        if read_fd is not None:
            os.close(read_fd)
            os.close(write_fd)
        raise GitError("git_failed", redact(str(exc)[:300], token))
    if credential:
        os.close(read_fd)
        try:
            os.write(
                write_fd,
                f"username=x-access-token\npassword={token}\n".encode(),
            )
        except BrokenPipeError:
            pass  # git exited before asking; its error surfaces below
        finally:
            os.close(write_fd)
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()
        raise GitError("git_timeout", "git took too long and was stopped")
    if proc.returncode != 0:
        detail = "; ".join((stderr or "git failed").splitlines())
        raise GitError("git_failed", redact(detail[:300], token))
    return stdout or ""


def _clone(url: str, dest: str, token: str = "") -> None:
    try:
        _git(
            ["clone", "--depth", "1", "--single-branch", "--no-tags",
             "--", url, dest],
            cwd="/tmp",
            token=token,
            timeout=180,
        )
    except GitError as exc:
        raise GitError("clone_failed", exc.message)


def clone_repo(canonical_url: str, dest: str) -> None:
    """Clone a public repo anonymously, with no token in the URL.

    The token is deliberately not used here: git stores the clone URL
    in the clone's .git/config, and the repo's own test suite runs
    inside that clone next, so an authed URL would hand the token to
    untrusted repo code. The token goes only to `git push`, through a
    credential-helper pipe fd (see push_branch).
    """
    _clone(canonical_url, dest)


def _inside(root: str, rel: str) -> str:
    """Resolve a report path against the clone root. Rejects escapes."""
    abs_path = os.path.realpath(os.path.join(root, rel))
    if os.path.commonpath([abs_path, os.path.realpath(root)]) != os.path.realpath(root):
        raise GitError("invalid_file", f"path escapes the repo: {rel}")
    return abs_path


def create_delete_commit(root: str, files: list, branch: str) -> None:
    """Branch, delete the selected files, commit. Nothing is pushed."""
    _git(["checkout", "-b", branch], cwd=root)
    for ghost in files:
        path = _inside(root, ghost["path"])
        if not os.path.isfile(path):
            raise GitError(
                "file_missing",
                f"{ghost['path']} is not in the fresh clone, aborting",
            )
        os.remove(path)
        log.info("pr deleting path=%s", ghost["path"])
    _git(["add", "-A"], cwd=root)
    if not _git(["status", "--porcelain"], cwd=root).strip():
        raise GitError("nothing_to_commit", "deletions produced no diff")
    n = len(files)
    _git(
        [
            "-c",
            f"user.name={COMMIT_AUTHOR_NAME}",
            "-c",
            f"user.email={COMMIT_AUTHOR_EMAIL}",
            "commit",
            "-m",
            f"Remove {n} unused file{'s' if n != 1 else ''} (GhostCode)",
        ],
        cwd=root,
    )


# .git files untrusted tests could tamper with to redirect the push
# (config insteadOf / credential.helper / fsmonitor), execute as the
# API user (hooks, covered by core.hooksPath below), or point git at
# a crafted repo (commondir/gitdir/alternates). Snapshotted before
# the sandbox run and restored verbatim before the push.
_GIT_STATE_FILES = (
    "config",
    "HEAD",
    "commondir",
    "gitdir",
    os.path.join("objects", "info", "alternates"),
)


def _head_sha(root: str) -> str:
    """HEAD commit sha read from .git files, never by running git in a
    repo untrusted code may have tampered with."""
    git_dir = os.path.join(root, ".git")
    with open(os.path.join(git_dir, "HEAD")) as f:
        head = f.read().strip()
    if not head.startswith("ref:"):
        return head
    ref = head[4:].strip()
    ref_path = os.path.join(git_dir, ref)
    if os.path.isfile(ref_path):
        with open(ref_path) as f:
            return f.read().strip()
    packed = os.path.join(git_dir, "packed-refs")
    if os.path.isfile(packed):
        with open(packed) as f:
            for line in f:
                parts = line.split()
                if len(parts) == 2 and parts[1] == ref:
                    return parts[0]
    raise GitError("git_failed", "could not resolve HEAD in the clone")


def snapshot_git_state(root: str) -> dict:
    """Capture .git state + HEAD before untrusted tests run."""
    git_dir = os.path.join(root, ".git")
    files = {}
    for rel in _GIT_STATE_FILES:
        path = os.path.join(git_dir, rel)
        files[rel] = open(path, "rb").read() if os.path.isfile(path) else None
    return {"files": files, "head": _head_sha(root)}


def restore_git_state(root: str, state: dict) -> None:
    """Undo any .git tampering by the test run; verify HEAD is the
    commit that was created before the tests, nothing else pushes."""
    git_dir = os.path.join(root, ".git")
    # Never follow symlinks here: test code owns the clone and could
    # point .git (or a state file) at another job's clone, turning
    # this restore into a write-as-API-user into that job.
    if os.path.islink(git_dir) or not os.path.isdir(git_dir):
        raise GitError("git_failed", "clone .git directory was replaced")
    for rel, content in state["files"].items():
        path = os.path.join(git_dir, rel)
        parent = os.path.dirname(path)
        if os.path.islink(parent):
            os.remove(parent)
        if content is None:
            if os.path.lexists(path):
                os.remove(path)
        else:
            os.makedirs(parent, exist_ok=True)
            if os.path.islink(path):
                os.remove(path)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC
                         | os.O_NOFOLLOW, 0o660)
            with os.fdopen(fd, "wb") as f:
                f.write(content)
    if _head_sha(root) != state["head"]:
        raise GitError(
            "git_failed",
            "HEAD changed during the sandbox run; refusing to push",
        )


def push_branch(root: str, branch: str, canonical_url: str,
                token: str) -> None:
    """Push the branch to the plain URL; token via credential fd only.

    safe.directory: the clone is owned by the job's sandbox UID after
    the test run, which git would otherwise refuse as dubious
    ownership. core.hooksPath=/dev/null: a pre-push hook planted by
    test code must never execute as the API user.
    """
    try:
        _git(
            [
                "-c", f"safe.directory={root}",
                "-c", "core.hooksPath=/dev/null",
                "push", "--", canonical_url, f"{branch}:{branch}",
            ],
            cwd=root,
            token=token,
            credential=True,
        )
    except GitError as exc:
        raise GitError("push_failed", exc.message)


def pr_body(files: list, repo_label: str, test_summary: str) -> str:
    lines = ["## What this removes", ""]
    total_loc = 0
    total_saving = 0.0
    for ghost in files:
        loc = ghost.get("loc", 0)
        saving = ghost.get("annual_saving_usd", 0.0) or 0.0
        total_loc += loc
        total_saving += saving
        reason = (ghost.get("reasons") or ["flagged as unreferenced"])[0]
        lines.append(
            f"- `{ghost['path']}`, {loc} LOC, ~${saving:,.2f}/yr, {reason}"
        )
    lines += [
        "",
        "## Why it is safe",
        "",
        "GhostCode's dependency graph found zero incoming edges for each "
        f"file above, and the repo's test suite passed in a sandbox after "
        f"the deletions ({test_summary}).",
        "",
        "---",
        "Opened by GhostCode. Review the diff before merging, nothing "
        "here was merged automatically.",
    ]
    return "\n".join(lines)


def open_pull_request(
    token: str,
    owner_repo: str,
    branch: str,
    files: list,
    test_summary: str,
) -> str:
    """Create the PR on GitHub. Returns the PR's HTML URL."""
    n = len(files)
    title = f"Remove {n} unused file{'s' if n != 1 else ''} (GhostCode)"
    try:
        gh = Github(auth=Auth.Token(token))
        repo = gh.get_repo(owner_repo)
        pr = repo.create_pull(
            title=title,
            body=pr_body(files, owner_repo, test_summary),
            head=branch,
            base=repo.default_branch,
        )
        url = pr.html_url
    except Exception as exc:
        raise PrError("pr_failed", redact(str(exc)[:300], token))
    finally:
        try:
            gh.close()
        except Exception:
            # never fails the PR, but a leak here is worth a debug line
            log.debug("github client close failed", exc_info=True)
    log.info("pr opened repo=%s branch=%s", owner_repo, branch)
    return url
