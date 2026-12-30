# Connecting an IDE to Verrun

Start `verrun serve --stdio` in a configured checkout. Use one JSON-RPC 2.0
request per line, with an integer or string ID. The process writes one JSON
reply per request to stdout and exits at EOF. Keep requests within 65,536
characters, including the newline. Use a separate process to run a task.
No HTTP listener, authentication token or repository script is required.

## Monitor without approval access

Start `verrun serve --stdio --read-only` for a local monitoring client. This selects a separate
protocol. Only the following methods are available. Each result includes `schema_version: 1`.
Clients should check the version, ignore new optional fields and treat all returned strings as data.

```json
{"jsonrpc":"2.0","id":1,"method":"list","params":{}}
{"jsonrpc":"2.0","id":2,"method":"status","params":{"task":"F001"}}
{"jsonrpc":"2.0","id":3,"method":"events","params":{"task":"F001","cursor":0}}
{"jsonrpc":"2.0","id":4,"method":"report","params":{"task":"F001"}}
{"jsonrpc":"2.0","id":5,"method":"operator_status","params":{"task":"F001"}}
```

- `list` returns `tasks` with id, saved stage, kind and priority.
- `status` checks the current source and returns id, stage, stop_code, a needs_approval boolean
  and the total number of model calls as model_calls. When the baseline has drifted,
  `baseline_changes` gives an action (`approve_baseline`, `refine` or `inspect`). Only the first
  indicates that the saved scope can be kept. A successful comparison includes source_changed,
  specification_changed, policy_changed, scope_rejected and affected_files. The count covers
  distinct files the refinement used, including additions and removals. It is null when there is
  no saved refinement. An unreadable comparison returns only the inspect action.
  At a call limit or a request for extra calls, the optional `next_round` object shows
  the stage, reason, purpose, calls used, calls reserved, calls needed, extra calls, limit,
  minimum total and recommended action. A null count is unknown. A reservation can cover
  part of a round. Use `minimum_total` directly and never add `reserved` to it.
  A recommendation grants no permission to start a call or increase the limit.
- `operator_status` returns a fixed, closed-vocabulary snapshot shared with the `operator_status`
  object in `verrun status <ID> --json`: `schema_version` (`1`), `id`, `stage`, `activity`,
  `reason_code`, `responsible` (`engine`, `owner`, `operator`, `none` or `unknown`),
  `baseline_action` (`approve_baseline`, `refine`, `inspect` or `null`), and `model_calls`
  (non-negative integer, or `null` when unknown). If a registered task's saved state is
  unreadable, `operator_status` returns `stage: "unknown"`, `activity: "unknown"`,
  `reason_code: "unavailable"`, `responsible: "unknown"`, `baseline_action: null`, and
  `model_calls: null` without writing or creating files. No commands, project names, file paths,
  raw notes, model identities or candidate hashes are included; the client pairs its own local
  project label with `id`.
- `events` uses the cursor below and returns only from, to and at for each transition.
- `report` reads saved gate records without creating REPORT.md. It returns task, stage and gates
  with gate, passed, at and any recorded tests, failures, errors and skipped counts.
  These are historical attempts. A passing gate alone does not establish current approval.

No method accepts a decision. Unknown methods return -32601. Invalid requests and unreadable task
data return generic errors. No titles, commands, event notes, patches or approval details are included.
This local protocol does not authenticate remote clients. Keep the process private to the checkout.

### Closed-vocabulary operator status across two checkouts

| Situation | Before (`status` alone) | With `operator_status` (CLI & read-only RPC) |
| --- | --- | --- |
| Active run (with in-flight unfinished call record) | Read-only `status` omitted `timing`, so a live `IMPLEMENTATION` looked identical to a killed run. | `activity: "working"`, `reason_code: "active_run"`, `responsible: "engine"`. |
| Interrupted model call with unknown outcome (M6) | Read-only `status` showed `stop_code: "paused"` without `next_round`; CLI required matching English prose or missed non-interrupted `SIGKILL` stages. | `reason_code: "unknown_outcome"`, `responsible: "owner"` (until confirmed at an interactive terminal). |
| Baseline drift (`approve_baseline`, `refine`, `inspect`) | `needs_approval` was `false` on `refine`/`inspect`, and `COMPLETED`/`CANCELLED` tasks kept old drift codes. | `reason_code: "baseline_changed"` with `baseline_action` in `approve_baseline` (`owner`), `refine` (`operator`) or `inspect` (`operator`); finished tasks report `completed`/`cancelled` (`none`). |

Two separate checkouts (`alpha` and `beta`) can each hold `F001`. A local monitor pairs its own
project label with `id` and maps closed-list codes to fixed ASCII labels within 38 columns:

```text
alpha   F001  running              3c
beta    F001  refine baseline      0c
```

```json
{"jsonrpc":"2.0","id":5,"result":{"schema_version":1,"id":"F001","stage":"IMPLEMENTATION","activity":"working","reason_code":"active_run","responsible":"engine","baseline_action":null,"model_calls":3}}
{"jsonrpc":"2.0","id":5,"result":{"schema_version":1,"id":"F001","stage":"BACKLOG","activity":"idle","reason_code":"baseline_changed","responsible":"operator","baseline_action":"refine","model_calls":0}}
```

The same two tasks after an interruption (an unclarified interrupted model call in `alpha`, and a
model call limit in `beta`):

```text
alpha   F001  confirm resume       4c
beta    F001  owner call limit     8c
```

```json
{"jsonrpc":"2.0","id":6,"result":{"schema_version":1,"id":"F001","stage":"PAUSED","activity":"paused","reason_code":"unknown_outcome","responsible":"owner","baseline_action":null,"model_calls":4}}
{"jsonrpc":"2.0","id":6,"result":{"schema_version":1,"id":"F001","stage":"PAUSED","activity":"paused","reason_code":"call_limit","responsible":"owner","baseline_action":null,"model_calls":8}}
```

Responsibilities and terminal confirmation semantics:

- `responsible: "engine"` (`active_run`): A live worker owns the task. Wait and start nothing.
- `responsible: "owner"`: A person must decide. For `unknown_outcome`, the interrupted call counts
  as used and only a person at an interactive terminal running `verrun resume <ID>` in that
  checkout can confirm continuing under the existing budget (`--auto`, pipes and controller RPCs
  cannot). For `approval`, `scope_extension`, `baseline_changed` with `approve_baseline`,
  `extra_calls` and `call_limit`, the owner reviews the scope/plan/diff or enters a new call limit.
  Missing or `false` `needs_approval` grants no permission.
- `responsible: "operator"`: Stopped for reassessment (`baseline_changed` with `refine` or
  `inspect`, `refinement_incomplete`, `replayed_answer`, `quota`, `correction_limit`, `plan_limit`,
  `attention`, `blocked`, `failed`) or idle at a clean checkpoint (`ready`, `paused`). Inspect
  status, events or evidence without starting unapproved model calls.
- `responsible: "none"` (`completed`, `cancelled`): Terminal state; earlier stop text is inactive.
- `responsible: "unknown"` (`unavailable`, `model_calls: null`): State could not be read; inspect
  the checkout and never assume `0` calls.
- Pressing `Enter` at any real terminal choice (`[y/N]` for approvals, extra calls, interruption
  confirmation or setup save, or empty input at a call-limit prompt) always declines or pauses:
  zero model calls start, saved consents and limits stay unchanged, and no retry is consumed.

For a dashboard that only needs saved records, start with `list`, then poll `events`
from the last cursor and request `report` for recorded checks. These three methods do
not construct a task workflow. Use `operator_status` or `status` when the current
source, remaining work or permission to proceed needs assessment. A saved stage
alone cannot establish that a task is ready.

## Follow a task

Replace `F001` with the ID from `verrun list`.

```json
{"jsonrpc":"2.0","id":1,"method":"status","params":{"task":"F001"}}
{"jsonrpc":"2.0","id":2,"method":"events","params":{"task":"F001","cursor":0}}
{"jsonrpc":"2.0","id":3,"method":"diff","params":{"task":"F001"}}
{"jsonrpc":"2.0","id":4,"method":"approval","params":{"task":"F001"}}
```

- `status` returns the current workflow state and next action.
- `events` returns up to 100 recorded events, the current stage and the next
  cursor. Poll with that cursor while the task runs. After a reset, restart
  at zero if Verrun reports an invalid cursor.
- `diff` returns the proposed text and the candidate hash. Render it as
  untrusted plain text. The working checkout stays untouched.
- `approval` previews an outstanding baseline, plan or final decision. Show
  the summary, binding and, for a baseline, planned calls to the owner.
  A missing or stale decision produces an error. Refresh the status.

## Record an approval

After the owner selects Approve, copy the exact `kind` and `digest` from
the preview into a request like the following.

```json
{"jsonrpc":"2.0","id":5,"method":"approve","params":{"task":"F001","kind":"baseline","digest":"<digest from preview>","decision":"approve"}}
```

The server locks the task, reads it again and recomputes the digest. An
outdated preview or replay cannot grant a new call budget. The stdio server
asks for confirmation on the controlling terminal. A pipe alone cannot
approve a task. A trusted Python host can instead instantiate
`verrun.controller.Controller(root, make_flow, inspect, confirm)` and use
`call(method, params)`. Its `confirm(kind, binding, summary)` callback must
display that exact decision to a person and return their explicit answer.

Check `result.approved` and refresh status before continuing. Approval does
not create a commit or run build commands. Use the CLI for extra scope,
lessons, a changed baseline or resuming a stopped task.

## Offline batch checks

Run `verrun run-all --dry-run` to see task order and dependencies. Add `--json` for one versioned,
read-only document with `first_eligible_id`, each task's blocking dependencies, missing source
prerequisites, `next_roles` and `role_blockers` (for example the security reviewer of a security task
without Claude authorization or with an exhausted quota). Before initial scope approval,
`role_blockers` includes missing Claude consent for later planned roles. `next_roles` still names
only the next calls. The approval and preview use the same ordered plan from the guarded call
budget module. A positive `execution_ready` describes the checks the preview can perform at that
moment. The engine rechecks live permissions and limits before running. Once model
roles and consent are configured, use `verrun run-all --isolated --priority P1`
or omit the priority for all open tasks. Each successful task creates a local
task branch. The source checkout stays in place. A completed dependency does
not automatically merge its branch. Review and integrate dependencies whose
code is needed by later tasks before continuing. Use `--depends-on F001`
for ordering alone. For an exact prerequisite, register the next task with
`verrun new feature "Expose the order service" --requires-source F001`.
Both flags are repeatable and also work with `intake`. A source requirement
already includes ordering.

When the queue cannot advance, the preview names the blocking task, the reason and a next step.
It also identifies work that can proceed independently. For example, if the API task needs the
verified changes from the service task, a completed service task alone may leave the API waiting.
When the first eligible task needs source, both the text preview and the JSON field
`ordering_note` use the same source check as task start. Review any suggested merge
before running it. The preview itself changes no files or branches and grants no approval.

Before taking a baseline, on resume and on baseline renewal, Verrun checks
the completed task's local approval, review, diff and passing test evidence.
It compares the bytes and executable bit of **all** its changed files,
including tests and generated files, with the current source. A squash or
applied patch can supply the changes. Normal clean-tree rules for committing
still apply. A revert, partial integration or replacement of approved content will
stop the task. Inspect the listed paths and retry after integration. Use
ordering alone when the files are expected to evolve between tasks.

When a task uses `--requires-source` and Verrun automatically added
`CHANGELOG.md` to the earlier task's scope, parallel tasks can each add
complete, single-line `- ` notes to the list under `## Unreleased` or
`## [Unreleased]`. Keep every approved line in order, including blank lines,
and keep the file mode. A single block of new notes can also follow the
final newline. A changelog named explicitly in the scope and older approvals
without this provenance still require identical content. A new task binds
its own baseline to the full current file, including the added lines.

Closing a task by hand supplies no verified candidate. A historical approval
does not authorize any work in the receiving task, which uses current policy.

- Build commands require macOS `/usr/bin/sandbox-exec` or Linux
  `/usr/bin/bwrap` with usable namespaces. No fallback runs them on the host.
  An unavailable backend stops the batch. Availability of the binary alone
  cannot guarantee the OS will permit the sandbox.
- Each task gets a private cache. Commands can write in the build copy and
  private scratch space only. Network access is denied even during preparation.
  User PATH customisations, personal dependency caches and host JDK selection
  are unavailable. Choose an attended run if the build needs downloads.
- Isolation covers project build commands. Configured model clients run
  separately and can still contact their providers. Existing review rules,
  scope checks and budgets apply. A needed human decision stops the batch.
  Use `verrun status ID` to find the next action.

### Isolated Java and Kotlin builds

For a Maven checkout that already has a working local build, you can reuse its
offline dependencies. Run `verrun config sandbox` at a terminal. Verrun looks
for the configured Java major in `JAVA_HOME_<major>`, `JAVA_HOME` and SDKMAN,
Maven in `MAVEN_HOME`, `M2_HOME` or SDKMAN, and dependencies in this checkout's
Verrun check cache. It runs no tool during discovery. If the cache is empty,
run a trusted `verrun check` interactively first.

Review all three paths. Only confirm if the files are trusted and safe for
project code to read, including Maven's distribution settings and any cached
artifacts. Enter declines. Approval saves the paths and a content fingerprint
in `~/.local/share/verrun/offline/` for this checkout only. Preview and staging
both check the fingerprint. If the inputs change, inspect them again before
repeating setup. Use `verrun config sandbox off` to remove only this profile.
This setting grants no permission to build or use a model. It only supplies
inputs for `verrun run-all --isolated`. Ordinary interactive tasks are unchanged.

An explicit `VERRUN_ISOLATED_TOOLS` always takes precedence, even if invalid.
For an offline Maven project with an explicit Java version, set
`VERRUN_ISOLATED_TOOLS` to the absolute, canonical path of a trusted directory
outside the checkout. Keep the directory private. For a Java 21 project, supply
these three directories.

| Directory | Contents |
|---|---|
| `jdk-21/` | A complete JDK home including `release`, `bin/java` and `bin/javac`. Supply one home per configured major version. |
| `maven/` | A complete Maven distribution with an executable `bin/mvn` that supports `MAVEN_ARGS`. Use the project's `MAVEN_REPO_LOCAL` cache setting. |
| `repository/` | An offline repository with every required plugin, parent and dependency. |

Use regular files and directories only. Reject links, including hard links,
when preparing the directory. Keep credentials, private settings, unrelated
packages and user caches out of it. Treat every file as visible to project code.
Verrun checks the Java major and fingerprints the copies. Choose and verify
the origin of the distributions yourself.

```sh
export VERRUN_ISOLATED_TOOLS="$HOME/verrun-offline"
verrun run-all --isolated --dry-run --json
verrun run-all --isolated
```

The preview checks the layout and reports `isolated_java_problem` or
`isolated_java_note`. It starts no processes for the tools. A ready queue can
still encounter an incompatible VM or an incomplete repository. At dispatch
the sandbox sees private, read-only copies. It probes the VM and runs the
configured preflight for code tasks before contacting a model. The checkout's
ordinary readiness record cannot replace this check. Missing inputs stop the
task. Supply them outside Verrun or choose an attended run. No setting enables
network access, a host JDK fallback or automatic confirmation of interrupted calls.

#### Offline Gradle inputs on Linux

For Gradle, set an explicit Java major on the configured checks. Keep the same
`jdk-<major>/` layout and provide the following directories under
`VERRUN_ISOLATED_TOOLS`. Check the provenance of the distributions and copy only
the dependencies needed for this project. Leave personal properties, credentials,
init scripts and unrelated caches out.

| Directory | When to include it |
|---|---|
| `gradle-modules/` | Always. Supply the contents of a clean, compatible `caches/modules-2/`. |
| `gradle-dists/` | For `./gradlew` or `sh gradlew`. Supply the corresponding `wrapper/dists/` contents, including the version, URL-specific directory and completed distribution marker. Keep the project's wrapper files in the workspace. |
| `gradle/` | For a direct `gradle` command. Supply a distribution with an executable `bin/gradle`. |

Each check gets its own writable `GRADLE_USER_HOME` copied from the read-only
snapshot. The executor adds `--offline` and `--no-daemon` to recognized commands.
It keeps the Linux network namespace separate. Account for the extra disk space
and time needed to copy the distribution. The preview checks paths and files.
Only a real build can confirm compatibility and the presence of every dependency.

On macOS, Gradle's local socket coordination can fail even with offline mode and
a complete cache. The isolated queue reports `isolated_build_unsupported` before
starting a build or model call. Run a single task interactively in a trusted
checkout or use a Linux environment that provides the required isolation.
