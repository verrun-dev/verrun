# Releasing Verrun

The repository is [verrun-dev/verrun](https://github.com/verrun-dev/verrun). See the [release history](https://github.com/verrun-dev/verrun/releases) for previous previews. The examples below prepare `v0.8.0b7`. Check the release history for the latest published tag. The Homebrew tap `verrun-dev/homebrew-tap` tracks the published previews. Nothing is on PyPI.

A release is a tag `v<version>` on `main`. The version is `__version__` in `src/verrun/__init__.py`, and nothing else. Use the same Python version string in the tag and both distribution filenames. For example, the title “Verrun 0.8.0 beta 7” corresponds to version `0.8.0b7`.

## Before the tag

```sh
python3 -B src/verrun/unittest_junit.py --output build/tests.xml --jobs 0 --discover tests
python3 -m pip install build && python3 -m build   # dist/verrun-<version>-py3-none-any.whl and .tar.gz
python3 -m venv /tmp/verrun-check && /tmp/verrun-check/bin/pip install dist/*.whl
cd /tmp && /tmp/verrun-check/bin/verrun --version  # from outside the source tree
```

CI runs the same on Python 3.11 and the newest Python, on Linux and macOS, and compares the installed files with the source. Check that it is green on the commit you tag.

### Check upgrades before publication

Use a disposable Git repository and synthetic providers. With the previous release, pause a managed feature before the first part, then repeat with queue progress saved. Run `verrun feature --resume` from the original checkout using the candidate. Check that unchanged settings work and changed settings stop before model calls.

Exercise both a pending Git update and an integrated first part (`tests/test_upgrade_delivery.py`). A version-only update must preserve the first commit. A change to enforcement must block stale approvals. A failed final acceptance program must leave the result branch absent. Document any required configuration, permission or approval changes in the release notes.

## GitHub release

```sh
git tag -a v0.8.0b7 -m "Verrun 0.8.0 beta 7"
git push origin v0.8.0b7
gh release create v0.8.0b7 --verify-tag dist/verrun-0.8.0b7-py3-none-any.whl dist/verrun-0.8.0b7.tar.gz --prerelease --title "Verrun 0.8.0 beta 7" --notes-file notes.md   # this version's section of CHANGELOG.md
```

From then on these work without PyPI:

```sh
pipx install git+https://github.com/verrun-dev/verrun@v0.8.0b7
uv tool install git+https://github.com/verrun-dev/verrun@v0.8.0b7
```

## PyPI

Once, by the owner: create the project `verrun` on PyPI with a trusted publisher for this repository (no API token is stored anywhere). Then, per release:

```sh
python3 -m pip install twine
python3 -m twine check dist/*
python3 -m twine upload dist/verrun-0.8.0b7*      # or a publish workflow using the trusted publisher
pipx install verrun && verrun --version
```

A version on PyPI can never be replaced. A fix is a new version.

## Homebrew tap

The tap is the repository `verrun-dev/homebrew-tap`, and `Formula/verrun.rb` in it is a copy of `packaging/homebrew/verrun.rb`. Per release, in a clone of the tap:

```sh
shasum -a 256 dist/verrun-0.8.0b7.tar.gz            # goes into sha256 in the formula. The URL is the same file in the GitHub release
brew tap verrun-dev/tap "$PWD"                    # the clone as the tap, so the formula is tested before it is pushed
brew install --build-from-source verrun-dev/tap/verrun && brew test verrun-dev/tap/verrun
brew audit --strict --online verrun-dev/tap/verrun
git commit -am "verrun 0.8.0b7" && git push
brew uninstall verrun && brew untap verrun-dev/tap && brew install verrun-dev/tap/verrun
"$(brew --prefix)/bin/verrun" --version           # the full path: another verrun earlier on PATH would answer instead
```

Building from source needs Command Line Tools that Homebrew accepts for the macOS version. The formula points at the release asset on
GitHub; once PyPI has the file, `url` can point there instead. Copy the formula back to
`packaging/homebrew/verrun.rb` so the two stay the same.

## Not part of a release

APT, Docker images, a server, a database, a GUI or a plugin framework.
