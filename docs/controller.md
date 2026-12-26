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
- `events` uses the cursor below and returns only from, to and at for each transition.
- `report` reads saved gate records without creating REPORT.md. It returns task, stage and gates
  with gate, passed, at and any recorded tests, failures, errors and skipped counts.
  These are historical attempts. A passing gate alone does not establish current approval.

No method accepts a decision. Unknown methods return -32601. Invalid requests and unreadable task
data return generic errors. No titles, commands, event notes, patches or approval details are included.
This local protocol does not authenticate remote clients. Keep the process private to the checkout.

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

Run `verrun run-all --dry-run` to see task order and dependencies. Once model
roles and consent are configured, use `verrun run-all --isolated --priority P1`
or omit the priority for all open tasks. Each successful task creates a local
task branch. The source checkout stays in place. A completed dependency does
not automatically merge its branch. Review and integrate dependencies whose
code is needed by later tasks before continuing. Use `--depends-on F001`
for ordering alone. For an exact prerequisite, register the next task with
`verrun new feature "Expose the order service" --requires-source F001`.
Both flags are repeatable and also work with `intake`. A source requirement
already includes ordering. The dry run lists the requirement without running it.

Before taking a baseline, on resume and on baseline renewal, Verrun checks
the completed task's local approval, review, diff and passing test evidence.
It compares the bytes and executable bit of **all** its changed files,
including tests and generated files, with the current source. A squash or
applied patch can supply the changes. Normal clean-tree rules for committing
still apply. A revert, partial integration or replacement of approved content will
stop the task. Inspect the listed paths and retry after integration. Use
ordering alone when the files are expected to evolve between tasks.

One narrow exception allows later release notes. When Verrun added
`CHANGELOG.md` to the approved scope automatically, a single new block of
complete `- ` bullet lines and blank lines may follow the `## Unreleased`
heading or the final newline. All previous bytes and the file mode must
remain intact. A changelog named explicitly in the scope and older approvals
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
