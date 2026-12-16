# Verrun

[![CI](https://github.com/verrun-dev/verrun/actions/workflows/ci.yml/badge.svg)](https://github.com/verrun-dev/verrun/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/verrun-dev/verrun?include_prereleases&label=release)](https://github.com/verrun-dev/verrun/releases)
[![License](https://img.shields.io/badge/license-Apache%202.0-blue)](LICENSE)

**Automate the work. Keep the control.**

Verrun (Verified Run) is a local-first AI software engineering orchestration tool with human governance, bounded model calls, verified tests, independent reviews and Git-native delivery. You describe a change in one sentence. Verrun proposes a scope, has AI agents write the tests and the change, runs your project's own build and test commands, has the result reviewed in a separate model call, and ends with a commit on a local task branch that you merge yourself.

> **Preview, 0.1.1.** Verrun has completed tasks with real models on a Maven/Kotlin library ([httpkt](https://github.com/httpkt/httpkt)) and a Spring Boot 3 application ([httpkt-spring-boot-demo](https://github.com/httpkt/httpkt-spring-boot-demo)), and its tests run whole tasks on a Python `unittest` example project. Expect rough edges elsewhere.

## Local-first, inference at the provider

| On your machine | At the AI provider |
| --- | --- |
| Verrun itself: Python 3.11+, standard library only | Model inference on prompts and relevant project context |
| Git, and your project's own build and test commands | Reached through the official CLI you are signed in to: `codex`, `claude` or `agy` |
| All task state, in `.verrun/` in your repository | Usage is charged to the account signed in to that CLI |

Verrun uses no API keys, never reads or stores a provider's sign-in, and never falls back to paid API usage. No server, no database, no account with Verrun.

**One subscription is enough.** `verrun setup --provider codex`, `claude` or `gemini` puts every role on that provider; writers and reviewers still run in separate sessions. With two or three subscriptions, the work is reviewed by another provider than the one that wrote it. Use `verrun models` to see the configured models and review mode before starting a task.

## Install

You need macOS or Linux, Python 3.11+, Git, and one signed-in provider CLI. Verrun has no third-party Python dependencies. The preview is a tag on GitHub and a formula in a Homebrew tap; it is not on PyPI yet.

Pick one of the two routes.

### Homebrew

```sh
brew install verrun-dev/tap/verrun
verrun --version
```

### pipx

```sh
pipx install git+https://github.com/verrun-dev/verrun.git@v0.1.1
verrun --version
```

Both install the same released preview.

### Providers, CLIs and sign-in

| Provider | `--provider` | CLI | Sign in |
| --- | --- | --- | --- |
| Codex | `codex` | `codex` | Run `codex login` and choose ChatGPT |
| Claude | `claude` | `claude` | Run `claude auth login --claudeai` |
| Gemini | `gemini` | `agy` | Open `agy` and sign in with Google |

Your provider account controls purchased credits and extra usage. Check those settings before running a task. Verrun limits the number of calls, which can vary in token usage.

To follow `main`, link the cloned repository's `verrun` script into a directory on your PATH. Run `git pull` in the clone to update it.

## Quick start

Start in a Git project you can build locally with Maven, the Gradle wrapper or Python `unittest`; `init` proposes checks for those three. For other projects, [configure the build checks manually](docs/guide.md#the-build-checks-are-configuration). Install a supported provider CLI from the table above. The example uses Codex; choose `claude` or `gemini` instead if that is your subscription.

```sh
cd ~/git/my-project
verrun init       # review the proposed checks and type y to accept
verrun doctor
verrun new bug "Describe a small bug and how to reproduce it"
```

- `init` proposes checks for Maven, for a Java or Kotlin project with the Gradle wrapper and for Python `unittest`, and shows the commands before asking to save them. At `[y/N]`, type `y` to save the checks. Pressing Enter declines them.
- If README.md or AGENTS.md is missing or empty, `init` in a terminal offers to draft it with one model call that you see before anything is written, or you write it yourself and run `init` again. Without a terminal, `init` makes no model call and does not create the missing or empty document; it says what is missing.
- If you decline the checks, `init` writes a minimal shared `.verrun/verrun.toml` that says build verification is not set up, plus the local settings file and the ignore rules. Run `verrun init` again and accept the checks, or configure them manually before starting a task.
- When `init` finishes cleanly in a terminal, it asks `Continue to setup now? [Y/n]`; Enter continues, so you choose the provider and sign in there. If you answered no, run `verrun setup --provider codex` yourself (or `claude`, `gemini`). With no accepted checks, `setup --provider` is unavailable: plain `verrun setup` only saves your personal provider choice and consents.
- `.verrun/verrun.toml`, `.verrun/.gitignore`, any `.verrun/policies/` and `.verrun/agents/` overrides, and your `README.md` and `AGENTS.md` belong in Git. `.verrun/verrun.local.toml` and everything under `.verrun/local/` stay local; `init` writes the ignore rules for them.
- Not sure what to start with? `verrun suggest` proposes up to three small tasks with one model call, each with the `verrun new` command that starts it. It shows only suggestions whose evidence it found in your code or Git history, and it changes nothing.
- For your first run, read the proposed scope and the final diff before approving. Use the task ID printed by Verrun in the commands below.

```sh
verrun status F001
verrun diff F001
verrun commit F001    # after final approval
```

- `verrun report F001` reports the saved state, also after the source changed, and never changes the task. `verrun report --stats` (`--json` for JSON) shows totals over every saved task: outcomes, model calls, corrections since the latest baseline, tokens per role and provider, active time, and the cost per completed task with the cost of cancelled tasks included. It uses no model, network or Git. A value nobody recorded is shown as not measured. A task you delivered by hand is not recorded, so it counts as cancelled and not as completed.
- Once you know the workflow, `verrun new bug "Describe the bug" --auto --max-calls 7` preapproves the run with a hard cap of seven calls for that task. It can stop at a checkpoint when the limit is reached or a check fails. Follow the next command shown by `verrun status` to resume with the same task ID.
- The result is a verified commit on a local branch such as `verrun/F001`. Verrun never automatically pushes or merges.

## The Fast workflow

```mermaid
flowchart TD
    D["Your sentence"] --> R["Model · Refine into a specification and a scope"]
    R --> S{"You approve the scope?"}
    S -->|No| X["Task saved; your branch is unchanged"]
    S -->|Yes| T["Model · Write tests"]
    T --> RED["RED · the new test fails for the expected reason, where required"]
    RED --> I["Model · Implement the change"]
    I --> G["GREEN · your project's build and tests pass"]
    G --> V["Model · Independent review of the verified diff"]
    V --> A{"Approve the verified candidate?"}
    A -->|Yes| M["Manual commit · you run verrun commit F001 · local commit on verrun/F001"]
    A -->|Yes, run started with --auto| U["Automatic commit · --auto commits the verified candidate on verrun/F001"]
    A -->|No| X
    classDef model fill:#eee5ff,stroke:#694594,color:#21142f;
    class R,T,I,V model;
```

Four model calls in a run that goes through; a task on existing tests skips the test writer. A failed check or a review that wants changes can add calls, within the limit you set.

| | Fast | Standard |
| --- | --- | --- |
| For | Small, low-risk changes | More design, a larger change or higher risk |
| Steps | The diagram above | A written plan, reviewed independently by an architect and a tester and approved by you, before any test or code |
| Model calls in a run that goes through | Usually 4 | Usually 7 |

The refiner recommends one and you decide when you approve the scope. Security-relevant work runs on Standard, with a security review of the plan and of the candidate.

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
| Hard budgets | A hard call cap with `--auto --max-calls N` and a bounded number of correction rounds. A provider can still refuse a call when your allowance runs out |
| Quota on `main` (unreleased) | `verrun status ID` shows the latest limits Claude reported for that task. If Claude refused calls until a known reset time, Verrun waits for you to [resume](docs/guide.md#when-a-provider-runs-out-of-quota) and skips calls to Claude before that time |
| Tests that ran | Every candidate passes your project's own build and test commands (GREEN). The scope you approve also says whether new tests must first fail for the expected reason without the change (RED). That needs tests that can run before the change; tests of code that does not exist yet, tasks on existing tests and documentation tasks are verified by GREEN alone. The evidence is the test reports |
| Independent review | Every review is a separate model call in a session of its own, with the diff and the build results and not the writer's conversation. By default it runs on another provider than the writer; with one subscription it runs on the same provider, in that separate session. Security-relevant changes get a security review |
| Approvals that bind | An approval covers one exact scope or candidate; when the source, the specification or the rules change, it no longer applies |
| Resumable | Every stage is checkpointed; a stopped run continues with one command |
| Git-native | Work happens in copies and optional worktrees; the outcome is a local commit on a task branch |

## What it does not do

No local model inference, no API-key mode, no automatic merge or push, no server, database or GUI.

Verrun is not a sandbox. The build and test commands you approve run as ordinary local processes: your project's code, with the generated change in it, on your machine and as you. Do not point it at a repository you would not build yourself. What Verrun controls is which files a model may change, which commands run, and what an approval covers.

Build checks are proposed for Maven, Gradle with the wrapper and Python `unittest` only; other projects write the roughly 25 lines of settings themselves, and npm and pytest have no tested example. The Gradle proposal is tried on one Java project with one Gradle project in it; Kotlin and builds with several projects are proposed from the same rules and not yet tried on a real build, and Kotlin Multiplatform, Android, composite builds and nested projects get no proposal.

## More

- [Guide](docs/guide.md): workflows, commands, approvals, settings.
- [Roadmap](docs/ROADMAP.md): what is open and what comes next, in order, including the first task of developing Verrun with Verrun.
- [Releasing](docs/RELEASING.md) and [moving from Factory](docs/MIGRATING.md), the name this tool had before 0.1.0.
- [Contributing](CONTRIBUTING.md): what is welcome during the preview, and how to run the tests.
- License: [Apache 2.0](LICENSE).
