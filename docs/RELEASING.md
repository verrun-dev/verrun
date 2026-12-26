# Releasing Verrun

The repository is `verrun-dev/verrun`. `v0.1.0` and `v0.1.1` were tagged and released on GitHub on 2026-12-12 as previews, `v0.1.2` and `v0.1.3` on 2026-12-16, `v0.1.4` on 2026-12-17, `v0.1.5` on 2026-12-18, `v0.1.6` on 2026-12-18, `v0.1.7` on 2026-12-19, `v0.2.0` on 2026-12-21, `v0.2.1` on 2026-12-22, and `v0.3.0`, `v0.3.1` and `v0.3.2` on 2026-12-23. The next preview is `v0.4.0` on 2026-12-26. The Homebrew tap `verrun-dev/homebrew-tap` carries the formula for the latest. Nothing is on PyPI. On 2026-12-11 the name `verrun` was free on PyPI and in homebrew-core.

A release is a tag `v<version>` on `main`. The version is `__version__` in `src/verrun/__init__.py`, and nothing else.

## Before the tag

```sh
python3 -B src/verrun/unittest_junit.py --output build/tests.xml --jobs 0 --discover tests
python3 -m pip install build && python3 -m build   # dist/verrun-<version>-py3-none-any.whl and .tar.gz
python3 -m venv /tmp/verrun-check && /tmp/verrun-check/bin/pip install dist/*.whl
cd /tmp && /tmp/verrun-check/bin/verrun --version  # from outside the source tree
```

CI runs the same on Python 3.11 and the newest Python, on Linux and macOS, and compares the installed files with the source. Check that it is green on the commit you tag. A run with a real provider by someone other than the author is still missing; it was meant to come before `v0.1.1`, and the pilots on `v0.1.2` are to give it.

## GitHub release

```sh
git tag -a v0.1.2 -m "Verrun 0.1.2 (preview)"
git push origin v0.1.2
gh release create v0.1.2 dist/verrun-0.1.2-py3-none-any.whl dist/verrun-0.1.2.tar.gz --prerelease --title "Verrun 0.1.2 (preview)" --notes-file notes.md   # this version's section of CHANGELOG.md
```

From then on these work without PyPI:

```sh
pipx install git+https://github.com/verrun-dev/verrun@v0.1.2
uv tool install git+https://github.com/verrun-dev/verrun@v0.1.2
```

## PyPI

Once, by the owner: create the project `verrun` on PyPI with a trusted publisher for this repository (no API token is stored anywhere). Then, per release:

```sh
python3 -m pip install twine
python3 -m twine check dist/*
python3 -m twine upload dist/verrun-0.1.2*      # or a publish workflow using the trusted publisher
pipx install verrun && verrun --version
```

A version on PyPI can never be replaced. A fix is a new version.

## Homebrew tap

The tap is the repository `verrun-dev/homebrew-tap`, and `Formula/verrun.rb` in it is a copy of `packaging/homebrew/verrun.rb`. Per release, in a clone of the tap:

```sh
shasum -a 256 dist/verrun-0.1.2.tar.gz            # goes into sha256 in the formula; url is the same file in the GitHub release
brew tap verrun-dev/tap "$PWD"                    # the clone as the tap, so the formula is tested before it is pushed
brew install --build-from-source verrun-dev/tap/verrun && brew test verrun-dev/tap/verrun
brew audit --strict --online verrun-dev/tap/verrun
git commit -am "verrun 0.1.2" && git push
brew uninstall verrun && brew untap verrun-dev/tap && brew install verrun-dev/tap/verrun
"$(brew --prefix)/bin/verrun" --version           # the full path: another verrun earlier on PATH would answer instead
```

Building from source needs Command Line Tools that Homebrew accepts for the macOS version. The formula points at the release asset on
GitHub; once PyPI has the file, `url` can point there instead. Copy the formula back to
`packaging/homebrew/verrun.rb` so the two stay the same.

## Not part of a release

APT, Docker images, a server, a database, a GUI or a plugin framework.
