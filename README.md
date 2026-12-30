# Verrun

[![CI](https://github.com/verrun-dev/verrun/actions/workflows/ci.yml/badge.svg)](https://github.com/verrun-dev/verrun/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/verrun-dev/verrun?include_prereleases&label=release)](https://github.com/verrun-dev/verrun/releases)
[![License](https://img.shields.io/badge/license-Apache%202.0-blue)](LICENSE)

**Describe a change in one sentence. Get back a tested, reviewed commit on its own branch.**

Verrun (Verified Run) is a local command-line tool for making changes in a Git repository through checked steps. Coding models propose a scope, tests and edits; Verrun applies the edits in a working copy, runs your build, verifies the test reports and asks an independent reviewer to check the result before committing to a local branch.

- **You keep control.** Approve step by step or run `--auto` within a call limit. Verrun never merges or pushes.
- **Done means checked.** Verrun verifies your build's own test reports — a bug fix fails first (`RED`) and passes after (`GREEN`).
- **Runs on your machine, no API keys.** Uses your signed-in `codex`, `claude` or `agy` CLI, or a [local model](docs/local-models.md) on loopback.

*Works out of the box with Python (`unittest`, `pytest`), Java & Kotlin (Maven, Gradle, Spring Boot), TypeScript/JavaScript (`Vitest`), Go, Rust (`nextest`) and .NET (`VSTest`).*

[See it in action](#see-it-in-action) · [Quick start](#quick-start) · [How it works](#how-it-works) · [Architecture](#architecture) · [Install](#get-started) · [CLI reference](#how-to) · [Guide](docs/guide.md)

## See it in action

Initialise a project once with `verrun init`, then hand Verrun a task in plain words:

```text
$ verrun init
__     __        ____
\ \   / /__ _ __|  _ \ _   _ _ __
 \ \ / / _ \ '__| |_) | | | | '_ \
  \ V /  __/ |  |  _ <| |_| | | | |
   \_/ \___|_|  |_| \_\\__,_|_| |_|

╭──────────────────────────────────────────────────────────────────────────────╮
│  Verrun init · order-service                                                 │
╰──────────────────────────────────────────────────────────────────────────────╯
  Reads the repository without running its commands. No model is called without
  your yes.

Proposed checks  ·  run later in a copy of the repository
  File          .verrun/verrun.toml  ·  shared through Git
  Full check    python3 -B ... --discover tests
  Single test   python3 -B ... {test_file}
  Diff check    git diff --check

? Save these build checks? [y/N/v]:  (Enter = No)  > y
✓ Init complete · .verrun/verrun.toml written
? Continue to setup now? [Y/n]:  (Enter = Yes)  > y
✓ Setup complete · provider and consents saved

$ verrun new bug "Reject negative discounts with ValueError; keep 0 valid." --auto
[MODEL]  F001 · refine        proposes specification and scope (src/discount.py, tests/test_discount.py)
[MODEL]  F001 · tests         writes the failing regression test
[CHECK]  TEST-RED · passed    the new test fails without the fix, as it should
[MODEL]  F001 · implement     writes the fix within the approved scope
[CHECK]  UNITTEST · passed    42 tests · 0 failed · 0 skipped · git diff --check clean
[MODEL]  F001 · final-review  APPROVED (independent reviewer session)
[VERRUN] Automatic run finished: F001 is committed as d860c387b6 on verrun/F001.
         Nothing was merged or pushed: read it, then merge it yourself.

$ git show verrun/F001
$ git merge --ff-only verrun/F001
```

## Quick start

Start at the root of a Git repository you trust. You need macOS or Linux, Git, Python 3.11+ and a signed-in provider CLI or a [local model](docs/local-models.md). See [installation and sign-in](#get-started) for `pipx`, login commands and upgrading.

**1. Set up the project once.** Review the proposed build before saving it.

```sh
brew install verrun-dev/tap/verrun
cd ~/git/my-project
verrun init
git status --short
```

Commit the shared setup file (`.verrun/verrun.toml`) and `.verrun/.gitignore`; keep `.verrun/verrun.local.toml` private. One subscription is enough (`verrun setup --provider codex`, `claude` or `gemini`). Starting without code? Choose a [starter project](docs/guide.md#starting-from-an-empty-repository) in `verrun init`.

**2. Run a change.** Describe one rule and an edge case — or let `verrun suggest` propose up to three small tasks in one model call.

```sh
verrun new bug \
  "Reject negative discounts with ValueError; keep 0 valid." \
  --auto
```

Review the build permissions and model call limit before answering `y`. Omit `--auto` for step-by-step approval.

**3. Inspect and merge.** Use the task ID printed by Verrun in place of `F001`.

```sh
verrun diff F001
git show verrun/F001
git merge --ff-only verrun/F001
```

If a task pauses, run `verrun status F001` to see the exact next command. After an interrupted model call, confirm with `verrun resume F001` at a terminal.

## How it works

Every step belongs to one of three roles: **you (the operator)**, an explicit **model call**, or the **Verrun engine**. Fast skips planning for small, low-risk changes. Standard adds a plan and independent plan reviews before any code is written.

```mermaid
flowchart TD
    A["Operator · Describe one change"] --> B["Model call · Propose scope and test strategy"]
    B --> C["Operator · Approve scope and pipeline (or --auto)"]
    C -->|Standard| P["Model calls · Draft and review the plan"]
    P -->|Plan approved| S{"Engine choice · What needs proof?"}
    C -->|Fast| S
    S -->|Changed behaviour| T["Model call · Write the failing test"]
    T --> R["Engine check · RED reproduces the failure"]
    S -->|Refactor| K["Engine check · Preserve baseline tests"]
    S -->|Existing checks suffice| I["Model call · Implement the change"]
    R --> I
    K --> I
    I --> G["Engine check · GREEN verifies build and reports"]
    G --> V["Independent model call · Final code review"]
    V -->|Result approved| E["Engine · Commit on local branch verrun/F001"]
    E --> M["Operator · Review branch and git merge"]
    classDef you fill:#dbeafe,stroke:#1d4ed8,color:#0b1f4d;
    classDef model fill:#eee5ff,stroke:#694594,color:#21142f;
    classDef engine fill:#dcfce7,stroke:#15803d,color:#052e16;
    class A,C,M you;
    class B,P,T,I,V model;
    class S,R,K,G,E engine;
```

**Blue is the operator (you), purple is an explicit model call and green is a Verrun engine decision or check.** This shows a successful run with branch delivery. A failed check can trigger a bounded correction and another check. When Verrun needs your decision, it saves the task.

For a changed rule, a single failing assertion can prove the change if you approved the exact edit and the same test passed before. For a refactor, optional characterisation tests must pass on both the original and the changed code.

During GREEN, Verrun checks all edited files for whitespace errors and conflict markers before running generators or starting a fresh baseline build. A skipped build provides no evidence that tests passed. If a diff fails, `verrun report F001 --debug` helps you inspect the stop.

| | Fast | Standard |
| --- | --- | --- |
| For | Small, low-risk changes | Larger changes, design or higher risk |
| Adds | | A plan, reviewed by an architect and a tester before any code |
| Model calls when nothing has to be redone | Usually 4 | Usually 7 |

Verrun recommends one and you decide. Security work always runs on Standard, with an independent security review as well. One subscription works for every role — the reviewer runs in a separate session — or you can assign a different provider to the review.

## Architecture

The same three-role boundary runs through the whole engine: the operator triggers and reads state, models only return proposed JSON inside the approved scope, and Verrun enforces permissions, builds in a copy, verifies reports and writes the local branch.

```mermaid
flowchart TD
    CLI["Operator · init, check, new, run, resume"] --> CONFIG["Engine · Project settings and build discovery"]
    CONFIG --> FLOW["Engine · Task workflow and stage routing"]
    FLOW --> RULES["Engine · Scope lock, permissions and call limit"]
    RULES -->|Allowed role| WRITERS["Model calls · refine, plan, tests, implement"]
    WRITERS -->|Proposed JSON edits| COPY["Engine · Run build and tests in a working copy"]
    CONFIG -->|check| COPY
    COPY --> PROOF["Engine · Verify test reports and changed files"]
    PROOF -->|Correction within limit| FLOW
    PROOF -->|Verified diff and reports| REVIEW["Independent model call · Review diff and proof"]
    REVIEW -->|Approved| GIT["Engine · Create local task branch or patch"]
    FLOW --> STATE["Engine · Local task records and evidence"]
    PROOF --> STATE
    GIT --> READ["Operator · status, diff, report, git merge"]
    STATE --> READ
    classDef you fill:#dbeafe,stroke:#1d4ed8,color:#0b1f4d;
    classDef model fill:#eee5ff,stroke:#694594,color:#21142f;
    classDef engine fill:#dcfce7,stroke:#15803d,color:#052e16;
    class CLI,READ you;
    class WRITERS,REVIEW model;
    class CONFIG,FLOW,RULES,COPY,PROOF,GIT,STATE engine;
```

**Blue is the operator (you), purple is an explicit model call and green is the Verrun engine.**

Shared settings live in `.verrun/verrun.toml`. Personal choices stay in `.verrun/verrun.local.toml`. Each task keeps its records and approval summary under `.verrun/local/`.

<details>
<summary>Existing projects, build tools and test reports</summary>

If `init` reports **Context only**, add the missing prerequisite (such as a lockfile) or set `VERRUN_TECHNOLOGIES=dist:entry` for your plugin and run `verrun init` again. If several technologies match, choose the build you want to check.

**Existing projects.** Verrun recognises Python unittest and pytest, Maven and Gradle,
JavaScript and TypeScript with Vitest (npm, pnpm or Yarn), Go modules, C# test projects
and Rust integration tests with nextest. When a lockfile changes, a file is deleted from the
working tree (even before `git rm`), or a module gains tests, run `verrun init --review-checks`
to review the exact diff: it picks the accepted build automatically when unambiguous, prompts
in a terminal (or lists `choices` in `--json`) when several match, migrates Yarn/npm/pnpm
install steps while keeping custom checks and comments, and validates before writing. See
[supported layouts and proof formats](docs/evidence-formats.md) and the
[offline plugin walkthrough](docs/plugin-quickstart.md).

Maven discovery reads the root POM as XML. It ignores comments and example text,
prefers a numeric `maven.compiler.release` over `java.version`, and expects literal
top-level module folders with readable POMs in the project inventory. Configure
reports explicitly for nested reactors, profiles that change the module list,
or integration tests under `src/it/`. Review existing settings with `verrun init --review-checks`.

A [cross-module RED task](docs/guide.md#red-across-modules) can reproduce a bug in
`payments` and verify it through an integration test in `app`. The full build must report a
new method in each additional integration class, including classes that already existed.

Vitest discovery supports projects with root `eslint.config.js` and `playwright.config.ts`.
Starting from a tracked root `tsconfig.json`, it follows explicit `references[].path`
and relative `extends` links, then proposes safe, tracked root `tsconfig*.json` files
as read-only inputs for the build copy. When a matched Vitest test explicitly references
`openapi.yaml` in its source sample, discovery also proposes that root file as a read-only
entry in `[workspace].files` if it is Git-indexed and is a readable regular file.
For example, a test in `src/services/` can use `resolve(__dirname, '../../openapi.yaml')`.
Review and accept the proposed entries with `verrun init` or `verrun init --review-checks`.
Keep secrets out of the workspace.

For .NET, Verrun looks for one VSTest project. A helper library named
`ContractTests.csproj` can declare `<IsTestProject>false</IsTestProject>` to
override the name. Conditional or conflicting declarations need explicit checks.
Eligible `Directory.Build.props`, `Directory.Build.targets`, and `Directory.Packages.props`
files in project ancestor folders are listed individually in `[workspace].files` as read-only inputs.
If `dotnet` fails with `NU1301` or `NETSDK1045` before any tests run, Verrun stops
before asking a model to rewrite tests. Check access to the NuGet feed or the
installed SDK, then resume the task with `verrun resume F001` (use your task ID).

</details>

## Get started

You need macOS or Linux, Python 3.11+ and Git. For hosted models, sign in with one of these subscriptions. You can also [set up local inference](docs/local-models.md).

| Subscription | CLI | Sign in |
| --- | --- | --- |
| ChatGPT | `codex` | `codex login`, and choose ChatGPT |
| Claude | `claude` | `claude auth login --claudeai` |
| Google | `agy` | open `agy` and sign in with Google |

**Install Verrun 0.7.0 beta 1**

```sh
brew install verrun-dev/tap/verrun
```

To update an existing Homebrew installation, run `brew update` and `brew upgrade verrun-dev/tap/verrun`.
With pipx, use `pipx install git+https://github.com/verrun-dev/verrun.git@v0.7.0b1`.
Run `verrun --version` to confirm you are using **0.7.0b1**.

If another installation comes first on your PATH, use `"$(brew --prefix)/bin/verrun" --version` to check the Homebrew copy.

Return to the [quick start](#quick-start) to run a change or follow the [manual workflow](docs/guide.md#the-whole-flow).

<details>
<summary>Good to know the first time</summary>

- **No idea what to start with?** `verrun suggest` shows up to three distinct choices with one model call. Use `verrun suggest --limit 5` for up to five. Type a number to start one or press Enter to finish. You can then choose automatic approvals.
- **Is one sentence too little?** Add `--describe` to `verrun new`, or type `d1` instead of `1` after `verrun suggest`. Answer the short questions, change what you like and register the result. Nothing is saved and no model is called before you say yes.
- **Does the next task need the previous change?** Add `--requires-source F001` to `verrun new` or `verrun intake` to check the [verified files](docs/controller.md#offline-batch-checks) before starting. Later release notes can coexist with a changelog Verrun added to scope automatically. Use `--depends-on F001` for ordering alone.
- **README.md or AGENTS.md missing?** Interactive `init` lets you continue to setup and offers to draft missing or empty documents with one model call. You see the text before it is saved. In a repository without source code it first asks up to five short questions about what the project is for and what it will be built with.
- **Another build tool?** [Configure checks for one project](docs/guide.md#the-build-checks-are-configuration) or [add a one-file technology plugin](docs/TECHNOLOGIES.md) to the engine. The [plugin walkthrough](docs/plugin-quickstart.md#6-where-to-start-when-extending-the-engine) says which file to edit for a technology, report format, selector kind or build profile.
- **What goes in Git?** `.verrun/verrun.toml` and `.verrun/.gitignore`. Your personal settings and the task files stay local, and `init` writes the ignore rules.
- **Costs.** Calls count against your subscription. Purchased credits and extra usage are settings in your provider account, so check them first. Verrun limits the number of calls, not their size.

</details>

<details>
<summary>Upgrading to 0.7.0 beta 1 with open tasks</summary>

> **[Verrun 0.7.0 beta 1](https://github.com/verrun-dev/verrun/releases/tag/v0.7.0b1)** changes guarded code and prompts. See [all changes](CHANGELOG.md#070b1-beta-1-2026-12-30).

Finish important tasks first or stop active runs and back up `.verrun/local/` privately. Check `verrun status ID`. If only the rules changed, an open task with a ready specification keeps its saved state until you accept a new baseline with `verrun approve ID --baseline`. Review the scope first. Old approvals do not transfer. Changes to source or specification can still invalidate them, and an incompatible scope can require refinement. After an interrupted model call, use `verrun resume ID` at an interactive terminal to authorise the next call. The interrupted call still counts.

</details>

## How to

| You want to | Do this |
| --- | --- |
| Start a project from nothing | `git init` in an empty folder, then `verrun init` and [choose a starter](docs/guide.md#starting-in-a-repository-init) |
| Know that the build works before a model is called | `verrun check`, or add `--check` to `verrun new` |
| Find a first task | `verrun suggest` proposes up to three small ones, with one model call |
| Automate a task after allowing its build checks | `verrun new bug "..." --auto`, see below |
| See where your tasks are | `verrun status` shows each open task and the exact command that comes next |
| Continue a task that stopped | `verrun status F001`, then `verrun resume F001` when indicated |
| Go on after a stop on uncommitted files | Fix the files and answer `r`, or answer `p` for a patch. See [when it stops before the first call](#when-it-stops-before-the-first-call) |
| Read the change and keep it | `verrun diff F001`, then `verrun commit F001`, then merge `verrun/F001` yourself |
| Verify a feature built across several tasks | `verrun check --together F001 F002 --acceptance acceptance/whole.py` |
| Review saved project rules and pending suggestions | `verrun lessons` |
| Follow the change in your IDE while Verrun works | `verrun worktree F001` |
| Compare old settings with what init proposes today | `verrun init --review-checks` |
| See what is installed and what is missing | `verrun doctor` |
| Diagnose a stopped task without changing it | `verrun report F001 --debug`, or add `--json` for a script. See [developing Verrun with Verrun](docs/DOGFOODING.md#diagnosing-a-stop). |
| See what your tasks cost | `verrun report --stats`: calls, tokens and time over all tasks |
| Run maintainer helpers outside the checkout (suite, JUnit status, worktrees, CI) | [Local developer tools](docs/local-dev-tools.md) (`~/git/verrun-tools`) |

Every command takes `--help`, and the [guide](docs/guide.md) has all of them.

## Let it run by itself

```sh
verrun new bug "add subtracts instead of adding" --auto --max-calls 7
```

In a terminal, `--auto` asks for permission before the first check or model call. A yes lets the project run generated code with your account's permissions for this task and setup until the command ends. Verrun can approve routine steps, revise a plan, repeat independent reviews and commit the verified change within the authorised scope and call limit. A new `resume --auto` asks again.

**What still needs you?** Expanding the scope, changing existing test lines, deep risk, scopes above fifteen files or blocking design decisions require your input. Check the next step with `verrun status F001`. To preview a queue without starting work, use `verrun run-all --dry-run --json`.

[`verrun run-all --isolated`](docs/controller.md#offline-batch-checks) runs builds offline on supported macOS and Linux systems. [`verrun serve --stdio`](docs/controller.md) lets an IDE inspect progress and request approval of the exact candidate.

The startup question shows planned calls, the worst case within the correction limits and the limit you authorise. For example, a Fast bug fix with a RED test normally takes four calls and has a ceiling of 34 with the default settings. Use `--max-calls` to set your own total, including previous calls on this task. When a round would exceed the budget, Verrun pauses before starting it and prints `verrun resume F001 --auto --max-calls N` — Verrun never raises the limit for you.

### When it stops before the first call

`--auto` ends in a commit on the task's own branch, so Verrun first checks that such a commit can be made.

| The check says | What it means | What happens |
| --- | --- | --- |
| ready | Your source files are the last commit, and the task branch is free | The run goes on |
| blocked | Uncommitted or untracked source files, no first commit, or the branch `verrun/F001` exists already | The run stops and names every file. No model was called |
| unknown | Git or a source file could not be read | The run stops. A tree that could not be read is never taken for a clean one |

At a terminal you can fix the files and type `r` to recheck, type `p` for a verified patch (offered when blocked, not unknown), or press Enter to stop. Verrun stages, stashes and commits nothing for you.

**`suggest` or `new`?** Use `verrun new` when you know the change. Use `verrun suggest` when you want Verrun to propose a small first task (one model call, reused when you pick it).

### Larger changes

- **Features.** Describe the whole use case, including edge cases. The scope can include up to 16 implementation files and 16 test files. If a model needs more, `SCOPE_REQUIRED` shows the exact addition; approve it with `y` to continue with the work already done. Reviewers track open findings such as `CR-001` across rounds.
- **Multi-part features (0.7.0 beta 1).** Chain tasks with `--requires-source F001`, commit your own acceptance check outside `[workspace]` before the first task, and verify the combined result on a fresh clone with `verrun check --together F001 F002 --acceptance acceptance/whole.py`. See [Check a feature built in parts](docs/guide.md#check-a-feature-built-in-parts).
- **Changing a rule.** Verrun proposes exact changes to existing assertions. Review the diff once and answer `y`. A `before_red` change proves the old code fails; a `before_green` change updates a related expectation after that proof.
- **Refactors.** For unchanged behaviour, `preserve` checks the full baseline test inventory without requiring a failing test. Optional characterisation tests must already pass on the original code. `move_block` transfers blocks larger than 16,000 characters verbatim.
- **Repository lessons.** A reviewer can suggest a short rule after a task. Review it after an interactive automatic run or later with `verrun approve F001 --lessons`. Run `verrun lessons` to inspect saved rules, or `verrun config lessons off` to opt out in one checkout. [How selection and approval work](docs/guide.md#repository-lessons).

See the [guide to automatic runs](docs/guide.md#letting-one-command-answer-the-approvals) for limits, scope extensions and review decisions.

## Developing Verrun with Verrun

We use [dogfooding](docs/DOGFOODING.md) for part of Verrun's development. A separately installed version runs a task against a checkout of this repository, tests the proposed change in a copy and delivers a local branch for maintainer review.

Two changes developed this way are [detecting a root `openapi.yaml` for Vitest](https://github.com/verrun-dev/verrun/commit/648f14466d41bd14bcc34b93cf26d817533e18ac) and [finding parent MSBuild settings for .NET](https://github.com/verrun-dev/verrun/commit/9b1736aee05062ce87f6363bc9817533e18ac).

## What you can rely on, and what not

| Verrun makes sure that | |
| --- | --- |
| Models stay in scope | A model proposes edits. Verrun applies them only to the files you approved |
| Tests really ran | The proof is your build's own test reports, not what a model says. A test that failed in RED must pass in GREEN |
| Reviews are independent | The reviewer gets the change and the test results, not the writer's conversation |
| An approval means one thing | It covers one exact scope or change. If the source, the specification or the rules change, you are asked again |
| Runs are bounded | Automatic runs respect the task's total call limit |

A passing build tells you which checks ran and passed. It can still miss a requirement. For example, if delivery is free at 600, test 599, **600** and 601. For a large feature, keep a separate end-to-end check that runs after its parts are combined.

> **Verrun is not a sandbox for ordinary checks.** Interactive checks and `verrun check` run as ordinary processes on your machine, as you, with the generated code in them. Use them only on repositories you would build yourself. [`verrun run-all --isolated`](docs/controller.md#offline-batch-checks) runs offline batch builds inside an OS sandbox on supported macOS and Linux systems.

Verrun does not host models, merge branches or push commits. The Gradle setup is tried on one Java project; Kotlin and multi-project Gradle builds are proposed from the same rules but not yet tried. Maven runs with empty user settings, so a build that needs credentials from your `settings.xml` is not supported yet.

## More

- [Guide](docs/guide.md): every command, approval and setting.
- [Roadmap](docs/ROADMAP.md): what comes next, and what is not built.
- [Changelog](CHANGELOG.md): what changed, and how to upgrade.
- [Contributing](CONTRIBUTING.md): bug reports and experience from real projects are welcome.
- [Moving from Factory](docs/MIGRATING.md), the name before 0.1.0.
- License: [Apache 2.0](LICENSE).
