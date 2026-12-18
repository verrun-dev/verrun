# Verrun

[![CI](https://github.com/verrun-dev/verrun/actions/workflows/ci.yml/badge.svg)](https://github.com/verrun-dev/verrun/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/verrun-dev/verrun?include_prereleases&label=release)](https://github.com/verrun-dev/verrun/releases)
[![License](https://img.shields.io/badge/license-Apache%202.0-blue)](LICENSE)

**Describe a change in one sentence. Get back a tested, reviewed commit on its own branch.**

Verrun (Verified Run) is a command-line tool that puts the AI coding CLI you already subscribe to through a fixed process: agree on the scope, write the tests, make the change, run your own build, review the result. The models propose. Verrun decides what they may change, runs the checks itself, and stops when it needs you.

- **You keep control.** You approve the scope and merge the branch yourself. Verrun never merges or pushes.
- **Done means checked.** Your project's own build and tests must pass, and a separate model call reviews the change.
- **It runs on your machine.** It uses the `codex`, `claude` or `agy` command you are signed in to. No API keys, no server, no account with Verrun.

> **Preview, 0.1.6.** Used on a Maven/Kotlin library, a Spring Boot application and Verrun itself, so far by its author only. Expect rough edges, and [tell us where it stopped](https://github.com/verrun-dev/verrun/issues).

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

Or with pipx: `pipx install git+https://github.com/verrun-dev/verrun.git@v0.1.6`

**2. Set up your project.** Stand in a Git repository that builds with Maven, the Gradle wrapper or Python `unittest`.

```sh
cd ~/git/my-project
verrun init
```

`init` shows the build and test commands it found. Type `y` to accept them, then press Enter to go on to setup, where you choose your provider. Accepted an older proposal? `verrun init --review-checks` shows how it differs from today's and changes it only with a yes.

**3. Check that your build works in Verrun.** This calls no model and changes no source file.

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

- **No idea what to start with?** `verrun suggest` proposes up to three small tasks, with one model call.
- **README.md or AGENTS.md missing?** `init` needs both and offers to draft them with one model call. You see the text before it is saved.
- **Another build tool?** You can [write the checks yourself](docs/guide.md#the-build-checks-are-configuration), about 25 lines. npm and pytest have no tested example yet.
- **What goes in Git?** `.verrun/verrun.toml` and `.verrun/.gitignore`. Your personal settings and the task files stay local, and `init` writes the ignore rules.
- **Costs.** Calls count against your subscription. Purchased credits and extra usage are settings in your provider account, so check them first. Verrun limits the number of calls, not their size.

</details>

## Let it run by itself

```sh
verrun new bug "add subtracts instead of adding" --auto --max-calls 7
```

`--auto` answers the approvals for that one command and ends in the local commit. `--max-calls` is a hard limit. This is the output of the repository's own example test, which uses stand-in models, shortened and with explanations added:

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

It stops and saves the task when something needs a person, such as a build that fails without the change, a limit that is reached or an existing test that must change. `verrun resume F001 --auto` continues from there.

## How it works

```mermaid
flowchart TD
    A["You describe the change"] --> B["Refine: specification and scope"]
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
    class RED,G,E engine;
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
    CLI["verrun command line"] --> CORE["Verrun core"]
    CORE --> POL["Approvals and evidence"]
    CORE --> FLOW["Workflow: Fast and Standard"]
    CORE --> BUILD["Your build and tests"]
    CORE --> AI["AI providers, through their own CLI"]
    BUILD --> MVN["Maven"]
    BUILD --> GRD["Gradle wrapper"]
    BUILD --> PY["Python unittest"]
    BUILD --> OTHER["Other tools, with your own settings"]
    AI --> CODEX["Codex"]
    AI --> CLAUDE["Claude"]
    AI --> GEMINI["Gemini"]
```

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

## Everyday commands

| Command | What it does |
| --- | --- |
| `verrun new "..."` | Start a task |
| `verrun status` | Your open tasks, and what comes next |
| `verrun resume F001` | Continue a task that stopped |
| `verrun diff F001` | Show the change |
| `verrun commit F001` | Commit the approved change on its own branch |
| `verrun check` | Run your build checks, without a model |
| `verrun suggest` | Get up to three small tasks to start with |
| `verrun report --stats` | Calls, tokens and time over all tasks |
| `verrun doctor` | What is installed and what is missing |

## More

- [Guide](docs/guide.md): every command, approval and setting.
- [Roadmap](docs/ROADMAP.md): what comes next, and what is not built.
- [Changelog](CHANGELOG.md): what changed, and how to upgrade.
- [Contributing](CONTRIBUTING.md): bug reports and experience from real projects are welcome.
- [Moving from Factory](docs/MIGRATING.md), the name before 0.1.0.
- License: [Apache 2.0](LICENSE).
