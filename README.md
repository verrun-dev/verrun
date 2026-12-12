# Verrun

**Automate the work. Keep the control.**

Verrun (Verified Run) is a local-first AI software engineering orchestration tool with human governance, bounded model calls, verified tests, independent reviews and Git-native delivery. You describe a change in one sentence. Verrun proposes a scope, has AI agents write the tests and the change, runs your project's own build and test commands, has the result reviewed in a separate model call, and ends with a commit on a local task branch that you merge yourself.

> **Preview, 0.1.0.** Verrun has been developed and tested on one Maven library and a Python example project. Expect rough edges elsewhere.

## What "local" means

Verrun runs on your machine and keeps all its state in your repository and beside it. The models do not run locally: Verrun starts the official command-line tools of providers you already subscribe to (`codex`, `claude`, `agy`), and those tools talk to their providers. Verrun uses no API keys, never reads or stores a provider's sign-in, and never falls back to paid API usage.

## Install

Verrun needs Python 3.11 or newer and Git, on macOS or Linux, and has no third-party Python dependencies. The preview is a tag on GitHub and a formula in a Homebrew tap; it is not on PyPI yet.

**With pipx**, the released preview:

```sh
pipx install git+https://github.com/verrun-dev/verrun.git@v0.1.0
```

**From a clone**, with a link on your PATH (follows `main`; `git pull` updates it):

```sh
git clone https://github.com/verrun-dev/verrun.git ~/git/verrun && ln -s ~/git/verrun/verrun ~/.local/bin/verrun
```

**With Homebrew**, the released preview, built from the source archive of the GitHub release:

```sh
brew install verrun-dev/tap/verrun
```

`verrun --version` shows that it works. After `v0.1.0`, `pipx install verrun` and `uv tool install verrun` will install from PyPI.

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

## What it guarantees

| | |
| --- | --- |
| Two pipelines | Fast for small, low-risk changes; Standard adds a reviewed plan |
| Hard budgets | A limit on model calls per task and a bounded number of correction rounds |
| Tests that ran | Every candidate passes your project's own build and test commands. Where the approved scope has new tests for a fix or a feature, they must also fail for the expected reason before the change; a task on existing tests, or a documentation task, has no such step. The evidence is the test reports |
| Independent review | The reviewer is a separate model call that sees the diff and the build results, not the writer's session. In the shared defaults the reviewers run on another provider than the writer; with `setup --provider` every role runs on one provider, in separate sessions. Security-relevant changes get a security review |
| Approvals that bind | An approval covers one exact scope or candidate; when the source, the specification or the rules change, it no longer applies |
| Resumable | Every stage is checkpointed; a stopped run continues with one command |
| Git-native | Work happens in copies and optional worktrees; the outcome is a local commit on a task branch |

## What it does not do

No local model inference, no API-key mode, no automatic merge or push, no server, database or GUI.

Verrun is not a sandbox. The build and test commands you approve run your project's code, with the generated change in it, on your machine and as you. What Verrun controls is which files a model may change, which commands run, and what an approval covers.

 Build checks are proposed for Maven and Python `unittest` only; other projects write the roughly 25 lines of settings themselves, and Gradle, npm and pytest have no tested example.

## More

- [Guide](docs/guide.md): workflows, commands, approvals, settings.
- [Roadmap](docs/ROADMAP.md): what is still open after `v0.1.0`, and what is planned.
- [Releasing](docs/RELEASING.md) and [moving from Factory](docs/MIGRATING.md), the name this tool had before 0.1.0.
- License: [Apache 2.0](LICENSE).
