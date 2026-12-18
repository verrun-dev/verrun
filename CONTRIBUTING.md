# Contributing

Verrun is a preview. Its workflow and file formats can still change between minor versions.

**Welcome now:** bug reports, and feedback on the Fast and Standard workflows from real projects: what a run
cost in model calls, where it stopped, and what was unclear. The issue templates ask for what helps.

**Please ask first:** a pull request that changes behaviour. Open an issue that describes the problem, so we
can agree on the change before you write it. Fixes to documentation and typos are welcome as they are.

## Working on the code

Verrun is Python 3.11+ and uses the standard library only. The tests use fake providers: they make no model
call and need no sign-in.

```sh
git clone https://github.com/verrun-dev/verrun.git && cd verrun
python3 -B -m unittest discover -s tests
```

A change keeps that suite passing with no failure, error or skip, and `git diff --check` clean. A fixed bug
gets a test that fails without the fix. No new dependency, no network call from the engine or its tests.

`tests/golden/prompts/` pins the wording of every model prompt byte for byte. When a change of that wording is
meant, `python3 -B tests/write_golden_prompts.py` writes the files again from the code. Nobody types them, and the
diff of those files is read like any other change.

## Security

Verrun runs your project's build and test commands as ordinary local processes; the README says what that
means. To report a security problem in Verrun itself, open an issue that names the area without the details,
and ask for a private channel.

By contributing you agree that your contribution is licensed under the [Apache License 2.0](LICENSE).
