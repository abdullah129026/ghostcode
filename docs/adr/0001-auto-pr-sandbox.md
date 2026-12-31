# ADR 0001: Auto-PR sandbox and token handling (Day 6)

Date: 2026-10-20. Status: accepted.

## Context

The auto-PR feature clones a repo, deletes files, and runs the repo's
own test suite before opening a pull request. Running untrusted test
code is the most dangerous thing this backend does. The brief demands
sandboxed test runs, and the budget is $0: the backend runs on Render's
free tier in a plain container, no Docker socket, no privileged
namespaces.

## Decision

Defense in depth with plain OS primitives (`backend/autopr/sandbox.py`):

1. Scrubbed environment, built from scratch (allowlist, not denylist).
   No secrets, no tokens, no GHOSTCODE_* variables survive.
2. `setrlimit` in a preexec_fn: CPU time, address space (2 GB), max
   file size (512 MB), process count (256). Fail closed if limits
   cannot be applied.
3. argv only, no shell. cwd pinned to the disposable clone.
   Wall-clock timeout per command (default 600 s).
4. Dependencies install inside the same sandbox. A failed install
   fails the gate instead of being skipped.
5. Raw test output never reaches the API. The job record keeps a
   tail server-side; the API reports a one-line verdict (counts only),
   because assertion diffs can contain source lines.

The gate rules, in order: no detectable test suite means no PR
(`no_test_suite`); a failing suite means no PR (`tests_failed`); only
a green run pushes the branch and opens the PR.

The GitHub token is supplied per request in the POST /pr body
(Pydantic SecretStr). It lives only in the worker thread's call stack,
reaches `git push` only through a credential-helper pipe fd (see the
2026-12-24 update below; it was originally a one-shot URL argument),
never written to the repo config, and every error path redacts it
before it can reach a log line or an API response. It is never
persisted.

Eligibility is the trust contract (`backend/autopr/select.py`): only
ghost FILES with LOW deletion risk (confidence >= 0.85) are deletable,
at most 8 per PR, and a client-supplied file list must be an exact
subset of the eligible set. Symbols and MED/HIGH risk files stay human.

## Consequences

- The sandbox does NOT isolate the network (no netns without
  privileges). Dependency installs and test runs can reach the
  internet. This is the known residual risk; the upgrade path is a
  real container boundary (Docker-in-Docker or gVisor) when the
  project outgrows the free tier.
- JS repos need node/npm in the image to run their suites; the current
  backend image has neither, so npm suites report `runner_unavailable`
  instead of silently passing. Adding node to the image is a
  follow-up, not a Day 6 scope change.
- PRs go to the user's own repo with their own token. Fork-based PRs
  (for repos the user cannot push to) are explicitly deferred to v2.

## Alternatives considered

- Docker-in-Docker on Render free: not available, no socket to mount.
- Skipping the test gate when no suite is found: rejected. The
  brief's hard rule is "the auto-PR never opens without a green
  sandbox test run", and a silent pass would be the exact false
  confidence this product exists to kill.

## Update 2026-12-24: per-job UID boundary, token out of argv

The 2026-12-24 security pass (CLOUD-AND-DEPLOYMENT) confirmed a
cross-job token theft: untrusted tests ran as the API user while a
concurrent job's `git push` carried the user's token in its argv, so
test code could poll /proc and read it (and the API environ). Fixed
in the same $0 single container:

6. Per-job UID boundary. The image installs one setuid launcher
   (`backend/autopr/sandbox_launch.c`, root-owned, 4755). Only the
   API user (10001) may invoke it; it hands the fresh clone and
   throwaway home to a per-job UID (20000-20063, one slot per running
   job, group = API group with setgid dirs and no world bits, so the
   API can still push and delete while other jobs get nothing), then
   drops irreversibly: no supplementary groups, no_new_privs,
   dumpable off, env re-scrubbed, extra fds closed. A configured
   launcher that fails fails the gate closed; tests never fall back
   to running as the API user. Outside the image (dev/CI) no launcher
   is configured and commands run as the current user.
7. Token never in argv or env. `git push` gets it through a
   credential helper reading an inherited pipe fd
   (`/proc/self/fd/N`, so fd numbers above 9 work under dash). Git
   children also get a scrubbed environment built from scratch.
8. .git tamper restore. Config, HEAD, commondir, gitdir and
   alternates are snapshotted before the test run and restored
   before the push; HEAD must still be the pre-test commit, and
   hooks are disabled (`core.hooksPath=/dev/null`), so test code
   cannot redirect the push with an insteadOf rewrite or execute as
   the API user through a planted pre-push hook.
9. Image code is root-owned and world-readable only; neither the API
   user nor test code can rewrite it.

Residual risk, unchanged in kind: no network isolation (egress and
localhost API reachable from tests), no cgroup, resource exhaustion
within rlimits. A setsid grandchild keeps its job UID only until job
end, when the launcher reaps every process of that UID; the UID slot
is released only after a successful reap, so a survivor cannot
inherit the next job that reuses the UID.
The container/gVisor upgrade path stands.
