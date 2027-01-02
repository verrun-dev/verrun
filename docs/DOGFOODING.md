# Developing Verrun with Verrun

We develop some changes to Verrun by running Verrun on its own repository. This is called dogfooding. Each task uses two copies.

- **The controller** is a separate installation, such as the Homebrew package or a wheel installed in a virtual environment. Its code, prompts, policy
  modules and unittest runner execute the task. A task never changes it.
- **The target** is this checkout. Its settings are in `.verrun/`, and the task changes files under `src/`,
  `tests/` and `docs/` in a copy. The result is one local commit on `verrun/ID`.

The rule that keeps them apart: never start a task here with the `verrun` file of this checkout, with
`python3 -m verrun` from `src/`, or with a `verrun` on your PATH that is a link into a checkout. The code being
changed would then be the code that approves the change.

## Examples on main

These changes went through Verrun. Open each commit message to see its task ID and the
fingerprint of the tested candidate. Git signature verification is a separate check.

| Task | Change |
| --- | --- |
| F042 | [Include Maven and Gradle resource extensions during setup](https://github.com/verrun-dev/verrun/commit/f41a0472502918e20b5b19c9c5729d446e671eec) |
| F079 | [Show elapsed seconds while a command is running](https://github.com/verrun-dev/verrun/commit/410b4c13c98443953a989a76ae9bf7d57a86477b) |
| F081 | [Stop before a correction would exceed the model call limit](https://github.com/verrun-dev/verrun/commit/354601c95d53600ae7ff0e6a1402b665dc979934) |
| F001 | [Keep Python filenames such as `__init__.py` intact in terminal output](https://github.com/verrun-dev/verrun/commit/3515f699aab59b54b3aec4ffcf341533b5e07685) |

## Before a task

Optional maintainer helpers (full suite, JUnit freshness, worktrees, CI for
`HEAD`) live outside this checkout in `~/git/verrun-tools/`. See
[local developer tools](local-dev-tools.md).

```sh
command -v verrun                    # /opt/homebrew/bin/verrun, not a path into a checkout
ls -l "$(command -v verrun)"         # check where the command points
verrun --version                     # the release that will run the task
cd ~/git/verrun
git status --short                   # clean: an approved scope is bound to a commit
verrun doctor                        # tools and settings; no model call
```

Then a task is started as in any other project, for example:

```sh
verrun new bug "Report a missing build tool before asking for a code change" --auto --max-calls 7
verrun status
```

`.verrun/verrun.toml` defines the checks, workspace, file classification and the documentation role's
instruction path. For a docs task, the refiner should name no tests. The writer uses
`.verrun/agents/documentation.md` to check facts against the source and edit only approved documents.
Providers, models, pipelines, budgets and approvals inherit the controller defaults. Nothing here loosens an
approval, a scope, a test requirement or a model-call limit, and a task cannot be approved to change `.verrun/`.

## What runs which code

| Step | Code that runs |
| --- | --- |
| Refining, planning, approvals, scope and budget checks, the commit | the controller |
| The prompts the agents get | the controller's prompt files; `src/verrun/prompts` here is text a task may change |
| RED and GREEN | the controller's unittest runner starts `python3` in a copy of the workspace; every test file puts that copy's `src` first on its import path, so the tests exercise the candidate |
| The policy hash an approval is bound to | the controller's guarded modules and prompts, and the files in `.verrun/` here |

RED and GREEN run in a copy made from the workspace files alone. Your working tree, your index and the branch you
are on are not touched, and nothing is merged or pushed. Read `verrun/ID`, then merge it yourself.

## Diagnosing a stop

With a controller that supports `--debug`, substitute the actual task ID and run these from the target repository.

```sh
verrun report F001 --debug
verrun report F001 --debug --json
verrun status F001
```

The debug view reads saved state and local call records, so it also works while a task holds the lock.
It writes no report, starts no model and runs no build. It shows the current controller digest and the
last recorded call's digest, up to eight recent stages, the stop category, the stage to resume, corrections,
test counts and open findings by phase. A changed digest is a reason to check which controller ran the task.
The latest test counts can come from RED. They do not certify a complete GREEN. Missing values are
`unknown` in the terminal and `null` in JSON. Review the metadata before sharing it.

To reproduce a problem, start with a small synthetic fixture. Capture the observed stage, expected transition
and a regression test. For example, while developing this controller, run the following targeted tests.

```sh
python3 -B tests/test_debug_report.py -v
python3 -B tests/test_starter_contract.py -v
```

The second command checks each discovered starter's first workspace, preparation inputs and classification
without installing dependencies. A failing subtest names its module. Run actual technology builds separately
in disposable projects with `verrun check`. Turn a reproduced defect into a small `verrun new bug` request
for the installed controller. Include the test file, intended engine files and any user-visible changelog entry.
Check the resulting branch against the original reproduction before merging.

## Checking it afterwards

Every model call stores a digest of the controller code that made it.

```sh
verrun report F001 --json | python3 -c 'import json,sys; print(json.load(sys.stdin)["benchmark"]["code"])'
"$(brew --prefix verrun)/libexec/bin/python" -c 'from verrun.metrics import engine_identity; print(engine_identity())'
git log --oneline main..verrun/F001   # the one commit of the task
git status --short                    # still clean
```

The report must show one `engine` digest for all its calls, equal to the second line. A task that changes a module
gives the code on `verrun/ID` another digest; that is the candidate, and it must not be the one in the report.

Upgrade the controller between tasks, not during one: a new release has other guarded modules and prompts, so an
open task then needs `verrun approve ID --baseline` once.

Maintainer note for tests: a test that needs policy drift changes an effective policy, one that is in the policy
hash, such as `.verrun/policies/architecture.md`, and not `WORKFLOW.md` or a reviewer policy. A test of plan and
review reuse changes a hashed controller setting that leaves the plan and review prompts unchanged: it raises
`max_correction_iterations` by one, which keeps the replay within the plan revision limit, so the same plan and
reviews are reused with no new model calls.

## What Git ignores

`.verrun/.gitignore` keeps `.verrun/local/` (task state, model reports, build evidence) and
`.verrun/verrun.local.toml` (your personal settings and consents) out of Git. Verrun stores no sign-in. Neither
is part of a candidate, and `MANIFEST.in` keeps both out of the source distribution.

## Before 2026-12-12

Until then a task on Verrun ran in a small repository of its own, the candidate, which held a copy of this
checkout in a folder `engine/` and the settings as its `.verrun/`. A second, detached checkout was the
controller. A finished task came back as a patch with the `engine/` folder stripped:

```sh
git -C ~/git/verrun-selfhost format-patch -1 --stdout verrun/F001 | git -C ~/git/verrun am -p2
```

That repository and its task evidence are kept as they are, and a task that is still open there is finished
there, with the controller that started it. The settings it used are in this repository's history, under
`profiles/verrun-engine/` up to `v0.1.1`.
