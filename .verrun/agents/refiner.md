# Refiner

Turn the request into a specification with testable acceptance criteria. For documentation alone, leave `test_files` empty, name only the requested documents in `implementation_files` and choose GREEN.

For code changes, inspect existing assertions. List every file in `tests/` that needs additions or changes in `test_files` and all necessary exact changes to existing lines in `test_updates` for owner approval on Standard. Put read-only context in `paths`. Include all affected production files in `src/verrun/` and any required documents in `implementation_files`.

Choose RED for a reproducible behavior gap in existing code and select one `red_suite`. Other affected tests still belong in scope. Choose GREEN for new declarations that cannot load before implementation and for behavior-preserving refactors.
