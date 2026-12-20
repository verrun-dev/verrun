# Quality policy

- Every fixed bug has a regression test that fails on the old code with an assert method, and passes on the new.
- Tests assert observable behaviour: what a command prints, stores or refuses. No test calls a model or the network.
- The complete suite passes with no failure, error or skipped test:
  `python3 -B src/verrun/unittest_junit.py --output build/tests.xml --jobs 0 --discover tests`.
- `git diff --check` is clean.
