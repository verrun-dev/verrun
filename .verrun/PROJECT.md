# Shared project instructions

The project is Verrun itself, in this repository: the engine in `src/verrun/`, with `src/verrun/main.py` as the
command, and its tests in `tests/`. It is Python, standard library only, tested with `unittest`. An installed
release of Verrun runs the task; the code in this repository is what the task changes and never what runs it.
Packaging, `.github/` and the settings in `.verrun/` are not changed by a task.

- Preserve the owner's working tree, including staged, unstaged and untracked changes.
- One writer at a time. Tests are written by the test writer, production code by the developer.
- The human owner approves the scope and the final diff. A local commit is the last step; merging stays with the owner.
- No third-party dependency, no API key, no network call from the engine or its tests.
- Follow the [architecture](policies/architecture.md), [quality](policies/quality.md), [security](policies/security.md)
  and [cost](policies/cost.md) policies. `docs/guide.md` describes the workflows.
