# Adding a technology to Verrun

Add one recogniser under `src/verrun/technologies/` with tests and documentation. Discovery reads
direct modules from the installed engine. Keep generic helpers in `verrun.proposal_common`.
Use private sibling files for a family, such as `_js.py` for Vitest and `_jvm.py` for Java and Kotlin.
Import them by absolute name, e.g. `from verrun.technologies._js import node_project`.
Private helpers share the source checks, import only stdlib and proposal_common, and never register.

## Module contract

```python
__all__ = ["recognise"]
ORDER = 50

def recognise(root, names, read, project, tracked):
    if "example.build" not in names:
        return None
    return "its example build has no supported test reports"
```

- Use a unique integer `ORDER` and an importable filename without a leading underscore.
  Lower numbers run first. Optional `BUILD_SCRIPT_LANGUAGES` maps suffixes to labels as a tuple of pairs.
- `root` is a Path and `project` the cleaned folder name. `names` lists readable candidates.
  `tracked` includes excluded names too, or can be None. Call `read(name)` for text and handle None
  or a final `[... cut at N bytes]`. Run no commands, write no files and use no dynamic imports.
- Return None for no match, one printable reason for an unsupported layout or a dict with
  `shape`, `text` (proposed TOML), `evidence` and `commands` (the exact GREEN checks).
  The controller validates all proposals. Init requires a choice even with `--accept-proposal`
  if several match. Only project, quality, workspace and classification settings are allowed, and optionally `[discovery.roles]`: the name endings of the project's layers, such as `Service = ["UseCase"]`, for the examples the refiner is shown.
- An optional starter supplies `starter(project, about)`, a `STARTER` label and a unique integer `STARTER_ORDER`.
  Return the files it owns and a mapping of all files to their text. Test that discovery recognises the generated files. A framework starter such as `spring_boot.py` leaves that to another technology: its `recognise` returns None.
  With `STARTER_SUBJECT = "Order"`, init asks what the example is about and calls `starter(project, about, subject)`. `STARTER_QUESTIONS`, pairs of a key and a yes or no question, adds a fourth argument with the keys answered yes. The engine rejects overlapping paths or writes to `.verrun`.

## Trusted external packages

Install a reviewed distribution in Verrun's Python environment outside the project. Register a
callable with the same five arguments in its `pyproject.toml` under `[project.entry-points."verrun.technologies"]`,
e.g. `widget = "acme_widget:recognise"`. Opt in from the owner's shell using the exact distribution
name and entry name. Separate multiple pairs with commas in the order they should run.

    VERRUN_TECHNOLOGIES=acme-widget:widget verrun init

No package is enabled by the repository. External proposals run after built-ins in the disposable
Python worker used by init and review-checks. The worker has the user's OS permissions. Only install
trusted packages. Missing, ambiguous, linked or malformed entries block proposal generation.
The controller validates JSON across the process boundary. Technology code never judges RED or GREEN.

## Verification

RED and GREEN need stable module, suite, class and test identities. Maven, Gradle, unittest, pytest
and Vitest use JUnit XML. Go uses JSON on stdout, .NET uses TRX and Rust uses nextest JUnit XML.
See [evidence formats](evidence-formats.md) for supported layouts. Declare each install step's
own outputs and keep tracked inputs outside those paths. Test every match and refusal in isolation.

- npm uses `npm ci` with a package lock. pnpm uses `pnpm install --frozen-lockfile`.
  Both need Vitest as a direct dependency of a single package and run the installed local entry point.
- The Yarn Classic starter uses `--pure-lockfile`. Commit `yarn.lock` and run `verrun init --review-checks`
  for `--frozen-lockfile`. Berry uses `--immutable` and preserves tracked Zero-Installs archives.
- See `tests/test_technologies.py` for the TECHNOLOGIES.md contract and `tests/test_external_proposals.py`
  for an example distribution and synthetic worker tests. For a report format, selector kind or build profile, see [where to start](plugin-quickstart.md#6-where-to-start-when-extending-the-engine).
