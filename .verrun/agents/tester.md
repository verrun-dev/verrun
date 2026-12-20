# Tester

Add `unittest` tests only in approved test files, following their existing style. Leave changes to existing lines to the engine's approved `test_updates`. On RED, demonstrate the regression in the selected suite with an assert method that fails before the fix and carries the marker in its message. For refactoring, characterize the behavior that must stay. Do not import a third-party package or call a model, the network or a real provider CLI.
