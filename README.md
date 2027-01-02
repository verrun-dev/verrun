# Verrun (Verified Run)

[![CI](https://github.com/verrun-dev/verrun/actions/workflows/ci.yml/badge.svg)](https://github.com/verrun-dev/verrun/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/verrun-dev/verrun?include_prereleases&label=release)](https://github.com/verrun-dev/verrun/releases)
[![License](https://img.shields.io/badge/license-Apache%202.0-blue)](LICENSE)

**Turn a change request into a tested Git branch in your existing project.**

Verrun coordinates your coding agents, runs your build in a copy of the project and checks the test reports. A separate session reviews the diff. You get a local branch and a report. Verrun never merges or pushes.

## Quick start

**1. Install the beta on macOS or Linux.** You need one signed-in CLI (Codex, Claude Code or Antigravity) or a [local model](docs/local-models.md).

```sh
brew install verrun-dev/tap/verrun
```

[Other install options and sign-in](#get-started) · [Supported projects](#supported-projects)

**2. Try one small change.** Open a terminal at the root of a Git project you trust, with a clean working tree and tests you can run locally. Replace the example with a rule from your project.

```sh
verrun feature "Reject negative prices, allow zero and test both cases"
```

The first time, Verrun offers to run `init` or `setup` in your terminal. It saves settings in `.verrun/` and continues with your request.

- Review the proposed build commands. Type `y` to save them. Enter leaves the project in read-only mode.
- Choose your provider and review the permissions. You can skip drafting missing documentation.
- Local builds can run generated code with your account's permissions. At the build prompt, `y` approves the checks and the displayed model call budget. If offered, `y 7` caps this task at seven calls.

**3. Review the result.** Inspect the diff and test results using the task ID Verrun prints. The ID for `verrun/F001` is `F001`.

```sh
verrun diff F001
verrun report F001
```

Your current branch stays checked out. If Verrun pauses, run `verrun status` to see the next step. [Setup questions explained](docs/guide.md#quick-start) · [Larger requests and named branches](#follow-one-request-from-start-to-delivery)

<details>
<summary>No task in mind? Ask Verrun for suggestions or start in your coding chat.</summary>

Start with `verrun init` and follow the setup prompts. You can run `verrun check` to see which tests pass without calling a model.

When you are ready, `verrun suggest` uses one model call to find up to three small tasks. Pick a number to start one or press Enter to leave without starting a task.

If you prefer working in a coding chat, ask your agent to help you choose a first task.

```text
Look at this repository and suggest one small change I can verify with a test.
Show me the current behavior, the expected result and the Verrun command to run.
Leave the files unchanged and let me run the command myself.
```

</details>

## What Verrun delivered in Startlån

[Startlån](https://github.com/verrun-dev/startlaan) is a fictional Norwegian municipal loan service built with Kotlin, Spring Boot, PostgreSQL and React across eight Maven modules. We gave Verrun two separate requests.

| Request | What changed | Verified result |
| --- | --- | --- |
| [Prioritize cases for municipal staff](https://github.com/verrun-dev/startlaan/blob/main/oppgaver/05-arbeidsliste.md) | `GET /api/cases/worklist` shows only cases from the officer's municipality. Replies come first, then new applications, then cases under review. Applicants get HTTP 403. | [57 tests passed](docs/startlaan.md#what-the-worklist-delivered) · [Feature branch](https://github.com/verrun-dev/startlaan/tree/verrun/bedre-saksoversikt) |
| [Load the case list without fetching entire journals](https://github.com/verrun-dev/startlaan/blob/main/oppgaver/02-lesemodell.md) | Across four modules, Verrun changed `GET /api/cases` to fetch six fields in one query per lookup, preserving the response, ordering and access rules. | [54 tests passed before and after the second commit](docs/startlaan.md#what-the-refactoring-delivered) · [Refactoring branch](https://github.com/verrun-dev/startlaan/tree/verrun/lesemodell-med-bevaring) |

Warp operated the terminal. Verrun split each request into two dependent parts, checked both commits together and delivered **one branch and one report per request**. The developer approved the local builds. [See the commands, commits and checks from the beta 5 development build](docs/startlaan.md).

## More ways to use Verrun

| I want to… | Where to start |
| --- | --- |
| Check setup without spending a model call | Run `verrun check` after setup to build a copy and inspect the test results. |
| Refactor existing code | `verrun refactor "Extract the invoice parser and keep all accepted formats"` |
| Give Verrun a larger request | Write a brief with a title and acceptance criteria. Run [`verrun feature SPEC.md`](#see-it-in-action) or [`verrun refactor SPEC.md`](#refactor-six-modules). |
| Review each step myself | Use `verrun new feature "Reject negative prices and allow zero"` for [manual approvals](docs/guide.md#the-whole-flow). |
| Reuse what the project has learned | Run [`verrun lessons`](docs/guide.md#repository-lessons) to review local rules and suggestions. |
| Start a new project | Run `git init` in an empty folder, then `verrun init` and [choose a starter](docs/guide.md#starting-from-an-empty-repository). |

[CLI reference](#how-to) · [Workflows](#choose-the-workflow-once) · [Approvals](#choose-when-verrun-asks-you) · [How it works](#how-it-works) · [Architecture](#architecture) · [Guide](docs/guide.md)

## Supported projects

Verrun recognises Python (pytest and unittest), Java and Kotlin (Maven and Gradle), JavaScript and TypeScript (Vitest), Go, Rust (nextest) and .NET (VSTest). [Check the layouts and test reports](docs/evidence-formats.md).

**Already using pytest?** Keep `calc.py` and `test_calc.py` together at the repository root. Verrun also recognises a root module with `tests/test_calc.py`, packages and `src/` layouts. [See Python examples](docs/guide.md#python-project-layouts).

**Kotlin and React in one repository?** In Startlån, Maven builds both. `verrun init` identifies the frontend, `verrun setup` checks Node.js and npm, and `verrun check` lists the [Vitest results separately from the JVM tests](docs/guide.md#frontend-tests-in-a-maven-module).

**What goes in Git?** Before a multi-part plan, review and commit `.verrun/verrun.toml` and any ignore rules added by `init`. If prompted, keep the request open and follow the Git commands in a second terminal. Keep `.verrun/verrun.local.toml` and `.verrun/local/` private.

If the detected checks miss something, use `verrun init --review-checks` to compare an existing configuration with the current proposal. [Tell us where you got stuck](https://github.com/verrun-dev/verrun/issues) with your OS, build tool and Verrun version. Leave out private code and data.

<details>
<summary>Existing projects, build tools and test reports</summary>

If `init` reports **Context only**, add the missing prerequisite (such as a lockfile) or set `VERRUN_TECHNOLOGIES=dist:entry` for your plugin and run `verrun init` again. If several technologies match, choose the build you want to check.

Review your checks after a lockfile change, a file deletion or a new module test.
Verrun selects the accepted build if the choice is clear. If several builds match, it asks
at a terminal or lists `choices` in `--json`. It updates Yarn, npm or pnpm install steps,
keeps custom checks and comments, and validates the settings before writing. See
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

## See it in action

**One request → two parts → three commits on one local branch.** In this example, a Java shop needs a pricing module. The basket must use the new price type and catch integer overflow.

<details>
<summary>Follow the shop example from setup to the final diff</summary>

[![Verrun workflow from init and setup to one task commit or a verified multi-part feature branch. The Maven example resumes at the second task and delivers three signed commits.](https://github.com/verrun-dev/verrun/releases/download/v0.8.0b1/verrun-feature-flow-en.png)](https://github.com/verrun-dev/verrun/releases/download/v0.8.0b1/verrun-feature-flow-en.png)

### 1. Let Verrun read the project

```console
$ verrun init
__     __        ____
\ \   / /__ _ __|  _ \ _   _ _ __
 \ \ / / _ \ '__| |_) | | | | '_ \
  \ V /  __/ |  |  _ <| |_| | | | |
   \_/ \___|_|  |_| \_\\__,_|_| |_|

╭────────────────────────────────────────────────────────────────────────────╮
│  Verrun init · shop                                                        │
╰────────────────────────────────────────────────────────────────────────────╯
Repository  ·  10 files
  Languages  Java (4), Python (1)
  Files      3 source  ·  2 test  ·  3 build  ·  0 CI

Proposed checks  ·  run later in a copy of the repository
  File          .verrun/verrun.toml  ·  shared through Git
  Modules       shop-dsl · shop-functions
  Full check    mvn -B -ntp clean verify
  Diff check    git diff --check

? Save these build checks? [y/N/v]:  (Enter = not now)  > y
✓ Init complete · .verrun/verrun.toml written
```

Press **v** to see the full configuration or **y** to save it. Press **Enter** at this prompt to defer the build settings. Saving starts no build. Continue to setup or run `verrun setup` later to choose providers and review permissions. Review and commit the shared settings before starting the multi-part plan.

### 2. Start a feature from Markdown

For a multi-part feature or refactoring, **the brief names the branch**. Start `SPEC.md` with `# Add checked basket pricing` and run one command.

```sh
verrun feature SPEC.md
```

Verrun proposes `verrun/add-checked-basket-pricing`. For a refactoring, `verrun refactor SPEC.md` uses the same rule. Check the proposed name before you confirm. [Choose a shorter name or include the task type](#follow-one-request-from-start-to-delivery) with `--name`.

Verrun can handle the brief as one task or propose a plan for larger changes. For a multi-part plan, confirm planning first. The next prompt shows the workflow preference, minimum test evidence, scheduled approvals and files for the proposed parts. Review the whole plan before Verrun runs it.

**The shop example** uses a brief one directory up and an optional acceptance program. Commit the program outside the configured workspace before you start. The following walkthrough uses title-based branch names and the recorded checks and commits from an earlier pilot.

<details>
<summary>Read the shop’s SPEC.md</summary>

> **Add checked basket pricing**
>
> Create one new Maven module shop-pricing. Use the controller's scaffold, not handwritten build files. Two separately deliverable milestones are required. Deliver and verify the price type before implementing the basket, which depends on the first delivery. Each has its own tests. Do not touch other modules, existing tests, build files or docs.
> - R1. In shop-pricing/src/main/java/example/shop/Price.java create public Java 21 record Price(int cents) in package example.shop. Reject negative cents with IllegalArgumentException, allow zero and every positive int. Add PriceTest in shop-pricing/src/test/java/example/shop/PriceTest.java using JUnit Jupiter, including boundaries.
> - R2. In shop-pricing/src/main/java/example/shop/Basket.java create public final class Basket in example.shop with public static int total(Price... prices). Sum cents exactly, return zero for no inputs, throw ArithmeticException on overflow. Add BasketTest in shop-pricing/src/test/java/example/shop/BasketTest.java using JUnit Jupiter covering normal totals, empty input, overflow. Keep the Price implementation unchanged.

</details>

```sh
verrun feature ../SPEC.md --acceptance acceptance/total.py
```

| Part | Work | Maven tests passed |
| --- | --- | --- |
| F001 | Add a price type with validation | 8 |
| F002 | Check the basket total for overflow | 13 |

We interrupted the pilot after the price commit. From the original checkout, resume the only unfinished plan with the command below. Verrun keeps the first commit and the acceptance check.

```sh
verrun feature --resume
```

### 3. Inspect the branch

Verrun checked the combined project and ran the acceptance program in a fresh clone. The original checkout stayed on its starting branch. With the name proposed above, inspect the result with these commands.

```sh
git log --oneline HEAD..verrun/add-checked-basket-pricing
git diff HEAD...verrun/add-checked-basket-pricing
```

The pilot produced three commits. All three passed `git verify-commit` with the pilot's signing key.

```text
f3673e6 feat(pricing): Add Basket total with overflow check
c3704d6 feat(pricing): Add Price record with validation
07d49c3 Add Maven module shop-pricing
```

</details>

## Refactor six modules

**One brief, six signed commits, 60 changed files.** In a sample Maven project, 53 public Java methods each calculated the same price. We asked Verrun to move that logic into a shared helper and preserve the results, including overflow cases.

After setup, choose an optional final check once per checkout. Commit the check outside the editable workspace first.

```sh
verrun config acceptance acceptance/check.py
```

Then describe the change and the behavior to keep in a Markdown file. Our brief listed six milestones in dependency order, one per module.

```sh
verrun refactor ../SPEC.md
```

Verrun asks before planning and again before running the proposed parts. In this pilot the remaining steps ran without intervention. The final check exercised all 53 methods with 49 input pairs each, for **2,597 comparisons**.

For a new run with the heading `# Extract the pricing rules`, inspect the resulting branch and all six parts in one report.

```sh
git diff HEAD...verrun/extract-the-pricing-rules
verrun report verrun/extract-the-pricing-rules
```

We ran this on the development build at `1f133bd` with Java 21, cached dependencies and a test signing key. We added `--subscription-only` for one run. A single provider handled 19 calls, with separate sessions for writing tests, implementing changes and reviewing each part. Your project’s approval rules can require additional decisions.

**Refactoring without behavior changes?** Add a line reading `Verification: PRESERVE` to your Markdown request and run `verrun refactor SPEC.md`. Each part must keep the same tests passing before and after its change. Incompatible project rules or missing test report settings stop planning before a model call.

**Interrupted?** In the original checkout, run `verrun feature --resume` for either a feature or a refactoring. With several plans, use the title, branch or ID, for example `verrun resume "Extract the read model"`. Verrun shows where it will continue before you confirm. [How Verrun splits a request](docs/guide.md#let-verrun-split-a-larger-request).

For a trusted project without offline Java tools, review the local checks and budgets at the plan prompt.
`y` covers the first pending part and final checks. Each later part asks separately because it can run
newly generated code with your account permissions outside the OS sandbox. Enter saves the plan and stops.
Unattended queues still require isolation.

If you press Ctrl-C during a build in part two, you can confirm the saved checkpoint from that same checkout. Part one stays integrated. You can even [rename the request](#follow-one-request-from-start-to-delivery) and resume by its new title. If a model call has an unknown outcome, Verrun stops before asking to continue. Resolve that call first. A direct `run-all` still stops at a paused part.

### Follow one request from start to delivery

A multi-part feature or refactoring appears once in the original checkout. The branch is `verrun/<title>`. Verrun takes the first Markdown heading at the top of the brief or the opening sentence of a plain request and turns it into a short, lowercase name with hyphens.

**No naming flag needed.** A brief starting with `# Bedre saksoversikt` produces `verrun/bedre-saksoversikt` if that name is free. If the name is taken, Verrun adds a short suffix and shows the proposed branch before you approve the plan.

**Want the task type in the name?** Keep the fixed `verrun/` prefix and put the type in the heading or use `--name`. These examples override the original Startlån titles. Choose one in a fresh checkout.

```sh
verrun feature oppgaver/05-arbeidsliste.md --name "Feature Bedre saksoversikt"
# verrun/feature-bedre-saksoversikt

verrun refactor oppgaver/02-lesemodell.md --name "Refactor Lesemodell"
# verrun/refactor-lesemodell
```

Verrun creates the branch after the integrated checks pass. For the feature example above, use the same name while the plan runs and after delivery.

```sh
verrun status verrun/feature-bedre-saksoversikt
verrun report verrun/feature-bedre-saksoversikt
```

If the plan stops, run `verrun resume verrun/feature-bedre-saksoversikt` in the original checkout. Use `verrun list` to distinguish attempts with the same title. A request ID identifies one attempt. `verrun rename FEATURE_ID "New title"` changes the display title and keeps the approved Git branch name.

The [local report](docs/guide.md#one-receipt-for-the-whole-request) keeps the brief, specifications, summaries and reviews together even after the private clone is gone. The six-module pilot recorded 19 model calls including planning, 60 changed files, zero resumes and a passing acceptance check.

**Carry fixes forward.** If a new test missed a check, the next test writer working on related files
gets a reminder to check test discovery. Verrun selects short, fixed tips from completed local work.
It adds no model calls and grants no permissions. Use `verrun config lessons off` to opt out.
[What stays local](docs/guide.md#learning-from-corrections).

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

## Get started

You need macOS or Linux, Python 3.11+ and Git. For hosted models, sign in with one of these subscriptions. You can also [set up local inference](docs/local-models.md).

| Subscription | CLI | Sign in |
| --- | --- | --- |
| ChatGPT | `codex` | `codex login`, and choose ChatGPT |
| Claude | `claude` | `claude auth login --claudeai` |
| Google | `agy` | open `agy` and sign in with Google |

For Homebrew, follow the [quick start](#quick-start). For pipx, choose a tag from [published releases](https://github.com/verrun-dev/verrun/releases).

```sh
pipx install git+https://github.com/verrun-dev/verrun.git@v0.8.0b8
```

**Upgrading with work in progress?** Finish any parts approved under older rules with the version that checked them first. [Check what carries over](#upgrading-with-open-tasks).

To update an existing Homebrew installation, run `brew update` and `brew upgrade verrun-dev/tap/verrun`.
Run `verrun --version-details` in the same terminal to check the active version.

If another installation comes first on your PATH, use `"$(brew --prefix)/bin/verrun" --version` to check the Homebrew copy.

<details>
<summary>Good to know the first time</summary>

- **No idea what to start with?** `verrun suggest` shows up to three distinct choices with one model call. Use `verrun suggest --limit 5` for up to five. Type a number to start one or press Enter to finish. You can then choose automatic approvals.
- **Is one sentence too little?** Add `--describe` to `verrun new`, or type `d1` instead of `1` after `verrun suggest`. Answer the short questions, change what you like and register the result. Nothing is saved and no model is called before you say yes.
- **Does the next task need the previous change?** Add `--requires-source F001` to `verrun new` or `verrun intake` to check the [verified files](docs/controller.md#offline-batch-checks) before starting. Later release notes can coexist with a changelog Verrun added to scope automatically. Use `--depends-on F001` for ordering alone.
- **README.md or AGENTS.md missing?** Interactive `init` lets you continue to setup and offers to draft missing or empty documents with one model call. You see the text before it is saved. In a repository without source code it first asks up to five short questions about what the project is for and what it will be built with.
- **Another build tool?** [Configure checks for one project](docs/guide.md#the-build-checks-are-configuration) or [add a one-file technology plugin](docs/TECHNOLOGIES.md) to the engine. The [plugin walkthrough](docs/plugin-quickstart.md#6-where-to-start-when-extending-the-engine) says which file to edit for a technology, report format, selector kind or build profile.
- **What goes in Git?** Commit `.verrun/verrun.toml` and any ignore rules added by `init`. Your personal settings and task files stay local.
- **Costs.** Calls count against your subscription. Purchased credits and extra usage are settings in your provider account, so check them first. Verrun limits the number of calls, not their size.

</details>

### Upgrading with open tasks

Beta 8 changes how Verrun handles missing permissions when Antigravity reads files. Open tasks may require fresh approval after the upgrade. Finish work approved under earlier rules with the original engine if you can. Stop active runs before updating. Keep private backups of `.verrun/local/` and `~/.local/share/verrun/batches/` if you have unfinished work.

For Maven projects where a dependency stops RED with `No tests were executed!`, run `verrun init --review-checks` after finishing open tasks. Beta 7 can propose a test filter that includes a unit test in each affected dependency. Review the change before saving it. The selected suite must still demonstrate RED.

If a command rejects `production_sources`, run `verrun --version-details` and check which installation created the settings. Use a compatible engine and keep the file list intact. Review any new checks after finishing open plans.

| What you have | What to do |
| --- | --- |
| A managed feature or refactoring | Run `verrun feature --resume` in the original checkout. Check the next part and confirm once. Continuing an older order requires matching source, settings and checks. Parts approved under obsolete rules need the original engine. |
| A part checked under different rules | Use the engine and settings that checked that part to finish the order, or start a new order for fresh verification. Verrun leaves the incompatible checkpoint alone. |
| A single task | Run `verrun status ID`. If only the rules changed, review the ready specification before `verrun approve ID --baseline`. This resets the active plan, approvals and checks. An interrupted call still counts when you run `verrun resume ID`. |
| Team settings and permissions | Keep your existing `.verrun/verrun.toml`. One-command permissions such as `--subscription-only` and `--authorize-claude` expire after that command. Verrun reads your current permissions again on resume. |

From beta 5 onward, a version number change alone can keep approvals valid. Each saved delivery still has to match its evidence and Git history. Verrun runs the integrated checks and any configured acceptance program before returning the branch.

## How to

| You want to | Do this |
| --- | --- |
| Start a project from nothing | `git init` in an empty folder, then `verrun init` and [choose a starter](docs/guide.md#starting-in-a-repository-init) |
| Know that the build works before a model is called | `verrun check`, or add `--check` to `verrun new` |
| Start a feature | `verrun feature "short request"` or `verrun feature SPEC.md` · [terminal example](#see-it-in-action) |
| Find a first task | `verrun suggest` proposes up to three small ones, with one model call |
| Automate a bug fix after allowing its build checks | `verrun new bug "..." --auto`, see below |
| See where your tasks are | `verrun status` shows each open task and the exact command that comes next |
| Continue a task that stopped | `verrun status F001`, then `verrun resume F001` when indicated |
| Go on after a stop on uncommitted files | Fix the files and answer `r`, or answer `p` for a patch. See [when it stops before the first call](#when-it-stops-before-the-first-call) |
| Merge a reviewed branch | For a single task already committed on `verrun/F001`, run `git merge --ff-only verrun/F001` from the intended base branch. In the manual workflow, use `verrun commit F001` first |
| Refactor across modules | `verrun refactor SPEC.md` · [six-module example](#refactor-six-modules) |
| Continue one unfinished plan | `verrun feature --resume` |
| Verify a feature built across several tasks | `verrun check --together F001 F002 --acceptance acceptance/whole.py` |
| Review saved project rules and pending suggestions | `verrun lessons` |
| Follow the change in your IDE while Verrun works | `verrun worktree F001` |
| Compare old settings with what init proposes today | `verrun init --review-checks` |
| See what is installed and what is missing | `verrun doctor` |
| Diagnose a stopped task without changing it | `verrun report F001 --debug`, or add `--json` for a script. See [developing Verrun with Verrun](docs/DOGFOODING.md#diagnosing-a-stop). |
| See what your tasks cost | `verrun report --stats`: calls, tokens and time over all tasks |
| Run maintainer helpers outside the checkout (suite, JUnit status, worktrees, CI) | [Local developer tools](docs/local-dev-tools.md) (`~/git/verrun-tools`) |

Every command takes `--help`, and the [guide](docs/guide.md) has all of them.

## Choose the workflow once

Start with `verrun feature "Reject negative prices"`. Automatic selection uses the refiner's recommendation
and the project's rules. To prefer fewer steps for routine changes, set a local preference once.

```sh
verrun config workflow          # preview steps, minimum proof and approvals
verrun config workflow fast     # prefer no plan for low-risk changes
verrun refactor SPEC.md         # the same preference applies to every part
```

Choose `verrun config workflow standard` for a reviewed plan or `verrun config workflow auto` to reset.
A higher risk, deletion, existing test edit or team requirement can still bring back the plan.
Fast keeps the required tests and independent final review. A profile controls approvals and minimum checks.

## Choose when Verrun asks you

See the approvals and compatible pipelines for this checkout, then pick a profile once.

```sh
verrun config profile
verrun config profile flow
verrun feature "Reject negative prices and allow zero"
```

| Profile | When you approve a routine task with `--auto` |
| --- | --- |
| `flow` | Verrun handles routine approvals within the allowed scope and budget. |
| `standard` | You approve the final candidate after cross-provider review. |
| `strict` | You approve scope, plan and candidate. Requires a reviewed plan, a failing test before the fix, cross-provider review and a changelog entry. |

For one feature, keep just the final decision with `verrun feature "Add a date filter" --ask-at final`. Use `verrun config profile team` to restore project settings. The team can require more approvals in every profile.
For one task, let Verrun choose a pipeline by risk or select a compatible one with `verrun refine F001 --pipeline standard`.
A pipeline defines the steps. A profile sets the minimum checks and who approves them.

Verrun checks whether the requested work can meet your team's policy before planning.
For example, a behavior-preserving refactor conflicts with mandatory RED. Verrun explains the conflict before
spending a model call. A team that requires `preserve` can compare before-and-after test reports for refactors
and still require RED for features. The planner cannot lower the team's minimum.

Setting a minimum for your team? [Set the same profiles in TOML](docs/guide.md#set-team-approval-requirements). Changing requirements can invalidate approvals on open tasks.

## Let it run by itself

```sh
verrun new bug "add subtracts instead of adding" --auto --max-calls 7
```

In a terminal, `--auto` asks for permission before the first check or model call. A yes lets the project run generated code with your account's permissions for this task and setup until the command ends. Verrun can approve routine steps, revise a plan, repeat independent reviews and commit the verified change within the authorised scope and call limit. A new `resume --auto` asks again.

**What still needs you?** Deep risk and unresolved design decisions need you. By default, so do scopes above fifteen files and edits to existing test lines. [Your profile](#choose-when-verrun-asks-you) can change those thresholds. Check the next step with `verrun status F001`. To preview a queue without starting work, use `verrun run-all --dry-run --json`.

[`verrun run-all --isolated`](docs/controller.md#offline-batch-checks) runs builds offline on supported macOS and Linux systems. [`verrun serve --stdio`](docs/controller.md) lets an IDE inspect progress and request approval of the exact candidate.

When the terminal offers a lower limit for local checks, type `y 7` to approve them with at most seven model calls in total for this task or part. A number alone grants no permission.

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
- **Managed features.** Use `verrun feature SPEC.md --compose` to request a plan explicitly. Resume the only interrupted plan with `verrun feature --resume`. See the [terminal example](#see-it-in-action).
- **Manually linked tasks.** Chain tasks with `--requires-source F001`, commit your own acceptance check outside `[workspace]` before the first task, and verify the combined result on a fresh clone with `verrun check --together F001 F002 --acceptance acceptance/whole.py`. See [Check a feature built in parts](docs/guide.md#check-a-feature-built-in-parts).
- **Changing a rule.** Verrun proposes exact changes to existing assertions. Review the diff once and answer `y`. A `before_red` change proves the old code fails; a `before_green` change updates a related expectation after that proof.
- **Refactors.** For unchanged behaviour, `preserve` checks the full baseline test inventory without requiring a failing test. Optional characterisation tests must already pass on the original code. `move_block` transfers blocks larger than 16,000 characters verbatim.
- **Repository lessons.** A reviewer can suggest a short rule after a task. Review it after an interactive automatic run or later with `verrun approve F001 --lessons`. Run `verrun lessons` to inspect saved rules, or `verrun config lessons off` to opt out in one checkout. [How selection and approval work](docs/guide.md#repository-lessons).

See the [guide to automatic runs](docs/guide.md#letting-one-command-answer-the-approvals) for limits, scope extensions and review decisions.

## Developing Verrun with Verrun

We use [dogfooding](docs/DOGFOODING.md) for part of Verrun's development. A separately installed version runs a task against a checkout of this repository, tests the proposed change in a copy and delivers a local branch for maintainer review.

Examples include [preserving `__init__.py` in terminal output](https://github.com/verrun-dev/verrun/commit/3515f699aab59b54b3aec4ffcf341533b5e07685), [detecting a root `openapi.yaml` for Vitest](https://github.com/verrun-dev/verrun/commit/648f14466d41bd14bcc34b93cf26d817533e18ac) and [finding parent MSBuild settings for .NET](https://github.com/verrun-dev/verrun/commit/9b1736aee05062ce87f6363bc9817533e18ac).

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
