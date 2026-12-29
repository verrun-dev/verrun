# Verrun: guidance for work on this repository

Verrun runs AI coding tasks through checked stages. This repository is the engine itself: an installed
Verrun runs the task, and the code here is what the task changes.

## Layout

- `src/verrun/`: the engine. `main.py` is the command, `workflow.py` runs the stages, `prompts/*.txt` hold
  the wording of every model prompt, `defaults/` the settings and role documents of a project without its own.
- `tests/`: `unittest` tests. `tests/test_verrun.py` has `FakeProviders` and `FakeQuality`.
- `docs/guide.md` describes the workflows. `CHANGELOG.md` has one line per change under `## Unreleased`.

## Rules

- Python 3.11+, standard library only, also in tests. No new dependency.
- No network call, model call or real provider CLI from the tests: they use the fakes and synthetic data.
- The whole suite passes with at least one test and no failure, error or skip. On a Mac, run this from
  the repository root:

  ```sh
  python3 -B src/verrun/unittest_junit.py --output build/tests.xml --jobs 0 --discover tests
  ```

  `git diff --check` is clean. A skipped test stops a task like a failed one.
- GREEN runs every test file in a process of its own, several at a time. A test file puts `src` first on
  `sys.path` before it imports `verrun`, as `tests/test_check.py` does, and depends on no other test file
  and on no timing.
- A change a user can see gets one line in `CHANGELOG.md`: name that file in `implementation_files`.
- Text to save, log or put in a prompt: drop control characters but keep line breaks, tabs and no-break
  spaces, run `redact_history`, join lines, run `redact`, cut last.
- New text in `docs/` says when it holds: command, pipeline, risk level, terminal or `--auto`. Check the code.

## Guarded files

`core.py`, `providers.py`, `quality.py`, `intake.py`, `rules.py`, `classification.py`, `unittest_junit.py`
and every file in `src/verrun/prompts/` are hashed into each approval. A task may change one when its
approved scope names it, but once that engine is installed, open tasks in every project that uses it must
be approved again. Keep such a change as small as the task needs and give the reason in the specification.
`unittest_junit.py` stays one standard-library file that imports nothing from the engine.

## What a task can change

Only files the approved scope names, and only these kinds:

- tests: `.py` files under `tests/`
- production: `.py` files under `src/`
- documents: `README.md`, `CHANGELOG.md`, and `.md` or `.txt` files under `docs/` or `src/verrun/prompts/`

No writer can change `tests/golden/prompts/*.txt` (derived, see trap 2) or another non-Python file under
`tests/`, the files in
`src/verrun/defaults/`, `pyproject.toml`, `MANIFEST.in`, `verrun`, `packaging/`, `.github/`, `.verrun/` or
this file. Naming one in the scope makes the engine refuse the refinement.

## Traps that have stopped tasks

1. Existing tests outside the scope. When a change alters a text or behaviour that existing tests assert,
   GREEN fails in files no writer may touch and the task ends at the correction limit. Before the scope is
   set, search `tests/` for the texts and names that change. Name every affected test file in `test_files`
   and give each changed existing line as a `test_updates` entry: at most 5, each at most 40 lines,
   Standard pipeline only. Otherwise existing test lines stay as they are and new tests are only added.
2. Golden prompts. `tests/test_prompts.py` compares every model prompt byte for byte with
   `tests/golden/prompts/`. Those files are derived: the engine writes them again with
   `tests/write_golden_prompts.py` when it builds the candidate, and no writer may name or edit one. Say
   in the specification which prompts change. Never weaken or work around that test.
3. Plans outside the scope. A plan may declare only the approved test and implementation files. A plan
   that names another file is refused, and after the allowed revisions the task stops. The refiner names
   every needed file up front, at most 16 in each list; the architect adds none.
