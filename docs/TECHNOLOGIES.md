# Adding a technology to Verrun

To add a build proposal, add **one file** under `src/verrun/technologies/`, plus tests and documentation.
The installed package discovers its direct Python modules when it first needs proposals or starters.
There is no registration list. Keep helpers shared by two or more modules in `verrun.proposal_common`.

## Module contract

Optional `BUILD_SCRIPT_LANGUAGES` metadata is a tuple of (file suffix, display language) pairs. Init categorises matching files as build scripts and counts them under the given language. Longer suffixes take priority; duplicate suffixes are rejected.

```python
__all__ = ["recognise"]
ORDER = 40

def recognise(root, names, read, project, tracked):
    if "example.build" not in names:
        return None
    return "its example build has no supported test reports"
```

- Give the file an importable name and a unique integer `ORDER`. Lower numbers run first.
  Maven uses 10, unittest 20, pytest 25 and Gradle 30. A tie or invalid module stops discovery and names the file.
- Use the five parameters shown above. `root` is a Path and `project` is the cleaned folder name.
  `names` lists readable candidates. `tracked` includes excluded names too, or can be None.
- Get text from `read(name)`. Treat None as unreadable. If a complete file matters, check for the
  `[... cut at N bytes]` suffix as the Gradle module does.
- Return a dict with `shape`, `text` (the proposed TOML), `evidence` and `commands` for a match.
  `propose()` returns the first match. Init uses `propose_all()` and requires an explicit choice between
  multiple matches, even with `--accept-proposal`. The engine rejects extra keys, malformed settings,
  missing GREEN JUnit XML, mismatched commands and settings outside project, quality, workspace and
  classification. No proposal can set a gate result. Return a reason for unsupported layouts or None
  for unrelated repositories. With no match, init joins reasons or uses the fallback sentence.

## Optional starter

Provide `starter(project, about)`, a `STARTER` label and a unique integer `STARTER_ORDER`.
The menu uses a separate order, currently Python 10 and Maven 20. The function returns the files
it owns and a mapping of all files to their text. Include source, a passing test, any build file
and the appropriate ignore rules. The engine validates the returned ownership and relative file paths;
it refuses overlapping files or writes to .verrun. Verify that your proposal recognises the generated project.

## Review and verification

- Modules ship as trusted engine code. Use standard library imports and `verrun.proposal_common` only.
  Keep subprocess, importlib, builtins and dynamic imports out of modules. Run no commands and write no files.
  Source checks help enforce the convention. Init and review-checks run proposal, metadata and starter operations
  in a disposable isolated-mode Python subprocess. It retains the user’s OS permissions: this is not a sandbox
  and does not authorize untrusted extensions.
- The owner accepts the proposal. The engine runs commands and decides RED and GREEN.
  Both runs need JUnit XML and a stable module, suite, class and test identity.
  RED uses an explicit `selector_kind` when configured: `jvm_class`, `python_module` or `file_path`.
  The selector chooses a target; the report records its actual test owner and logical method separately.
  Legacy project settings remain supported. The pytest proposal asks the project’s own process to emit
  xunit2 XML and preserves configured plugins.
- Test each match, refusal and non-match, priority in mixed projects and any starter.
  See `tests/test_technology_discovery.py` for a package extended with a single file,
  and `tests/test_technologies.py` for the contract covered by TECHNOLOGIES.md.

The synthetic cross-producer contract is in `tests/test_evidence_contract.py`. It runs without any
external test framework, build tool, network access or model calls.
