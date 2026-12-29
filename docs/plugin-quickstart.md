# Technology Plugin & Onboarding Quickstart

> **Version note:** Features described here—including `VERRUN_TECHNOLOGIES`, Go/C#/Rust proposals, npm/pnpm proposals, `Context only` recovery, and safe multi-match / package-manager migration in `verrun init --review-checks`—are released in the `0.2.0` preview and later.

Verrun separates **proposal discovery** (`verrun init` and `verrun init --review-checks`) from **runtime verification** (`RED` and `GREEN`). A technology plugin never judges a build or overrides policy: it inspects repository paths and files in an isolated worker process and proposes a declarative `.verrun/verrun.toml` (`[quality]`, `[workspace]`, and `[classification]`) that the controller validates before asking the owner.

For the full engine contract and evidence rules, see [TECHNOLOGIES.md](TECHNOLOGIES.md).

Where source paths reliably identify runnable classes, a proposal can include
[`[[quality.test_classes]]`](guide.md#checking-each-new-test-class) for a specific check
and report group. Keep helpers outside the selected file endings. The controller compares
the reported methods with the original inventory and checks the evidence on replay.

---

## 1. Option A — Add an in-tree technology module (one file)

Add one Python module to `src/verrun/technologies/`. Import the standard library,
`verrun.proposal_common` or private family helpers. The example assumes a custom
`zig-junit-runner` that implements the commands below and emits JUnit XML. The
offline demonstration supplies a fake runner. Verrun does not ship a Zig adapter.

```python
"""src/verrun/technologies/zig.py"""
from verrun.proposal_common import ROOT_FILES, array, classification, existing, header

__all__ = ["recognise"]
ORDER = 95  # unique integer; lower numbers run first


def recognise(root, names, read, project, tracked):
    if "build.zig" not in names:
        return None
    tests = [n for n in names if n.startswith("tests/") and n.endswith(".zig")]
    sources = [n for n in names if n.startswith("src/") and n.endswith(".zig")]
    if not tests or not sources:
        return "its Zig project needs source files in src/ and test files in tests/"
    green = ["zig-junit-runner", "--green", "--output", "build/tests.xml"]
    red = ["zig-junit-runner", "--red", "{test_file}", "--output", "build/red.xml"]
    lines = header(project) + [
        "[quality]",
        'diff = ["git", "diff", "--check"]',
        'build_directories = ["build", "zig-out", ".zig-cache"]',
        "",
        "[quality.red]",
        f"argv = {array(red)}",
        'reports = "build/red.xml"',
        'selector_kind = "file_path"',
        'suite = "the repository-relative Zig test file"',
        'assertion = "std.testing.expect with the marker"',
        'example = \'try std.testing.expectEqual(expected, actual); // {marker}\'',
        "",
        "[[quality.checks]]",
        'name = "ZIG"',
        f"argv = {array(green)}",
        'reports = { tests = "build/tests.xml" }',
        "",
        "[workspace]",
        f"files = {array(['build.zig', *existing(root, ROOT_FILES)])}",
        'prefixes = ["src/", "tests/"]',
        "",
        *classification(root, [".zig"], ["src"], ["tests"]),
    ]
    return {
        "shape": "a Zig project tested with zig build test",
        "text": "\n".join(lines) + "\n",
        "evidence": [f"build.zig with {len(tests)} Zig test file(s) in tests/"],
        "commands": [" ".join(green)],
    }
```

To offer an empty-repository starter in `verrun init`, add `STARTER`, `STARTER_ORDER`, and `starter(project, about) -> (owned_files, all_files_map)`. A starter that also declares `STARTER_SUBJECT` takes a third argument, see [the contract](TECHNOLOGIES.md#module-contract).

---

## 2. Option B — Use a trusted external entry-point package

External packages must be installed into **Verrun's own Python environment** (never inside the target repository) and expose a `verrun.technologies` entry point:

```toml
# pyproject.toml of the external distribution
[project]
name = "acme-cmake"
version = "1.0.0"

[project.entry-points."verrun.technologies"]
ctest = "acme_cmake_plugin:recognise"
```

Enable it explicitly from your shell as `distribution:entry`:

```sh
VERRUN_TECHNOLOGIES=acme-cmake:ctest verrun init
```

Only enable packages you trust. The worker runs with your OS permissions.
- **Never auto-loaded:** Installed distributions that are omitted from `VERRUN_TECHNOLOGIES` are never imported. A repository's `.verrun/verrun.toml` cannot enable plugins.
- **Process & path isolation:** Entry points load only inside the `-I` isolated proposal worker, never in the controller process. Packages, symlinks, or shadow modules inside the target repository are rejected before import.
- **Same contract check:** `plugin_contract.validate()` verifies that the returned TOML configures only `project`, `quality`, `workspace`, and `classification`, with matching `GREEN` commands and valid `RED`/`GREEN` report paths.

---

## 3. From empty or existing repository to the first task

```sh
# 0. In a brand-new empty folder only
git init

# 1. Inspect repository (or pick a starter in an empty repo) and review proposed checks
verrun init

# 2. If you generated a starter in a fresh repo, make the initial commit first
git status --short
# Review and stage the intended files, then commit them
git add --interactive
git diff --cached --name-only
# Stop if private files are listed
git commit -m "Start the project"

# 3. Verify provider CLIs, assign roles, and save local account consents
verrun setup

# 4. Run GREEN checks on a copy of the working tree and cache the baseline test inventory
verrun check

# 5. Propose small tasks or start your first verified change
verrun suggest
verrun new "Describe a small change" --auto
```

- **First commit matters:** `verrun check` can run on a starter before the first commit, but it saves `.verrun/local/check/readiness.json` and the reusable baseline test inventory only after `HEAD` exists.
- **Multiple matches:** When more than one technology matches (for example `unittest` and `pytest`, or a built-in plus an allowlisted `VERRUN_TECHNOLOGIES` entry), `verrun init` lists each shape and command and asks you to choose (`--accept-proposal` refuses to guess).
- **Saying no & recovery (`Context only`):** Declining a proposal (or missing a prerequisite such as a lockfile or `.config/nextest.toml`) leaves build commands unset. **Context only** means `.verrun/verrun.toml` records `build_verification = "unsupported"` for reading and document drafting only. After a no, run `verrun init` again and answer `y`. When a prerequisite is missing, first add the file or pass `VERRUN_TECHNOLOGIES=distribution:entry`. Both ways `verrun init` upgrades `.verrun/verrun.toml` in place.

---

## 4. Keeping checks in sync (`verrun init --review-checks`)

When your build evolves—for example after committing `yarn.lock` in a Yarn starter (`--pure-lockfile` → `--frozen-lockfile`), migrating between Yarn, npm and pnpm (even before `git rm` on the old lockfile), or adding a new tested Maven/Gradle module—compare `.verrun/verrun.toml` against today's proposal:

```sh
verrun init --review-checks
verrun init --review-checks --json
```

- **Exact diff & safety:** Verrun shows `-`/`+` values (with reasons where evidence explains the change), validates the complete resulting configuration against `.verrun/verrun.local.toml` before touching `.verrun/verrun.toml`, and preserves custom checks, custom prepare steps and comments. Declining with `n` or `Enter` leaves the file untouched.
- **Multiple matches:** `init --review-checks` auto-selects only when one proposal unambiguously matches your accepted check and prepare names. When ambiguous, it prompts in a terminal and lists `choices` in `--json` without writing.
- **Package-manager migration:** Replace the lockfile (and update or remove `"packageManager"` in `package.json` when switching away from Yarn Berry), then run `verrun init --review-checks` to migrate `YARN-INSTALL` ↔ `NPM-INSTALL` / `PNPM-INSTALL` safely in place.
- **External plugins:** Pass the same `VERRUN_TECHNOLOGIES=distribution:entry` variable in any new shell when reviewing checks generated by an external technology package.

---

## 5. Run the offline end-to-end demonstration

The full offline user journey—covering a single-file technology module, an allowlisted external entry point, unapproved plugin blocking, multi-match selection, declining with `n`, and lockfile/module/package-manager updates via `init --review-checks`—can be run without network access, external build tools, or live model calls:

```sh
python3 -B src/verrun/unittest_junit.py --output build/plugin-ux.xml --path src tests/test_plugin_onboarding_ux.py
```

---

## 6. Where to start when extending the engine

A technology module proposes settings as data. What those settings can say is decided by closed tables in the
engine, and each table has one home:

| To add | Edit | Tests to extend |
| --- | --- | --- |
| A technology proposal | One new module `src/verrun/technologies/<name>.py` with `ORDER` and `recognise`. Shared code goes in `src/verrun/proposal_common.py` or a private `_<family>.py` beside the module. Discovery finds the module: there is no list to register it in. | A test file of its own, such as `tests/test_go_plugin.py`. `tests/test_technologies.py` already checks every module in the package. |
| A report format | A reader `src/verrun/evidence/<format>.py` whose `parse(data, *, module="")` returns a `ReportEvidence`. Then, in `src/verrun/evidence/__init__.py`, its name and file suffixes in `REPORT_SUFFIXES` and its branch in `parser_for`. A setting only that format has, as `source_prefix` for `go_json`, is also a key and a check in `src/verrun/core.py`. Describe it in [evidence-formats.md](evidence-formats.md). | `tests/test_evidence_contract.py` |
| A selector kind | `src/verrun/test_selectors.py` only: an entry in `SELECTOR_KINDS` (what the models are told a selector is, and whether it is a file path or a declared suite name) and its matching in `selector_file`, `failure_in_file` and `selected_failure`. Add the name to the `selector_kind` row of [guide.md](guide.md). | `tests/test_selector_kinds.py`, `tests/test_selectors.py` |
| A build profile or build diagnostic | `src/verrun/build_profiles.py`: a `BuildProfile` in `PROFILES` under the program's file name. Its `environment_error` is the output pattern that marks a failure of the environment; another way to pick the lines shown from a failed build is a branch in `BuildProfile.summary`. A name for `uses` is an entry in `BUILD_TOOLS`. | `tests/test_build_profiles.py`, and a test of the diagnosis such as `tests/test_dotnet_environment.py` |

`src/verrun/core.py` validates `selector_kind`, `report_format` and `uses` against those tables, and
`src/verrun/plugin_contract.py` loads every proposal through the same validation, so a technology cannot name a
kind, format or build tool the engine does not define.

The core keeps the rest and no technology module takes part in it:

- **Safety rules:** which files a task may read and write (`src/verrun/rules.py`, `src/verrun/intake.py`,
  `src/verrun/classification.py`) and what a technology module may import or call
  (`check_source` in `src/verrun/technologies/__init__.py`).
- **Process execution:** which commands start, with which permit, environment and isolation
  (`src/verrun/build_execution.py`, `src/verrun/quality.py`, `run_process` in `src/verrun/providers.py`).
- **Approval:** what a person approves and when an approval no longer holds (`src/verrun/rules.py`). Every engine
  file named in this section, other than a technology module, is a guarded source hashed into each approval
  (`guarded_sources` in `src/verrun/rules.py`): installing an engine that changed one means open tasks are
  approved again.
- **Evidence binding:** whether a run is RED or GREEN, read from the declared reports and bound to the approved
  test files (`src/verrun/quality.py`, `src/verrun/test_selectors.py`, `src/verrun/evidence/`), and whether a
  saved result still counts for this policy and parent commit (`src/verrun/checkpoints.py`).
