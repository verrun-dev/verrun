# Verrun

[![CI](https://github.com/verrun-dev/verrun/actions/workflows/ci.yml/badge.svg)](https://github.com/verrun-dev/verrun/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/verrun-dev/verrun?include_prereleases&label=release)](https://github.com/verrun-dev/verrun/releases)
[![License](https://img.shields.io/badge/license-Apache%202.0-blue)](LICENSE)

**Describe a change in one sentence. Get back a tested, reviewed commit on its own branch.**

Verrun (Verified Run) is a command-line tool that coordinates coding models through a fixed process to agree on the scope, write the tests, make the change, run your own build, review the result. The models propose. Verrun decides what they may change, runs the checks itself, and stops when it needs you.

- **You keep control.** You approve the scope and merge the branch yourself. Verrun never merges or pushes.
- **Done means checked.** Your project's own build and tests must pass, and a separate model call reviews the change.
- **It runs on your machine.** Use a signed-in `codex`, `claude` or `agy` CLI, or connect a [local model](docs/local-models.md) on loopback. Verrun needs no API key.

> **[Verrun 0.3.2 preview](https://github.com/verrun-dev/verrun/releases/tag/v0.3.2)** shows the current step, remaining work, model calls, active time and reported tokens in the terminal. When you resume, Verrun keeps your choice of a patch and checks the evidence before offering it. See the [changelog](CHANGELOG.md#032-preview-2026-12-23) for the verification and Liquibase fixes.
>
> **Upgrading with open tasks?** The approval policy changed. Review each task with a saved baseline and renew its approval with `verrun approve ID --baseline`. If Verrun reports a conflict between two test report groups, rename one in `.verrun/verrun.toml` before running `verrun check` again.

### On main since 0.3.2

For Spring projects, `init` can propose JVM class rules and a Liquibase XML layout. The full build checks the module and report that ran each recognized new unit test. You can also [pin a PostgreSQL integration check](docs/guide.md#checking-the-postgresql-version) to the exact server version. Review the [unreleased changes](CHANGELOG.md#unreleased) before resuming open tasks.

## Quick start

These examples use [Verrun 0.3.2](#get-started).

From the root of a Git repository, follow three steps in a terminal.

1. **Set up** with `verrun init`. In an empty folder, run `git init` first and choose a starter for Python (`unittest` or `pytest`), Java (`Maven` or `Gradle`), TypeScript (`Yarn` and `Vitest`), Go or a Spring Boot service in Java or Kotlin. In an existing repository, review the proposed build commands and choose explicitly if several technologies match. Continue to provider setup.
   - If you generated a starter, review the files and make the first commit (`git add -A && git commit -m "Start the project"`) before starting a task or saving a baseline check.
   - If `init` reports **Context only** (for example, a missing lockfile or omitted `VERRUN_TECHNOLOGIES`), add the prerequisite or set `VERRUN_TECHNOLOGIES=dist:entry` and run `verrun init` again to upgrade `.verrun/verrun.toml` in place.
2. **Check** with `verrun check`, or accept the same offer during setup. It runs the project's checks without a model.
3. **Start a task** with `verrun suggest`. Pick a number and opt into `--auto`, or describe the change yourself with one of these commands.

```sh
verrun new feature "Count words across multiple input files and report each total" --auto
verrun new refactor "Extract the word counter without changing any results" --auto
verrun new bug "Treat a line containing only tabs as empty" --auto
```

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

On main, a [cross-module RED task](docs/guide.md#red-across-modules) can reproduce a bug in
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

A successful automatic run leaves a local commit on a branch such as `verrun/F001`. Review it with
`git show verrun/F001`. You decide when to merge.

## Get started

You need macOS or Linux, Python 3.11+ and Git. For hosted models, sign in with one of these subscriptions. You can also [set up local inference](docs/local-models.md).

| Subscription | CLI | Sign in |
| --- | --- | --- |
| ChatGPT | `codex` | `codex login`, and choose ChatGPT |
| Claude | `claude` | `claude auth login --claudeai` |
| Google | `agy` | open `agy` and sign in with Google |

**1. Install the released preview**

```sh
brew install verrun-dev/tap/verrun
```

To update an existing Homebrew installation, run `brew update` and `brew upgrade verrun-dev/tap/verrun`.
With pipx, use `pipx install git+https://github.com/verrun-dev/verrun.git@v0.3.2`.
Run `verrun --version` to confirm you are using **0.3.2**.

If another installation comes first on your PATH, use `"$(brew --prefix)/bin/verrun" --version` to check the Homebrew copy.

**2. Set up your project.** Run the command at the root of your Git repository.

```sh
cd ~/git/my-project
verrun init
```

`init` shows the build and test commands it found. Type `y` to accept them, then press Enter to go on to setup, where you choose your provider. Accepted an older proposal? `verrun init --review-checks` shows how it differs from today's and changes it only with a yes.

**3. Check that your build works in Verrun.** Accept the offer after setup or run the command below. This calls no model and changes no source file.

```sh
verrun check
```

**4. Start with something small**

```sh
verrun new bug "Describe a small bug and how to reproduce it"
```

Verrun asks before it calls a model, shows the scope for you to approve, and asks again before the change is final. At that last question, `y` approves and `c` approves and commits at once. Lost track? `verrun status` shows your open tasks and the exact command that comes next.

**5. Read the change and commit it.** Use the task ID Verrun printed. If you answered `c`, it is committed already.

```sh
verrun diff F001
verrun commit F001
```

The commit is on the branch `verrun/F001`. Merge it when you are happy with it.

<details>
<summary>Good to know the first time</summary>

- **No idea what to start with?** `verrun suggest` shows up to three distinct choices with one model call. Use `verrun suggest --limit 5` for up to five. Type a number to start one or press Enter to finish. You can then choose automatic approvals.
- **Is one sentence too little?** Add `--describe` to `verrun new`, or type `d1` instead of `1` after `verrun suggest`. Answer the short questions, change what you like and register the result. Nothing is saved and no model is called before you say yes.
- **Does the next task need the previous change?** Add `--requires-source F001` to `verrun new` or `verrun intake` to check the [verified files](docs/controller.md#offline-batch-checks) before starting. On main, later release notes can coexist with a changelog Verrun added to scope automatically. Use `--depends-on F001` for ordering alone.
- **README.md or AGENTS.md missing?** `init` needs both and offers to draft them with one model call. You see the text before it is saved. In a repository without source code it first asks up to five short questions about what the project is for and what it will be built with.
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
| Continue a task that stopped | `verrun resume F001` |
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

In a terminal, `--auto` asks once before the first check or model call. A yes allows the project's build commands to run generated code with your account's permissions for that task and setup until the command ends. A new `resume --auto` asks again. To process a queue, preview it with `verrun run-all --dry-run`.
[`verrun run-all --isolated`](docs/controller.md#offline-batch-checks) runs builds
offline on supported macOS and Linux systems. [`verrun serve --stdio`](docs/controller.md)
lets an IDE inspect progress and request approval of the exact candidate.

Fast allows 8 model calls and Standard 18. Four or more files in scope or a security review raise the limits to 11 and 26. The startup question shows the limits. An explicit `--max-calls` overrides them, including calls already made on the task. The example above allows seven in total.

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

Verrun saves the task if the original build fails or a limit is reached. Run `verrun status` for the next command. Deep risk, changes to existing test lines and scopes above fifteen files require an owner decision.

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
- **Lessons.** When an interactive automatic run finishes with a new lesson, review the diff and answer `y` to save it to `.verrun/lessons.toml`. Press Enter to leave the file alone. You can review later with `verrun approve F001 --lessons`. Commit the file separately to share lessons.

See the [guide to automatic runs](docs/guide.md#letting-one-command-answer-the-approvals) for limits, scope extensions and review decisions.

## How it works

```mermaid
flowchart TD
    A["You describe the change"] --> K["Preflight checks the original build when enabled"]
    K --> B["Refine: specification and scope"]
    B --> C{"You approve the scope"}
    C -->|"Fast: small, low risk"| T["Write the tests"]
    C -->|"Standard: larger or riskier"| P["Write a plan"]
    P --> Q["Independent plan reviews"]
    Q -->|"changes wanted"| P
    Q --> R{"You approve the plan"}
    R --> T
    T --> RED["RED: the new test fails for the right reason"]
    RED --> I["Make the change"]
    I --> G["GREEN: your build and tests pass"]
    G -->|"fails"| I
    G --> V["Independent review of the change"]
    V -->|"changes wanted"| I
    V --> D{"You approve the result"}
    D --> E["Local commit on verrun/F001"]
    E --> M["You merge it"]
    classDef you fill:#dbeafe,stroke:#1d4ed8,color:#0b1f4d;
    classDef model fill:#eee5ff,stroke:#694594,color:#21142f;
    classDef engine fill:#dcfce7,stroke:#15803d,color:#052e16;
    class A,C,R,D,M you;
    class B,T,P,Q,I,V model;
    class K,RED,G,E engine;
```

**Blue is you, purple is a model call, green is Verrun.** Every step is saved, so a stopped task continues where it was. RED is skipped for work that cannot have a failing test first, such as documentation or a behaviour-preserving refactor. The scope you approve says which applies.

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

### The parts

```mermaid
flowchart LR
    YOU["You, at a terminal"] --> CLI["verrun command line"]
    subgraph ENGINE["Verrun, on your machine"]
        CLI --> SETUP["Setup: init, setup, doctor, check"]
        CLI --> FLOW["Workflow: the stages of one task"]
        FLOW --> SCOPE["Scope: a model proposes, only approved files change"]
        FLOW --> RULES["Approvals: what a yes covers, and when it ends"]
        FLOW --> QUAL["Checks: RED, GREEN and your test reports"]
        FLOW --> PROV["Providers: one bounded model call at a time"]
        FLOW --> COMMIT["Commit: one local commit per task"]
    end
    SETUP --> TOML[".verrun/verrun.toml: shared settings, in Git"]
    SETUP --> BUILD
    FLOW --> LOCAL[".verrun/local: tasks and evidence, not in Git"]
    PROV --> AI["Official CLI or your local model endpoint"]
    QUAL --> BUILD["Your build and native test reports"]
    COMMIT --> GIT["Your repository: branch verrun/F001"]
    classDef you fill:#dbeafe,stroke:#1d4ed8,color:#0b1f4d;
    classDef engine fill:#dcfce7,stroke:#15803d,color:#052e16;
    classDef outside fill:#f3f4f6,stroke:#4b5563,color:#111827;
    class YOU you;
    class CLI,SETUP,FLOW,SCOPE,RULES,QUAL,PROV,COMMIT engine;
    class TOML,LOCAL,AI,BUILD,GIT outside;
```

**Green is Verrun, grey is yours and stays where it is.** The command line starts either the setup commands or the workflow of one task. A task reaches its model through a provider adapter. It never edits your files directly from a model's answer: the scope part applies the proposed edits to the files you approved, and the checks part runs your build and reads its test reports. Everything about a task, with the evidence of each check, is kept under `.verrun/local`.

One subscription is enough: `verrun setup --provider codex` (or `claude`, `gemini`) uses it for every role, and the reviewer still gets a session of its own. With two or three, another provider than the writer does the review.

## What you can rely on, and what not

| Verrun makes sure that | |
| --- | --- |
| Models stay in scope | A model proposes edits. Verrun applies them only to the files you approved |
| Tests really ran | The proof is your build's own test reports, not what a model says. A test that failed in RED must pass in GREEN |
| Reviews are independent | The reviewer gets the change and the test results, not the writer's conversation |
| An approval means one thing | It covers one exact scope or change. If the source, the specification or the rules change, you are asked again |
| Runs are bounded | Automatic runs respect the task's total call limit |

> **Verrun is not a sandbox for ordinary checks.** Interactive checks and `verrun check` run as ordinary processes on your machine, as you, with the generated code in them. Use them only on repositories you would build yourself. [`verrun run-all --isolated`](docs/controller.md#offline-batch-checks) runs offline batch builds inside an OS sandbox on supported macOS and Linux systems.

Verrun does not host models, merge branches or push commits. The Gradle setup is tried on one Java project; Kotlin and multi-project Gradle builds are proposed from the same rules but not yet tried. Maven runs with empty user settings, so a build that needs credentials from your `settings.xml` is not supported yet.

## More

- [Guide](docs/guide.md): every command, approval and setting.
- [Roadmap](docs/ROADMAP.md): what comes next, and what is not built.
- [Changelog](CHANGELOG.md): what changed, and how to upgrade.
- [Contributing](CONTRIBUTING.md): bug reports and experience from real projects are welcome.
- [Moving from Factory](docs/MIGRATING.md), the name before 0.1.0.
- License: [Apache 2.0](LICENSE).
