# Verrun guide

Verrun turns a short change request into a tested Git commit on a dedicated local branch. It proposes which files may change, has agents write the tests and the change, runs the project's own build and test commands, and has a separate model review the result before anything is committed. Your team sets the minimum checks and approvals. You can choose to review more steps yourself.

Verrun runs on your machine. Choose a signed-in provider CLI (`codex`, `claude`, `agy`) or
[connect a local model](local-models.md). The optional local provider connects only to loopback
and sends no API keys. Use a trusted inference server with cloud forwarding disabled.

[Quick start](#quick-start) · [Fast and Standard workflows](#how-a-request-becomes-a-commit) · [Install](../README.md#get-started) · [Apache 2.0 license](../LICENSE)

## Quick start

Use Python 3.11+, Git, your project's build tools and a signed-in provider CLI. Follow [the installation instructions](../README.md#get-started) for your version of Verrun. Run these commands from your Git repository or a linked worktree.

```sh
verrun init
verrun feature "Add a date filter"
```

Use `init` once to review the build settings and continue to provider setup. Review and commit the shared settings before your first task. Keep `.verrun/verrun.local.toml` private. If you skipped the initial checks, you can run `verrun check` separately.

In a terminal you can also start with `verrun feature "Add a date filter"` or `verrun refactor SPEC.md`.
If shared settings are missing, Verrun offers `init`. In a fresh clone with shared settings but no personal
file or subscription permission, it offers `setup`. Answering yes keeps the request in memory through setup.
Enter stops before registration. No extra standalone check is offered in that path. The normal request
still needs its own permissions. For a large first request the terminal can wait while
you review and commit shared settings in another terminal. Confirm to keep going. CI, redirected
streams, `--non-interactive`, `new`, JSON plans and resumes never start this dialog.

A direct `feature` or `refactor` request in an interactive terminal uses automatic approvals within project rules.

**When should I type yes?** On a first interactive `verrun init` with detected build checks, review each step.

| Prompt | When to type `y` or `yes` | What Enter does |
| --- | --- | --- |
| Save these build checks? | To save the checks for code tasks. No build starts yet. | Leaves the project in reading-only mode. |
| Continue to setup now? | To open personal setup. | Continues if checks are saved and permission is missing. Otherwise finishes. |
| Providers to use | Choose by name or number here. A first `yes` shows help. | Keeps all available providers. |
| Use your existing subscriptions… | To allow subscription use after verifying paid extras are off. | Leaves cloud calls blocked. |
| Allow Verrun to use your Claude subscription… | To give Claude its additional permission. It also needs the previous one. | Leaves Claude blocked. |
| Write `.verrun/verrun.local.toml`? | To save the proposed settings. | Discards the proposal. |
| Where should candidate diffs open? | Choose by name or number here. | Keeps the terminal. |
| Run `verrun check` now? | To run the project checks in a temporary copy. No model call. | Leaves the check for later. |

Standalone `verrun setup` uses the same permission questions and leaves `verrun check` for you to run separately. With unchanged roles in your own settings, granting the last missing permission saves it immediately. At the unfinished setup menu, choose `back` to revisit a missed permission. See [Consents](#consents).

**Ready to start?** Review the build commands and call budget for your task.
Answer `y` to allow the displayed checks and model budget for this run. Enter declines.
Use `verrun status` if you need help, then follow the command it shows. A routine pause may allow
`verrun resume F001 --auto`. After a model call with an unknown outcome, only you can continue with
`verrun resume F001` at a terminal. The interrupted call still counts. Substitute your own task ID.
Review `verrun diff F001` before integrating the branch. The automatic run never merges or pushes.

**Starting from scratch?** Run `git init` first. Choose a [starter](#starting-from-an-empty-repository) for Python with unittest or pytest, Java with Maven or Gradle, TypeScript with Yarn and Vitest, Go, or a Spring Boot service in Java or Kotlin. Review the generated files and make a first commit before starting a task.

**Working in a large codebase?** Check the detected modules, commands and test reports during [setup](#starting-in-an-existing-codebase). If several proposals match, select the build you want. Use `verrun init --review-checks` to compare previously accepted checks. Run `verrun setup` if you deferred provider setup.

For ideas, run `verrun suggest`. For a specific change, try one of these commands.

```sh
verrun feature "Accept a batch of invoices and report each validation error"
verrun refactor "Move invoice parsing to its own module without changing behaviour"
verrun new bug "Reject duplicate invoice numbers within a batch" --auto
```

Use the printed task ID in `verrun status F001` to see what happens next. Read the candidate with `verrun diff F001` or inspect the finished commit with `git show verrun/F001`. The [automatic run settings](#letting-one-command-answer-the-approvals) control spending and when Verrun asks for help.

## How a request becomes a commit

The refiner recommends **Fast** for small, low-risk changes or **Standard** for work that needs a reviewed plan. Each box labelled **Model** represents a model call. Verrun runs the Git and Maven steps locally. The diagrams show a successful run. Corrections can add calls, and a blocked check or exhausted budget pauses the task.

### Fast

Usually **four model calls** with new tests, or **three** when the approved scope uses existing tests. For a regression, RED means a test must fail for the expected reason before implementation. GREEN verifies the candidate.

On either pipeline a focused check can report how many original RED tests now pass. Every original case must run exactly once. If only approved RED assertions still fail, an `--auto` run can use its first correction for the implementation when the writer and all final reviews fit the call budget. If existing test lines changed, the owner must have approved those exact edits and each failure must identify an existing test in an updated file. If the developer disputes an approved expectation, the owner decides. The failed check never approves a candidate. The corrected code still needs the full build, negative RED control and final review. Different failures, errors and a second focused failure still stop for inspection.

```mermaid
flowchart TD
    R["Model · Refine request"] --> S["Approve scope"]
    S --> N{"Test changes in scope?"}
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

Usually **seven model calls** with new tests. The architect and tester review the plan independently and can work in parallel. Notes travel with the plan to the writers. A blocker can trigger a revised plan. If every blocker needs an owner decision, Verrun stops before spending a revision. Clarify the request and run `verrun refine ID`, or close it with `verrun close ID`. An identical plan with a repeated blocking finding also calls for a decision.

Security-sensitive work adds independent security reviews. When the budget covers both final reviews, the security and code reviewers assess the same verified candidate. Their findings go into one correction round. The `edits` list identifies the affected files. When both writers are needed, the test writer goes first. Only the engine applies exact approved test replacements.

Plan and final reviews track blockers separately by reviewer and ID, such as `CR-001`. From round two, each reviewer must report every open ID exactly once in `previous_findings`, with evidence and a status of `resolved` or `unresolved`. An omitted finding stays open. A new blocker must identify its `origin` as `introduced` by a change or `missed` in a previous round. Reviewers must cite evidence of a defect, a violated requirement, a security problem or missing test proof. Style preferences and equivalent designs belong in a `note`.

```mermaid
flowchart TD
    R["Model · Refine request"] --> S["Approve scope"]
    S --> P["Model · Draft plan"]
    P --> A["Model · Architect reviews plan"]
    P --> T["Model · Tester reviews plan"]
    A --> D{"Both reviews approved?"}
    T --> D
    D -->|Technical finding within budget| C["Model · Revise plan"]
    D -->|Owner decision required| W["Pause for your input"]
    C --> A
    C --> T
    D -->|Yes| O["Approve plan"]
    O --> E["Continue with the test strategy in the Fast diagram"]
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

### Answering a question

When refinement stops at `REFINED` with `needs_clarification`, even during `--auto`, keep the task ID.
For example, if F001 asks which clients to support, run

```sh
verrun show F001
verrun refine F001 --answer "Keep both clients compatible with Java 11."
verrun show F001
```

The refiner gets the registered request, including any original `--file` text, and your answers in order.
Keep secrets out of answers. The task and your shell history can retain them. An answer grants no approval.
If the specification is ready, use `verrun run F001 --auto` for automatic execution or follow the manual steps above.

For JVM projects the refiner can propose existing build descriptors at the project or configured module roots.
In `--auto`, a question solely about controller permission for such a requested edit can get one retry within
the approved call limit. A genuine question or a repeated clarification still goes to you.

### Model calls need your yes

The test writer receives up to 1,024 bytes of location data from the approved scope and baseline. The engine uses the project's classification and selector settings. It can point to a regular test file already named as context in the same directory. Examples give no permission to edit. A GREEN-only task gets no RED selector, and an ambiguous selection produces no map. All verification requirements remain in force.

Lines that start with `[MODEL]` are model calls on your subscriptions. Lines that start with `[CHECK]` or `[VERRUN]` are local work: the configured build checks, Git, reports and cleanup never call a model. Before a model runs you see which one, in which role and for what. After it you see the result, the time it took and the path of its Markdown report from the repository root. `--verbose` adds prompt sizes and token counts.

A model call that was not in the group you approved asks first, with the reason: a correction after a failed build, a proposal the controller refused, a review that wants changes. A correction and the new final review it leads to are one question. When a final review asks for test changes and also has a blocking finding that is not about the approved test files alone, a finding that names no file included, the test writer and then the implementation writer correct them in one correction, under one question, before one GREEN check and one new final review. A task with a security review gets both final reviews again, and a security review that asks for the changes starts the same round. If you say no, or there is no terminal to ask at, the task pauses and `verrun resume ID` asks again. `max_correction_iterations` limits the corrections after failed checks and, separately, the corrections a final review asks for.

With `--auto`, one extra review correction is possible within the default or explicit call limit after the configured rounds. A limit of zero disables corrections. The code reviewer must have the full list of earlier blocking findings, confirm they are resolved, and identify one or two distinct new defects. Every required edit must be in scope and at least one must name a test file the writer can change. Missing evidence, a recurring defect or an owner decision ends the run at the usual limit.

Verrun reserves the writers and all required final reviews before starting, within the same call limit. It requires changed tests, repeats RED when applicable, runs GREEN and repeats all required reviews. The code reviewer must confirm regression coverage for each case. A rejected proposal, failed check or further rejection stops the extra round. Existing approvals still apply.

### Letting one command answer the approvals

```sh
verrun new docs "Add a README example showing how to read all Set-Cookie values with headerValues" --auto
verrun resume F001 --auto
```

In an interactive terminal, `new`, `run` and `resume` with `--auto` ask once for permission to run the project's build checks. Answer `y` before the first check or model call. Project commands can run generated code with your account's permissions. Enter or a refusal stops the command with exit code 2 and keeps the task for a later `resume`.

Permission covers this repository, task, build configuration, execution mode and the allowed operations for this command. Preflight, RED, GREEN, generated files, baseline runs and repeat checks share it. Even a cached preflight requires permission for later builds. `--no-check` skips only the preliminary check. A new `resume --auto` asks again. Unattended execution requires enforced OS isolation and stops before model calls if it is unavailable.

For offline Java and Kotlin queues, see [isolated builds](controller.md#isolated-java-and-kotlin-builds).
If setup or check review warns about `.mvn/maven.config`, review the contents for sensitive data and instructions before explicitly including the file in the workspace. Two .NET builds sharing a writable dependency cache take turns using it. Builds with separate caches can proceed independently.

A scope can include up to 16 implementation files and 16 test files. More than 15 writable files in total require owner review.

For a large Java or Kotlin change, Verrun can suggest which part to build first. It uses configured module dependencies, explicit imports between existing files and groups the refiner describes in the specification. A group can describe new code before the files exist. For example, a service and its tests can depend on a pricing rule and its tests. Other projects keep filename-based suggestions.

Read the suggestion with `verrun show F001` or look for `split_advice` in `verrun show F001 --json` after refinement. Each proposed part has room for up to 14 files plus a possible changelog. An incomplete module layout, conflicting prerequisites or an indivisible change that is too large can prevent a recommendation. A suggestion cannot prove that all dependencies are present. Check the tests and risk of each part, approve it separately, integrate the verified change and recheck the next part against the new baseline. Verrun creates no tasks and grants no approvals from the suggestion.

When an interactive automatic run offers a smaller budget at the local build question, type `y 7` to authorise the checks with a total limit of seven model calls. That total includes calls already made on the task. It must be higher than the number used and lower than the offered limit. A number alone grants no permission. For a multi-part request the combined plan and local build question covers the first pending part only. Each later part has its own budget. Use `--max-calls` to supply a limit on the command line.

The startup question shows planned calls, the worst case within the configured correction limits and the total you are authorising. Before refinement it uses the largest route. After refinement the default follows the actual route.

Before the first model call, a run with `--auto` checks whether a verified local commit can be made from the working tree. The same check is used by `suggest`, `new` and `resume`, and it has three answers:

| Answer | Meaning | What happens |
| --- | --- | --- |
| ready | The source files are the last commit, and the task branch is free | The run continues |
| blocked | Named source files differ from the last commit, the branch `verrun/ID` exists, or there is no commit yet | The run stops before any model call and lists the files |
| unknown | Git or a source file could not be read | The run stops. An unreadable tree is never treated as clean |

At a terminal the stop asks one question. Answer `r` to have the check made again after you have committed or restored the files, `p` to continue with a verified patch instead of a local commit, or press Enter to stop and use `resume` later. A patch is offered only when the blocking files are known. Verrun stages, stashes, restores and commits nothing of yours: it shows a commit command for exactly the blocking files, and calls it project setup only when every file is one `verrun init` writes.

### Start a feature from text or Markdown

In an initialized project, start with a sentence or pass a Markdown file directly.

```sh
verrun feature "Offer a discount for ten or more tickets"
verrun feature requirements.md
verrun refactor SPEC.md
verrun new feature "Group discount" --file requirements.md --auto
```

In beta 3, direct terminal requests use the automatic workflow for a single task too.
For step-by-step approvals, use `verrun new feature "Add a filter"` or `verrun new refactor SPEC.md`.
These commands register one task. Use `feature` or `refactor` to let Verrun split a large request.
All task kinds accept
`new [KIND] --file FILE`. Use a regular UTF-8 Markdown or text file (`.md`, `.markdown` or `.txt`).
The optional quoted title and the request together must fit in 32 KiB. The first line supplies the
title when you omit it. The file's text becomes part of the request and may be sent to the configured
models. Keep credentials and independent acceptance checks out of it. Editing the file later leaves
the registered task unchanged. Use `--describe` for an interview or `--file` for a written request.

For a single task, `--non-interactive` alone registers it without starting work. The terminal default
does not apply in CI, with redirected input or output, or with interactive mode disabled.
A JSON plan still needs explicit `--auto` for execution. A request never grants subscription permission.

### Let Verrun split a larger request

In a terminal, start with `verrun feature SPEC.md` or `verrun refactor SPEC.md`. For a refactoring,
say which behavior must remain unchanged. Keep the tracked files clean and commit the project
settings first. The Markdown file itself may live outside the checkout.

For a managed feature, Verrun proposes a local branch such as `verrun/improve-case-visibility`.
The first nonempty line supplies the title. To override it, use
`verrun feature SPEC.md --name "Improve case visibility"`. The branch label uses at most 45
ASCII letters, digits and hyphens. If the name is taken, a short suffix is shown before
confirmation. A later collision stops the return without replacing an existing branch.

Use `verrun list` in the original checkout. Pass the displayed slug, full title in quotes or
stable ID to `verrun status`, `verrun show`, `verrun report` or `verrun feature --resume`.
An ambiguous title requires an ID. For example, `verrun rename feature-66a131f889e6 "Improve case visibility"`
changes a managed feature's local title. The pinned branch, approval, request and Git history stay
unchanged. Older features retain their ID-based branch. Single tasks keep their F-number branch.

Verrun looks for requests that span modules, name more than 15 files, or describe numbered
milestones that depend on each other. For example, write “Milestone 1: Extract the price calculator.
Milestone 2: Migrate checkout after milestone 1.” English and Norwegian milestone labels work.
For an implicit change such as “replace the pricing layer”, add `--compose` to request planning.

1. Confirm up to three planning calls on a read-only copy. A small result can return to the single-task
   flow. A plan with dependent milestones keeps them separate.
2. Review the parts, files, deletions, call limits and final checks. Confirm to run a managed plan
   automatically in a private clone. You can omit `--auto` here. The project's approval points still apply.
3. Inspect the returned local branch with the printed `git diff` command. Your checkout stays on its
   original branch. You decide when to merge or push.

If a first request needs a shared settings commit, review the listed files and commit them in another
terminal. Keep `verrun.local.toml` private. Answering `y` checks Git again. An early answer keeps the
original request open. Enter stops.

For a managed feature or refactoring in an interactive terminal, review the build mode before confirming.
Without offline Java tools the private clone runs checks with your account permissions outside the OS
sandbox. Only accept for a trusted project. The combined prompt lists the plan and call limits.

- `y` authorizes the first pending part and the final checks. Each later part asks separately because
  it can execute code generated in earlier parts. Permits expire with the command. Each part has its
  own call limit. Risk and review rules still apply.
- Enter saves the plan and stops. A new invocation asks again. A plan creating a module first needs a
  separate confirmation before scaffolding, followed by individual local build permissions.

A selected offline tool directory or saved clone profile stays on the isolated path, including when
validation fails. Direct `run-all --isolated` always requires isolation.

From the original checkout, `verrun status` shows the last reported stage and whether a build permission
is pending in the original terminal. Call totals reflect the last checkpoint. After Ctrl-C, run
`verrun feature --resume` to review a saved plan. An interruption before the first check completes
restarts the check for that part. Earlier integrated commits stay in place. If a model call has an unknown
outcome, resolve it before continuing. When no task is open, status includes the last recorded managed
delivery and a report command. Check the recorded commit if the branch has since moved.

If a managed feature or refactoring stops after final approval but before the local commit,
run `verrun feature --resume` from the original checkout in a terminal. Review the saved plan,
then confirm the private commit separately. Enter leaves the approved candidate available for later.
Verrun rechecks the delivery and runs the integrated checks before returning the branch. A previously
recorded commit whose branch was removed must be restored at its recorded revision.

If Docker or Testcontainers fails during a managed plan's initial build, check `verrun status <id>` in
the original checkout. A passing `verrun check` on the host does not prove Docker is available inside
the sandbox. Resolve the environment issue before retrying. The failed build cannot supply test evidence.

When the first interactive `feature` or `refactor` request opens setup and the available providers
match the project's roles without changing review independence, Verrun shows those roles above the
subscription question. Press `b` there to choose providers. Enter declines permission. Claude still
requires its own confirmation. If a role must move, choose providers before reviewing permissions.
Run `verrun setup` separately to choose a diff viewer or install optional display tools.

If you have an independent acceptance program, choose it once per checkout with
`verrun config acceptance acceptance/total.py`. Commit it outside the editable workspace first.
You will see the program before approving each new managed plan. Use `--acceptance PATH` for
one run or `verrun config acceptance off` to clear the default. This personal setting applies only to
managed plans. It grants no model or build permissions. Use `verrun setup` for subscription consent.

After an interruption, use `verrun feature --resume` from the original checkout, including for
refactorings. If several unfinished plans exist, choose one with `verrun feature --resume KEY`.
The saved plan keeps its original acceptance program. Verrun checks the source and settings again
and asks before continuing.

### One receipt for the whole request

A managed `verrun feature` or `verrun refactor` appears as one row in `verrun list` in the original
checkout. Use the title, result branch or stable request ID. For example, after the
[Startlån feature](startlaan.md), run `verrun report verrun/bedre-saksoversikt`.
If titles repeat, use the ID printed for that run.

`verrun status ID` shows the integrated part count at the last checkpoint. `verrun report ID`
shows dependencies, requirements, corrections, tests and reviews for each part. Add `--json`
for the measurements. Counts from successive builds may cover the same tests.

Zero recorded stops can still mean you answered questions. New receipts count separate terminal
requests for build permission after plan confirmation, including a question interrupted with Ctrl-C.
The count excludes setup, the plan confirmation itself and checks using an existing permission.
Older receipts without a count omit it.

The combined checks must pass and the local branch must be created before the receipt says delivered.
An owner exception remains visible as an unverified review. After interruption, use
`verrun feature --resume`. A saved checkpoint can outlive the process that wrote it.
The original pinned order and source checks still govern resumption.

On delivery Verrun prints the path to `.verrun/local/features/ID/REPORT.md`. Open that one file
for links to available copies of the original brief and every part's specification, summary, plan and review.
These are private project documents. Review before sharing. The report records history and cannot
authorize a change. It remains readable without the private clone. The clone retains the full raw evidence.
`verrun report --stats` counts each managed order once, including its recorded planning calls and
all part calls across resumes. Ordinary single tasks still have their own IDs and reports.

### Describe a task before it is registered

`verrun new feature "Confirm an order with the agreed price" --describe` asks four to seven short questions, depending on the kind of task. After `verrun suggest`, type `d1` to describe suggestion 1 in the same way. Both give the same kind of description:

- Press Enter to leave a question open. In a suggestion, the benefit and the verification are filled in as suggested. Type `y` to accept one, your own text to replace it or `-` to remove it.
- The summary marks each answer as confirmed, suggested or open. Type its number to change it, and Verrun shows the old and the new lines. `t` shows the exact text, `y` uses it and `q` cancels.
- An answer that looks like a password, key or token is refused and not repeated.
- Nothing is saved and no model is called before you answer `y`. The text is then the request in the task's `SPEC.md`, which refinement reads with the same three marks. Open questions stay open there, and refinement records its assumptions for you to approve with the scope.
- If you change nothing, the original request is registered, so a checked suggestion can still be reused without a model call. A changed description is refined by the model.

`--describe` needs an interactive terminal. Without one, write the description in a file and use `verrun intake FILE`.

When a task is started from a `suggest` result, `refine` either reuses the checked analysis without a model call or says why it does not, for example an empty analysis, a title over 60 characters or a source that changed. The reason is stored with the task. A refused reuse costs nothing extra: the refiner is asked as for any other task, and gets the suggestion's checked quotes as untrusted leads.

### How many model calls can an automatic run make?

With tests and the default `max_correction_iterations = 2`, these totals include refinement.
The ceiling covers rejected proposals, repeated checks that need new model answers and bounded retries.

| Route | Planned calls | Default ceiling with RED | Default ceiling with GREEN or preserve |
| --- | ---: | ---: | ---: |
| Fast | 4 | 34 | 36 |
| Standard | 7 | 47 | 49 |
| Standard with security review | 9 | 55 | 57 |

A completed answer with an invalid format can get one retry within the budget. A writer that proposes
no changes must still have an attempt left. A cancelled review or a provider returning the wrong model
stops the run. An interrupted call with an unknown outcome counts toward the total and requires a
person at a terminal to confirm before another call.

An explicit `--max-calls N` sets the total instead. Prior calls on the same task, retries and corrections count toward it. Reused results cost no calls. Verrun reserves the calls for a revision or correction and its required reviews before starting that round. If they do not fit, it saves the task. To allow more calls, run `verrun resume ID --auto --max-calls N` with a higher total. For example, if 16 of 18 calls are used and the saved round needs three more, the minimum total for that round is 19. The minimum also includes approved calls reserved for later stages when an extra call would exceed the budget. At an interactive request for extra calls, a higher total that still falls short gives you one chance to correct the number. The original limit stays in force until you enter a sufficient total. Press Enter to pause. You decide whether to increase the limit. A local commit can still finish at the limit.

`--auto` applies only to the command you type. Verrun records automatic approvals separately from your own. It can take a ready specification through planning, checks, review and a local commit. You control the merge.

- Review scopes above fifteen files, deep-risk tasks and [changes to existing test lines](#changing-existing-tests) yourself. Production work without a test file also needs your approval unless the refactor uses `preserve`. At an interactive prompt you can decide directly. Otherwise use `verrun approve ID` and `verrun resume ID --auto`.
- A missing provider consent, incomplete specification, changed baseline or rules, failed original build, missing review evidence, exhausted corrections or a blocked commit can stop the run. Follow `verrun status ID` for the next step.

The exit code is `0` when the candidate is committed, `2` when the run stopped for you with the task saved, and `1` when the command itself failed. `verrun status` shows why it stopped and the command that continues. Both end with STOPPED (YOUR DECISION when an approval waits for you), SAFE and NEXT.

Refinement can suggest tests and documents from the last 100 local commits. It ranks matching tests for excerpts and supplies further paths to inspect, up to 16 matching tests in all. If ripgrep is unavailable, Verrun uses Python to find matching test paths. The refiner also searches for callers, fixtures and assertions about the old rule. Only files you approve enter scope.
With `--auto`, technical plan revisions and all independent reviews use the same approved scope and call limit with or without a terminal. The full round must fit before it starts. A blocking decision for the owner stops the automatic run even when reviewers also requested technical changes. In a manual interactive run, revision 2 and later revisions ask before spending calls. Each follow-up final
review receives the complete candidate diff and a short summary of changes since the previous review.
If GREEN passed and a final review reached the correction limit, run `verrun resume ID` at a terminal to
choose one additional correction. Enter leaves the task stopped. A yes counts as a personal intervention.
Normal call limits, GREEN and independent review still apply. This option does not extend RED or plan limits.

When an extra batch of calls exceeds the automatic budget at a terminal, you can enter a new
total covering the calls already made, reserved and requested. Enter alone leaves the task paused.
The limit belongs to this command. Other stops can still require a separate resume.
In status JSON and the IDE status reply, `status_version` is 1. `stop_code` identifies the reason
(for example `call_limit`, `scope_extension` or `correction_limit`) or is null. Read `stopped` for
the explanation and `next` for the recommended action, with the preferred command first.
Replace the placeholder N in a budget command with your chosen total before running it.

### Choose which approvals to give yourself

At an interactive terminal, add `--ask-at` to an automatic run. In beta 3 a single-task
`feature` or `refactor` needs no other flag. With `new`, `run` and `resume`, include `--auto`.
Repeat `--ask-at` to choose several approvals.

```sh
verrun new bug "Keep encoded slashes in paths" --auto --ask-at final
verrun feature request.md --ask-at scope --ask-at plan
verrun resume F001 --auto --ask-at final
```

- `scope` asks you to approve the specification, file list and planned calls before coding.
- `plan` asks you to approve the reviewed plan before coding. A new task uses the first configured
  pipeline with a plan stage. If the task already uses Fast, Verrun stops and explains why.
- `final` lets you review the verified candidate. When a local commit is offered, `c` approves and
  commits it on the task branch. `y` gives approval alone. Enter declines and keeps the task saved.

These choices last for one command. Repeat the remaining choices when you resume. You cannot
request an approval the task has already passed. Required approvals, consent, checks and call limits
still apply. The option is unavailable with `--non-interactive`, `--dry-run`, JSON feature plans and
`run-all`.

### Pick a workflow and a personal profile

Run `verrun config workflow` to preview the pipelines available in this checkout, including custom names.
It starts no model or build. Use `verrun config workflow fast` to prefer the shorter path on low-risk work,
`verrun config workflow standard` to prefer a reviewed plan or `verrun config workflow auto` to reset.
The setting lives only in `.verrun/verrun.local.toml`. It applies after refinement to new pipeline decisions.
The initial refiner still uses the project default. An explicit `refine ID --pipeline NAME` takes precedence.
A higher risk, edits to existing tests, deletions, cross-module RED or project policy can require a plan.
Each part of an automatic feature uses the preference in its private clone. Restore the starting preference
before resuming a paused feature. Existing approved tasks retain their pipeline.

To see the team's approval requirements, run `verrun config profile` in a configured checkout. It lists the
current approvals for `--auto`, the compatible pipelines and any unavailable profiles. It makes
no model call and changes no settings. For example, to approve each routine candidate yourself,
choose `standard` once and start a feature in your terminal.

```sh
verrun config profile standard
verrun feature "Reject negative prices and allow zero"
```

For a registered task, `verrun refine F001 --pipeline standard` requests the planned workflow.
Omit `--pipeline` for risk-based selection. A profile controls minimum checks and approvals across
pipelines. Selecting one gives no build or subscription permission. A multi-part run can pause
at a required approval in any part.

Use `verrun config profile flow` for fewer scheduled approvals or `verrun config profile strict`
for the most review. The choice applies only to this checkout. `verrun config profile team` removes
your profile even if a new team minimum has made that profile invalid. If you set individual gates
by hand, edit the local table directly to keep control of those overrides. Changing requirements
can invalidate approvals, so finish important tasks before switching.

### Set team approval requirements

For automatic runs, put required owner decisions in the existing `[verrun]` table in
`.verrun/verrun.toml`. For example, `ask_at = ["plan", "final"]` selects a planned pipeline and keeps
both decisions with a person. A terminal `--ask-at` adds decisions. An unattended run waits when
it reaches one. Resume the same task at a terminal.

With no `[strictness]` table existing projects keep their previous behaviour. To choose a profile,
add a separate top-level table to the shared file, or choose one for yourself in
`.verrun/verrun.local.toml`. A local choice can only tighten a shared profile.

```toml
[strictness]
profile = "flow"
max_files = 24
max_test_updates = 2
```

- `flow` allows automatic approvals with `--auto` for up to 32 files (16 per list) and five
  exact test updates. A test update still needs a reviewed plan. Deletions, test moves, build files
  and changes combining a contract and a database migration still need owner approval.
- `standard` asks at final approval and requires cross-provider review. The default thresholds
  for owner review are 15 files and zero changes to existing test lines.
- `strict` asks at scope, plan and final approval. It requires a reviewed plan, RED before GREEN,
  cross-provider review and a new changelog entry.

Thresholds say when the owner needs to review the scope. The 16-file limit per list and five-update
limit still apply. Override individual minimums with `approvals` (autonomous, guided or manual),
`planning` (off, plan or reviewed-plan), `verification` (green, preserve or red), `review`
(none, same-provider or cross-provider) and `require_changelog` (true or false). A stronger pipeline may
still run. A single-provider setup needs a session-based pipeline and a compatible profile.
Changing these requirements invalidates earlier approvals on open tasks.

With `approvals = "manual"`, the owner also approves any plan the task makes when planning is
optional. Only autonomous approvals can raise the 15-file review threshold or approve exact test
updates automatically. With `review = "none"`, choose guided or manual approvals and planning off
or plan. For ordinary low-risk tasks with executed tests, the owner can then do the final review
in person. Security and deep tasks still require both model reviews.

All profiles reject skipped tests by default. With `allow_skipped_tests = true`, each report
group in `verrun check` must still run at least one test. GREEN compares skips with the original
source by group, test identity and count. It rejects new skips, including a different skipped test
with the same total. RED, required new tests and preserve evidence retain their own checks.

For a task with a profile, read the recorded checks in `SUMMARY.md`, the task's `strictness` in
`verrun status ID --json` and the local commit. A changed gate makes the choice custom. Missing
required evidence yields an unverified claim. The integrated check reports each part separately.
When `feature --prepare` creates a private clone it carries over the selected gates only from local
settings. Consent stays in the original checkout. Restore the pinned gates or prepare a new feature
if you change them.

### Scope extensions and large features

Describe the full use case, including error handling, existing contracts and affected tests. The refiner can name up to 16 implementation or documentation files and 16 test files. A plan can only use the approved scope.

The planner receives the approved file names and allowed operations. Before independent review, a plan outside the approved scope can get one correction in manual and automatic runs if the remaining budget covers the round. An automatic run also checks the operation on each file. Check `verrun status ID` for the next step. Use `verrun resume ID` for a pending correction or `verrun resume ID --retry-agent` for a fresh plan if the correction failed. The planner must stay within the approved files or request the necessary additions together. Only the owner can approve more access. After approval, planning resumes with the new scope.

In a manual or automatic plan, a read-only reference such as `[test: app/src/test/java/CartTest.java] [check: BUILD]` can cite a tracked test from the approved baseline. The same clause must name an applicable check with a matching report for that module and source. The plan may use an explicit class mapping or a recognised JVM convention. The reference grants no right to edit the file or run another command. The build still has to supply the evidence.

For `run` or `resume` with GREEN verification, a developer may mistake a new candidate test for a test already in the source. Before implementation, a standalone request about one such file can return the candidate to the test writer once. The test writer must check the claim independently. Verrun applies none of the developer’s proposed test edits. The approved scope and plan stay in place. The call limit must cover the test writer, implementation and remaining reviews. With `--auto` this can run without an extra prompt inside the limit. If the dispute persists, inspect the candidate with `verrun worktree ID`.

When a test writer leaves the new GREEN test unchanged after that objection, the stop shows both reports. Use `verrun resume F004 --auto --retry-agent --test-feedback "Check the UTF-8 bytes for the new test case"` with your own task ID and observation. The observation is visible in shell history and local task artifacts. Leave out credentials. This allows one fresh answer per test candidate within the existing model limit. It grants no extra file access. After implementation, a Maven type error isolated to a new test and confirmed by a developer request can return to its writer with the compiler evidence. Production edits are preserved, and GREEN and final review still have to pass.

When work needs another file or an exact test change, a model can return `SCOPE_REQUIRED` with up to eight entries in `scope_request`. Verrun validates the paths, operations, reasons and any `test_updates` against the project rules. For JVM builds, a later `modify_file` request can name the same existing build inputs at the project or configured module root as refinement. Even with `--auto`, the owner must approve the addition before the writer can edit the file. An interactive automatic run shows the addition. For an ordinary addition, answer `y` to bind the extended scope to your approval and continue in the same command. Existing work and open findings stay with the task. New tests still go through the required verification. A pending request consumes no correction round. If it pauses, use `verrun approve ID` followed by `verrun resume ID --auto`.

If a Fast task needs to replace existing test lines, check the old expectation against your request.
Verrun shows the exact lines, work to be set aside and estimated calls. Approve the switch only if
your request makes the old expectation wrong. Verrun archives the earlier attempt in the task's
`history` folder, starts a fresh plan and repeats independent reviews and checks. If the old lines
are correct, decline the switch and confirm that you want to keep them. Enter leaves the request
pending. Even with `--auto`, only you can choose. Without a terminal, use `verrun approve ID` later.
The route needs the providers and permissions for the new reviews.

A write scope combining an editable authoritative OpenAPI contract with a file under a registered
migration location needs your approval, even for additive changes. An interactive run asks once for
the scope or its extension. An unattended run pauses. This rule uses configured authority and locations.
It cannot identify an unconfigured custom migration directory. Separate migration checks and approval
of destructive SQL still apply.

### What the refiner is shown about your code

Before the refiner is called, Verrun looks for the files a request is about and gives it the result as evidence. None of it grants access: the scope is what the refiner proposes, the engine validates and you approve.

- **Eight paths with excerpts.** A file is a candidate when its name holds a word of the request, or when it is linked to such a file: it imports or names it, or is imported or named by it, up to two steps away. The module the request names comes first, so classes of the same name in another module take no place: a module is an entry of `modules` in `[quality]`, else the top folder. Then come the files a feature word names, those that also hold a layer word of the request (`service`, `repository`) first, then the linked files. A file that only a layer word names is one of many and ranks with the linked files. Up to four places go to tests: two to tests that name a chosen file, the others to tests ranked by the request words they hold.
- **Linked files to inspect.** Up to ten further files with the reason, up to half of them tests. `imports X` and `imported by X` are stated on an import line: every package or folder name on the line agrees with the path of one file, or the line gives a path from the importing file. `names X` and `named by X` are a name match only, also when an import line agrees with a path in part, as `java.util.List` beside a `util/List` of the project. A file name that cannot be printed takes no part, and a path over 200 bytes stands in no list.
- **Other files named by request words.** The files whose names hold a feature word of the request and that got neither one of the eight places nor a line among the linked files, at most eight: no file the request names is left out.
- **Vertical examples.** One file per layer (controller, service, repository, entity or DTO, security, OpenAPI, migration, unit and integration tests) of the feature the request names, when at least two of controller, service and repository share a word of three letters or more in one module. Among several such words the one whose layers bear it most exactly is the feature: `OrderService` and `OrderController` before three unrelated `Default…` classes. Layers the project lacks are listed as missing. A file over the usual example size is named with its size.
- **Project setup this request touches.** When the request asks for a database migration (it says migration, migrering, Flyway or Liquibase; naming `CHANGELOG.md` or migrating from one library to another is no such request): the registered `[[quality.migrations]]` layouts, or that none is registered. In that case the note names what stops with `CONFIGURATION_REQUIRED` under `src/main/resources/db/` (a Liquibase changelog, an SQL file that a changelog includes, a Flyway migration) and says that no other file is checked as a migration. With none registered, up to three tracked files that look like migrations are named in a list of their own, marked as untrusted names.

A project whose layers have other names can declare the endings, in addition to the built-in ones:

```toml
[discovery.roles]
Controller = ["Endpoint", "Resource"]
Service = ["UseCase"]
Repository = ["Gateway"]
```

The roles are `Controller`, `Service`, `Repository`, `Entity/DTO`, `Security`, `Unit tests` and `Integration tests`. An ending counts as a whole word at the end of the file name, also after an abbreviation as in `OrderDBGateway`. A test file named in front, as `test_order_service.py` or `TestOrderService`, is a unit test of what follows. A test role is given only to a test file and a layer role only to a file that is not one, as `[classification]` says. The table changes which files are named as examples and nothing else, so it is not part of what an approval binds.

### Refactoring without changing behaviour

For `verrun new refactor "..." --auto`, describe what must stay the same. A specification with `verification = "preserve"` skips the failing RED stage. Optional additive characterisation tests must run and pass against the original source before implementation. Full GREEN must retain the baseline test inventory and pass the added tests too. If the refactor deliberately changes an interface or business rule, describe the new result explicitly. Choose RED for a reproducible failure, or GREEN when the tests need a new declaration. Both routes allow exact approved `test_updates` on Standard.

For a module transfer, review the proposed deletions and the exact old and new test methods before approving the scope. A planned preserve task can remove explicitly listed source files (nonempty and at most 16,000 characters each). For a Java or Kotlin test transfer, use new destination files and keep the annotated methods intact. The original methods must pass in their old modules and each destination must pass with the same invocation count in its named report group. Put additional characterisation tests in separate files so they can run on both builds. Unmapped losses and ambiguous transfers stop verification. Leave parameterised methods and methods with custom display names in place. Their labels can depend on the test runner and arguments. Inspect the delivered branch or patch before merging. Manual adoption of commits that remove source files remains unsupported.

For a JVM refactor across modules, ask for examples through each affected service's existing API. The specification can leave `red_suite` unset (`null`) and list the characterisation files in all affected modules. With standard JUnit reports, Verrun checks the added test methods against their class, module and report group before and after the change. A repeated test in another module cannot supply that proof.

For an internal extraction, test the current caller with fixed examples at both sides of a boundary. A shipping quote for 1,000 and 1,001 grams can be checked before and after the move. A direct test of a proposed helper cannot run on the original source. On the GREEN route an optional preview can report this compile problem. It supplies no RED proof and only the final build can establish GREEN.

For a transfer larger than 16,000 characters, the writer can use `op = "move_block"`. Both files must be approved. Unique inclusive `start` and `end` anchors select the original span in `source_path`. The engine replaces it with `source_after` and inserts its original bytes at the single `<<MOVED_BLOCK>>` in the destination's `after`. The destination `path` needs a unique `before` anchor, or an empty one for a new file.

### Prepare and run an ordered feature

For a new feature or a refactoring that spans tasks, supply a JSON plan you have reviewed. A prose
request starts one task. You decide where to split a larger change. For example, in a Python project
that allows new files under `src/` and `tests/`, save this as `tickets.json`.

```json
{
  "version": 1,
  "requirements": ["count", "discount"],
  "parts": [
    {
      "id": "F001", "title": "Count paid tickets",
      "description": "Exclude fully refunded tickets from the paid count.",
      "requirements": ["count"], "dependencies": [], "requires_source": [],
      "implementation_files": ["src/count.py"], "test_files": ["tests/test_count.py"]
    },
    {
      "id": "F002", "title": "Apply the group discount at ten paid tickets",
      "description": "Use the paid count. Give 10 percent off at ten or more, zero below ten.",
      "requirements": ["discount"], "dependencies": ["F001"], "requires_source": ["F001"],
      "implementation_files": ["src/price.py"], "test_files": ["tests/test_price.py"]
    }
  ]
}
```

Each requirement must appear in a part with a test file. The plan checks that mapping. The owner
still needs to check whether the tests exercise the requirement. Use distinct titles and provisional
IDs such as `F001`. The preview orders dependencies first and preserves input order among ready parts.
List existing files in the part's optional `carries` array. To edit a file again, also list its previous
writer in both dependency arrays. `requires_source` checks that the earlier delivery is present.
Normal file rules apply, including the 16-file limit per list. The default owner review threshold is
15 files combined. A project can change it with [approval requirements](#set-team-approval-requirements).
Verrun counts an automatically reserved changelog in the preview. Each part needs an implementation
file. The order does not support file moves. With `verrun feature --plan PLAN.json --kind refactor`, the
last part can list `deletes`: implementation files that it carries and removes. No other part can
delete, and the refined scope of the last part must delete exactly those files. A person approves
that scope: `verrun run-all --isolated --integrate PIN` stops there under every profile. The deletion itself
follows the rules of a single task: a refactoring that preserves behavior, in a pipeline with a plan
stage. A refactoring can add a replacement API, update one Maven module at a time, then remove the old
bridge class in its last part.

```sh
verrun feature --plan tickets.json
verrun feature --plan tickets.json --prepare ../tickets-batch --acceptance acceptance/group_discount.py
```

Use `--kind refactor` when preparing a refactoring. A positional JSON plan such as `feature tickets.json`
also works. Preview and preparation make no model calls. Commit the project settings and your own
acceptance file outside the configured workspace before preparing the order. Use a clean checkout
and a new destination outside the source repository. Only the committed tree enters the private clone.
The clone has no remote or inherited consent. If your local approval requirements differ from the
shared ones, preparation recreates only the selected gates in the clone. The command prints its path and a pin.
Keep the full pin from preparation. It identifies the order, starting commit, input requests, file lists
and the committed acceptance directory, including support files. Version 1 orders already pin the
starting commit, so you can use their original pin with the directory checks.

```sh
cd ../tickets-batch
verrun setup
verrun run-all --isolated --integrate PIN --dry-run
verrun run-all --isolated --integrate PIN
verrun check --integrated PIN
```

Replace `PIN` with the printed value. Configure any local JDKs and Git identity the clone needs.
The dry run checks the recorded order and reports progress. A live run needs an available OS sandbox
for the builds and the usual provider permissions. It processes parts serially, stops at owner decisions
and advances only the private branch to each verified local commit. It never combines a subset or
overrides the planned scope. Resolve a stop in the clone and repeat the same command. After an interruption
a saved pending commit must match the previous or current branch position. Preserve the clone if the
recorded evidence, active settings or checkout have changed.

Run the last command explicitly in a trusted project. The full build and your acceptance file use
ordinary local execution as described below. The final check verifies the entire order and rejects
changes since delivery. Inspect the combined diff against the printed starting commit before deciding
whether to take it into your original project. No command above publishes the result.

### Check a feature built in parts

Before the first task, commit an independent acceptance check outside the configured `[workspace]`.
Use a repository you trust. Both the project build and the acceptance file run locally with your
permissions. A fresh clone protects the working tree from ordinary edits and is not an OS sandbox.
The acceptance file must be a regular file. Give an executable script a shebang, or use a non-executable
Python file. It receives the absolute path of the clone as its first argument. Test a requirement that
crosses the parts, including a case where a plausible implementation would be wrong. Return zero for success.

For example, commit `acceptance/group_discount.py` before you start work on a group discount.
Have it check what a customer pays for nine tickets and ten, then check what happens after a refund.
After reviewing and integrating the parts yourself, run this in the checkout that holds their task
records and delivery branches. Give the IDs in the order the changes build on each other.

```sh
verrun check --together F001 F002 F003 --acceptance acceptance/group_discount.py
```

Use a clean source workspace. Keep each delivery commit in the history of the checked-out commit
and retain its task branch. A squash merge alone loses the required ancestry. Where a later task changes
the same file, it must start from the earlier result. A missing, emptied, reverted or mode-changed file
can stop the check before a build. Other edits appear under `changed_since`. The acceptance check must
catch any behaviour those edits removed.

For `feature --prepare`, `run-all --integrate`, `check --integrated` and `check --together`, put the
script and its helpers in a dedicated `acceptance/` directory outside the workspace. Even a script
under `acceptance/checks/` locks all of `acceptance/`. For a script elsewhere Verrun locks its
containing directory, or just the script if it is at the repository root. Commit every file, keep
symlinks and ignored or untracked files out, and write temporary output elsewhere.

Both forms of the final check compare names, bytes and Git modes across every part's baseline and
the current commit. Verrun also checks the directory in the fresh clone before and after execution.
It runs the configured checks again and requires verified test reports. Only then
does it run the acceptance file in a fresh clone of this commit. It reports the outcome and discards
the script's output. Run the script separately in a trusted copy for diagnostics. No model is called
and the command does not approve tasks, merge branches or push commits.

Add `--json` for the commit, part IDs, coverage status and six answers in `answers`. A check that
did not run has a null answer. Exit 0 means all six passed. Exit 1 means the delivery was incomplete
or verification could not finish. Exit 2 indicates incorrect arguments or a checkout that needs
attention before verification. On errors the command can write a diagnostic to stderr instead of JSON.
A complete result covers the listed tasks. Verrun cannot infer an omitted requirement. Imports and
other inputs outside the acceptance directory are outside the lock.

### Learning from corrections

For new tasks with lessons enabled, Verrun looks at up to 64 recent task folders and the local
experience saved from delivered features and refactorings. It selects up to four fixed reminders
by role and related files. The set of past corrections is captured when the task starts. For example,
a developer working on a related module can get a reminder about missed boundary cases from a
previous GREEN failure. The new change still has to pass its own checks.

Inside a managed request, later parts can learn from completed earlier parts. The original checkout
receives new guidance only after the result branch is returned. Up to 48 records live in
`.verrun/local/experience.json` with a source ID, a known problem code, file paths and a timestamp.
Only fixed advice enters the prompt through this mechanism. The files, diagnostic text and old model
answers stay out of it. No extra model call is needed. The report lists the saved codes by part.
For a refinement retry, Verrun uses the recorded cause. An older retry without a known cause
does not teach the next task to change its scope or answer format.

Use `verrun config lessons off` to disable this in your checkout. Turning it off keeps existing history
and excludes work started while it is off from future learning. Sharing a rule through
`.verrun/lessons.toml` still requires your approval.

### Repository lessons

A lesson is advice for future tasks in this repository. For example, after fixing a rounding error in checkout, a reviewer might suggest a rule to round the order total once. If you accept it, a developer working on checkout can see the rule in a later task. The model itself is unchanged. Verrun never adds these suggestions to `AGENTS.md`.

The refiner, planner, tester, developer and reviewers receive relevant lessons from `.verrun/lessons.toml` by role and file path. Each selection is limited to five lessons and 1,024 bytes.

Lessons about the files of the task come first. For the refiner, which has no approved files yet, the files refinement discovery suggests count as the task, and the files it only names as leads (layer examples, linked files, other matching tests and Git co-change hints) come next.

Verrun then looks for nearby lessons. For production and test files it considers other source files in the same directory. This keeps advice about `src/db/` out of a task confined to `src/api/`. For other paths it considers the same top folder, nearest first. A lesson whose files are all missing can still match a task that brings one of them back. Within the same group and folder proximity, Verrun prefers lessons covering more distinct task files and leads, then the most recent saved match or use.

Only the final code review of the approved candidate can propose lessons. If a correction replaces a rejected candidate, its earlier suggestions are discarded. For a standalone task, interactive `--auto` offers one diff after verifying the local commit when a reviewer has proposed a new lesson. Type `y`, `yes` or `approve` to write that change or press Enter to leave the file alone. The task stays committed either way. A duplicate rule alone triggers no question.

For a managed feature or refactoring, use the [combined report](#one-receipt-for-the-whole-request)
to see which local reminders were saved. These stay in the checkout. `verrun lessons` lists
repository rules and suggestions for review.

Run `verrun lessons` in any pipeline, with or without a terminal, to see whether lessons are on in this checkout, each active rule, its source task, files and roles. It lists completed tasks with unsaved suggestions, including ones you declined, because Verrun does not record a refusal. While lessons are on, it shows how to review each suggestion. Only the review displays the proposed text. The overview calls no model and changes nothing.

To review later, run `verrun approve ID --lessons` at a terminal. The review groups proposals and usage updates from that task in one diff. You can include retirement of lessons with no saved use or direct file match for 30 tasks or lessons whose paths were all absent from the task's starting sources. Verrun checks for files added by the task and excludes lessons used by the task or changed since it began. Confirm the final diff to write the file. Commit it separately to share it with others.

When a lesson for the role directly matches a task file or a discovery lead but exceeds the five-lesson or byte limit, the review lists it as a file match. After a validated answer, saving the diff advances `last_used_task` for that lesson. This keeps it current without adding a use. Nearby files and general advice alone do not qualify. Earlier runs without a match record keep their original counts.

A lesson's `uses` count records tasks where a model returned a validated answer to a prompt containing that lesson. A quota refusal or an interrupted call alone does not count. Several roles and retries count once per task. The count changes when you accept the lesson diff. It cannot tell you whether the advice helped.

Both reviews skip repeated active rules, even under another title. They also skip a different rule with the same title as an active lesson covering a proposed file. Comparisons ignore case and extra spaces. Check the wording for other conflicts when you review the diff. Only `approve ID --lessons` can offer a previously retired rule again.

Each new task takes its own snapshot of active lessons. At scope approval you can inspect the pinned advice, including its ID and roles. Check it against the current source. A record of usage only counts saved updates to the lessons file. A missing count does not prove a lesson was never sent. A resumed task keeps its original snapshot. For example, an approved lesson about `orders/` can guide the next developer working in `orders/`. A task confined to `billing/` receives no such hint. Each task requires its own approvals.

`verrun config lessons off` leaves lessons out in this checkout, in every pipeline and with or without `--auto`. It writes `lessons = false` under `[verrun]` in your `verrun.local.toml`. `verrun config lessons on` takes the line out again. Your colleagues and `.verrun/lessons.toml` are not affected.

A task in BACKLOG checks the choice again when you retry refinement after a missing permission. Once refinement starts calling a model, the choice stays with that attempt. With lessons off, a new task does not read the file, no model is shown a lesson and the final review is not asked for new ones. When you resume a started task it still uses its original choice, even if you have since changed it. Its prompts and approvals stay as you approved them, and `refine`, `run` and `resume` say so when the task and the setting differ. If the task goes back to refinement, it reads the choice again.

What Verrun asks you and writes to `.verrun/lessons.toml` follows the setting at that moment, also when you change it in another terminal. With lessons off, an automatic run asks nothing after the commit and `verrun approve ID --lessons` stops without a change. If you turn lessons off while a question about them is open, a yes saves nothing. `verrun report ID` still shows suggestions from earlier tasks. Turn lessons on to take them up with `approve ID --lessons`.

The setting controls advice and suggestions. Files explicitly included as ordinary project inputs still belong to the workspace. Keep personal material out of shared project files.

### Tools

Use Python 3.11+, Git, the build tools for your project and at least one signed-in official CLI (`codex`, `claude` or `agy`). macOS and Linux terminals work directly. Windows contributors can use WSL.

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
| `suggest [TYPE] [--path FOLDER] [--limit N] [--json]` | Show up to three small tasks by default, each with the `verrun new` command that starts it. The one with the most benefit for the least risk comes first. `Do first` names what must be in place before the step, and `Stop if` says when to leave the code as it is. Set `--limit` from 1 to 5. Identical checked rows share one number. A shared title alone does not group different requests. Plain `--json` returns all checked rows including repeats. With an explicit limit, JSON follows the numbered choices. The saved answer and all checks for conflicting analyses stay the same. One model call, by the refiner's provider, model and effort, under the same consent as a task (`--subscription-only` and `--authorize-claude` give it for this one command) and stopped by the same reported quota. `TYPE` is one of the task kinds and keeps only that kind; `--path` keeps only tasks inside one folder, while the model still reads the whole workspace. The model reads a read-only copy of the workspace as it stands and gets the recent commits from the controller. A suggestion is shown only when the controller found its evidence: a quote that is in a workspace file exactly once, shown with its line, or a commit that exists; at least one must be code, a test or a commit. What does not hold is dropped and counted with the reason. A `bug` is marked as a possible defect until it is reproduced, and a suggestion that matches a registered task shows its ID and status. No suggestions is a valid answer. A wrong `TYPE` or folder is refused before any call. An answer that cannot be used, a provider error and a timeout all end the command with an error after that one call: it is not asked again. The search leaves its record, logs and answer in `.verrun/local/suggest/`. At a terminal, choose a number and answer `y` to start with `--auto`, or keep the usual approvals. Enter at the number prompt ends the search without registration. CI, redirected output and JSON output never prompt or start a task. |
| `list [--json]` | All tasks, one line each, generated from the task registrations and their saved state. |
| `status [ID] [--verbose] [--json]` | Your open tasks, those that wait for you first; finished ones are only counted. With an ID, that task in full, and with `--json` every task. Where each one is, why it stopped, what is waiting for your approval, and the exact next command. |
| `new [KIND] "description"`, `intake FILE [--kind KIND]` | Register a feature, or with `KIND` a bug, improvement, security task, refactor or docs task. Optional `--priority P0`–`P3` and repeatable `--depends-on ID` for ordering or [`--requires-source ID`](controller.md#offline-batch-checks) for ordering plus the exact verified changes. `intake` calls no model. At a terminal `new` goes on to the refinement, the scope approval and the run, asking before the first model call; `--subscription-only` and `--authorize-claude` give a missing consent for that one command. `--check` first runs the project's checks, as `verrun check` does, and stops with no model call and the task still unrefined when they fail (the next step is `verrun init --review-checks` for a report group that holds no test, otherwise `verrun check`); a record that `verrun check` left is trusted instead of a new run only when it passed and is of this exact source and setup; any change to the source or setup since then means one new run. `--no-check` skips that and is remembered for the task. Neither applies to a docs task or to a project without `[[quality.checks]]`. |
| `refine ID [--provider NAME] [--pipeline NAME]` | Check the request against the repository and write the canonical specification. `--pipeline` is your choice and replaces the refiner's recommendation; the risk rule applies to what you chose. |
| `show ID [--plan] [--verbose] [--json]` | The task's status and its specification, or with `--plan` the current plan. |
| `approve ID [--baseline]`, `approve ID --lessons` | Review a pending approval or scope extension. Use `--baseline` for a changed baseline or `--lessons` for the lesson diff after completion. Add `--verbose` for details. `y`, `yes` or `approve` typed at the terminal approves; Enter, `n` and anything else decline. |
| `run ID`, `resume ID` | Execute or continue the pipeline. `--provider NAME [--model NAME]` moves the remaining model stages to another signed-in provider, `--dry-run` only looks, `--non-interactive` stops at approval boundaries, `--retry-agent` asks for a fresh result. |
| `diff ID [--side-by-side] [--stat] [--json]` | The candidate's actual changes with files and line counts. Redirected, it prints exactly the patch. |
| `diff ID --open`, `diff ID --viewer NAME` | The same changes in your preferred diff viewer, or in the named one for this command. See [Reviewing a candidate](#reviewing-a-candidate). |
| `config`, `config diff-viewer NAME`, `config worktree on\|off`, `config lessons on\|off` | Show your personal settings, choose where you review a candidate, turn the IDE worktree on, or leave [repository lessons](#repository-lessons) out of new tasks. |
| `lessons` | Read [repository lessons](#repository-lessons) and list tasks with suggestions awaiting review. Exit 1 if the saved lessons cannot be read. |
| `commit ID [--message "first line"]` | Put the approved candidate on its own branch, `verrun/ID`, as one local commit. Nothing is merged or pushed. See [Committing an approved candidate](#committing-an-approved-candidate). |
| `worktree ID [--open] [--remove]` | Show or update the task's IDE worktree, open it in your editor, or remove it. See [Following a task in your IDE](#following-a-task-in-your-ide). |
| `resume ID --from-commit SHA` | Inspect a local proposal and start fresh checks under the task's approved scope and plan. |
| `report ID [--verbose] [--json]` | Progress, changes, model calls, build checks, approvals and history as one document. |
| `report ID --debug [--json]` | Read the saved checkpoint, recent stages, call count, last test counts, pending scope and open finding IDs. No lock, report file, build or model call. See [diagnosing a stop](DOGFOODING.md#diagnosing-a-stop). |
| `report --stats [--last N] [--json]` | Summarize local tasks, model calls, stops and deliveries. See [Task statistics](#task-statistics). |
| `report ID --compare-commit SHA [--json]` | Compare a local commit with the saved candidate. Exit 0 means the parent, files and modes match and the candidate has a saved GREEN run with passing tests. Exit 1 means a difference, missing test evidence or an inconclusive comparison. Review and final approval are shown separately. Even `CHANGES_REQUIRED` can accompany exit 0. |
| `reverify ID --from-commit SHA [--json]` | Create a new recorded verification attempt for a local commit. Exit 0 means VERIFIED, not APPROVED; exit 1 means parked. The original task and its approval are not overwritten. |
| `run-all --dry-run`, `run-all --isolated --priority P1` | Preview dependencies or [run tasks with offline build isolation](controller.md#offline-batch-checks). |
| `serve --stdio` | [Follow a task and request a hash-bound owner approval](controller.md) from an IDE. |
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

Plan rounds count a revision when a revised plan exists, even if its next review stops. Multiple reviewers
can use several calls for one round. In JSON, `tasks.plan_rounds` groups revised and first-pass plans by
the files first approved on the current baseline, before extensions. Budget starts refer to the recorded
grant. Saved calls can include earlier attempts. Extra slots cover all stages. The same `--last` limit applies.

## Approvals

Each screen says what you approve, why, what earlier approvals are kept, and what happens next:

| Approval | When | What it covers |
| --- | --- | --- |
| Scope | After refinement | The specification, the files that may change, each [existing test line that changes](#changing-existing-tests), risk, pipeline and review independence. For a change under `src/main` Verrun adds `CHANGELOG.md` to those files when the [classification](#which-files-are-code-tests-and-documentation) rules let a writer change it, so the entry is written, reviewed and approved with the code |
| Plan | After independent plan review. Not in `fast`, which has no plan stage | The exact reviewed plan and the notes of its reviewers |
| Final | After the build checks and final review | The exact verified candidate diff |
| New baseline | When the source, the specification or the Verrun rules changed after an approval | The current working tree as the new starting point. Lists what changed and resets the task’s earlier approvals. A still-valid refinement is kept |

The text you read is built from the same identity that is stored with the approval. `--verbose` prints that identity as well. In manual use, you approve each stage. Approving the final candidate does not apply it. Use `verrun commit ID` for a local commit on its own branch, or `verrun diff ID` and `git apply`, when you want the change.

You answer with `y`, `yes` or `approve`, in any letter case. Enter, `n` and anything else decline. The question is read from the terminal itself, never from a pipe or an agent, and keys pressed before the question appeared are discarded, so a `y` typed by habit during a long run approves nothing.

For a task with a reviewed plan, the final approval summary lists any declared files missing from the verified diff under **Planned but unchanged**. This includes the summary shown during `--auto`. A file allowed by the scope alone does not count. An unchanged file can be intentional, so this notice adds no extra approval. Inspect the diff against the original request, particularly changes that span modules. For example, a passing calculation test does not establish that the result was stored.

At final approval in either pipeline, including `--auto`, **Criteria** shows up to ten entries from the approved specification. Verrun counts any remaining entries. It reports when it cannot read the approved text or find any criteria. Compare the requirements with the diff and the checks that ran. A passing build does not tell you which test covers each requirement. When `SUMMARY.md` quotes the final review, it identifies the model as the author. After an automatic commit or patch delivery, `--auto` reminds you to compare each requirement with the diff.

A new test file explicitly promised by that plan is different. If it is missing, Verrun asks the test writer to supply it within the existing correction limit. A sibling test file cannot replace it.

In either pipeline, if a new test fails during GREEN and the developer questions the test, the test writer may change it on the route without RED. Review the first failure against the request. A later pass covers the revised tests. Final approval shows the earlier failure and the report explaining the change. With `--auto`, Verrun leaves this decision to you. Run `verrun approve ID` to review it without another build or model call. If the code needs a fix, decline and follow [the IDE workflow](#following-a-task-in-your-ide).

At the final approval, `c` or `commit` approves and makes the local commit described below in one answer. It is offered only when that commit can be made, and the reason is printed when it cannot. If the commit then fails, the approval stands.

### Changing existing tests

A test writer only adds lines to an existing test file, so a failing test can never be made to pass by editing it. In a Python test file an added line can still take a test away, so Verrun also refuses a proposal that defines a name a second time in the same class or module, or that assigns, imports or deletes the name of an existing test: Python would stop running the earlier test without a message. When a request changes behavior that a current test checks, the refinement lists the test lines that have to change: the exact old lines, the exact new lines and the requirement behind them. At most five places, each at most 40 lines.

- **You approve the lines.** The scope approval shows each change as a diff with its reason, whole, and so do a new baseline approval and `verrun show ID`. `--auto` never approves them by itself: at a terminal, with interactive use on, an automatic run asks you at the scope approval and stores your yes as yours; anywhere else it stops and names `verrun approve ID`. Such a task always gets a pipeline with a reviewed plan.
- **The engine applies the approved replacement.** Set `test_updates.phase` to `before_red` only in the selected RED test file, with the regression marker in a failure message string literal. Use `before_green` for replacements that should wait until after RED. Without a phase, Verrun looks for the marker in the selected file. No model gets write access to an existing test line, and before GREEN and at the final approval Verrun checks that every other existing line of the test files is still there.
- **The reviewers judge it.** They see the list and are asked whether each change follows from a requirement and still checks what stays. If one is wrong, the task stops for you: correct the specification and run `verrun status ID`. If the refinement is still valid, `verrun approve ID --baseline` keeps it and resets prior approvals. Otherwise follow `verrun refine ID` to refresh the scope before approval.

For example, suppose orders now earn three points per euro instead of two. The refiner can propose changing the one-euro expectation from 2 to 3 with `before_red` and the twenty-euro expectation from 40 to 60 with `before_green`. A single approval covers both exact changes. The negative control replays the original RED test text against the old code. GREEN runs both new expectations and the unchanged zero-value case. Any additional unapproved edit invalidates the proof.

Verrun cannot judge what an assertion is worth, so read the diff carefully. It makes sure that what you read is what is written. Files with Windows line breaks, lines with credential-shaped text and expected-output files that are not source files cannot be changed this way.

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

If an acceptance criterion needs optional evidence from outside this repository, put a line such as
`AC9 [external: PARTNER_COMPATIBILITY]` in the original request. Use a unique criterion and an uppercase
identifier distinct from every configured check. Refinement must keep the line in the acceptance section.
An external declaration cannot waive a required test or a failing build.

On a first final code review that reports only the declared gaps, after passing GREEN and an approved
security review, read `verrun report ID` and the diff. Only a terminal owner can run `verrun approve ID`
and type the exact confirmation. The local commit records the exception. The review stays UNVERIFIED.
Legacy free-text findings are readable but do not qualify for a new exception.

Verrun uses your Git identity and adds `Co-Authored-By: Verified Run <noreply@verrun.dev>` before the
task and candidate trailers. To turn off this credit for this repository, run
`git config verrun.coAuthor false`. The evidence trailers remain. GitHub associates the credit
with a profile only when that profile has the email address.

For `verrun commit ID`, approval with a commit and automatic deliveries, Git hooks stay off.
When `git config --type=bool commit.gpgSign` reports `true`, Verrun asks Git to sign with
your configured signer. Unlock your signing key in your agent first. If signing fails or times
out, the branch stays unchanged and the approval is saved. Unlock the key and retry
`verrun commit ID`. Verrun never retries an unsuccessful signature unsigned. GitHub verifies
signatures separately from co-author credit.

Private feature batches take the Git preferences from the source repository at preparation time.
Integration fast-forwards over the original commits and preserves each signature and trailer.

After the commit the task's IDE worktree is removed, with the same check as `verrun worktree ID --remove`: it stays, and its files are named, when it holds anything Verrun did not write. A worktree that could not be removed never undoes the commit.

### Follow a task in the terminal

At stage changes, a live terminal shows the task, its position on the current route and the remaining steps.
For example, a Fast task with a RED check might show

```text
[F001] Keep order totals
Now    5/8 · Implementation
Next   GREEN check → Final review → Final approval
Usage  Task calls 2/8 started · 41s active
```

The first fraction is a step number. Corrections can return to an earlier step. The second counts model calls
started for this task against its current limit, including interrupted calls. Reusing a result spends no call.
There is no denominator when no limit applies. Token counts appear by provider when reported. Active time
uses the task clock. A separate `suggest` call and your account balance are outside these task totals.
The block makes no extra model or network requests. Pipes, CI and JSON output keep their regular format.

When a process exits before it can save the result of a model call, Verrun still counts that start.
Before another call, confirm at an interactive terminal that you want to continue. This leaves the
existing call limit in place. A failure while preparing the model's workspace spends no call.
Parallel reviewers can finish their own calls while another review in the same batch is still running.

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

For GREEN without RED, a new test file in scope or test writer additions in existing files require
at least one new logical test method in the reports compared with the baseline. This applies to features,
improvements, bugs, security tasks and behavior-changing refactors. Approved `test_updates` alone do not
require a new method. Repeating an old method in another report or adding a parameter to it does not count.

With `report_identity = "classname_path"`, each new file matching the project's
`classification.test_patterns` must appear in the reports, including on replay. For example,
a result for `src/cart.spec.ts` cannot cover an omitted `src/fee.spec.ts`. A helper file that
does not match a test name pattern needs no result of its own. If the adapter uses
only test directories without name patterns, every new test source in those directories
needs a result. For `binary_name`, each new direct Rust target in `tests/NAME.rs`
needs a result from its own binary. These checks apply after RED and during preserve
as well. When a GREEN-only change requires a new method in existing files, these
two readers count methods only from the files in scope. Saved counts alone cannot
replace that evidence on replay.

For Go, a new file declaring a top-level test must have a new result for its
package and function. The standard whole-module RED command may report marked
failures in several approved files. The selected file must fail too. For TRX,
Verrun matches conventional attributed tests in top-level, concrete C# classes
or records by qualified class name. Conditional, partial, nested and generic
types cannot be reliably attributed by this check. A new helper file by itself
does not establish test coverage. For Python, new companion modules with standard
discovery names also need evidence after RED or during preserve.

With the default JUnit identity, a class name alone cannot generally
prove which file ran. Use path identity only when the runner reports those exact paths.

The `jvm_class` selector checks the class name and reported module. Python reports with exact source
origins also let Verrun check each direct new test definition in a reported class. For top-level classes
directly extending `unittest.TestCase`, Verrun checks new methods even if the entire class or file is
missing from the report. An approved replacement inside one such test body requires that existing
method to run. Other report formats may identify only a package or binary. If GREEN stops with
`MISSING_EVIDENCE`, check discovery and the required reports. These checks cannot prove every test
ran or that its assertions cover the requested behavior. Independent review still applies.

### Checking each new test class

For new Maven and Gradle projects, `init` proposes `selector_kind = "jvm_class"` under
`[quality.red]`. It also looks for unit test classes under `src/test/java` and `src/test/kotlin`
whose files end in `Test.java`, `Tests.java`, `Test.kt` or `Tests.kt`. A proposed rule names
the exact module and unit report group. Review each rule before accepting the proposal.

The scan reads at most 64 test sources across the project. It omits a rule if it cannot
check every matching file for that root and suffix, or if the package, class, filename
or test annotations do not follow a clear convention. Abstract fixtures are excluded.
Check other layouts and integration test discovery manually. Existing configurations
keep their settings. To opt in, set the selector above and add the rules for your project.

If test files follow a package and class naming convention, add a rule like this to
`.verrun/verrun.toml`. Here the existing check is named `MAVEN` and its `reports` table
has a group named `integration`. Use the exact names from your own check.

```toml
[[quality.test_classes]]
root = "src/test/java"
suffixes = ["Test.java", "Checks.java"]
check = "MAVEN"
report = "integration"
```

For the GREEN-only tasks above and for features with RED verification, each matching new test file
in scope must contribute a new logical method in that group during the full build. For example,
`src/test/java/example/RateChecks.java` needs a method reported under `example.RateChecks`
or one of its nested classes. A method already in any baseline group does not count.
If the build overlooks that class, GREEN names the missing file and group. Fix the discovery
settings or the file layout. Running only the missing test separately cannot replace GREEN.
Verrun checks the saved evidence again when resuming the same candidate.

Use repository-relative source roots. For a module with reports under `orders/target/`, set
`module = "orders"` and, for example, `root = "orders/src/test/kotlin"` and
`suffixes = ["IT.kt"]`. Omit `module` for reports at the repository root. Use separate
tables for distinct roots or report groups. Every matching rule applies. Suffixes are literal
file endings. Keep helpers and abstract classes outside them. This convention assumes the
path under the root gives the fully qualified class name. It cannot establish that every
method ran.

For GREEN-only tasks above, Verrun also checks unit test files that have no matching rule.
Both explicit and inferred checks apply to new files and to existing Java or Kotlin files where
the test writer adds test annotations. The inferred convention applies under `src/test/java` and
`src/test/kotlin` to files ending in `Test.java`, `Tests.java`, `Test.kt` or `Tests.kt`.
Verrun looks for a concrete class named after the file and a `@Test`, `@RepeatedTest` or
`@ParameterizedTest` annotation. It uses the declared package. Names starting with `IT`,
abstract bases and files without these markers keep the general discovery check.

This check uses the default JUnit identity with a `legacy` or `jvm_class` selector.
The `[quality.red]` report pattern must be fixed apart from an optional `{module}`.
Each required full-build group with that exact pattern for the module must confirm a
new method in the class. A missing group stops the task with `CONFIGURATION_REQUIRED`.
Register other layouts explicitly. GREEN rebuilds an older count-only checkpoint when
it needs class evidence. Final approval requires that evidence to be present.

### Checking new JUnit methods on GREEN-only tasks

For the Java and Kotlin classes above, GREEN compares the approved source with the test
writer's text before approved `test_updates`. Each identifiable new method needs a new
logical report identity in every required default JUnit group for that class and module.
If a tag filter runs only one of two new methods, a passing build with zero skips can still
stop with `MISSING_EVIDENCE`. Check the named method, module, group and discovery filters.
A different class, another group, duplicate reports or more invocations cannot supply it.

The conventional forms are `@Test void name(...)` and `@Test fun name(...)`, including
qualified annotations and explicit `@Nested` classes reported as `Outer$Child`. Simple
Kotlin backtick names containing words and spaces match the literal name with or without
empty parentheses. For standard `surefire-reports/` and `failsafe-reports/` paths Verrun
also expects method names for `@ParameterizedTest`, `@RepeatedTest` and `@DisplayName`.
For an `internal fun` in module `orders-api`, Verrun also recognises a reported name
such as `download$orders_api`. The suffix must match the module folder with hyphens
replaced by underscores. Surefire and Failsafe may include a single simple parameter
type such as `(Path)`. The class, module and report group must still match.

Other paths can carry only invocation labels or display names for those tests, so they
retain class and inventory checks. This exception does not excuse a missing ordinary method.

This is a source convention, not a compiler. Only the file's matching concrete class and
its recognised nested classes are scanned. Overloads share one logical name. Other classes
in the file, generated or dynamic tests, custom annotations, complex syntax and renamed
methods may have only the earlier discovery checks. A report that substitutes arbitrary
display names for identifiers can cause a mismatch or a name collision. Use stable method
names in XML. Evidence cannot prove individual arguments, overloads or assertion coverage.

The checkpoint stores versioned method hashes in `baseline-inventory/class-methods.json`.
Resume and final approval check the required names again. Class-only evidence cannot
satisfy them. Installing this change alters the guarded policy. Open tasks need a fresh
baseline approval and verification under that policy. Leave old evidence intact.

If explicit rules map two new files to the same module and fully qualified class,
Verrun names both paths before accepting the proposed scope or asking you to expand it.
Set the correct `module` on each rule for separate modules. Different report groups alone
cannot distinguish the files. For inferred classes, Verrun checks for collisions once
it has the test source. GREEN still verifies the methods in the full build.

### RED across modules

Use a pipeline with a reviewed plan for one failing unit class in a module such as
`payments` and integration tests in other modules such as `app`. Select the unit class
by its full name in `red_suite`. RED and negative RED still run that selector. Every test
file must carry the task marker in an assertion message. Each integration class must
also contribute a new method in the full build, even in a file that already had tests.

List each module in `quality.modules`. Set `selector_kind = "jvm_class"`, use the default
JUnit identity and include `{module}` in both the RED command and its report path.
The command also needs `{suite}`, `{class}` or `{test_file}` to select the test.
For example, with `{module}/target/surefire-reports/TEST-*.xml`, the full build needs
one mandatory group for `payments/target/surefire-reports/TEST-*.xml`. List the
integration pattern, for example `app/target/failsafe-reports/TEST-*.xml`, in
`quality.integration_reports` and give it a separate mandatory group. Only one
matching unconditional group per module is supported for each role.

Use a conventional path such as `app/src/test/java/example/RefundIT.java` with
package `example` and class `RefundIT`. The workspace and test classification must
allow it. An ambiguous selector or multiple independent RED selectors require a narrower task. A passing count, a new parameter of an old
method or a method reported in another group cannot supply the missing evidence.

A reviewed JVM plan can also change existing unit tests across modules when one
class demonstrates the failure in RED. In this case every other test file must
already exist and receive only the exact `before_green` replacements you approved.
The controller applies those replacements. The test writer cannot add a test there.
Keep the same classes and test methods and configure one mandatory unit report
group for each module. GREEN must confirm the RED tests in their original group
and a passing case for each other class in its own group, also on resume.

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

An approval binds the source in scope, the specification, project policies and instructions,
gate and scope configuration (including `[classification]`), and the code that enforces
them. Verrun follows local imports from the modules listed in `rules.GUARDED`. This includes test
discovery evidence, migration checks, baseline caching, state resets and the Python test report writer.
An engine upgrade that changes these checks requires fresh approval for open tasks.
New approvals record the engine version and fingerprints of the security rules, evidence
checks and prompts in the receipt. An edit to an engine prompt alone leaves approvals valid.
At a terminal, `verrun --version` shows a short policy hash for the engine's enforcement
code and default instructions. Use `verrun --version-details` for the same information in a pipe.
A task also binds its own project configuration and documents.

When only these rules changed, `run`, `resume` and `approve` leave an open task with a ready specification as it
was saved, at a terminal and with `--auto`, and ask for `verrun approve ID --baseline`. No earlier approval counts
under the new rules. Your yes starts the task again from its specification. No and Ctrl-C change nothing, so the
task still goes on where it was if you return to the earlier rules. If the new rules exclude part of the approved
files, that command sends the task back to `refine` without asking. A changed source or specification ends the
approvals at the next of these commands.

Each model prompt is assembled from plain text templates in the running engine's `src/verrun/prompts/`.
The project defines where tests and production code live in `[classification]` and how to identify a
RED assertion in `[quality.red]`. Changes confined to presentation, stage sequencing, timeouts or model
selection leave approvals valid. After you approve an unchanged task again, `status` counts reused
agent deliverables as avoided model calls.

For GREEN-only changes to Python tests, Verrun saves hashed test identities with the checkpoint and
checks discovery again on replay. A legacy checkpoint without the required proof needs a fresh build.
If a new JVM integration test has no matching report group, configure the integration reports in
`[[quality.checks]]` or map the class in `[[quality.test_classes]]`.

Before the first model call of a task, `verrun new` and `verrun refine` print one line `Note: N source files differ from the last commit (first: NAME). ...` when tracked source files hold changes that are not committed: the task builds on them and `verrun commit` asks about them. Nothing stops because of it.

The check before the first call runs by default when standard input and standard output are both a terminal, the project configures checks, and the task is not a documentation task. Verrun then prints `[CHECK] Checking the project before the first model call. --no-check skips it.` and runs the checks once; `--no-check` skips the check and is remembered for the task. A passed record of `verrun check` for this exact source and setup is trusted, so no check runs. In a pipe, a script or CI, nothing is checked unless you ask with `--check`, which works everywhere. A failed check stops before any model is called.

When that check fails, Verrun also says what the configured commands lack, found without running a build: a program that is not on `PATH`, a script that `[workspace]` does not select or that is not executable, a JDK a check or `[quality.red]` names (with `require_all_java_versions = false` only the one `[quality.red]` names), a module folder without source files, and a migration master file that is not listed. Each line says what is missing, which command needs it, where Verrun looked and what to do.

## Starting in a repository: init

On an interactive terminal, yellow marks questions, magenta identifies file paths, and bold cyan marks commands to run. Command examples from project files stay plain. Green marks success and red marks failure. Set `NO_COLOR` to keep the labels and layout without colour.

Use `verrun init --verbose` to see the file lists and where command examples came from. Before init saves build checks at a terminal, it sums up what you would approve: every command, the files each copy gets, and what counts as source, tests and documents. Answer `v` to read the whole proposed `.verrun/verrun.toml` and be asked again. With `--verbose`, with `--accept-proposal`, in CI and without a terminal, init prints the whole file at once.

In a terminal, the lines above `Save these build checks?` say what each answer does, and the question names what Enter does. There Enter means not now: the checks are not saved, and the repository gets a reading-only setup. At `Continue to setup now?`, Enter goes on to setup where the build checks are saved and a consent is missing. Without build checks, or with your consents saved already, Enter ends init. While a consent is missing, init ends with exit code 1 after a no, so that a chained command such as `verrun init && verrun check` waits. Warp shows such a block in red, though nothing failed.

Use the same three steps in a new Git repository or an existing checkout. Run the commands from the project root.

1. **Run `verrun init`.** Choose a starter if the repository is empty. Review the proposed commands, paths and reports before accepting the shared settings. Continue to setup to select providers and save your personal consents. If you defer setup, run `verrun setup` before asking for a model call.
2. **Run `verrun check`.** If you continued into setup from interactive `init` and accepted the check there, skip this step. After a standalone `setup`, run the check separately. It runs the configured build and tests in a temporary copy. It makes no model call. Review project commands before running them because the copy uses your account's permissions.
3. **Run `verrun suggest` or `verrun new`.** Start from a Git commit. In a terminal, pick a numbered suggestion and answer `y` to start it with `--auto`, or press Enter at the selection prompt to finish without registering anything. For a request you already know, try `verrun new "Add a line counter beside the word counter" --auto`. The command shows its call limit and asks for permission to run project checks.

### Starting from an empty repository

Create a directory, run `git init` there and start `verrun init` in a terminal. The starter menu also appears if Git only knows about `README.md`, `AGENTS.md`, `LICENSE`, `LICENSE.md`, `.gitignore` and files under `.verrun/`. Each of the eight built-in choices includes a small example and passing tests.

| Starter | What you need for the first check |
| --- | --- |
| Python with unittest | Python 3.11+ with its standard library. Verrun supplies the JUnit XML runner. |
| Maven with Java 21 | `mvn` on PATH and JDK 21. Maven resolves the test dependencies. |
| Python with pytest | Python 3.11+ with pytest 7 or later available to `python3 -m pytest`. Activate the intended environment first. |
| Gradle with Java 17 | An installed `gradle` on PATH and JDK 17. The starter supplies the build scripts and uses the installed command. |
| Go with go test | Go 1.22 or later. The starter uses the standard library and produces native JSON events. |
| Spring Boot service with Maven and Java 21 | Maven and JDK 21. The first check downloads Spring Boot 4.1.1 if it is not in your local Maven repository. |
| Spring Boot service with Maven and Kotlin | The same as the Java service. Maven also downloads the Kotlin version that Spring Boot manages, 2.3.21. |
| TypeScript with Yarn and Vitest | Node.js and Yarn Classic 1.22.22. The check installs the declared dependencies in the copy before running Vitest. |

Before you answer, init lists every file it would write, the checks it would propose and where the dependencies are named. When `README.md` or `AGENTS.md` names a technology, init points to the starter that fits best, or to two that fit equally well. Skip stays the default.

The two Spring Boot starters build the same service, in Java or in Kotlin, and ask the same questions. They ask for the first thing the service manages, for example `Order` or `Delivery note`, and build one small service around it: a `POST` and a `GET`, a domain type with one rule, a service and a repository. The integration tests go from HTTP to the table and back. They use H2 in a test profile, while the service itself uses PostgreSQL. H2 does not prove PostgreSQL's locking, concurrency or own SQL.

If you choose the HTTP example, the generated service looks up a price and tests the call against a local WireMock server. The Kotlin starter uses [httpkt](https://github.com/httpkt/httpkt) for the request and typed JSON response. Its tests cover encoded references, unusable replies, server errors and a timeout while reading a slow response. The Java starter uses Spring's RestClient. Declining the example adds no HTTP client dependency.

The last question is whether its tests should also use a real PostgreSQL. A yes adds `*PostgresIT`, which starts a PostgreSQL container with Testcontainers, and binds Maven Failsafe so that it gets its own report. `mvn test` still runs without Docker. The full check, `mvn verify`, needs Docker running and downloads the image the first time. Without Docker the check fails with `ENVIRONMENT_FAILURE` and nothing is skipped. A task run with `--isolated` has no access to Docker, so run tasks in such a project without it. A no adds no dependency for it.

Press Enter to skip the starter. If `AGENTS.md` is missing, init asks what agents should know about the project. Review the files it displays and answer `y` to create them. Declining stops before settings are written. Existing documents are kept. A conflicting or ignored source, test or build file stops creation. Init checks again before writing and removes files it created if a conflict appears during the write. Creating the starter runs no build, downloads nothing and calls no model.

You can check a starter before its first commit. This diagnostic run saves no readiness record or reusable baseline inventory. Inspect `git status` and the generated files, including `.verrun/verrun.toml`. Choose **add untracked** to stage only intended files. Leave out personal settings and environment files such as `.env.azure`. Check the staged names before making the initial commit.

```sh
git add --interactive
git diff --cached --name-only
# Stop if the list includes any private files or unexpected changes
git commit -m "Start the project"
```

The Yarn starter pins direct dependencies and uses `yarn install --pure-lockfile` so the first check can run without a lockfile. For reproducible installs, run `yarn install` in the checkout and commit `yarn.lock`. Run `verrun init --review-checks` and review the switch to `--frozen-lockfile` and the addition of `yarn.lock` to the install inputs. Commit the updated settings and run `verrun check` again.

### Starting in an existing codebase

Init lists languages, build files, CI, source and tests. It distinguishes commands found in files from suggestions and runs neither during discovery. It considers tracked files and new files Git would add, skipping build output, caches, Verrun state and likely secrets. The overview considers up to 5,000 candidate paths, prioritising root files and build descriptors. Check proposals use the full path inventory to identify tested modules, including those beyond the overview. Its text budget is 16 KiB per README or agent document, 8 KiB per other file and 48 KiB total.

If several build configurations match, select the one you want by number. A project can use both unittest and pytest, for example. Even `--accept-proposal` needs an explicit choice when several match. When init asks at a terminal, it names and leaves out a configuration that cannot verify the repository, such as Python tests beside a Maven build, and proposes the remaining one directly if only one is left. Init preserves an existing build configuration. If you leave a proposal for later or none matches, init writes a reading-only setup, also called **Context only** (`build_verification = "unsupported"`), for reading and drafting. After a not now, run `verrun init` again when you want to save the checks. When none matched, first add the missing build prerequisite (such as a lockfile or `.config/nextest.toml`, or pass `VERRUN_TECHNOLOGIES=dist:entry` for a trusted external plugin). Both ways init upgrades that file in place. If someone creates, changes or deletes `.verrun/verrun.toml` while init waits for your answer, init leaves it as it is now, saves nothing and ends with exit code 1. Run `verrun init` again to start from what is there. You can also configure [the build checks](#the-build-checks-are-configuration) manually.

For Maven and Gradle projects, `init` checks for literal paths in Java and Kotlin tests. For example, `Path.of("..", "openapi.yaml")` in a top-level module can add the tracked root contract to the proposed workspace. This allows the build to read it. For computed paths or other filenames, check `[workspace].files` yourself. Existing projects can compare settings with `verrun init --review-checks`.

In a Maven or Gradle application, Python helper tests under `scripts/`, `tools/` or `tooling/` alone cannot verify the application. Check that the proposed modules and report paths cover the backend. If the Maven Failsafe property `skipITs` is true, interactive `verrun init` offers to include `-DskipITs=false` in the full check. Agree only if you want integration tests to run, including any containers or external services they use. Enter declines. Neither `--accept-proposal` nor a check review can introduce this override. A literal skip in the plugin configuration needs a POM change.

For a large checkout, compare `[workspace]` with the files your build reads, including shared libraries, build logic and fixtures. Check the test report groups for every module you expect to run. Verify those settings with `verrun check`, then narrow the first request to one area.

```sh
verrun suggest --path src
```

Or start a refactoring task directly with a specific behavior to preserve.

```sh
verrun new refactor "Extract the invoice parser and preserve all accepted input formats" --auto
```

Once HEAD exists, a passing check can record readiness for this source and setup. With a known runtime and complete test evidence it can also supply the unchanged baseline inventory for a later GREEN. Reuse requires the same source, policy, runtime and required checks. The candidate still has to pass its own checks.

### Documentation and setup

When `README.md` or `AGENTS.md` is missing or empty, you can write it yourself or request one model call to draft both missing documents. Init shows the provider, model, files to send and subscription use before asking for that call. In a repository with no source or test file yet, init first asks up to five short questions that the files cannot answer: what the project should solve and for whom, how it will be used, its language and build tool, its database or external services, and what a coding agent must always or never do. Press Enter to skip one. A question is left out when its document already exists or a build file answers it. The answers go into that one call, marked as the owner's statements, and are saved nowhere; one that looks like a credential is left out. Review the drafts before saving. A document written in the meantime is kept. An unsaved draft can be reused while the repository is unchanged. Ctrl-C during the call stops the provider. A later call needs a fresh yes.

You can continue to setup with documents outstanding: answer `y` at `Continue to setup now?`, or use `verrun setup` later. Init checks that Git ignores `.verrun/verrun.local.toml` before creating it with both consents off. Existing personal settings are preserved.

At the provider picker, enter names or numbers in priority order. Enter, `all` or `*` keeps all available providers. A first `y` or `yes` shows help and leaves all three attempts available. Setup asks separately for missing permissions. A new file or changed roles need a final confirmation. For unchanged roles in your own settings, the last missing permission is saved at once.

### Without a terminal

You can prepare an existing project and register a task without a terminal.

```sh
verrun init --accept-proposal
verrun check
verrun new "What you want"
verrun status
```

The first command accepts a single matching configuration. With several matches, run `verrun init` in a terminal to choose. No starter or model draft is offered without a terminal. Run the check only if the project has configured checks and you trust its build commands.

Provider consent flags cover model use only. Unattended candidate checks require enforced OS isolation. Only `run-all --isolated` enables the offline backend. A standalone `new --auto` stops before registration without an interactive terminal, with `--non-interactive`, or with `interactive = false`. To continue a registered task in a terminal, run `verrun resume F001 --auto` with the ID printed by `new`. Automatic success requires a verified local task commit with the exact baseline parent, paths, modes and contents.

### Reviewing an existing configuration

`verrun init --review-checks` compares the current proposal with accepted checks in `.verrun/verrun.toml`. It matches checks and preparation steps by name within `[[quality.checks]]` and `[[quality.prepare]]`. It compares `modules`, `build_directories`, `build_paths`, `runtime_programs` and `cache_env` in `[quality]`, plus `[quality.red]`, `[workspace]` and `[classification]`. Tracked files deleted from the working tree are ignored even before `git rm`. This command runs no project code and calls no model.

### Checking the PostgreSQL version

To require an exact PostgreSQL version, add `postgresql_version` to an always-run
JUnit check that owns an integration report. Keep the runner under the owner's
control, outside the files the candidate can edit. For example, with a trusted
`verify-database` executable on the build PATH, add this to the project's checks
and include the report pattern in `quality.integration_reports`.

```toml
[[quality.checks]]
name = "DATABASE"
argv = ["verify-database"]
reports = { migration = "target/db-tests/TEST-*.xml" }
postgresql_version = "14.12"
```

The example uses a single project. With a complete module graph, place the report
under the module that owns the migration or a module that depends on it. For example,
for a migration in `data`, use `data/target/db-tests/TEST-*.xml` in both the runner's
report group and the integration configuration. A project-root report does not
identify the module. The runner and its tests must still check the actual database changes.

Use a disposable database. The runner should query `SHOW server_version_num`
on the connection used for the migration, verify the expected changes ran
and check the resulting schema and rollback. For Liquibase, distinguish
`EXECUTED` from `MARK_RAN`. Generate a fresh JUnit report. On success, write
exactly one line to stdout using the observed number. For 14.12 the line is
`VERRUN_POSTGRESQL_SERVER_VERSION_NUM=140012`. Never echo a configured value
or pass through untrusted test output as the assertion.

Verrun checks the runner's assertion, exit status and reports. It has no database
credentials and cannot authenticate the server independently of that runner.
An optional Java runtime, conditional check or dependent check cannot be used
for this assertion.

For Maven projects with a literal `postgresql.target.version` in an approved
POM, Verrun also checks new Liquibase changes in that module or its listed
reactor modules. It flags conflicting direct database preconditions and
`MERGE INTO` before [PostgreSQL 15](https://www.postgresql.org/docs/15/release-15.html).
These static checks do not infer the running database from a driver version
or validate arbitrary SQL. Keep the live check enabled.

### Database migrations and integration evidence

Before a test or implementation writer starts, Verrun checks the current scope for registered migrations. A Liquibase master must already exist in the approved baseline. Each required integration report must have an active JUnit check. A `CONFIGURATION_REQUIRED` stop names the file and the setting to review. Update the project configuration and review the new baseline before resuming. A successful setup check grants no permission to run SQL.

In each module under `src/main/resources/db/`, Verrun also flags unregistered Flyway versioned scripts under `migration/` and characteristic Liquibase names such as `changelog/master.xml` and `changelog/001-orders.xml`. It checks the XML root of existing and proposed changelogs and looks for static `sqlFile` references in approved XML. A new file with an unconventional name may only be identifiable when GREEN inspects its contents. The same registration rules apply to generated changes. A generator cannot supply a migration on behalf of a writer. Always register custom locations explicitly.

The workflow also stops unregistered `.sql` files under `src/main/resources/db/changelog/migrations/`
even when no XML references them. Elsewhere under the same module's `db/changelog/`,
this applies when the approved baseline contains a Liquibase XML changelog or a YAML
or JSON file with a literal first key of `databaseChangeLog`. Verrun also checks
changed files there for that key and SQL scripts for a Liquibase formatted SQL header.
Only XML changelogs can be verified. A recognized, unregistered YAML or JSON changelog
stops the task even if its includes are correct. Keep ordinary queries outside those
migration folders. The check applies to the planned scope, writer changes and generated changes.

For new Maven and Gradle projects, `init` can propose a Liquibase location for a literal
`spring.liquibase.change-log=classpath:db/changelog/master.xml` setting. It checks up to
eight modules containing changelog XML, in path order. Each needs one readable
`application.properties`, `application.yml` or `application.yaml` in `src/main/resources`
and a matching Liquibase XML root directly in that module's `db/changelog` directory.
The reader accepts flat properties and simple two-space YAML mappings. Review profiles,
imports, computed paths and other layouts manually. This check does not run Spring.
Confirm the active master, the target database and integration reports before accepting
the proposal. Unit reports are never promoted to integration evidence by discovery.

Register each independently deployed migration history in `.verrun/verrun.toml`. Add migration folders and extensions to the production file classification when writers need to edit them.

```toml
[quality]
integration_reports = ["target/failsafe-reports/TEST-*.xml"]

[[quality.migrations]]
tool = "flyway"
locations = ["src/main/resources/db/migration"]

[[quality.migrations]]
tool = "liquibase"
locations = ["src/main/resources/db/changelog"]
master = "src/main/resources/db/changelog/master.xml"
```

Use one Flyway registration for locations that share a version history. Verrun discovers standard `V1__name.sql` files in those locations and requires new versions to follow the approved history. For Liquibase, add a new XML changelog with a changeSet and make it reachable from the master through static includes. XML changelogs can reference UTF-8 SQL through `sqlFile`. XML include paths can be relative to the changelog when explicitly marked. Historical files are immutable, and the master can only extend its existing entries. Ambiguous metadata and SQL requiring dynamic interpretation are refused. Custom Flyway naming, repeatable migrations, custom Liquibase executors, and non-XML changelog formats are outside the supported layouts.

Register the JUnit report patterns in the checks that run the integration tests. Verrun also uses the report requirements it discovers for Maven Failsafe and Gradle `integrationTest`. Integration-sensitive changes need a fresh run with at least one test and zero skips, failures, and errors in each required report group. A destructive change such as `DROP TABLE` or `TRUNCATE` requires the deep route and a separate terminal approval of the exact migration diff before GREEN. The task stops for the owner with `MISSING_EVIDENCE` when reports are absent or invalid, `CONFIGURATION_REQUIRED` when a required group lacks a configured JUnit check, and `ENVIRONMENT_FAILURE` when the build reports that Docker or Testcontainers is unavailable.

For nested Gradle modules, review the discovered tasks with `verrun init --review-checks`.
A declared `contractTest` task in `services/orders` adds test roots under
`services/orders/src/contractTest/java` and `services/orders/src/contractTest/kotlin`.
Its report proves tests in that module. It does not by itself establish integration coverage.

In a Maven reactor, include a Surefire group for each discovered module with unit test
sources, even when the modules are all at the same level. Integration reports must
cover each module with a migration, directly or through a dependent module when
the graph is complete. A unit group cannot double as an integration group.

If a combined Maven or Gradle check fails before any test or report, Verrun can
offer a correction for a production compilation error. This requires a passing
baseline and complete diagnostics pointing to changed, approved Java or Kotlin files.
Gradle must identify one matching `compileJava` or `compileKotlin` task. Partial
reports or unclear diagnostics cannot trigger this correction. The existing call
limits apply and the corrected candidate must pass a fresh full check.

A combined JUnit check can report `UNIT_TEST_FAILURE` when only the RED unit group fails and every failure matches a test accepted in RED. The same check must cover all required reports, with passing integration tests, no errors and no skips. This routes the failure to the usual correction and model-call limits. The failed run earns no reusable GREEN evidence. The next candidate must pass the full build, integration checks and negative RED control before review.

A failing integration test can also trigger a correction (`INTEGRATION_TEST_FAILURE`) when every required
group ran. An existing unit regression can trigger `UNIT_TEST_FAILURE` even if the build stops before
integration tests start. In that case every approved RED test must have run and passed. In both cases
the original build must pass and the failed tests must be known from that build or belong to the task.
Ambiguous failures, skipped tests and unavailable services still stop the task. Every repair must pass a
fresh full check within the existing limits.

If the build succeeds but the required test evidence is missing, the task history shows the successful build
and the failed evidence check separately. The successful command alone cannot verify the change.

- **Multiple matching proposals:** If several technologies match, `init --review-checks` selects your accepted configuration automatically only when exactly one proposal's check and preparation entries match. When matches remain ambiguous, it asks in a terminal (Enter or `n` skips without writing) and returns `choices` in `--json` without modifying the file.
- **Switching JS package managers (Yarn, npm, pnpm):** When a single built-in install step (`YARN-INSTALL`, `NPM-INSTALL`, `PNPM-INSTALL`) is replaced by another after updating the lockfile and any `"packageManager"` field, `init --review-checks` proposes migrating that step in place alongside `build_paths`, `cache_env`, `runtime_programs` and `workspace.files`. Custom checks, custom preparation steps and comments are preserved.
- **External plugins:** If the accepted checks came from a trusted external package, pass the same `VERRUN_TECHNOLOGIES=distribution:entry` variable in the shell when running `init --review-checks`.

The display uses `-` for your value and `+` for the proposed value. It keeps custom checks and shows additions or complex changes for manual editing. Answer `y` in a terminal to apply the proposed replacements. Verrun validates the complete candidate configuration against `.verrun/verrun.local.toml` in a temporary copy before touching `.verrun/verrun.toml`, checks for concurrent edits, and restores the original if a post-write check fails. The command lists open tasks that need `verrun approve ID --baseline`. It grants no approvals. Without a terminal, on a refusal (`n` or Enter) or with `--json`, the file stays unchanged.

## Personal settings

### One provider for every role

From the target repository, run `verrun setup --provider claude` in a terminal. Use `codex` or
`gemini` to select a different provider. Setup checks the CLI's sign-in and shows the proposed role and
model assignments before saving them. It keeps the model for roles already on that provider, and uses
the provider's configured default for roles that move. For a single model across all roles, set each
`[roles.NAME]` model in `.verrun/verrun.local.toml` to the same supported model ID.

From Codex Remote on a phone, ask Codex to run setup in an interactive terminal in the target
repository and show the proposal. Confirm the choices and the write there. Then ask Codex to run
`verrun new "Describe the change" --auto` in the same repository or to resume an existing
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

Init asks for reports only from modules that have tests. Run `verrun init --review-checks` to see where an older accepted configuration asks for more.

A project can also name the files one of its own commands writes, such as a lock file written by its package manager command or source written by its formatter. Each is a `[[quality.derived]]` entry with a `name`, an `argv` and the `paths` it writes. Whenever the candidate is built for GREEN, every entry runs in the candidate's folder, in the order written, before the whitespace checks and the first check, and what it changed or created below its paths becomes part of the candidate. The hash, diff and local commit cover the derived files. The final approval, `verrun show` and the report group them by entry. No model and no person types these files, and no writer may name one in a scope, a plan or an edit. A command may write only below its paths and in build folders; a file left anywhere else, a removed file, a file that is not UTF-8 text and a credential-shaped added line stop the task. A command that ends with another exit code than 0 is a failed GREEN check under its name. Derived files are stored as text, so a file mode or executable bit is not carried. RED runs none of them.

| Setting | Meaning |
| --- | --- |
| `[[quality.derived]]` | In `[quality]`, optional, one entry per command with exactly `name`, `argv` and `paths`. The name is unique among the derived entries and the checks, and `argv` follows the rules of a check's `argv`. `paths` is a non-empty list of folders ending in `/` or of single files, each inside `[workspace]`, none in a `build_directories` folder, none equal to or inside a documentation file or folder of `[classification]`, none holding a repository script used as `argv[0]` by a build command, and no two overlapping. A settings file that breaks one of these is refused when it is read, with a message that names the entry and the setting. |
| `argv` | A program and its arguments as a list. Never a shell line. A program with a `/` is a script of the repository, named from its root: `scripts/test.sh`, or `./gradlew` for a script in the root itself. It is started as written, in the copy the check runs in, and is never looked for on PATH. |
| `reports` | Where the command leaves test results, one entry per group. Every group must have run at least one test, with none failed, in error or skipped. A `testsuite` root and a `testsuites` root are both read. A check may leave `reports` out: then its exit code decides, 0 passes, and nothing is counted. |
| `report_format` | Choose `junit` (default, including nested XML suites), `go_json` or `trx` independently for RED and each check. |
| Report group names | Each check and group pair needs a unique evidence path, ignoring case. For example, `UNIT` with group `JVM-core` and `UNIT-JVM` with group `core` both produce `UNIT-JVM-core`. Rename one group. Verrun also checks for conflicts with baseline diagnostics, digests and reserved evidence folders. |
| `report_stdout` | Atomically save stdout to the single declared report path inside a build output location. Use an exact path, without shell redirection. |
| `java` | The JDK the command runs on. Doctor looks for every JDK a check names; `[quality.jdk_homes]` in `verrun.local.toml` says where one is when it is not found. |
| `uses = ["maven"]` | The command runs Maven: its version is recorded and it gets empty user settings, so local repository credentials are not read. |
| `output` | Texts the command must print. Its exit code alone is then not enough. |
| `needs` | An earlier check whose build output this one uses. It starts when that check passed, and the checks after it build a copy of the candidate meanwhile. One level only. |
| `when = "production"` | Only for a task that changes production code. |
| `[[quality.prepare]]` | Run a named command once per fresh working copy before checks such as RED and GREEN. Use `inputs` for files it reads and `outputs` for build output such as `node_modules/`. Each declared input must exist. A step with outputs may write only there and create missing parent folders. Check the proposed outputs before updating an existing installation. |
| `build_directories` | Folder names for build output at any depth, such as `target` or `__pycache__`. Verrun omits these from fresh copies and stops before a model call if a source file lies inside one. `verrun doctor` names the file. |
| `build_paths` | Individual files or folders relative to the repository root. End a folder name with `/`. Prefix a single root file with `./`, for example `./.pnp.cjs`. Checks may leave files only in declared build locations. Old reports are removed before each command. Links in a report path stop the task. |
| `runtime_programs` | Additional programs on PATH that the build needs, such as `node` for a command started by Yarn. |
| `cache_env` | An environment variable for a private dependency cache, or a table that maps each variable to its own cache folder. |
| `{module}`, `{suite}`, `{class}`, `{test_file}` | In `[quality.red]`, the test file's top folder, the test selector, the file name without its extension and the full repository-relative file path. |
| `selector_kind` | The selector must identify exactly one approved test file. Use `file_path` for an exact path, `python_module` for a module or `jvm_class` for a class. The default `legacy` matches a dotted suite name to the file name. |
| `{engine_unittest_junit}` | As one whole argument of any command: the path of the engine's unittest runner, a single standard-library file that runs `unittest` tests with the project's own Python and writes JUnit XML. No test at all ends with exit code 5. With `--discover DIR`, `--jobs N` runs each test file in a process of its own, N at a time (`0`: one per processor): the report names the same tests, a test file can no longer lean on what another left behind, and a suite of many slow files finishes sooner. |
| `suite`, `assertion`, `example` | In `[quality.red]`, optional: one line each that tells the models how this project's test report names a suite, what counts as an assertion, and what an assertion with the marker looks like (`{marker}` stands for it). |

On the RED route the command must exit with code 1 unless `exit_code` specifies another value. An existing test file normally needs at least one passing test alongside the expected failure. A new file can contain only failing tests. When the selected file contains just one test and the only edit is an exact change approved by its owner before RED, Verrun can check that test against the original source in a fresh copy. The same test must pass with the old expectation, fail on the marked assertion with the new expectation, and pass after the fix. The full build and negative RED replay still apply. This additional check supports Python unittest and JUnit assertions in Java and Kotlin. At least one assertion must fail. Every failure must come from the selected tests and carry the task's marker. Errors and skips stop the run. Use `failure_types` to narrow which types count, and `output` to require specific text in the command's output.

Each failing test must pass in GREEN under the same reported identity. Use compatible module, suite, class and test names across both runs. A missing or skipped test stops the task with a `RED-IN-GREEN` check that names it. The writer gets no correction attempt for missing evidence.

On the `preserve` route the task keeps the existing behavior. Any new characterization tests have to pass against the original code as well as the changed code. The candidate still runs GREEN and must retain the original test inventory.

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

The shared file defines the project's checks, workspace and file classification. Include all the files the build needs in `[workspace]`, since each check runs in a copy of those files. Providers, roles, pipelines, `[budget]` and `[verrun]` inherit defaults from the installed engine. Settings are merged table by table. For example, setting just `model` in `[roles.developer]` keeps the other defaults. Personal overrides in `.verrun/verrun.local.toml` apply last.

A workspace prefix never includes a file or directory whose name starts with `.env` (case-insensitive). Verrun leaves these paths out of task snapshots, including the copies used by models and builds. An existing tracked file stays in Git history and in a full IDE checkout. A local edit to that file stays local. Use test fixtures for configuration that your build needs.

A project can supply role instructions under `.verrun/agents/`, as well as `.verrun/PROJECT.md`, `.verrun/WORKFLOW.md` and policy documents under `.verrun/policies/`. Each overrides the default at the corresponding path. `tester.md` instructs the test writer, `plan-tester.md` the tester who reviews the plan and `documentation.md` the documentation writer. A project whose own `tester.md` also held rules for plan review must move them to its own `plan-tester.md`; until then the plan reviewer gets the engine's. A role with `instructions` set in the project's `verrun.toml` keeps that document. An approval records which documents came from the project and which from the engine. Adding, changing or removing a document in use requires fresh approval. Init can write a complete build configuration when you accept a proposal. If it wrote reading and drafting settings only, add the missing checks, workspace and classification before starting tasks.

Verrun's own repository is such a project too. For developing Verrun with Verrun, its `.verrun/` holds the settings, and [Developing Verrun with Verrun](DOGFOODING.md) says how an installed release runs a task there without the code under change ever being the code that runs it.

A task cannot add, change or skip a check. `[quality]` is part of the policy hash, so a changed check asks every open task for a new baseline. Ordinary checks run the project's code with your own permissions. Only isolated batch checks use an OS sandbox.

`verrun setup` asks which signed-in providers you use and writes `verrun.local.toml` (gitignored) after showing it to you. A file init created and you have not changed counts as not set up yet: setup asks as the first time and keeps its lines. With fewer than three providers it moves the other roles to one you have, on that provider's `default_model` and with the effort written out (the role's own, or medium for a role whose old provider named none), and switches the affected pipelines to separate review sessions, which it says plainly and every scope approval repeats. It never regenerates an existing file: a consent, or a diff viewer chosen there or with `verrun config`, sets that one line and keeps every other line and comment. The new file is checked before it replaces the old one in a single step, with its permissions kept, and a file that changed meanwhile or is a symlink is left alone. You can also edit the file by hand: executable paths, models per role, JDK homes.

### Consents

Two consents in `verrun.local.toml` let model calls start in this checkout:

```toml
[verrun]
subscription_confirmed = true   # your subscriptions may be used, with paid overages and extra API spending off
claude_authorized = true        # Verrun may use your Claude subscription, until you revoke it
```

In a reading-only project, `verrun setup` in a terminal selects one drafting model and asks only for missing permissions. If you give none, you can choose a saved permission to take back. Enter keeps it, and a plain `y` cannot revoke it. You review the changes before saving.

With build checks configured, run `verrun setup` in a terminal. It asks only for permissions missing from the roles you chose. A Claude role needs both permissions. Enter never grants or revokes either. Both default to false and only the personal file can grant them. A shared `verrun.toml` that tries to grant them is refused.

If you pressed Enter by mistake and then answered `y` for Claude, choose `back` at the unfinished setup question. Your provider choices and your Claude answer stay in place. Answer `y` to the subscription question only if you agree. A new file or changed roles require a final confirmation. For unchanged roles in your own settings, the last missing permission is saved as soon as you grant it.

Choose `stop` to leave the file unchanged or `save` to keep an unfinished setup with the named calls blocked. Run `verrun setup` again to finish. To revoke a saved permission, run setup without `--provider` and choose the permission by name when offered. A plain `y` cannot revoke it.

`--subscription-only` and `--authorize-claude` still give a missing consent for one command, and save nothing. So does your yes to the question that names Claude at the terminal, and `--provider claude` typed on a command. A provider remembered for a task from an earlier `--provider` is not a consent: once revoked, Claude is not called until you consent again.

A consent is not an approval. The scope, the plan and the final candidate are still approved by you, or by `--auto` on the command you typed, and nothing is merged, pushed or released for you.

### Sign-in and consent

A sign-in and a consent are different things. The sign-in is the provider's: the official CLI (`codex`, `claude`, `agy`) keeps it, with its own tokens, and every terminal, shell and later Verrun process on the machine uses it for as long as the provider keeps it valid. The consent is yours, saved for this project. Verrun needs both before a model call starts, and never takes one for the other.

`verrun setup` asks each CLI that one of your roles uses for its sign-in status, with the CLI's own status or catalog command and no model call. For one that is not signed in, or is signed in a mode Verrun refuses (an API key, a gateway, an unknown plan), it asks `Sign in to Codex using your browser? [y/N]` and on `y` starts the official sign-in, `codex login` or `claude auth login --claudeai`, then asks the CLI again. `agy` has no sign-in command: setup tells you to run `agy` and sign in with Google OAuth. Declining leaves that provider signed out, and Ctrl-C ends setup with nothing saved. No other command starts a sign-in, `--auto` included. API keys and alternative endpoints in your shell stay out of a sign-in: the sign-in command gets the same short list of variables a model call gets (home, path, locale, terminal), plus the desktop session a browser needs on Linux (`DISPLAY`, `WAYLAND_DISPLAY`, `XDG_RUNTIME_DIR`, `DBUS_SESSION_BUS_ADDRESS`, `BROWSER`, `COLORTERM`). Setup reports a sign-in that failed or could not start, and calls one successful only when the CLI's status says so afterwards. It ends with one `Next`, from what it actually saved: `verrun setup` while a consent or sign-in is missing, `verrun doctor --auth` when a status was unclear, `agy` and then `verrun setup` when Gemini is signed out, and the Quick Start command when everything is in place.

Plain `verrun doctor` checks tools and configuration without asking provider CLIs about sign-ins. For checks such as `python3 -B -m pytest`, it checks whether the selected interpreter can find the module in isolation. Activate the project’s virtual environment first. Use `verrun doctor --auth` to check each assigned provider's sign-in, required tools and JDKs, and your saved consents. It makes no model call. If setup is incomplete, the command explains what is missing and exits with code 1.

For projects with configured checks, the `Checks` line shows whether the last run passed on this source and setup. It can recommend `verrun check` without changing the doctor's verdict. Use `--json` for `ready` and `problems`. A source file inside a build folder is reported in `source_problem` and makes `ready` false. The commands `status`, `list`, `show` and `diff` ask no CLI about sign-ins.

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

Verrun saves the checkpoint and stays on subscription usage. With cross-provider review, the remaining
writers and reviewers must keep separate providers. Status shows when to check again if the provider
reported a reset. Once the limit has lifted, resume with the configured roles using `verrun resume F001`.

With session-based review, status can suggest another provider. It checks quota reports from all tasks
and suggestions in the checkout. For example, if Claude is available:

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

For everyday use, leave `--pipeline` out. Verrun uses the recommendation and selects a pipeline with a plan when risk or changes to existing test lines require it. An explicit choice overrides the recommendation. If you forced Fast and the task needs a plan, follow the `refine` command in `status` to recheck the saved answer with the planned pipeline. The scope approval shows the pipeline and every model call it plans. The security review follows the task's risk, which that approval binds, so there is no security pipeline to choose.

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

With `independence = "provider"`, Verrun also checks earlier contributions when you change role settings.
For example, if one provider wrote the implementation, that provider cannot review it after a restart.
The same check applies to saved answers and correction rounds. A conflict stops before the affected call.
Restore a compatible provider assignment and run `verrun resume ID` to keep your progress.

Provider scope and availability are verified with their official CLI capabilities where exposed. API keys, alternate gateways and paid fallback are excluded. Model names and provider billing choices never fall back silently. [Cost policy](../src/verrun/defaults/policies/cost.md)

## Measuring Verrun versions

`report ID --json` has a `benchmark` object, and `report ID` has a matching "Measurements" section. They show:

- **Code:** the task's base commit, the policy hash its approvals bind, and the engine, a digest of the controller code recorded with each model call. Calls made before the engine was recorded have none.
- **Time:** active time, summed model time, the current approval wait and the total time spent at extra-call questions. Time between terminal sessions, including the wait for scope, plan and final approvals, is not measured.
- **Model calls:** actual calls per stage and role, failed attempts included. Reused results and build checks are listed separately and never count as calls. Corrections are counted on their own.
- **Before the first call:** how often a run stopped because no verified local commit was possible, by what the check found (`benchmark.delivery_stops`: blocked or unknown), and whether the refinement reused a recorded suggestion or why not (`benchmark.suggest_reuse`). A task that recorded neither has `null` and no line. These are not counted as interventions in `report --stats`.
- **Tokens:** usage grouped by provider (`benchmark.tokens`) and by role (`benchmark.tokens_by_role`). Both views cover the same calls. Thinking is shown as part of the output, never added to it. Input, cache reads and cache writes are kept apart. Cache reads count per call, not as unique tokens. Each row shows how many calls reported usage.
- **Files:** the unique files of the final candidate diff, by production, tests, documentation and other.

Verrun also writes `.verrun/local/ID/SUMMARY.md` on final approval. It lists the actual changes, saved verification and an excerpt from the approved review when available. A later `verrun commit ID` updates the receipt with the local branch and commit. This uses existing evidence and makes no model call. A replacement proposal archives the previous receipt. A new verification attempt has no receipt until its own approval. If the file cannot be written, the approval and any commit still stand.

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
| `test_patterns` | Optional file name patterns for tests that live beside production code, such as `*.test.ts` |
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

### OpenAPI contracts

Set contract authority in the project's shared `.verrun/verrun.toml`. Each entry names one UTF-8 YAML or JSON contract in `[workspace]`. An editable contract must already exist.

```toml
[contracts.openapi]
"api/public.yaml" = "authoritative_editable"
"api/vendor.json" = "read_only_input"
"api/generated.yaml" = "derived"
"api/service.yaml" = "code_authoritative"
```

- `authoritative_editable` makes that exact file eligible for implementation scope outside test folders. The owner still approves the scope. Writers edit with unique, nonempty exact text anchors. Each anchor and its replacement together may use up to 2,048 UTF-8 bytes. The surrounding bytes, including line endings, are preserved. Existing edit limits and diff checks apply.
- `read_only_input` makes an imported contract available as context.
- `derived` marks a generator's output. A project can update it through a matching, approved `[[quality.derived]]` rule.
- `code_authoritative` marks a contract that follows implementation code. Writers change the code. An existing derived rule can regenerate the contract during GREEN.

Selected files named `openapi` or `swagger` with a `.yaml`, `.yml` or `.json` extension are discovered as read-only inputs unless the owner declares their authority or an existing derived rule owns them. Declare contracts with other names explicitly. Refinement shows bounded outlines when available. Model snapshots put a content-hashed outline or an unavailability notice at the contract path and use placeholders for local reference inputs. Short operation ID anchors may be available in the outline. Reviews receive bounded contract deltas. Builds and local candidate exports use the complete files. Verrun accepts contract changes through the anchor-edit workflow.

GREEN checks the shape of changed OpenAPI 3.0 and 3.1 contracts and validates local references in affected contracts. Validation covers core document, path, operation, response and component shapes. Projects can configure additional linting or compatibility checks through their usual quality commands. Verrun interprets every parsed `$ref` key as a reference, including in examples. Local targets must be selected YAML or JSON files in the snapshot. Referenced fragments are read-only for writers. Relative references can go up to sibling directories inside the workspace. Fragments use JSON Pointer, including escaped keys and array indices. Cyclic references are allowed. Remote, absolute, linked and escaping target paths are refused. URI fragments based on named anchors and JSON Schema features that alter reference resolution, such as `$id` and `$dynamicRef`, are unsupported.

The standard-library parser accepts JSON and a YAML subset with block mappings and sequences, nested flow collections, plain strings, single quotes, JSON-compatible double quotes, comments and block strings used as descriptive text. Strings required for structural validation and references must use plain or quoted scalars. YAML aliases, tags, merge keys, directives, multiple documents, multiline plain or quoted scalars and advanced numeric scalars are unsupported. Duplicate keys and unsupported contract syntax fail validation. Plain YAML mapping keys are read as strings. Quote versions such as `"1.0"` to keep them as strings.

Verrun accepts up to 1,024 entries in `[contracts.openapi]`. More entries make the settings invalid before a task can start. With valid settings, Verrun may also discover contracts by filename.

Reference traversal covers up to 1,024 contracts and 256 MiB across their reference graphs. A shared file counts once per graph. Each graph allows 32 documents, 8 MiB in total, 2 MiB per input, 200,000 values and 64 levels of nesting.

If traversal exceeds a limit, tasks that change no YAML or JSON file can continue. This applies in both pipelines at every risk level, in a terminal and with `--auto`. Model snapshots, including those for `suggest`, replace potential YAML and JSON reference inputs with placeholders naming the limit. A scope containing a YAML or JSON file stops at refinement. If a derived command changes one, the task stops at the candidate check.

When Verrun rejects a contract or reference, it also looks for `$ref` in the available text and follows the files it names. These inputs receive placeholders and stay closed to writers. Even a comment can count in a rejected contract. If a reference has no clear filename, as with a YAML alias or an absolute path, the same restrictions apply as when traversal exceeds a limit. The message identifies the file and line. Use a direct relative path to disambiguate the reference.

In both pipelines, refinement selects up to eight contracts and reports how many remain. With more than eight, it favours rare matches for request words in the path or text and proximity to files the request names. When traversal hits a limit or a reference is unclear, selection uses only paths and proximity. An outline can be unavailable if parsing fails or the snapshot runs out of room. Each outline is capped at 4 KiB. Writers retain the regular limit of fewer than 400,000 characters per proposed file.

### Frontend tests in a Maven module

In a Maven reactor such as [Startlån](https://github.com/verrun-dev/startlaan), run `verrun init` once. For an existing configuration, use `verrun init --review-checks` at a terminal and inspect the diff before accepting it. Run `verrun setup` to check Node.js and npm, then `verrun check` for the actual test counts. The same `clean verify` command runs the backend and frontend. You do not need to start a web server.

The built-in proposal recognises a module with a package manifest and npm lockfile, literal `exec-maven-plugin` bindings for `npm ci` and `npm run build` under `target/ui`, and a build script. A build alone grants no frontend edits. A declared Vitest run with test files and the JUnit output `../vitest-reports/TEST-frontend.xml` adds a required report named after the module, for example `frontend-vitest`. A missing or empty report stops verification even if the JVM tests pass. Other plugin configurations may need manual report settings.

When Maven explicitly stages the source tree and package files, init can also propose individual existing frontend files under `[classification].production_sources`. Review the paths before accepting. This list does not add a global source extension, make UI tests editable or change the JVM RED selector. Review the settings again to include additional files. Team policy and task scope still apply.

### How built-in proposals recognise a project

#### Python project layouts

Run `verrun init` from the repository root with the environment you normally use for pytest. You can keep an existing layout.

| Application | Example test |
| --- | --- |
| `calc.py` | `test_calc.py` or `calc_test.py` |
| `calc.py` | `tests/test_calc.py` |
| `calc/__init__.py` | `tests/test_calc.py` |
| `src/calc.py` | `tests/test_calc.py` |

When tests live at the root, GREEN runs pytest from the root and RED targets a single file. Review the files proposed by `verrun init`. Run `verrun check` to confirm the expected tests ran. Custom collection settings, ambiguous imports or more than 40 test and conftest files can require manual setup. When displaying Markdown in a terminal, `verrun show` preserves Python filenames such as `__init__.py`.

**Python unittest.** The unittest proposal expects one top-level test folder and a separate source folder. Init looks for `test_*.py` and signs of unittest use, such as a `TestCase` subclass. For unittest it also counts `test.py` and names such as `testCalc.py` or `test2.py` directly in a top-level `test/` or `tests/`, where the character after `test` is an uppercase ASCII letter or a digit. A name like `testing.py` does not trigger a proposal on its own. The unittest runner still discovers `test*.py` when it runs the folder. Importing `unittest.mock` alone does not select unittest. The pytest proposal also recognises `*_test.py` and looks for pytest configuration, imports or top-level test functions. It checks visible configuration files in [pytest's order](https://docs.pytest.org/en/stable/reference/customize.html), starting with `pytest.toml` (`[pytest]`, chosen even when empty), `pytest.ini`, `pyproject.toml` (native `[tool.pytest]` values or `[tool.pytest.ini_options]`), `tox.ini` and `setup.cfg`. It keeps the first applicable configuration's `pythonpath`. The native TOML settings require pytest 9 or later. Choose one format in `pyproject.toml` to avoid mixing native and INI settings. It runs `python3 -B -m pytest` with the project's plugins and requests xunit2 XML. RED selects the exact test file. GREEN runs the test folder or collects from the project root when there are root tests. Both proposals write reports under `build/`.

If the test folder is `tests/` or `test/` and matching filenames also occur under `src/`, init examines up to 20 such source files separately from its sample of tests. It lists each exception in the proposal evidence. Check those paths before accepting. The check reads Python syntax without running project code. It recognises a narrow set of ordinary definitions such as functions and data classes. More than 20 candidates, a nested test folder, incomplete source, signs of tests or uncertain definitions prevent this exception. The pytest proposal also declines the exception when its selected settings specify custom collection patterns, `testpaths` or `addopts`. For projects that generate tests or use custom collectors, verify the test commands and directories manually. Across all technologies, a check review with changed test directories or filename patterns also checks the accepted classification. If the new rules would turn an existing test into production code, review the setup by hand.

**Maven.** Init reads the root `pom.xml` and looks for Java or Kotlin tests under `src/test`. It supports a single module and literal reactor paths, including nested modules such as `services/api` with their own POMs. GREEN runs `mvn -B -ntp clean verify`. RED selects the test class and, where relevant, its module. For a project with Kotlin sources both commands also carry `-Dkotlin.compiler.daemon=false`: the Kotlin compiler daemon stays alive after Maven exits, and Verrun stops a check that leaves a background process behind. Verrun reads Surefire XML under `target/surefire-reports/` for modules with tests.

For a multi-module Maven build, `-am` applies the same class filter to required modules.
If Surefire explicitly sets `failIfNoTests` to `true`, `verrun init` can include one
fully qualified unit test class for each such dependency covered by the full build.
Only the selected test suite can supply the RED assertion or its passing control.
For an older standard filter, run `verrun init --review-checks` and review the proposed
change before saving it. A custom command or an ambiguous test class needs manual
review. When Verrun can trace a no-tests error to a required module, it stops before
asking the test writer for another attempt.

When the POM declares Failsafe's `integration-test` and `verify` goals and the layout is clear, init proposes a separate JUnit XML group under `target/failsafe-reports/`. RED continues to use Surefire. Maven and Gradle build descriptors have a separate 128 KiB limit for verification discovery. The model context limit for a document stays at 16 KiB.

The **VERRUN · Repository verification** section in `verrun check` shows the detected coverage. Each required group needs fresh reports with at least one test and zero failures, errors or skips to reach `VERIFIED`. An exit-only check can pass with test coverage still `UNVERIFIED`. `verrun init --review-checks` shows the expected coverage without running the build. Ambiguous bindings or unreadable descriptors require manual setup. If the POM's `skipITs` property is true, explicitly approve `-DskipITs=false` in the Maven verification command or change the POM. A literal `skipITs` in Failsafe configuration must be addressed in the POM.

**Gradle.** An existing Java or Kotlin build needs an executable `gradlew` and its wrapper JAR and properties under `gradle/wrapper/`, all visible to Git. Only the unchanged Gradle starter scripts in a clean wrapper-free layout qualify for the installed `gradle` command. For a wrapper project, GREEN runs `./gradlew --no-daemon --console=plain clean build`. RED selects the class with `--tests` in the relevant project's test task. The reports live in `build/test-results/test/`.

If Verrun detects `integrationTest`, configure the task and its separate `build/test-results/integrationTest/TEST-*.xml` report group explicitly. A declared Testcontainers dependency is shown as a build signal. Its tests still need passing reports from the task or plugin that runs them.

Init understands literal project includes, including nested paths such as `:services:api`, and a single numeric toolchain declaration such as `jvmToolchain(17)` or `JavaLanguageVersion.of(17)`. It pins the JDK only for a single detected version of 17 or higher. Otherwise Gradle starts with the shell's JDK. Check compatibility with your wrapper version. Nested projects, computed includes, composite builds, Android, Kotlin Multiplatform and a root with its own source beside subprojects can require manual settings. The separate `GRADLE_USER_HOME` keeps personal init scripts and credentials out of the build. The first check may need to download Gradle and dependencies. Add external project files such as `config/checkstyle/` to `[workspace]` if the build reads them.

**Yarn and Vitest.** Existing TypeScript and JavaScript projects need a root `package.json` that declares Vitest, a Git-visible `yarn.lock`, source in a folder and at least one `*.test.*` or `*.spec.*` file. Keep `reports/` and `node_modules/` free of tracked files. The proposal preserves a tracked Yarn release under `.yarn/releases/`. For Berry Zero-Installs, Git-visible zip archives in `.yarn/cache/` are copied as protected inputs. Plug’n’Play files such as `.pnp.cjs` are root build outputs. It selects `yarn install --immutable` for Berry and `yarn install --frozen-lockfile` for Classic. Only the generated starter can omit the lockfile. With a file path selector and no configured modules, the scope can include both colocated tests in `src/` and integration tests in `tests/`. RED passes only the selected file to Vitest and writes `reports/red.xml`. GREEN runs the suite and writes `reports/junit.xml`. An npm lockfile alone does not select Yarn.

For all Berry projects, Verrun keeps the global cache in `.verrun/local/cache/consumers/yarn-global/` so Vitest can use the packages installed during preparation. In an existing project, run `verrun init --review-checks`, review `YARN_GLOBAL_FOLDER` in `cache_env`, install outputs, tracked patches and plugins, then run `verrun check`. If you have custom cache settings, keep them when applying the change.

**Missing lockfile.** If init reports a Vitest project without a lockfile, use
the project's own package manager to generate one. Review and commit it, then
run `verrun init` again. Context-only settings can be upgraded in place.
For a project with accepted checks, use `verrun init --review-checks` instead.

**npm and pnpm.** For one package with Vitest and a committed lockfile, init proposes
`npm ci` or `pnpm install --frozen-lockfile`. Both run the installed local Vitest
entry point in the build copy. Select explicitly if several package managers match.
To migrate between Yarn, npm and pnpm, replace the lockfile (and update or remove
any `"packageManager"` field in `package.json`), then run `verrun init --review-checks`.
Deleted tracked lockfiles are detected even before `git rm`. Custom checks, custom
prepare steps and comments are preserved, and the complete configuration is validated
before writing.

**Go, C# and Rust.** See [native test evidence](evidence-formats.md) for a single
Go module, a .NET project with the TRX logger or a Rust package with separate
nextest integration targets. For Go, put the failing RED assertion in a top-level
`TestX` function. A failing subtest can also mark its parent as failed without a
source line, leaving too little evidence to attribute the failure.

### Adding a technology

Add one Python module to the installed engine's `src/verrun/technologies/` package. Give it a unique integer `ORDER` and a `recognise(root, names, read, project, tracked)` function. A match proposes settings, evidence and commands. A module can also provide a starter with its own menu order. No registration list needs editing. The engine validates each proposal and controls execution and verification. Install only reviewed modules. See the [one-file plugin contract and tests](TECHNOLOGIES.md).

## Where things are

| Path | Content | In Git |
| --- | --- | --- |
| `.verrun/verrun.toml`, `README.md`, `policies/`, `agents/`, `PROJECT.md`, `WORKFLOW.md` | The project's shared configuration, rules and role instructions. Each document replaces the engine's default of the same name | yes |
| `.verrun/verrun.local.toml` | Your personal settings | no |
| `.verrun/lessons.toml` | Shared project lessons, selected by role and file path | yes |
| `.verrun/local/tasks/ID/SPEC.md` | The one canonical specification of a task | no |
| `.verrun/local/ID/` | State, agent reports, build evidence, `candidate.diff`, `SUMMARY.md`, `REPORT.md` | no |
| `.verrun/local/cache/consumers/` | Dependencies a check downloads, kept between tasks when `cache_env` names the variable. Safe to delete | no |
| `.verrun/local/cache/baseline/` | Reusable baseline test inventories and evidence. Safe to delete | no |
| `../<repository>-verrun/ID/` | The task's IDE worktree, when you turned it on. Outside the repository | no |

The engine itself is not in your repository. In the Verrun installation, `src/verrun/prompts/` holds the prompt wording, `src/verrun/defaults/` the default settings and the generic project documents used where a project says nothing of its own, and `src/verrun/unittest_junit.py` the unittest runner.

### Scanner findings

Run `verrun findings import report.sarif` on a local SARIF 2.1.0 report, then
`verrun findings list` or `verrun findings show ID`. Commands print JSON. The
importer accepts a single repository-relative physical location per result.
Tool, automation ID, rule, path, line and column identify an observation.
Unsupported paths or malformed input reject the entire import. Messages,
attachments and proposed fixes are discarded. Reports are limited to 8 MiB and
10,000 results. The local inventory holds at most 10,000 distinct findings.

`verrun findings plan ID` previews a task. `verrun findings fix ID` registers
that task for the normal approval and verification workflow. After the linked
task has a verified, reviewed and approved delivery touching the finding's path
and an engine commit, its status is `PATCH_VERIFIED`.

For a trusted follow-up scan of this repository, use
`verrun findings import rescan.sarif --confirm-rescan`. `RESCAN_CONFIRMED`
requires a successful scanner invocation, the exact verified commit in the
scan's version control provenance, and an explicit matching absent result.
Omission from a report provides no confirmation. A later positive finding
reopens a confirmed result.
