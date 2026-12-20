# Architecture policy

- Keep exactly two pipelines, Fast and Standard. No third-party dependencies, database, service or general external orchestration.
- Allow a narrow declarative technology contract and a bounded adapter for executing approved checks.
  Keep dynamic extension code out of the approval engine. Only the engine validates evidence and approvals.
- `core.py`, `providers.py`, `quality.py`, `intake.py`, `rules.py`, `classification.py` and `unittest_junit.py` are
  guarded: a change there changes what an approval is bound to. Keep such a change as small as the task needs.
- Build and test commands come from the project's `verrun.toml`. The engine never runs a command a model wrote.
- The engine names no language, build tool or folder layout of a project. Such facts come from settings.
- `unittest_junit.py` stays one standard-library file that imports nothing from the engine.
