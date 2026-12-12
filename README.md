# Verrun

[![CI](https://github.com/verrun-dev/verrun/actions/workflows/ci.yml/badge.svg)](https://github.com/verrun-dev/verrun/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/verrun-dev/verrun?include_prereleases&label=release)](https://github.com/verrun-dev/verrun/releases)
[![License](https://img.shields.io/badge/license-Apache%202.0-blue)](LICENSE)

**Automate the work. Keep the control.**

Verrun (Verified Run) is a local-first AI software engineering orchestration tool with human governance, bounded model calls, verified tests, independent reviews and Git-native delivery. You describe a change in one sentence. Verrun proposes a scope, has AI agents write the tests and the change, runs your project's own build and test commands, has the result reviewed in a separate model call, and ends with a commit on a local task branch that you merge yourself.

> **Preview, 0.1.1.** Verrun has completed tasks with real models on a Maven/Kotlin library ([httpkt](https://github.com/httpkt/httpkt)) and a Spring Boot 3 application ([httpkt-spring-boot-demo](https://github.com/httpkt/httpkt-spring-boot-demo)), and its tests run whole tasks on a Python `unittest` example project. Expect rough edges elsewhere.

## What "local" means

Verrun runs on your machine and keeps all its state in your repository and beside it. The models do not run locally: Verrun starts the official command-line tools of providers you already subscribe to (`codex`, `claude`, `agy`), and those tools talk to their providers. Verrun uses no API keys, never reads or stores a provider's sign-in, and never falls back to paid API usage.

**One subscription is enough.** `verrun setup --provider codex`, `claude` or `gemini` puts every role on that provider; the writers and the reviewers still run in separate sessions. With two or three subscriptions, the shared defaults have the work reviewed by another provider than the one that wrote it. The reviewers default to `claude-opus-5-5`; to save quota, set them to `claude-sonnet-5-5` in `.verrun/verrun.local.toml`.

## Install

Verrun needs Python 3.11 or newer and Git, on macOS or Linux, and has no third-party Python dependencies. The preview is a tag on GitHub and a formula in a Homebrew tap; it is not on PyPI yet.

**With Homebrew**, the released preview:

```sh
brew install verrun-dev/tap/verrun
```

**With pipx**, the released preview:

```sh
pipx install git+https://github.com/verrun-dev/verrun.git@v0.1.1
```

**From a clone**, with a link on your PATH (follows `main`; `git pull` updates it):

```sh
git clone https://github.com/verrun-dev/verrun.git ~/git/verrun && ln -s ~/git/verrun/verrun ~/.local/bin/verrun
```

`verrun --version` shows that it works. Once Verrun is on PyPI, `pipx install verrun` and `uv tool install verrun` will work too.

## Quick start

```sh
cd ~/git/my-project
verrun init
verrun new "Describe the change" --auto --max-calls 7
verrun status
verrun diff F001
```

- `init` reads the repository without running any of its commands. For a Maven project and for a Python project tested with `unittest` it proposes the build and test settings and writes them only after your yes at the terminal. It then offers `setup`, which checks your tools and provider sign-ins and saves your consents.
- `new ... --auto --max-calls 7` runs one task from description to local commit and stops when seven model calls are used. Without `--auto` you approve the scope and the final candidate yourself.
- The result is a commit on the branch `verrun/F001`. Verrun never merges and never pushes.

## What a run looks like

One task, from the sentence to the local commit, shortened where marked. It comes from the repository's own example test: the real `verrun`, Git and `unittest`, with stand-in models, so the model calls take no time.

```text
$ verrun new bug "add subtracts instead of adding" --auto --max-calls 7
[MODEL] F001 · refine · refiner · codex/gpt-6.2-sol · effort high · turns your description into a specification and proposes the scope
[VERRUN] REFINED · ready · low · fast
…the specification and the scope: tests/test_calc.py, src/calc.py, RED before GREEN…
[MODEL] F001 · tests · test_writer · gemini/gemini-4-hydrogen-medium · model preset · writes the tests
[CHECK] TEST-RED · passed · 3 tests · .verrun/local/F001/red-evidence-q_3yki60
[MODEL] F001 · implement · developer · codex/gpt-6.2-sol · effort medium · writes the change
[CHECK] whitespace · passed · 2 files · .verrun/local/F001/green-evidence-4y6mnxul
[CHECK] UNITTEST · passed · 3 tests · .verrun/local/F001/green-evidence-4y6mnxul
[MODEL] F001 · final-review · code_reviewer · claude/claude-opus-5-5 · effort high · reviews the verified candidate independently
[MODEL] final-review · APPROVED · 0 s · .verrun/local/F001/final-review-code_reviewer-84zw5zo5/report.md
[VERRUN] Automatic run finished: F001 is committed as d860c387b6 on verrun/F001. Nothing was merged or pushed: read it, then merge it yourself.
$ git status --short    # prints nothing: your branch and working tree are as they were
```

`[MODEL]` lines are calls on your subscriptions, four in all here. `[CHECK]` and `[VERRUN]` lines are local work that calls no model.

## What it guarantees

| | |
| --- | --- |
| Two pipelines | Fast for small, low-risk changes; Standard adds a reviewed plan |
| Hard budgets | A limit on model calls per task and a bounded number of correction rounds |
| Tests that ran | Every candidate passes your project's own build and test commands (GREEN). The scope you approve also says whether new tests must first fail for the expected reason without the change (RED). That needs tests that can run before the change; tests of code that does not exist yet, tasks on existing tests and documentation tasks are verified by GREEN alone. The evidence is the test reports |
| Independent review | Every review is a separate model call in a session of its own, with the diff and the build results and not the writer's conversation. By default it runs on another provider than the writer; with one subscription it runs on the same provider, in that separate session. Security-relevant changes get a security review |
| Approvals that bind | An approval covers one exact scope or candidate; when the source, the specification or the rules change, it no longer applies |
| Resumable | Every stage is checkpointed; a stopped run continues with one command |
| Git-native | Work happens in copies and optional worktrees; the outcome is a local commit on a task branch |

## What it does not do

No local model inference, no API-key mode, no automatic merge or push, no server, database or GUI.

Verrun is not a sandbox. The build and test commands you approve run as ordinary local processes: your project's code, with the generated change in it, on your machine and as you. Do not point it at a repository you would not build yourself. What Verrun controls is which files a model may change, which commands run, and what an approval covers.

Build checks are proposed for Maven and Python `unittest` only; other projects write the roughly 25 lines of settings themselves, and Gradle, npm and pytest have no tested example.

## More

- [Guide](docs/guide.md): workflows, commands, approvals, settings.
- [Roadmap](docs/ROADMAP.md): what is open and what comes next, in order.
- [Releasing](docs/RELEASING.md) and [moving from Factory](docs/MIGRATING.md), the name this tool had before 0.1.0.
- License: [Apache 2.0](LICENSE).
