# Verrun guide (preview)

Verrun turns a short change request into a tested Git commit on a dedicated local branch. It proposes which files may change, has agents write the tests and the change, runs the project's own build and test commands, and has a separate model review the result before anything is committed. You approve the scope and the final candidate, or hand those approvals to one command with `--auto`.

Verrun runs on your machine and orchestrates the official command-line tools of AI providers you already subscribe to (`codex`, `claude`, `agy`). The models themselves run at the provider: Verrun does no local model inference, uses no API keys and never falls back to paid API usage.

[Quick start](#quick-start) · [Fast and Standard workflows](#how-a-request-becomes-a-commit) · [Install](../README.md#get-started) · [Apache 2.0 license](../LICENSE)

## Quick start

Stand in the Git repository you want to work on and run init in your terminal. When init is done it offers to go straight on to setup; Enter says yes. You need Python 3.11+, Git, the tools your project builds with, and at least one signed-in provider CLI.

```sh
verrun init     # ends with: Continue to setup now? [Y/n]
verrun setup    # only if you answered no, or to change your choices later
```

Init reads the repository without running any of its commands and creates your personal settings file, which Git ignores. In a Maven project, in a Java or Kotlin project built with the Gradle wrapper and in a Python project tested with `unittest` it proposes the build and test settings and writes them only after your yes. Setup checks your tools, guides you through sign-in when needed and saves your consents. It makes no model call.

Every command works on the Git repository you stand in, a linked worktree included, and refuses to run outside one. From a clone of Verrun, `./verrun` at its top does the same as the installed command, and hints show the command as you started it. [Install](../README.md#get-started) has the ways to get the command.

Start with a small change whose outcome you can describe in one sentence. This example starts an automatic run and can use your model subscription.

```sh
verrun new docs "Add a README example showing how to read all Set-Cookie values with headerValues" --auto
```

Verrun prints a task ID, such as `F001`. Use your actual ID in the commands below. You can check progress from a second terminal. If the run pauses, `status` gives the reason and the next command.

```sh
verrun status F001
verrun diff F001       # inspect the candidate once available
git show verrun/F001     # inspect the local commit after a successful automatic run
```

To set a hard limit on model usage, add `--max-calls N` alongside `--auto`, replacing `N` with the total calls you allow for the task. See [automatic approvals and stopping conditions](#letting-one-command-answer-the-approvals).

## How a request becomes a commit

The refiner recommends **Fast** for small, low-risk changes or **Standard** for work that needs a reviewed plan. Each box labelled **Model** represents a model call. Verrun runs the Git and Maven steps locally. The diagrams show a successful run. Corrections can add calls, and a blocked check or exhausted budget pauses the task.

### Fast

Usually **four model calls** with new tests, or **three** when the approved scope uses existing tests. For a regression, RED means the new test must fail for the expected reason before implementation. GREEN verifies the candidate.

```mermaid
flowchart TD
    R["Model · Refine request"] --> S["Approve scope"]
    S --> N{"New tests in scope?"}
    N -->|Yes| T["Model · Write tests"]
    T --> V["Verify RED if required"]
    V --> I["Model · Implement change"]
    N -->|No| I
    I --> G["GREEN · the project's build checks"]
    G --> F["Model · Review verified diff"]
    F --> A["Approve candidate and commit locally"]
    classDef model fill:#eee5ff,stroke:#694594,color:#21142f;
    class R,T,I,F model;
```

### Standard

Usually **seven model calls** with new tests. The architect and tester review the plan independently and can work in parallel. If either has a blocking finding, Verrun revises the plan and submits it for review again. Smaller points are notes: they cost no new round and go to the writers with the plan. A finding may name in `edits` the files that must change. A blocking finding that names only files outside the approved scope stops the task before any correction, plan revision or model call: add the files to the scope and run `verrun approve ID --baseline`, or cancel. For a blocking final or final security review finding, approved test files that a test writer may change go to that writer, and approved implementation files go to the implementation writer. When the finding names files for both writers, the test writer goes first in the same correction round. Test files with approved test updates are excluded from this routing. Security-sensitive work can add a security reviewer at both plan and final review.

A plan review finding may also carry an `origin`: introduced, missed, unresolved or decision, or null. A reviewer gives decision only when no plan can resolve the finding because the owner must settle it. When every blocking finding of a round is a decision, the task stops for the owner before any plan revision is called or counted, even at the revision limit, and lists each finding with its reviewer. Settle them in the request or specification and run `verrun refine ID`, or run `verrun close ID`. The same stop, shown as a contradiction, happens when the plan is byte for byte the plan of the round before and a reviewer repeats one of their blocking findings. The revision limit and its setting do not change, and findings without an origin are handled as before.

```mermaid
flowchart TD
    R["Model · Refine request"] --> S["Approve scope"]
    S --> P["Model · Draft plan"]
    P --> A["Model · Architect reviews plan"]
    P --> T["Model · Tester reviews plan"]
    A --> D{"Both reviews approved?"}
    T --> D
    D -->|No| C["Model · Revise plan"]
    C --> A
    C --> T
    D -->|Yes| O["Approve plan"]
    O --> E["Continue with the Fast diagram from New tests in scope"]
    classDef model fill:#eee5ff,stroke:#694594,color:#21142f;
    class R,P,A,T,C model;
```

### The whole flow

This is what the `Next` lines take you through:

```sh
verrun refine F001     # one model call: your sentence becomes a specification
verrun show F001       # read the specification
verrun approve F001    # explains what you approve, then asks
verrun run F001        # tests, code, build checks and review; asks at each approval
verrun diff F001       # the finished change, for you to read in the terminal
verrun diff F001 --open   # the same change in your own diff viewer
verrun commit F001     # the approved change as one commit on its own branch, verrun/F001
```

### Model calls need your yes

Lines that start with `[MODEL]` are model calls on your subscriptions. Lines that start with `[CHECK]` or `[VERRUN]` are local work: the configured build checks, Git, reports and cleanup never call a model. Before a model runs you see which one, in which role and for what. After it you see the result, the time it took and the path of its Markdown report from the repository root. `--verbose` adds prompt sizes and token counts.

A model call that was not in the group you approved asks first, with the reason: a correction after a failed build, a proposal the controller refused, a review that wants changes. A correction and the new final review it leads to are one question. When a final review asks for test changes and also has a blocking finding that is not about the approved test files alone, a finding that names no file included, the test writer and then the implementation writer correct them in one correction, under one question, before one GREEN check and one new final review. A task with a security review gets both final reviews again, and a security review that asks for the changes starts the same round. If you say no, or there is no terminal to ask at, the task pauses and `verrun resume ID` asks again. `max_correction_iterations` limits the corrections after failed checks and, separately, the corrections a final review asks for.

With `--auto --max-calls N`, one extra review correction is possible after the configured rounds. A limit of zero disables corrections. The code reviewer must have the full list of earlier blocking findings, confirm they are resolved, and identify one or two distinct new defects. Every required edit must be in scope and at least one must name a test file the writer can change. Missing evidence, a recurring defect or an owner decision ends the run at the usual limit.

Verrun reserves the writers and all required final reviews before starting, within the same call limit. It requires changed tests, repeats RED when applicable, runs GREEN and repeats all required reviews. The code reviewer must confirm regression coverage for each case. A rejected proposal, failed check or further rejection stops the extra round. Existing approvals still apply.

### Letting one command answer the approvals

```sh
verrun new docs "Add a README example showing how to read all Set-Cookie values with headerValues" --auto
verrun resume F001 --auto
```

In an interactive terminal, `new`, `run` and `resume` with `--auto` ask once for permission to run the project's build checks. Answer `y` before the first check or model call. Project commands can run generated code with your account's permissions. Enter or a refusal stops the command with exit code 2 and keeps the task for a later `resume`.

The permission covers the source check, RED, GREEN, derived files and repeated checks for this task and build setup. It expires when the command ends. A new `resume --auto` asks again. `--no-check` skips only the preliminary source check. A cached source check also leaves the permission question in place.

Verrun then handles the first model call, scope approval, planned calls, plan approval in Standard and final approval. A successful run creates one local commit on `verrun/F001`. You decide when to merge it.

The approvals go through the same checks as yours and are stored as automatic, with the command. `--auto` is a flag only: no settings file can turn it on.

It stops and leaves the task for you when:

- the refinement is not `ready`;
- the proposed scope exceeds six files. Review the list with `verrun show ID` and approve it yourself or narrow the task.
- the task's risk is `deep`, which `--auto` never approves. A task registered as kind `security` that the refinement rates `deep` keeps risk `deep` and every duty of security work: the plan, the independent security review of the plan and of the candidate, and adversarial tests. Risk `security` is approved automatically; its independent security review of the plan and of the candidate still runs and has to end in `APPROVED`. At a terminal, with interactive use on, each approval of a `deep` task is asked of you right there and stored as yours, not as automatic. Without a terminal, or with `interactive = false`, the run stops and names `verrun approve`;
- the specification [changes existing test lines](#changing-existing-tests) and nobody can be asked: you approve the exact lines yourself with `verrun approve ID`, and `verrun resume ID --auto` goes on from there. At a terminal with interactive use on, Verrun shows the diff and asks you to approve it. Your yes is recorded as your approval and the run continues. Plan and final approvals stay automatic for tasks below deep risk. A deep-risk task still asks you at each approval. Without a terminal, with `--non-interactive` or with `interactive = false`, the run stops and names `verrun approve`;
- the task changes production code and names no test file, and `--auto` would approve the scope itself: you approve the scope yourself with `verrun approve ID`, and `verrun resume ID --auto` goes on from there. Where you answer that approval at a terminal, you are asked right there and the run goes on;
- the source, the specification or the Verrun rules changed after an approval;
- the build is blocked, or fails without the change, which also holds when the build fails and no test did;
- a review needs more evidence, or the correction limit is reached;
- no local commit can be made of the candidate;
- the task needs a second round of model calls beyond the approved ones. One round goes by itself, whatever its number of calls: a plan revision or a correction, with the reviews it needs. `--max-calls N` replaces that rule with a total for the task.

Apart from those questions, nobody is asked in an automatic run. Without the consents the run needs it stops before any model call, keeps the task where it is and prints `verrun setup` and the command that continues. No setting turns `--auto` on: it holds for the command you typed, and the commands it prints to continue repeat it. A `--max-calls N` you typed is repeated unchanged, never raised or dropped, and it is a hard total: no model call starts that would take the task past it, approved or not. When the next step needs a call beyond it, the run stops with `[VERRUN] Model call limit reached`, the task and candidate saved and nothing started. To go on, type the command again with a higher `--max-calls` yourself. Steps that need no model call, such as the final approval and the local commit, still run within a used-up limit. A result Verrun reuses is not a call. A round of a correction or a plan revision and the reviews after it starts only when all of it fits under `--max-calls`; otherwise nothing of it starts, and the Next line says how many calls the round needs.

The exit code is `0` when the candidate is committed, `2` when the run stopped for you with the task saved, and `1` when the command itself failed. `verrun status` shows why it stopped and the command that continues. Both end with STOPPED (YOUR DECISION when an approval waits for you), SAFE and NEXT.

Refinement can suggest tests and documents from the last 100 local commits. Only files you approve enter scope.
At an interactive terminal, plan revision 2 and later revisions ask before spending calls. Each follow-up final
review receives the complete candidate diff and a short summary of changes since the previous review.
If GREEN passed and a final review reached the correction limit, run `verrun resume ID` at a terminal to
choose one additional correction. Enter leaves the task stopped. A yes counts as a personal intervention.
Normal call limits, GREEN and independent review still apply. This option does not extend RED or plan limits.

**Required:** Python 3.11+, Git, Maven, JDK 11 and 21, and at least one signed-in official CLI (`codex`, `claude` or `agy`). macOS and Linux terminals work directly; Windows contributors can use WSL.

**Recommended:** [Glow](https://github.com/charmbracelet/glow) for Markdown, [Delta](https://github.com/dandavison/delta) for diffs, [Bat](https://github.com/sharkdp/bat) for highlighting. Verrun works without them and never installs anything unasked.

```sh
brew install glow git-delta bat
```

`verrun doctor` shows what is installed and what is missing, required and recommended apart. `verrun check` then runs the project's own build checks once, without a model, so that a mistake in `[quality]` is found before a task spends calls on it. After the first commit, a run that reached build preparation or a check leaves `.verrun/local/check/readiness.json`: the engine version, when the run started and ended, the commit and the fingerprint of the source, one digest of the settings that decide how the checks run (`[quality]`, `[workspace]`, the engine version, `JAVA_HOME` and the local `jdk_homes`), whether the run passed, and for each check its exit code and the plain reason of every group of reports that has one. The next run replaces it. The record can satisfy the preliminary check on identical source and settings. The candidate must still pass its own GREEN. `verrun check --json` names it in `readiness`, or gives `null` when no record was written, as when a source file lies inside a build folder.

## Commands

| Command | What it does |
| --- | --- |
| `setup`, `doctor [--auth] [--verbose] [--json]` | Check tools, providers and configuration. `setup` asks each configured CLI whether it is signed in, offers its official browser sign-in, saves your consents and offers to install the display tools, each only after a yes. `doctor` is quick and checks no sign-in unless you add `--auth`. Use `--verbose` to see full tool paths. |
| `check [--json]` | Run the checks of `[[quality.checks]]` on a copy of the working tree as it stands, the way a GREEN runs them: the same environment, JDK, cache and report reading. For each check: passed or not, exit code and time, and for each group of reports its tests, failures and skipped tests, the suite names as the reports write them, and in plain words when a pattern matched no file or the reports ran no test. Every file a check left outside `build_directories` and every source file it changed is named. No model is called, nothing is asked, and no task is started or changed. One run at a time per repository: the logs are in `.verrun/local/check/logs` and the next run replaces them. Exit `0` only when everything passed. `[quality.red]` is not tried. |
| `suggest [TYPE] [--path FOLDER] [--json]` | Propose up to three small tasks, each with the `verrun new` command that starts it. One model call, by the refiner's provider, model and effort, under the same consent as a task (`--subscription-only` and `--authorize-claude` give it for this one command) and stopped by the same reported quota. `TYPE` is one of the task kinds and keeps only that kind; `--path` keeps only tasks inside one folder, while the model still reads the whole workspace. The model reads a read-only copy of the workspace as it stands and gets the recent commits from the controller. A suggestion is shown only when the controller found its evidence: a quote that is in a workspace file exactly once, shown with its line, or a commit that exists; at least one must be code, a test or a commit. What does not hold is dropped and counted with the reason. A `bug` is marked as a possible defect until it is reproduced, and a suggestion that matches a registered task shows its ID and status. No suggestions is a valid answer. A wrong `TYPE` or folder is refused before any call. An answer that cannot be used, a provider error and a timeout all end the command with an error after that one call: it is not asked again. The search leaves its record, logs and answer in `.verrun/local/suggest/`. At a terminal, type a displayed number to pass that request to the normal `new` flow. Enter ends the search without registration. CI, redirected output and JSON output never prompt or start a task. |
| `list [--json]` | All tasks, one line each, generated from the task registrations and their saved state. |
| `status [ID] [--verbose] [--json]` | Your open tasks, those that wait for you first; finished ones are only counted. With an ID, that task in full, and with `--json` every task. Where each one is, why it stopped, what is waiting for your approval, and the exact next command. |
| `new [KIND] "description"`, `intake FILE [--kind KIND]` | Register a feature, or with `KIND` a bug, improvement, security task, refactor or docs task. Optional `--priority P0`–`P3` and repeatable `--depends-on ID`. `intake` calls no model. At a terminal `new` goes on to the refinement, the scope approval and the run, asking before the first model call; `--subscription-only` and `--authorize-claude` give a missing consent for that one command. `--check` first runs the project's checks, as `verrun check` does, and stops with no model call and the task still unrefined when they fail (the next step is `verrun init --review-checks` for a report group that holds no test, otherwise `verrun check`); a record that `verrun check` left is trusted instead of a new run only when it passed and is of this exact source and setup; any change to the source or setup since then means one new run. `--no-check` skips that and is remembered for the task. Neither applies to a docs task or to a project without `[[quality.checks]]`. |
| `refine ID [--provider NAME] [--pipeline NAME]` | Check the request against the repository and write the canonical specification. `--pipeline` is your choice and replaces the refiner's recommendation; the risk rule applies to what you chose. |
| `show ID [--plan] [--verbose] [--json]` | The task's status and its specification, or with `--plan` the current plan. |
| `approve ID [--baseline] [--verbose]` | Explain what is being approved and why, then ask. `y`, `yes` or `approve` typed at the terminal approves; Enter, `n` and anything else decline. |
| `run ID`, `resume ID` | Execute or continue the pipeline. `--provider NAME [--model NAME]` moves the remaining model stages to another signed-in provider, `--dry-run` only looks, `--non-interactive` stops at approval boundaries, `--retry-agent` asks for a fresh result. |
| `diff ID [--side-by-side] [--stat] [--json]` | The candidate's actual changes with files and line counts. Redirected, it prints exactly the patch. |
| `diff ID --open`, `diff ID --viewer NAME` | The same changes in your preferred diff viewer, or in the named one for this command. See [Reviewing a candidate](#reviewing-a-candidate). |
| `config`, `config diff-viewer NAME`, `config worktree on\|off` | Show your personal settings, choose where you review a candidate, or turn the IDE worktree on. |
| `commit ID [--message "first line"]` | Put the approved candidate on its own branch, `verrun/ID`, as one local commit. Nothing is merged or pushed. See [Committing an approved candidate](#committing-an-approved-candidate). |
| `worktree ID [--open] [--remove]` | Show or update the task's IDE worktree, open it in your editor, or remove it. See [Following a task in your IDE](#following-a-task-in-your-ide). |
| `resume ID --from-commit SHA` | Inspect a local proposal and start fresh checks under the task's approved scope and plan. |
| `report ID [--verbose] [--json]` | Progress, changes, model calls, build checks, approvals and history as one document. |
| `report --stats [--last N] [--json]` | Summarize local tasks, model calls, stops and deliveries. See [Task statistics](#task-statistics). |
| `report ID --compare-commit SHA [--json]` | Compare a local commit with the saved candidate. Exit 0 means the parent, files and modes match and the candidate has a saved GREEN run with passing tests. Exit 1 means a difference, missing test evidence or an inconclusive comparison. Review and final approval are shown separately. Even `CHANGES_REQUIRED` can accompany exit 0. |
| `reverify ID --from-commit SHA [--json]` | Create a new recorded verification attempt for a local commit. Exit 0 means VERIFIED, not APPROVED; exit 1 means parked. The original task and its approval are not overwritten. |
| `run-all --dry-run`, `run-all --priority P1` | Preview the batch and its dependencies. Execution requires enforced isolation, which is unavailable in this release. |
| `plan ID`, `review-plan ID` | Use the planning or review stages separately, in a pipeline that has them. |
| `models [--pipeline NAME] [--catalog]` | Who runs each role (provider, model, effort) and the steps of each pipeline, as two separate lists. Catalog checks use provider metadata without inference. |
| `pause ID`, `cancel ID` | Mark an idle task checkpoint. |
| `close ID --delivered-by-hand` | End a blocked, paused or waiting task that you finished yourself. `--commit SHA` notes your commit. The task counts as cancelled, keeps its evidence and is shown as delivered by hand. Such a task is final: approve, refine, plan, review-plan, run, resume, pause, cancel, commit and close refuse it and change nothing, and report still shows it. |
| `backlog` | The historical findings R1–R12 and the task list. `show R1`–`show R12` print one finding. |

`verrun` in the repository root forwards to `scripts/verrun`, and `python3 verrun/src/verrun/main.py` is equivalent.

`--verbose` adds hashes, paths and timings. `--json` prints one JSON document and nothing else. Output that is redirected or piped is plain text: no colours, no pager, no display tools.

## Task statistics

`verrun report --stats --last 10` selects the ten most recently active readable tasks by their recorded
timestamps, with task ID breaking ties. Omit `--last` for all tasks. Standalone suggestion calls stay separate
and cover the full history. The report reads local records and makes no model calls or Git queries.

The scope groups count distinct test and implementation files in the refinement. Each group shows completed
tasks over all tasks in that group. Each recorded stop counts, even if a later run succeeded. Model calls
include failed calls and are grouped by stage. Adopted deliveries are completed tasks that began a manual
attempt. Verified deliveries have matching recorded GREEN, review and approval for the candidate. The
report shows the overlap and counts verified `reverify` attempts separately. A recorded verification is
historical. Use `report ID --compare-commit SHA` to check a local commit today.

## Approvals

Each screen says what you approve, why, what earlier approvals are kept, and what happens next:

| Approval | When | What it covers |
| --- | --- | --- |
| Scope | After refinement | The specification, the files that may change, each [existing test line that changes](#changing-existing-tests), risk, pipeline and review independence. For a change under `src/main` Verrun adds `CHANGELOG.md` to those files when the [classification](#which-files-are-code-tests-and-documentation) rules let a writer change it, so the entry is written, reviewed and approved with the code |
| Plan | After independent plan review. Not in `fast`, which has no plan stage | The exact reviewed plan and the notes of its reviewers |
| Final | After the build checks and final review | The exact verified candidate diff |
| New baseline | When the source, the specification or the Verrun rules changed after an approval | The current working tree as the new starting point. Lists what changed, keeps the refined specification, resets earlier approvals of that task |

The text you read is built from the same identity that is stored with the approval. `--verbose` prints that identity as well. Nothing approves on your behalf, and approving the final candidate does not apply it: use `verrun commit ID` for a local commit on its own branch, or `verrun diff ID` and `git apply`, when you want the change.

You answer with `y`, `yes` or `approve`, in any letter case. Enter, `n` and anything else decline. The question is read from the terminal itself, never from a pipe or an agent, and keys pressed before the question appeared are discarded, so a `y` typed by habit during a long run approves nothing.

At the final approval, `c` or `commit` approves and makes the local commit described below in one answer. It is offered only when that commit can be made, and the reason is printed when it cannot. If the commit then fails, the approval stands.

### Changing existing tests

A test writer only adds lines to an existing test file, so a failing test can never be made to pass by editing it. In a Python test file an added line can still take a test away, so Verrun also refuses a proposal that defines a name a second time in the same class or module, or that assigns, imports or deletes the name of an existing test: Python would stop running the earlier test without a message. When a request changes behavior that a current test checks, the refinement lists the test lines that have to change: the exact old lines, the exact new lines and the requirement behind them. At most five places, each at most 40 lines.

- **You approve the lines.** The scope approval shows each change as a diff with its reason, whole, and so do a new baseline approval and `verrun show ID`. `--auto` never approves them by itself: at a terminal, with interactive use on, an automatic run asks you at the scope approval and stores your yes as yours; anywhere else it stops and names `verrun approve ID`. Such a task always gets a pipeline with a reviewed plan.
- **The engine makes the change**, exactly as approved, after the new tests have run without the change (RED) and before the build checks (GREEN). No model gets write access to an existing test line, and before GREEN and at the final approval Verrun checks that every other existing line of the test files is still there.
- **The reviewers judge it.** They see the list and are asked whether each change follows from a requirement and still checks what stays. If one is wrong, the task stops for you: correct the specification and run `verrun approve ID --baseline`.

Verrun cannot judge what an assertion is worth, so read the diff: it makes sure that what you read is what is written. Files with Windows line breaks, lines with credential-shaped text and expected-output files that are not source files cannot be changed this way.

### Reviewing a candidate

A candidate is never written into your working tree, so your editor does not show it as a change there. Before the final approval Verrun therefore offers to show it where you prefer to read code. With the [IDE worktree](#following-a-task-in-your-ide) on, the IntelliJ IDEA and VS Code viewers open that worktree instead of the two folders below.

| Viewer | What happens |
| --- | --- |
| `terminal` (default) | The diff is shown in the terminal, through Delta when it is installed and as plain text otherwise. |
| `intellij` | IntelliJ IDEA compares the two folders in its own diff viewer. Uses `idea` from your `PATH`, or the IntelliJ IDEA application on macOS. |
| `vscode` | VS Code opens one comparison per changed file with `code --diff`. |
| `custom` | Your own command, for example `verrun config diff-viewer custom meld`. `{before}` and `{after}` are replaced by the two folders; a command that names neither gets them as its last arguments. |
| `manual` | Nothing is opened. The two folders are named so you can compare them in any tool. |

Choose one with `verrun config diff-viewer NAME`, or answer the question in `verrun setup`. `verrun diff ID --open` shows a candidate the same way at any time.

The editor viewers work from two folders under `.verrun/local/ID/review/`: `before` holds the changed files as they are in your working tree, `after` as the candidate would leave them. They are read-only copies, rewritten each time. Editing one changes nothing: the candidate, its build evidence and the hash your approval is bound to all come from the task state. Looking is not approving, and approving is not applying.

### Committing an approved candidate

```sh
verrun commit F001
```

shows the branch, the files and the first line of the message, asks once, and then creates the branch `verrun/F001` with one commit. What that commit is:

- The approved baseline commit plus exactly the files of the approved candidate, taken from the task state. Its parent is the baseline commit, not wherever `HEAD` is now.
- Built without your working tree, your index or the IDE worktree. Uncommitted, staged and untracked files of yours are neither included nor touched, and the branch you are on does not move.
- Checked first: the candidate's hash must be the one in your final approval and the one the build checks passed. No model is called and nothing is built again.
- Described by a generated message: `fix(dsl): <title>` from the kind of task, the module it changes and the English title the refinement returned, then the task, the approval time, and the trailers `Verrun-Task` and `Verrun-Candidate`. The title is shown with the scope approval, so you read it before anything is written. `--message` replaces the first line, and a task refined before titles were saved needs it.
- Yours to bring in. Nothing is merged, pushed or published. The command says whether `HEAD` is still the baseline (`git merge --ff-only verrun/F001`) or has moved on, and whether the commits since then change the candidate's files.

It refuses, and creates nothing, when:

- the task has no final approval, or the stored candidate is not the approved one;
- your source files were not committed when you approved the scope. The build checks then ran on something the baseline commit does not hold, so that commit plus the candidate is not what they verified. The files are named, and `git apply` remains;
- the baseline commit is gone from the repository;
- the candidate is already committed somewhere, found by its `Verrun-Candidate` trailer, or `verrun/F001` exists and is anything but the baseline commit plus exactly the candidate. A commit added on top of it counts: that was never verified. Running the command again after a successful commit says so and changes nothing, and `verrun status` then names the commit instead of the command.

Git hooks do not run for this commit and it is not signed.

After the commit the task's IDE worktree is removed, with the same check as `verrun worktree ID --remove`: it stays, and its files are named, when it holds anything Verrun did not write. A worktree that could not be removed never undoes the commit.

### Reverify a local commit

```sh
verrun reverify F001 --from-commit a1b2c3d
```

- An identical commit content and parent can reuse complete checked evidence when the baseline, policy,
  approvals and runtime still match. No model call is needed.
- When only approved production file contents changed with the same parent, Verrun verifies the old locked RED,
  runs fresh GREEN (including its negative RED control) and asks for the additional independent final review.
  It never starts an automatic correction writer. An unattended candidate check is refused without enforced OS isolation.
- Changed tests or parent on an unplanned RED route can run fresh verification when the checkout matches the exact
  candidate parent, refinement inputs and policy remain valid, and the proposed files preserve existing test lines
  and scope. The owner confirms the new baseline and exact candidate diff before checks. RED, GREEN, the inventory
  comparison and negative RED run anew, followed by independent review with new model-call consent. No previous
  approval or gate is copied. Changes to modes, scope, refinement inputs, policy, planned routes, exact existing
  test-line updates and derived files still park for fresh refinement or verification.
- New attempt records live separately under the original task's `attempts/N` directory. No historical state or
  approval is replaced. `VERIFIED` says the new attempt passed its checks and independent review;
  `NOT_APPROVED` says it has not been approved for delivery. The nested comparison reports historical evidence,
  not an approval of the new commit. There is no automatic commit or branch replacement from `reverify`.

### What a verification checkpoint covers

Workflow and reverify use the same key for a check. It binds the stage, baseline commit, candidate,
quality settings, runtime and policy, plus accepted RED identities or the preview suite when applicable.
Before reusing results, Verrun checks that every record belongs to that run and that the whole evidence
directory matches the recorded file names and SHA-256 digests. A missing, linked, changed or extra file
blocks reuse. A permitted missing optional runtime is shown in the live review and cannot be replayed.
A tests-first preview may record a failure. It cannot satisfy RED or GREEN.

For a new candidate, GREEN compares the tests that ran against the original source inventory. On a cold run
the two sets of checks use separate copies of the source and run concurrently. Later runs can reuse the
baseline inventory when the commit, source fingerprint, build settings, runtime, guarded policy, required checks
and evidence version match. A missing runtime identity or a damaged cache forces a fresh baseline run.
Each GREEN stores its own copy of the baseline evidence, so deleting the cache leaves past checkpoints intact.

### Following a task in your IDE

To see the tests and the code arrive while Verrun works, turn the IDE worktree on once:

```sh
verrun config worktree on
```

From the next `run`, Verrun creates a Git worktree for the task beside the repository, in `../<repository>-verrun/<ID>`, names the folder and offers to open it in IntelliJ IDEA or VS Code when that is your diff viewer. Open that folder as a project. Its local changes are the candidate: the test files appear while the RED check runs, the implementation while the GREEN check runs, and corrections after each round. Your editor's own Local Changes, side-by-side diff, navigation, colours and keyboard settings apply.

The worktree is a view. What it means in practice:

- The candidate is still the edit set in the task state. The build checks run on that, in their own temporary copy, and your approval is bound to its hash. Nothing is read back from the worktree.
- Only Verrun controller writes there. No provider sees the folder or gets Git access.
- Your working tree is not touched. Your uncommitted and untracked source files are the task's starting point; in the worktree they are one local commit on no branch, so the local changes show the candidate alone.
- A file you change there is left as you changed it and is not part of the candidate. Verrun says so, and the final approval screen says whether the worktree shows exactly what you approve.
- `verrun worktree ID --remove` removes it, unless it holds anything Verrun did not write. Files Git ignores count too, such as a local `.env` or a notes folder. Then it lists them and removes nothing. The same check runs before a worktree is replaced after a new baseline. Editor and build output that Git ignores (`.idea`, `*.iml`, `target`, `.DS_Store`) does not count and is deleted with the worktree.
- A file the candidate adds is new to Git, so IntelliJ IDEA lists it under Unversioned Files in the Commit window, not among the changed files, and `git diff HEAD` there does not show it. `git status` does.
- Staging or committing in the worktree stops automatic updates. Verrun leaves that folder in place. It shows how to reset the index while keeping your files.
- Verrun keeps a record of what it wrote, in `.verrun/local/ID/worktree.json`. If that file is missing or unreadable while the folder exists, Verrun leaves the folder alone and says so. Delete the folder and the file yourself and it is written again. None of this stops a task.
- `verrun worktree ID` and `verrun diff ID --open` do not write the worktree while a run of the same task is working. The run keeps it up to date.
- A worktree is not a sandbox. Building or running tests there runs the generated code as you, like any other code you open.

`verrun worktree ID` creates or updates the worktree for one task without the setting, and `--open` opens it in your editor. A task that needs a new baseline gets a new worktree after you approve the baseline.

For a manual fix, inspect the open blocking findings and local commands printed by `verrun worktree ID`.
Run RED on the test changes alone when required and GREEN on the full patch. Make a single local commit
whose only parent is the approved baseline commit. Keep the original checkout at that clean baseline.
Include only approved writer files, with existing test lines preserved except for the exact approved
`test_updates`. Leave generated files out. Verrun regenerates them during GREEN.

In the original checkout, run `verrun resume ID --from-commit SHA` and inspect the diff before answering.
On acceptance Verrun archives the previous state, approvals and evidence under the task's `attempts/N`,
records a manual takeover, and starts verification. The usual correction and review loop ends in a new
final approval. The local checks you ran supply no approval or evidence. A committed or cancelled task
cannot accept a proposal.

### What invalidates an approval

A changed source file in scope, a changed specification, a changed policy or instruction file, a changed prompt file of the engine, changed gate or scope configuration (`[classification]` included), and a change to the controller modules that enforce them (`core.py`, `providers.py`, `quality.py`, `intake.py`, `rules.py`, `classification.py`, and `unittest_junit.py`, which writes a Python project's test reports). The wording of every model prompt belongs to the engine, in `verrun/src/verrun/prompts/`: one plain text file per part with named `$placeholders`. It is read from the Verrun checkout that runs the task, never from the repository of the task, and it names no language or build tool: where tests and production code live comes from `[classification]`, and what a RED assertion looks like from `[quality.red]`. The controller only chooses the parts and fills in the values. Stage sequencing, the CLI, how output looks (`display.py`, `views.py`, `onboarding.py`, the `[display]` settings), timeouts and the provider or model behind a role are outside: fixing the controller, changing the presentation or switching provider does not restart a task. After a new approval of an unchanged task, earlier agent deliverables are reused, and `status` counts them as avoided model calls.

Before the first model call of a task, `verrun new` and `verrun refine` print one line `Note: N source files differ from the last commit (first: NAME). ...` when tracked source files hold changes that are not committed: the task builds on them and `verrun commit` asks about them. Nothing stops because of it.

The check before the first call runs by default when standard input and standard output are both a terminal, the project configures checks, and the task is not a documentation task. Verrun then prints `[CHECK] Checking the project before the first model call. --no-check skips it.` and runs the checks once; `--no-check` skips the check and is remembered for the task. A passed record of `verrun check` for this exact source and setup is trusted, so no check runs. In a pipe, a script or CI, nothing is checked unless you ask with `--check`, which works everywhere. A failed check stops before any model is called.

## Starting in a repository: init

`verrun init` reads the Git repository you stand in and gets it ready for Verrun. It never works on the folder Verrun itself is installed in or runs from, and `setup` afterwards works on the same repository.

It lists what the repository holds and which files show it: languages, build files, CI, tests and source, with commands written in the repository kept apart from commands it only suggests. It reads files Git tracks or would track, so a new repository counts before its first commit. It skips Verrun's own files, `.env` files, anything that looks like a credential, build output and caches, and runs nothing it finds. It reads at most 16 KB of README.md and of AGENTS.md, 8 KB of any other file and 48 KB in all, and a model call gets no more than that. A document longer than 16 KB counts as present, whatever its first part holds, and is never offered for replacement. A folder where README.md or AGENTS.md belongs stops init with a message that names it. It then creates `.verrun/verrun.local.toml` from the example, with both consents set to no, after making sure Git ignores it. A file that exists is kept byte for byte, so init can be run again at any time.

When README.md and AGENTS.md exist, that is all: no provider, model or sign-in is involved. In a terminal, init then asks `Continue to setup now? [Y/n]`: Enter or `y` starts the same setup as `verrun setup` in that repository, and anything else stops there with the command for later. You can continue to setup with documents still outstanding. A non-interactive run reports what remains. When one is missing or empty, init offers two ways on, drafting it now or writing it yourself and running init again. Drafting means one model call for both documents. You choose the provider when more than one supported CLI is installed (with one, init names it and goes on) and the model, from the CLI's own model list where it has one (Codex, agy) or as a model ID (Claude), sign in with the official CLI if needed, and see the provider, the model, the files sent and that it uses your subscription before you answer. That yes covers this call only. The drafts are shown before anything is written, rendered as Verrun shows other Markdown (Glow on a terminal that has it, the source otherwise), and a document someone wrote in the meantime is kept. Ctrl-C during the call stops the provider's process and writes nothing; the next init asks for your yes again before any new call. A draft you did not save is offered again by the next init, without a new call, as long as the repository is unchanged. Without a terminal, init only reports what is missing.

In a repository without Verrun settings, init also writes a minimal shared `.verrun/verrun.toml` that belongs in version control and says that build and test verification is not set up there yet. Such a repository gets documentation and personal setup (`setup` chooses your provider and model and saves your consents), and no complete task: Verrun says so rather than offering one.

### Starting from an empty repository

In a terminal, in a repository where Git tracks or would track nothing but `README.md`, `AGENTS.md`, `LICENSE`, `LICENSE.md`, `.gitignore` and files under `.verrun/`, init first offers a small working project to start from: `1` Python with unittest or `2` Maven with Java 21. Gradle and other projects you bring yourself. Enter goes on without a starter, and an answer init does not understand is asked once more and then counts as Enter. If AGENTS.md is missing, init asks what agents should know about the project, and the answer goes into AGENTS.md as typed. It then shows the full text of every file it would write and asks `Create these files? [y/N]`. Only `y` or `yes` writes the starter files. With no, or any other answer, init stops there and writes nothing: no starter file and no Verrun settings. Ctrl-C or end of input at any question also stops init before anything is written. Enter at the choice, or an answer init does not understand twice, goes on as for any repository, which may write Verrun's own settings. A file that exists is kept and left out of the list. An existing source, test or build file of the starter, also an ignored one, or one that a Git ignore rule would leave out of `git add`, stops the starter and is named; this is checked again just before writing, and a file that appears while the starter is written stops it and removes what this run created. Init does not offer a model draft of README.md or AGENTS.md after it wrote a starter. Nothing is run, downloaded or committed, and no model is called. Init then goes on as for any repository: it recognises the project, shows the proposed settings and asks before writing them. Only when the starter files were created and the repository has no commit yet, init ends with the `git add` and `git commit` commands: the first task requires a commit. You can already check the starter on a temporary copy. A repository that already has a commit, or where no starter was written, gets no such lines. Without a terminal, or in any other repository, init does what it did before.

After accepting a build configuration and completing setup in the same terminal, you can run the project
checks immediately. Press Enter to defer. Before the first commit this is a diagnostic run. Once HEAD exists,
a complete passing check with a known runtime also saves a verified baseline inventory. GREEN reuses it only
when the source, policy, runtime and required checks still match.

The provider table accepts a list of names or numbers in priority order. Enter, `all` or `*` keeps all
available providers. A first `y` or `yes` shows help and leaves the three attempts available. Subscription use,
Claude access and the proposed settings each have their own questions.

### Without a terminal

You can prepare the project and register a task without a terminal.

```sh
verrun init --accept-proposal                                              # prints the proposed build and test settings, then writes them
verrun new "What you want"                                                # registers the task
verrun status                                                              # where it stopped, and the command that continues
```

`--accept-proposal` writes a single matching configuration. If several match, run `verrun init` in a terminal and choose one by number. Provider consent flags cover model use only. Unattended candidate checks require enforced OS isolation. This version has no OS isolation backend, so `new --auto` stops before registration without an interactive terminal, with `--non-interactive`, or with `interactive = false`. For a task already registered with `new`, continue in a terminal with `verrun resume F001 --auto`, using the ID printed by `new`. Automatic success requires the local task branch to point to the verified, approved commit with the exact baseline parent, paths, modes and contents.

`verrun init --review-checks` shows how the accepted checks in `.verrun/verrun.toml` differ from what init would propose for the repository today, for a project that accepted an older proposal. It runs today's proposal exactly as init does, runs no command of the project and calls no model, and compares only the keys of each `[[quality.checks]]` entry (matched by name), `[quality.red]`, `[workspace]` and `[classification]`. Each difference is shown with `-` for your value and `+` for today's, and a sentence of why where the proposal carries evidence, for example `m2 has no test`. A check that only your file has is listed as `yours, kept` and is never proposed for removal. At a terminal it then asks once, `Change these lines in .verrun/verrun.toml? [y/N]`; on yes it replaces each differing value in the text of the file, where the value stands on one line as `key = value`, and every other line, comment and blank line stays as it was. A difference it cannot change that way is listed under `Change by hand:` with the line to write. The file is checked to be a regular file that still holds what was compared, written through a temporary file, loaded by Verrun's own loader, and put back if it does not load. Afterwards it names the open tasks, which need `verrun approve ID --baseline` once. It approves nothing. Without a terminal, or on no, nothing is written and the exit code is 0; `--json` prints the differences as one document and never asks. `verrun check` points to it when a group of reports matched no file or held no test.

## Personal settings

### One provider for every role

From the target repository, run `verrun setup --provider claude` in a terminal. Use `codex` or
`gemini` to select a different provider. Setup checks the CLI's sign-in and shows the proposed role and
model assignments before saving them. It keeps the model for roles already on that provider, and uses
the provider's configured default for roles that move. For a single model across all roles, set each
`[roles.NAME]` model in `.verrun/verrun.local.toml` to the same supported model ID.

From Codex Remote on a phone, ask Codex to run setup in an interactive terminal in the target
repository and show the proposal. Confirm the choices and the write there. Then ask Codex to run
`verrun new "Describe the change" --auto --max-calls 8` in the same repository or to resume an existing
task with its current call limit. Changing the pipeline's independence mode can require a new
baseline approval for an open task. `verrun status ID` shows the next command.

Fast and Standard use separate review sessions in this configuration. Each model call starts a
new CLI invocation with a fresh snapshot and the context Verrun supplies for that role. The
test writer can propose edits to approved tests. The implementation writer can read those tests
and propose changes to approved implementation files. Reviewers get a separate call and return a
verdict with no edits. `verrun models` and the scope approval show which independence mode applies.

### The build checks are configuration

RED and GREEN run what `[quality]` in `verrun.toml` says, and nothing else. The controller has no build tool built in.

```toml
[quality.red]                       # the tests alone, before the fix
argv = ["mvn", "-B", "-ntp", "-pl", "{module}", "clean", "test", "-Dtest={class}"]
reports = "{module}/target/surefire-reports/TEST-*.xml"
java = 21

[[quality.checks]]                  # GREEN runs these in order and stops at the first that fails
name = "MAVEN-JAVA-21"
argv = ["mvn", "-B", "-ntp", "clean", "verify"]
java = 21
reports = { shop-dsl = "shop-dsl/target/surefire-reports/TEST-*.xml" }
```

A module appears under `reports` only when it has tests: init asks for reports from modules that have tests, and `verrun init --review-checks` shows where an older accepted file asks for more.

A project can also name the files one of its own commands writes, such as a lock file written by its package manager command or source written by its formatter. Each is a `[[quality.derived]]` entry with a `name`, an `argv` and the `paths` it writes. Whenever the candidate is built for GREEN, every entry runs in the candidate's folder, in the order written, before the whitespace checks and the first check, and what it changed or created below its paths becomes part of the candidate. The hash, diff and local commit cover the derived files. The final approval, `verrun show` and the report group them by entry. No model and no person types these files, and no writer may name one in a scope, a plan or an edit. A command may write only below its paths and in build folders; a file left anywhere else, a removed file, a file that is not UTF-8 text and a credential-shaped added line stop the task. A command that ends with another exit code than 0 is a failed GREEN check under its name. Derived files are stored as text, so a file mode or executable bit is not carried. RED runs none of them.

| Setting | Meaning |
| --- | --- |
| `[[quality.derived]]` | In `[quality]`, optional, one entry per command with exactly `name`, `argv` and `paths`. The name is unique among the derived entries and the checks, and `argv` follows the rules of a check's `argv`. `paths` is a non-empty list of folders ending in `/` or of single files, each inside `[workspace]`, none in a `build_directories` folder, none equal to or inside a documentation file or folder of `[classification]`, none holding a repository script used as `argv[0]` by a build command, and no two overlapping. A settings file that breaks one of these is refused when it is read, with a message that names the entry and the setting. |
| `argv` | A program and its arguments as a list. Never a shell line. A program with a `/` is a script of the repository, named from its root: `scripts/test.sh`, or `./gradlew` for a script in the root itself. It is started as written, in the copy the check runs in, and is never looked for on PATH. |
| `reports` | Where the command leaves JUnit XML, one entry per group. Every group must have run at least one test, with none failed, in error or skipped. A `testsuite` root and a `testsuites` root are both read. A check may leave `reports` out: then its exit code decides, 0 passes, and nothing is counted. |
| `java` | The JDK the command runs on. Doctor looks for every JDK a check names; `[quality.jdk_homes]` in `verrun.local.toml` says where one is when it is not found. |
| `uses = ["maven"]` | The command runs Maven: its version is recorded and it gets empty user settings, so local repository credentials are not read. |
| `output` | Texts the command must print. Its exit code alone is then not enough. |
| `needs` | An earlier check whose build output this one uses. It starts when that check passed, and the checks after it build a copy of the candidate meanwhile. One level only. |
| `when = "production"` | Only for a task that changes production code. |
| `build_directories` | In `[quality]`: the folder names a check may write in, at any depth, such as `target` for Maven or `build` and `__pycache__` for Python. A file a check leaves anywhere else stops the task, and a copy made for a check leaves these folders out. Every report is inside one, and no file a task reads or changes may be. Before a command starts, files matching its report patterns are removed there, so a report is always the command's own; a report that is a link, or is reached through one, stops the task. A source file with one of these names in its path stops a task where it starts, before a model is called, and `verrun doctor` names the file. |
| `{module}`, `{suite}`, `{class}`, `{test_file}` | In `[quality.red]` only: the top folder of the task's test file, the test suite as the report names it, the test file's name without its extension, and the test file. The suite belongs to exactly one approved test file: that file's name without extension is the last part of the suite's dotted name. |
| `{engine_unittest_junit}` | As one whole argument of any command: the path of the engine's unittest runner, a single standard-library file that runs `unittest` tests with the project's own Python and writes JUnit XML. No test at all ends with exit code 5. With `--discover DIR`, `--jobs N` runs each test file in a process of its own, N at a time (`0`: one per processor): the report names the same tests, a test file can no longer lean on what another left behind, and a suite of many slow files finishes sooner. |
| `suite`, `assertion`, `example` | In `[quality.red]`, optional: one line each that tells the models how this project's test report names a suite, what counts as an assertion, and what an assertion with the marker looks like (`{marker}` stands for it). |

RED passes only when the command ends with exit code 1 (`exit_code` changes that), at least one test passed (or, when the RED test file did not exist in the approved baseline, every test in it failed), every failure is an assertion failure in the task's suite that carries the task's marker, and nothing is in error or skipped. Each test that failed there must pass in GREEN: the same module (the folder above the build folder of its report), suite, class and name, in any check. When one was not run or was skipped, the task stops for you with a failed `RED-IN-GREEN` check that names it, and no writer is asked for a correction. So RED and the checks must report a test under the same names, which they do when both use the same build tool or test runner. `failure_types` narrows which failure types count and `output` adds texts the build tool must print; A Maven project typically uses both.

A check without `reports` is for a command that judges the source and runs no tests: a linter, a type check, a formatter in its check mode, a validation of configuration files.

```toml
[[quality.checks]]                  # passes on exit code 0
name = "LINT"
argv = ["ruff", "check", "src", "tests"]
```

It is held to everything else a check is held to: it may write only in `build_directories`, a text named in `output` must be printed, and a task cannot skip it. The summary of a GREEN, which the final reviewers and you read, says `exit code 0, no test report asked for` for it, never a number of tests. Tests are only seen to run by a check that has reports, so a task may name test files only in a project where at least one check has them, and a test that failed in RED must pass in such a check.

A Python project tested with `unittest` needs no Maven and no Java. `tests/fixtures/python-project/` in the Verrun repository is a complete, small example, and `test_python_project.py` takes it from a sentence to a local commit with real test runs. Its whole `.verrun/` is a `.gitignore` and a `verrun.toml` with `schema_version`, `project`, `[quality]`, `[workspace]` and `[classification]`; this is the whole file:

```toml
schema_version = 2
project = "calc"
default_pipeline = "fast"

[quality]
diff = ["git", "diff", "--check"]
build_directories = ["build", "__pycache__"]

[quality.red]
argv = ["python3", "-B", "{engine_unittest_junit}", "--path", "src", "--output", "build/red.xml", "{test_file}"]
reports = "build/red.xml"
failure_types = ["AssertionError"]
suite = "the name of the test file without .py"
assertion = "a unittest assert method"
example = 'self.assertEqual(0, count, "{marker} reason")'

[[quality.checks]]
name = "UNITTEST"
argv = ["python3", "-B", "{engine_unittest_junit}", "--path", "src", "--output", "build/tests.xml", "--discover", "tests"]
reports = { tests = "build/tests.xml" }

[workspace]
files = ["README.md", ".gitignore"]
prefixes = ["src/", "tests/"]

[classification]
source_extensions = [".py"]
production_directories = ["src"]
test_directories = ["tests"]
documentation_extensions = [".md"]
documentation_files = ["README.md"]
documentation_directories = []
```

Such a project brings `verrun.toml`, and in it only what the engine cannot know: `[quality]` (its checks), `[workspace]` (the files a task may read and change; a candidate is built from these files alone, so the build files belong there too) and `[classification]`. Providers, roles, pipelines, `[budget]` and `[verrun]` come from the engine's `verrun/src/verrun/defaults/verrun.toml`; the project's file is laid over them table by table, so `[roles.developer]` with only `model = "..."` changes that one value, and `verrun.local.toml` is laid over both as before. Its role instructions (`agents/`), `PROJECT.md`, `WORKFLOW.md` and `policies/` are optional: the engine has a generic default of each in `verrun/src/verrun/defaults/`, and a project file with the same path under `.verrun/` replaces the default of that one file. The defaults name no language or build tool; they send the agents to the project's own `AGENTS.md` and `README.md` for its facts. An approval records which documents came from the project and which from the engine, so adding, changing or removing a project document, or changing a default the project uses, asks for a new approval. A project brings no prompt file and no Verrun code. The `verrun.toml` that `init` writes prepares a repository for reading and drafting only; replace it with one like the example above to run tasks.

Verrun's own repository is such a project too. For developing Verrun with Verrun, its `.verrun/` holds the settings, and [Developing Verrun with Verrun](DOGFOODING.md) says how an installed release runs a task there without the code under change ever being the code that runs it.

A task cannot add, change or skip a check. `[quality]` is part of the policy hash, so a changed check asks every open task for a new baseline. The checks run the project's own code on your machine, without a sandbox, as before.

`verrun setup` asks which signed-in providers you use and writes `verrun.local.toml` (gitignored) after showing it to you. A file init created and you have not changed counts as not set up yet: setup asks as the first time and keeps its lines. With fewer than three providers it moves the other roles to one you have, on that provider's `default_model` and with the effort written out (the role's own, or medium for a role whose old provider named none), and switches the affected pipelines to separate review sessions, which it says plainly and every scope approval repeats. It never regenerates an existing file: a consent, or a diff viewer chosen there or with `verrun config`, sets that one line and keeps every other line and comment. The new file is checked before it replaces the old one in a single step, with its permissions kept, and a file that changed meanwhile or is a symlink is left alone. You can also edit the file by hand: executable paths, models per role, JDK homes.

### Consents

Two consents in `verrun.local.toml` let model calls start in this checkout:

```toml
[verrun]
subscription_confirmed = true   # your subscriptions may be used, with paid overages and extra API spending off
claude_authorized = true        # Verrun may use your Claude subscription, until you revoke it
```

`setup` asks for each one, Claude only when a role runs on Claude, and saves only an explicit `y`. Enter never gives a consent and never takes one away. Run `setup` again to see them: for a consent that is saved it asks whether to revoke it, and `y` writes `false`. Both are `false` when missing. Only this personal file gives them: `verrun.toml`, a task, a prompt or a model's result cannot, and Verrun refuses a shared `verrun.toml` that tries.

`--subscription-only` and `--authorize-claude` still give a missing consent for one command, and save nothing. So does your yes to the question that names Claude at the terminal, and `--provider claude` typed on a command. A provider remembered for a task from an earlier `--provider` is not a consent: once revoked, Claude is not called until you consent again.

A consent is not an approval. The scope, the plan and the final candidate are still approved by you, or by `--auto` on the command you typed, and nothing is merged, pushed or released for you.

### Sign-in and consent

A sign-in and a consent are different things. The sign-in is the provider's: the official CLI (`codex`, `claude`, `agy`) keeps it, with its own tokens, and every terminal, shell and later Verrun process on the machine uses it for as long as the provider keeps it valid. The consent is yours, saved for this project. Verrun needs both before a model call starts, and never takes one for the other.

`verrun setup` asks each CLI that one of your roles uses for its sign-in status, with the CLI's own status or catalog command and no model call. For one that is not signed in, or is signed in a mode Verrun refuses (an API key, a gateway, an unknown plan), it asks `Sign in to Codex using your browser? [y/N]` and on `y` starts the official sign-in, `codex login` or `claude auth login --claudeai`, then asks the CLI again. `agy` has no sign-in command: setup tells you to run `agy` and sign in with Google OAuth. Declining leaves that provider signed out, and Ctrl-C ends setup with nothing saved. No other command starts a sign-in, `--auto` included. API keys and alternative endpoints in your shell stay out of a sign-in: the sign-in command gets the same short list of variables a model call gets (home, path, locale, terminal), plus the desktop session a browser needs on Linux (`DISPLAY`, `WAYLAND_DISPLAY`, `XDG_RUNTIME_DIR`, `DBUS_SESSION_BUS_ADDRESS`, `BROWSER`, `COLORTERM`). Setup reports a sign-in that failed or could not start, and calls one successful only when the CLI's status says so afterwards. It ends with one `Next`, from what it actually saved: `verrun setup` while a consent or sign-in is missing, `verrun doctor --auth` when a status was unclear, `agy` and then `verrun setup` when Gemini is signed out, and the Quick Start command when everything is in place.

Plain `verrun doctor` is quick: it checks tools and configuration, asks no CLI about sign-ins and says so, and exits `1` only when Git, a program a build check starts (Maven here) or every provider CLI is missing, or when a source file lies inside a folder that `build_directories` lists. `verrun doctor --auth` also asks each CLI that a role uses, with no model call, and exits `0` only when that is enough to run a task: required tools and both JDKs present, each used provider signed in (for Gemini, a catalog that lists models), subscription use confirmed and, when Claude runs a role, Claude authorized. Anything else is `Status: SETUP REQUIRED` with the reasons and exit `1`. A provider no role uses does not count. In a repository with `[[quality.checks]]` plain `doctor` also prints one `Checks` line under the build tools, from that record: `passed on this source, 12 min ago`, `failed on this source, 12 min ago`, `last run on another source or setup`, or `never run here`, each but the first followed by `verrun check`. It changes neither the verdict nor the exit code. `--json` gives the same verdict as `ready` and `problems`. A source file inside a build folder is in `source_problem` and makes `ready` false. `status`, `list`, `show` and `diff` ask no CLI about sign-ins.

The status is checked again before each model call, without counting that call: a refused check uses none of the approved calls and records no run. A passed check is reused for a minute within one command, for reviews running in parallel, and never stored. When a sign-in has ended, the task stops where it is with its approvals, candidate and build results, and says so:

```text
[VERRUN] Authentication required

  Provider   Claude
  Task       F013
  Stage      Final review

Run:
  verrun setup

Continue:
  verrun resume F013 --auto
```

Nothing switches to paid usage or to another provider. A status the CLI could not give, after a network error, a timeout or an answer Verrun does not recognise (for Claude anything but an explicit `loggedIn` true or false), is reported as `could not verify` and stops the call the same way, without calling it an expired sign-in: check again with `verrun doctor --auth`.

Verrun does not tie a consent to an account. It stores no email address or account identifier and never reads a CLI's credential store, so it does not notice that you signed in to another account or organisation: it only checks that the new sign-in is in an allowed mode. After such a switch, run `verrun setup` and revoke the consents that no longer apply.

### What Verrun can and cannot check

The consent is your statement, not something Verrun can verify. A program cannot read a provider's billing settings: a valid CLI sign-in does not prove that paid overages, extra credits or on-demand spending are off. Check them in each provider's account or workspace settings before you consent, and again when your plan changes. No local setting grants employer-account authorization, and no token or account identifier belongs in any verrun file.

### Display

`[display]` in [verrun.toml](../src/verrun/defaults/verrun.toml) sets `markdown`, `diff`, `syntax_highlighting`, `theme` and `width`, all `auto` by default, `diff_viewer`, which is `terminal` by default, and `worktree`, which is `off` by default. The same section in your `verrun.local.toml` overrides them for you. `auto` leaves theme and width to each tool and the terminal. If that gives poor contrast, set `theme = "light"` or `"dark"`, or export `VERRUN_THEME=light` for your own shell. `NO_COLOR=1` turns the tools off. Verrun changes no global Git or terminal configuration. On a terminal the live progress line starts with a mark that turns through `|`, `/`, `-`, `\` at every redraw, about once a second, and shows the seconds of each running call or check; with `NO_COLOR` it is drawn without colour, and with `TERM=dumb` or in a pipe or file the plain lines are printed as before.

## When a provider runs out of quota

Verrun saves the checkpoint, stays on subscription usage and prints the command to continue:

```sh
verrun resume F001 --provider claude
```

Claude reports its subscription limits with every call: how much of the five-hour and the seven-day window is used, when each resets, and whether extra usage is off. Verrun keeps that report with the call, reads nothing else for it and makes no extra call. `verrun status ID` shows the last report per provider and when it was made, as a line such as `claude: 5 h 27% used, resets 2026-12-12 20:30 UTC · 7 days 43% used, … · extra usage off (from its call at …)`. A provider that reported nothing is not shown, and is never taken to have quota left. When the last report says the provider refuses calls until a given time, the next call to it stops before it starts, so it uses none of the approved calls, and the message names that time. Codex and Gemini report no limits with their calls, so Verrun learns of their quota only when a call is refused.

The remaining model stages of F001 then run on Claude. The interrupted stage starts again, completed stages and approvals are kept, and the next `resume` remembers the choice. Add `--model NAME` for a model other than the provider's `default_model` in [verrun.toml](../src/verrun/defaults/verrun.toml). A pipeline with `independence = "provider"` refuses a switch that would give a writer and its reviewer the same provider, before any model is called.

## Pipelines and models

These are two separate settings. A **pipeline** is the steps a task goes through. A **model** is who runs a role: provider, model and reasoning effort. Choosing a pipeline never changes a model or its effort, and changing a model never changes the steps.

### Two pipelines

| | `fast` | `standard` |
| --- | --- | --- |
| For | Low-risk features and bug fixes: one module, clear acceptance criteria, no design decision | Changes that need a design decision, span modules or are not low risk |
| Before tests and code | Your approval of the specification | Your approval of the specification, a plan, two independent plan reviews, your approval of the plan |
| Model calls after the specification is approved | 3: test writer, implementation writer, independent final review | 6: plan, two plan reviews, then the same three |
| Security or deep risk | Not accepted | Adds an independent security review of the plan and of the final candidate (8 calls) |
| Build checks, final review, final approval | The same | The same |

The refinement recommends one per task from the risk it finds, and `verrun refine ID --pipeline fast|standard` is your choice. The scope approval shows the pipeline and every model call it plans. The security review follows the task's risk, which that approval binds, so there is no security pipeline to choose.

### Provider, model and effort per role

```sh
verrun models             # who runs each role, and the steps of each pipeline
verrun models --catalog   # also checks the names against each provider's catalog, without inference
```

Each role has one provider, one model and one effort, set under `[roles.NAME]` and the same in both pipelines. The shared defaults are in [verrun.toml](../src/verrun/defaults/verrun.toml): Codex for refinement, planning and implementation (medium effort for the implementation writer), Gemini Carbon Medium for test design, Gemini Hydrogen Medium for writing tests, and Claude Opus for the independent architecture, security and final reviews. Opus counts against a Claude plan's general usage; Fable has a tighter allowance of its own, so name it per role only where you want it. Your own choices go in `verrun.local.toml`, which is not committed:

```toml
[roles.developer]
provider = "claude"
model = "claude-opus-5-5"
effort = "medium"
```

A pipeline cannot set a provider, model or effort; the configuration is refused if one tries. Gemini has no effort setting: the model name carries the level, shown as `model preset`. A Codex or Claude role that names no effort is run at `high`, and every table and approval shows it as that. Every `[MODEL]` line of a run, every scope approval and `verrun status` show provider, model and effort for the call in question.

A pipeline may explicitly choose `independence = "session"` to use fewer providers. This gives separate review sessions. It does not give cross-provider review. The owner sees the mode at approval.

Provider scope and availability are verified with their official CLI capabilities where exposed. API keys, alternate gateways and paid fallback are excluded. Model names and provider billing choices never fall back silently. [Cost policy](../src/verrun/defaults/policies/cost.md)

## Measuring Verrun versions

`report ID --json` has a `benchmark` object, and `report ID` has a matching "Measurements" section. They show:

- **Code:** the task's base commit, the policy hash its approvals bind, prompt files included, and the engine, a digest of the controller code recorded with each model call. Calls made before the engine was recorded have none.
- **Time:** active time, summed model time, the current approval wait and the total time spent at extra-call questions. Time between terminal sessions, including the wait for scope, plan and final approvals, is not measured.
- **Model calls:** actual calls per stage and role, failed attempts included. Reused results and build checks are listed separately and never count as calls. Corrections are counted on their own.
- **Tokens:** usage grouped by provider (`benchmark.tokens`) and by role (`benchmark.tokens_by_role`). Both views cover the same calls. Thinking is shown as part of the output, never added to it. Input, cache reads and cache writes are kept apart. Cache reads count per call, not as unique tokens. Each row shows how many calls reported usage.
- **Files:** the unique files of the final candidate diff, by production, tests, documentation and other.

A value that was never recorded is `null` in JSON and "not measured" in the text. Active time is never rebuilt from timestamps or from the summed model time. `report` saves `REPORT.md` and checks the task first. For a historical task, read its `state.json` and `*/result.json` instead.

### Comparing two versions (M1B, not run yet)

Historical runs, read from their saved state. None has active time or an engine, so they show cost, not speed:

| Scenario | Pipeline | Calls | Model time | Files (prod / test / docs) |
| --- | --- | ---: | ---: | --- |
| F005, small Fast feature | fast | 9 | 431.55 s | 2 / 1 / 3 |
| F006, known compatibility break | standard | 15 | 1754.344 s | 2 / 1 / 1 |
| F007, repair of that break | standard | 9 | 1302.418 s | 2 / 2 / 2 |

- **Small Fast feature (like F005):** one module, no plan stage. Expected: tests and change in one pass, GREEN, final review approves. Evidence: the new regression test in the module's test suite and a passing GREEN.
- **Known compatibility break (like F006):** new final methods on a public exception class can collide with a subclass a user already has. Expected: a reviewer or a test finds the collision before final approval. Evidence: a review finding or a failing compatibility test. That test belongs in the project, not in the Verrun suite.
- **Repair (like F007):** expected: RED shows the subclass compatibility test failing, then GREEN after the fix.

Each comparison holds everything fixed except the variable under test: the same base commit and specification per scenario, a fresh task state per run, the same providers, models and effort levels, and the same cache conditions. For the same cache conditions, start each run at least an hour after the previous one, or alternate the order of the versions. Record each run with `report ID --json` and compare the engine fields first.

Start with a pilot: the Fast scenario once per version. That is 2 task runs and about 8 to 18 model calls. Cap it at 20 calls. The full plan has three scenarios, two versions and two repetitions. That is 12 task runs. At historical rates it is about 132 model calls and 3.9 hours of summed model time, and at least 72 calls when no stage has to run twice (4 per Fast run, 7 per standard run). M1B needs the owner's separate approval. Historical numbers alone do not show that a version is faster.

## Which files are code, tests and documentation

`[classification]` in [verrun.toml](../src/verrun/defaults/verrun.toml) tells Verrun which files of this project are production code, tests and documentation. The controller itself knows no language or folder layout.

| Setting | Meaning |
| --- | --- |
| `source_extensions` | Extensions of code files. Refinement reads them as context, and only they can be written as code or tests |
| `production_directories` | Folders with production code. A change there also runs the checks marked for production changes and adds `CHANGELOG.md` to the scope |
| `test_directories` | Folders with tests. A test folder inside a production folder counts as tests |
| `documentation_extensions` | Extensions of documentation files |
| `documentation_files` | Documentation files the writers may change, from the repository root |
| `documentation_directories` | Folders whose documentation files the writers may change |

Folders are paths from the repository root and are compared name by name, so `src/main` never matches `src/mainly`. `*` stands for any one folder name, here each Maven module:

```toml
[classification]
source_extensions = [".kt", ".java"]
production_directories = ["*/src/main"]
test_directories = ["*/src/test"]
documentation_extensions = [".md"]
documentation_files = ["README.md", "CHANGELOG.md", "AGENTS.md"]
documentation_directories = ["docs"]
```

For Maven and Gradle projects, init also puts the resource extensions it finds under `src/main/resources` (`.properties`, `.yml`, `.yaml`, `.xml`, `.sql`, `.json`, `.html`, `.txt`) into `source_extensions`, so that a task can change those files. To let a task change a file with another extension, add that extension to `source_extensions` in `.verrun/verrun.toml` by hand, for example `".conf"`; the file must still lie in a production or test folder.

The same code classifies a small Python project from this:

```toml
[classification]
source_extensions = [".py"]
production_directories = ["src"]
test_directories = ["tests"]
documentation_extensions = [".md"]
documentation_files = ["README.md", "CHANGELOG.md"]
documentation_directories = ["docs"]
```

A category is not a permission. The report counts every file under `src/main` as production, a resource file included, but a writer may change only a source file in a production or test folder, a named documentation file or one in a documentation folder, and only inside `[workspace]`. A Markdown file anywhere else stays closed, and `CHANGELOG.md` joins a change to production code only when these rules allow it. The rules are shared: `verrun.local.toml` cannot change them, and a contradiction is refused with the setting to correct: one folder named as both production and tests, `.` or a blank folder name, or a source extension and a documentation extension where one is the ending of the other (`.ts` and `.test.ts`). A change to them or to `classification.py` invalidates approvals like any other scope change. `approve --baseline` then reuses the saved refinement only while every file in its scope is still allowed by the current rules and `[workspace]`; otherwise it says which file and why, approves nothing and the task needs `verrun refine ID` again.

The checks themselves are configuration too: a Maven project runs Maven, a Gradle project runs its wrapper, and a Python project runs `unittest`. Node projects have no tested example yet.

To add a technology to init's proposals, see [TECHNOLOGIES.md](TECHNOLOGIES.md).

For Gradle, init proposes `./gradlew --no-daemon --console=plain clean build` as the check and `./gradlew --no-daemon --console=plain test --tests {suite}` as the RED run, both reading the JUnit XML Gradle writes to `build/test-results/test/`. It needs the wrapper in the repository (`gradlew`, executable, and `gradle/wrapper/` with its jar, none of them ignored by Git), reads the projects from `include("name")` in the settings script and the JDK from `jvmToolchain(N)` or `JavaLanguageVersion.of(N)` where the number is written out in the build script of the root or of a project. A toolchain set by a variable, a version catalog or a convention plugin is not read. The JDK is named in the settings only from Java 17, the oldest a current Gradle starts on; with an older or no toolchain the checks run on the JDK of your shell and Gradle finds the toolchain itself. Init does not check that the wrapper's Gradle version starts on that JDK, and a JDK that Gradle downloaded into your own Gradle home is not found from the checks' own. The checks get a Gradle home of their own through `cache_env = "GRADLE_USER_HOME"`: your personal `gradle.properties` and init scripts stay out, the first run downloads Gradle and the dependencies again, and a private repository that needs your credentials is not reached. No Gradle program is required on PATH, so the settings have no `uses`. There is no proposal, and a reason instead, for a build without a usable wrapper, nested projects such as `:libs:core`, projects that the settings script computes, includes inside a block or after a condition, a settings script that applies another, moves or renames, composite builds, a second build or a `pom.xml` beside it, Kotlin Multiplatform, Android, a root project with source beside its projects, a script too long for init to read whole, and a source file in a folder named `build`. The checks run in a copy that holds the files of `[workspace]` only, and `clean build` runs every verification the build has: a file it reads from another place, such as `config/checkstyle/` or `lombok.config`, must be added to `[workspace]`. `gradlew.bat` is left out of `[workspace]`: no check runs it. A failed download is not recognised as a blocked build environment the way Maven's is; it is a failed check. Tried so far: one Java project with one Gradle project, through `verrun check` and the RED run. Kotlin and several projects follow the same rules and are not yet tried on a real build, so run `verrun check` before the first task.

## Where things are

| Path | Content | In Git |
| --- | --- | --- |
| `.verrun/verrun.toml`, `README.md`, `policies/`, `agents/`, `PROJECT.md`, `WORKFLOW.md` | The project's shared configuration, rules and role instructions. Each document replaces the engine's default of the same name | yes |
| `.verrun/verrun.local.toml` | Your personal settings | no |
| `.verrun/local/tasks/ID/SPEC.md` | The one canonical specification of a task | no |
| `.verrun/local/ID/` | State, agent reports, build evidence, `candidate.diff`, `REPORT.md` | no |
| `.verrun/local/cache/consumers/` | Dependencies a check downloads, kept between tasks when `cache_env` names the variable. Safe to delete | no |
| `../<repository>-verrun/ID/` | The task's IDE worktree, when you turned it on. Outside the repository | no |

The engine itself is not in your repository. In the Verrun installation, `src/verrun/prompts/` holds the prompt wording, `src/verrun/defaults/` the default settings and the generic project documents used where a project says nothing of its own, and `src/verrun/unittest_junit.py` the unittest runner.
