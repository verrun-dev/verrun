# Local developer tools (`verrun-tools`)

Short terminal commands for maintainers who work on this repository. The
toolset lives **outside** the checkout, so it never enters a Verrun task
scope and cannot change production code, Git refs or shell configuration.

Default location:

```text
~/git/verrun-tools/
```

Its own README and Warp skill stay there:

```text
~/git/verrun-tools/README.md
~/git/verrun-tools/skills/verrun-local-dev/SKILL.md
```

Requirements: macOS or Linux, Python 3.11+, Git. `vr-ci` also needs the
GitHub CLI (`gh`). No extra Python packages and no model calls.

## Install for a session

```sh
export PATH="$HOME/git/verrun-tools/bin:$PATH"
# optional when not running from this repo root:
export VERRUN_REPO="$HOME/git/verrun"
```

Or call the scripts by absolute path. Do not put the scripts into this
repository; keep them in `~/git/verrun-tools/`.

## Commands

| Command | Purpose |
| --- | --- |
| `vr-test` | Run the full suite from the repository root |
| `vr-test-status` | Read the last JUnit result and say whether it matches **current** code |
| `vr-sync` | Read-only list of every Git worktree (path, HEAD, branch, dirty) |
| `vr-ci` | List CI runs for `HEAD` via `gh` without waiting |

### `vr-test`

Runs exactly the same command AGENTS.md and CI use:

```sh
python3 -B src/verrun/unittest_junit.py --output build/tests.xml --jobs 0 --discover tests
```

Also writes `build/tests.meta` with UTC time, exit code and a code snapshot
(`HEAD` plus a hash of `git status --porcelain`). `vr-test-status` uses that
snapshot. The suite still owns `build/tests.xml`; the meta file is only for
local freshness checks.

### `vr-test-status`

Reports tests, failures, errors, skipped, duration and result age.

| Exit | Status | Meaning |
| ---: | --- | --- |
| 0 | `GREEN` | Suite green **and** snapshot matches the current tree |
| 1 | `RED` | Failures, errors or skipped on the current tree (skipped counts as not green) |
| 2 | missing / invalid | No usable JUnit XML |
| 3 | `STALE` | A prior result exists but does not match current `HEAD` or dirty state |

A missing, invalid or stale result must never be treated as confirmed green
for the code you have now. Run `vr-test` again after you change the tree.

### `vr-sync`

Prints the common Git directory and one row per worktree: path, short HEAD,
branch (or detached) and whether the tree is clean or dirty. Read-only: no
fetch, checkout, reset or prune.

Use it before dogfooding or when several worktrees hold parallel experiments.

### `vr-ci`

```sh
gh run list --commit "$(git rev-parse HEAD)"
```

Classifies each run as one of:

`success` · `failure` · `cancelled` · `skipped` · `queued` · `in_progress`

It does not watch or wait. Exit code 1 if any run is `failure`.

## Typical sequence

```sh
cd ~/git/verrun
vr-sync
vr-test
vr-test-status
vr-ci
```

## Relation to dogfooding

These commands help **you** before or after a task. They are not the
installed controller and not a substitute for `verrun check` on a candidate.
For the controller vs target split, see [DOGFOODING.md](DOGFOODING.md).
