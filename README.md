# Verrun

[![CI](https://github.com/verrun-dev/verrun/actions/workflows/ci.yml/badge.svg)](https://github.com/verrun-dev/verrun/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/verrun-dev/verrun?include_prereleases&label=release)](https://github.com/verrun-dev/verrun/releases)
[![License](https://img.shields.io/badge/license-Apache%202.0-blue)](LICENSE)

**Describe a change in one sentence. Get back a tested, reviewed commit on its own branch.**

Verrun (Verified Run) is a command-line tool for making changes in a Git repository. Coding models propose a scope, tests and edits. Verrun applies the edits in a working copy, runs your build and asks an independent reviewer to check the result.

- **You keep control.** Approve each step or use `--auto` within a call limit. You decide when to merge. Verrun never merges or pushes.
- **Done means checked.** Verrun reads the test reports from your build and checks that the required tests ran.
- **It runs on your machine.** Use a signed-in `codex`, `claude` or `agy` CLI, or connect a [local model](docs/local-models.md) on loopback. Verrun needs no API key.

> **[Verrun 0.7.0 beta 1](https://github.com/verrun-dev/verrun/releases/tag/v0.7.0b1)** lets you [check a feature built in parts](docs/guide.md#check-a-feature-built-in-parts) against a test you wrote before the first task. [See all changes](CHANGELOG.md#070b1-beta-1-2026-12-30).
>
> **Upgrading with open tasks?** This release changes guarded code and prompts. Finish important tasks first or stop active runs and back up `.verrun/local/` privately. Check `verrun status ID`. If only the rules changed, an open task with a ready specification keeps its saved state until you accept a new baseline with `verrun approve ID --baseline`. Review the scope first. Old approvals do not transfer. Changes to source or specification can still invalidate them, and an incompatible scope can require refinement. After an interrupted model call, use `verrun resume ID` at an interactive terminal to authorise the next call. The interrupted call still counts.

[Quick start](#quick-start) · [Architecture](#architecture) · [CLI reference](#how-to) · [Guide](docs/guide.md)

## Quick start

Start at the root of a Git repository you trust. You need Git, Python 3.11+ and a signed-in provider CLI or a [local model](docs/local-models.md). See [installation and sign-in](#get-started) for alternatives to Homebrew.

**1. Set up the project once.** Run each command separately so you can review the proposed build before it runs.

```sh
brew install verrun-dev/tap/verrun
verrun --version
cd ~/git/my-project
verrun init
```

Check the detected build, modules and test commands. Type `y` to save a correct proposal. Continue to setup to choose providers and permissions. If you left setup early, run `verrun setup`. For cloud models, Enter at the subscription question declines access. Authorising Claude separately still requires subscription permission.

**2. Verify the starting point.** Skip this check if you ran it at the end of interactive `verrun init`. After a standalone `verrun setup`, run it separately. It runs the project's checks in a copy without calling a model.

```sh
verrun check
git status --short
```

Review and commit the shared setup files before asking for a local task branch. Keep personal settings out of Git. Starting without code? Choose a [starter project](docs/guide.md#starting-from-an-empty-repository) in `verrun init`.

**3. Run a change from the CLI.** This example targets a Kotlin service with a greeting endpoint. Replace the request with a rule and an edge case from your project.

```sh
verrun new bug \
  "On GET /hello/formal, reject two name parameters with HTTP 400. Keep a comma inside a single name." \
  --auto
```

Review the build permissions and model call limit before answering `y`. For step-by-step approval, omit `--auto`. For a task whose scope you already approved manually, start implementation with `verrun run F001`.

**4. Inspect the result.** Use the task ID printed by Verrun in place of `F001`.

```sh
verrun status F001
verrun diff F001
verrun report F001
git show verrun/F001
```

Run `diff` once a candidate exists and `git show` after the local commit. You choose when to merge. If the task paused, follow the next command in `status`. After an interrupted model call, confirm with `verrun resume F001` at a terminal.

## Architecture

The CLI starts or resumes a task. The workflow checks permissions and coordinates the model calls, build and review. You can inspect saved evidence while the task is paused.

```mermaid
flowchart TD
    CLI["CLI · init, check, new, run, resume"] --> CONFIG["Project settings and build discovery"]
    CONFIG --> FLOW["Task workflow"]
    FLOW --> RULES["Approved files, permissions and call limit"]
    RULES -->|Allowed role| ADAPTER["Provider adapters"]
    ADAPTER <--> MODELS["Provider CLI or local model"]
    ADAPTER -->|Proposed edits| COPY["Working copy"]
    CONFIG -->|check| COPY
    COPY --> BUILD["Project build and tests"]
    BUILD --> PROOF["Verify test reports and changed files"]
    PROOF -->|Correction allowed| FLOW
    PROOF -->|Verified task| REVIEW["Independent review and final approval"]
    REVIEW -->|Approved| GIT["Local task branch or patch"]
    FLOW --> STATE["Local task records and evidence"]
    PROOF --> STATE
    STATE --> READ["CLI · status, diff, report"]
    classDef engine fill:#dcfce7,stroke:#15803d,color:#052e16
    classDef entry fill:#dbeafe,stroke:#1d4ed8,color:#0b1f4d
    classDef external fill:#f3f4f6,stroke:#4b5563,color:#111827
    class CLI,READ entry
    class CONFIG,FLOW,RULES,ADAPTER,COPY,PROOF,REVIEW engine
    class MODELS,BUILD,GIT,STATE external
```

Shared settings live in `.verrun/verrun.toml`. Personal choices stay in `.verrun/verrun.local.toml`. Each task keeps its records under `.verrun/local/`, including a summary after final approval. See [how the checks work](#how-it-works) for the Fast and Standard pipelines.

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

Return to the [quick start](#quick-start) to run a change or follow the [manual workflow](docs/guide.md#the-whole-flow). For an existing setup, `verrun init --review-checks` compares the saved checks with a fresh proposal and asks before writing.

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

**What still needs you?** Expanding the scope, changing existing test lines or resolving a blocking design decision requires your input. Check the next step with `verrun status F001`. To preview a queue without starting work, use `verrun run-all --dry-run --json`.

[`verrun run-all --isolated`](docs/controller.md#offline-batch-checks) runs builds
offline on supported macOS and Linux systems. [`verrun serve --stdio`](docs/controller.md)
lets an IDE inspect progress and request approval of the exact candidate.

The startup question shows planned calls, the worst case within the correction limits and the limit you authorise.
Before refinement it uses the largest route. After refinement the default follows the actual route.
For example, a Fast bug fix with a RED test normally takes four calls and has a ceiling of 34 with the default settings.
Use `--max-calls` to set your own total, including previous calls on this task. The example above limits it to seven.

When a round would exceed the budget, Verrun saves the task before starting the round.
For example, four calls already used, three approved calls still reserved and three new
calls require ten in total. A limit of eight pauses the task. Run `verrun status F001`
to inspect the stop. To raise the limit, replace `N` in `verrun resume F001 --auto --max-calls N`
with the **total** you approve. Verrun never raises it for you.

The repository's example uses stand-in models. Its shortened output shows the steps after you give permission.

```text
[MODEL] F001 · refine · turns your description into a specification and proposes the scope
        scope: tests/test_calc.py, src/calc.py
[MODEL] F001 · tests · writes the tests
[CHECK] TEST-RED · passed · 3 tests          the new test fails without the fix, as it should
[MODEL] F001 · implement · writes the change
[CHECK] UNITTEST · passed · 3 tests          your own build and tests pass
[MODEL] F001 · final-review · APPROVED
[VERRUN] Automatic run finished: F001 is committed as d860c387b6 on verrun/F001.
         Nothing was merged or pushed: read it, then merge it yourself.
```

Verrun saves the task if the original build fails or a limit is reached. Deep risk and scopes above fifteen files also require an owner decision.

### When it stops before the first call

`--auto` ends in a commit on the task's own branch, so Verrun first checks that such a commit can be made. One check answers it, and `suggest` shows the same answer before you pick a task.

| The check says | What it means | What happens |
| --- | --- | --- |
| ready | Your source files are the last commit, and the task branch is free | The run goes on |
| blocked | Uncommitted or untracked source files, no first commit, or the branch `verrun/F001` exists already | The run stops and names every file. No model was called |
| unknown | Git or a source file could not be read | The run stops. A tree that could not be read is never taken for a clean one |

At a terminal you answer the stop in place: fix the files in another window and type `r` to have the check made again, type `p` to go on with a verified patch (a `.diff` you apply yourself) in place of a commit, or press Enter to stop. The patch is offered when the check says blocked, not when it says unknown. Verrun stages, stashes and commits nothing for you. Without a terminal the run stops and prints the command that continues it.

**`suggest` or `new`?** Use `verrun new` when you know the change: one sentence is enough. Use `verrun suggest` when you want Verrun to look for a small first task; it costs one model call, and a task you pick from it reuses the checked suggestion when it can. When it cannot, `refine` says why.

### Larger changes

- **Features.** Describe the whole use case, including edge cases. The scope can include up to 16 implementation files and 16 test files. If a model needs more, `SCOPE_REQUIRED` shows the exact addition. Approve it with `y` to continue with the work already done. Reviewers track open findings such as `CR-001` across rounds. Style preferences stay advisory.
- **Changing a rule.** For example, ask `verrun new feature "Raise the reward rate from two to three points per euro and keep zero-value orders at zero" --auto`. Verrun proposes exact changes to existing assertions. Review the diff once and answer `y` to continue. A `before_red` change proves the old code fails. A `before_green` change updates a related expectation after that proof.
- **Refactors.** For unchanged behaviour, `preserve` checks the full baseline test inventory without requiring a failing test. Optional characterisation tests must already pass on the original code. `move_block` transfers blocks larger than 16,000 characters verbatim.
- **Repository lessons.** A reviewer can suggest a short rule after a task. Review the diff after an interactive automatic run or later with `verrun approve F001 --lessons`. Run `verrun lessons` to see saved rules, when they apply and which suggestions await review. Enter leaves the file alone. If you save it, commit `.verrun/lessons.toml` separately to share it. Future tasks get relevant advice by role and file. Run `verrun config lessons off` to opt out in this checkout or `verrun config lessons on` to opt back in. Tasks already started keep their original choice. [How selection and approval work](docs/guide.md#repository-lessons).

See the [guide to automatic runs](docs/guide.md#letting-one-command-answer-the-approvals) for limits, scope extensions and review decisions.

## How it works

The scope determines how Verrun checks the change. Fast goes straight to the agreed test strategy. Standard adds a plan and independent plan reviews.

```mermaid
flowchart TD
    A["Describe one change"] --> B["Propose a scope and test strategy"]
    B --> C["Approve scope and choose pipeline"]
    C -->|Standard| P["Draft and review the plan"]
    P -->|Plan approved| S{"What needs proof?"}
    C -->|Fast| S
    S -->|Changed behaviour| R["RED · Reproduce the failure"]
    S -->|Refactor| K["Preserve · Record baseline tests"]
    S -->|Existing checks suffice| I["Implement the change"]
    R --> I
    K --> I
    I --> G["GREEN · Check the build and reports"]
    G --> V["Review the verified change independently"]
    V -->|Result approved| E["Commit on a local task branch"]
    E --> M["You decide whether to merge"]
    classDef you fill:#dbeafe,stroke:#1d4ed8,color:#0b1f4d;
    classDef model fill:#eee5ff,stroke:#694594,color:#21142f;
    classDef engine fill:#dcfce7,stroke:#15803d,color:#052e16;
    class A,M you;
    class B,P,I,V model;
    class C,S,R,K,G,E engine;
```

**Blue is you, purple is model work and green is Verrun.** This shows a successful run with branch delivery. Approvals can come from you or from `--auto` within its limits. A failed check can trigger a correction and another check. When Verrun needs your decision, it saves the task.

For a changed rule, a single failing assertion can prove the change if you approved the exact edit and the same test passed before. For a refactor, optional new tests must pass on both the original and the changed code.

During GREEN, Verrun checks all files edited by the writer for whitespace errors and
conflict markers before running generators or starting a fresh baseline build. Generated
files get separate checks. If a diff fails, `verrun report F001 --debug` helps you
inspect the stop. A skipped build provides no evidence that tests passed.

| | Fast | Standard |
| --- | --- | --- |
| For | Small, low-risk changes | Larger changes, design or higher risk |
| Adds | | A plan, reviewed by an architect and a tester before any code |
| Model calls when nothing has to be redone | Usually 4 | Usually 7 |

Verrun recommends one and you decide. Security work always runs on Standard, with a security review as well.

One subscription is enough. Run `verrun setup --provider codex` (or use `claude` or `gemini`) to use it for every role. The reviewer gets a separate session. You can also choose a different provider for the review.

## Developing Verrun with Verrun

We use [dogfooding](docs/DOGFOODING.md) for part of Verrun's development. A separately installed version runs a task against a checkout of this repository. It tests the proposed change in a copy and delivers a local branch. A maintainer reviews the branch and decides whether to merge it. The running version stays separate from the code under test.

Two changes developed this way are [detecting a root `openapi.yaml` for Vitest](https://github.com/verrun-dev/verrun/commit/648f14466d41bd14bcc34b93cf26d817533e18ac) and [finding parent MSBuild settings for .NET](https://github.com/verrun-dev/verrun/commit/9b1736aee05062ce87f6363bc98177b91859b61c).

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
