# Verrun

[![CI](https://github.com/verrun-dev/verrun/actions/workflows/ci.yml/badge.svg)](https://github.com/verrun-dev/verrun/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/verrun-dev/verrun?include_prereleases&label=release)](https://github.com/verrun-dev/verrun/releases)
[![License](https://img.shields.io/badge/license-Apache%202.0-blue)](LICENSE)

**Describe a change in one sentence. Get back a tested, reviewed commit on its own branch.**

Verrun (Verified Run) is a command-line tool that puts the AI coding CLI you already subscribe to through a fixed process: agree on the scope, write the tests, make the change, run your own build, review the result. The models propose. Verrun decides what they may change, runs the checks itself, and stops when it needs you.

- **You keep control.** You approve the scope and merge the branch yourself. Verrun never merges or pushes.
- **Done means checked.** Your project's own build and tests must pass, and a separate model call reviews the change.
- **It runs on your machine.** It uses the `codex`, `claude` or `agy` command you are signed in to. No API keys, no server, no account with Verrun.

> **Preview, 0.1.7.** Used on a Maven/Kotlin library, a Spring Boot application and Verrun itself, so far by its author only. Expect rough edges, and [tell us where it stopped](https://github.com/verrun-dev/verrun/issues).

Verrun 0.1.7 can run a project command to regenerate declared files during GREEN and include them in the reviewed commit. See [the build settings](docs/guide.md#the-build-checks-are-configuration) for setup.

## Quick start

```sh
brew install verrun-dev/tap/verrun
cd ~/git/my-project      # a Git repository built with Maven, the Gradle wrapper or Python unittest
verrun init              # finds your build and test commands, then sets up your provider
verrun check             # runs your build the way a task would; no model is called
verrun new bug "Describe a small bug and how to reproduce it"
```

Verrun asks before every model call and shows you the scope and the result to approve. When it is done, the change is one commit on the branch `verrun/F001`, and merging it is yours. The same five steps with explanations follow.

## Get started

You need macOS or Linux, Python 3.11+, Git, and one AI subscription with its CLI signed in:

| Subscription | CLI | Sign in |
| --- | --- | --- |
| ChatGPT | `codex` | `codex login`, and choose ChatGPT |
| Claude | `claude` | `claude auth login --claudeai` |
| Google | `agy` | open `agy` and sign in with Google |

**1. Install**

```sh
brew install verrun-dev/tap/verrun
```

Or with pipx: `pipx install git+https://github.com/verrun-dev/verrun.git@v0.1.7`

**2. Set up your project.** Stand in a Git repository that builds with Maven, the Gradle wrapper or Python `unittest`.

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

- **No idea what to start with?** `verrun suggest` proposes up to three small tasks with one model call. Type a number to start one or press Enter to finish.
- **README.md or AGENTS.md missing?** `init` needs both and offers to draft them with one model call. You see the text before it is saved.
- **Another build tool?** You can [write the checks yourself](docs/guide.md#the-build-checks-are-configuration), about 25 lines. npm and pytest have no tested example yet.
- **What goes in Git?** `.verrun/verrun.toml` and `.verrun/.gitignore`. Your personal settings and the task files stay local, and `init` writes the ignore rules.
- **Costs.** Calls count against your subscription. Purchased credits and extra usage are settings in your provider account, so check them first. Verrun limits the number of calls, not their size.

</details>

## How to

| You want to | Do this |
| --- | --- |
| Start a project from nothing | `git init` in an empty folder, then `verrun init` and choose the Python or Maven starter |
| Know that the build works before a model is called | `verrun check`, or add `--check` to `verrun new` |
| Find a first task | `verrun suggest` proposes up to three small ones, with one model call |
| Automate a task after allowing its build checks | `verrun new bug "..." --auto --max-calls 7`, see below |
| See where your tasks are | `verrun status` shows each open task and the exact command that comes next |
| Continue a task that stopped | `verrun resume F001` |
| Read the change and keep it | `verrun diff F001`, then `verrun commit F001`, then merge `verrun/F001` yourself |
| Follow the change in your IDE while Verrun works | `verrun worktree F001` |
| Compare old settings with what init proposes today | `verrun init --review-checks` |
| See what is installed and what is missing | `verrun doctor` |
| See what your tasks cost | `verrun report --stats`: calls, tokens and time over all tasks |

Every command takes `--help`, and the [guide](docs/guide.md) has all of them.

## Let it run by itself

```sh
verrun new bug "add subtracts instead of adding" --auto --max-calls 7
```

Run this in an interactive terminal. Before the first check or model call, Verrun asks once for permission to run project commands, including generated code, with your account's permissions. A yes covers this command through the local commit. `--max-calls` is a hard limit. Unattended runs require enforced OS isolation and stop before spending model calls when it is unavailable.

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

Verrun saves the task if a build fails on the original source or a limit is reached. It still asks you to approve changes to existing test lines and decisions on deep-risk tasks. A new `verrun resume F001 --auto` asks for build permission again.

## How it works

```mermaid
flowchart TD
    A["You describe the change"] --> K["Optional, with --check: your build passes before any model is called"]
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

**Blue is you, purple is a model call, green is Verrun.** Every step is saved, so a stopped task continues where it was. RED is skipped for work that cannot have a failing test first, such as documentation; the scope you approve says which applies.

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
    PROV --> AI["codex, claude or agy: your subscription's own CLI"]
    QUAL --> BUILD["Your build: Maven, Gradle wrapper, Python unittest, or your own commands"]
    COMMIT --> GIT["Your repository: branch verrun/F001"]
    classDef you fill:#dbeafe,stroke:#1d4ed8,color:#0b1f4d;
    classDef engine fill:#dcfce7,stroke:#15803d,color:#052e16;
    classDef outside fill:#f3f4f6,stroke:#4b5563,color:#111827;
    class YOU you;
    class CLI,SETUP,FLOW,SCOPE,RULES,QUAL,PROV,COMMIT engine;
    class TOML,LOCAL,AI,BUILD,GIT outside;
```

**Green is Verrun, grey is yours and stays where it is.** The command line starts either the setup commands or the workflow of one task. The workflow is the only part that calls a model, and it does so through the provider's own CLI. It never edits your files directly from a model's answer: the scope part applies the proposed edits to the files you approved, and the checks part runs your build and reads its test reports. Everything about a task, with the evidence of each check, is kept under `.verrun/local`.

One subscription is enough: `verrun setup --provider codex` (or `claude`, `gemini`) uses it for every role, and the reviewer still gets a session of its own. With two or three, another provider than the writer does the review.

## What you can rely on, and what not

| Verrun makes sure that | |
| --- | --- |
| Models stay in scope | A model proposes edits. Verrun applies them only to the files you approved |
| Tests really ran | The proof is your build's own test reports, not what a model says. A test that failed in RED must pass in GREEN |
| Reviews are independent | The reviewer gets the change and the test results, not the writer's conversation |
| An approval means one thing | It covers one exact scope or change. If the source, the specification or the rules change, you are asked again |
| Runs are bounded | Calls beyond the approved number need your yes or fit the limit you typed |

> **Verrun is not a sandbox.** Your build and tests run as ordinary processes on your machine, as you, with the generated code in them. Use it only on repositories you would build yourself.

Verrun also does not run models locally, use API keys, merge, push, or have a server or GUI. The Gradle setup is tried on one Java project; Kotlin and multi-project Gradle builds are proposed from the same rules but not yet tried. Maven runs with empty user settings, so a build that needs credentials from your `settings.xml` is not supported yet.

## More

- [Guide](docs/guide.md): every command, approval and setting.
- [Roadmap](docs/ROADMAP.md): what comes next, and what is not built.
- [Changelog](CHANGELOG.md): what changed, and how to upgrade.
- [Contributing](CONTRIBUTING.md): bug reports and experience from real projects are welcome.
- [Moving from Factory](docs/MIGRATING.md), the name before 0.1.0.
- License: [Apache 2.0](LICENSE).
