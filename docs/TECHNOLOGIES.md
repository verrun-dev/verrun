# Adding a technology to init's proposals

init proposes a `verrun.toml` for a repository it recognises. Each technology is one module in `src/verrun`:
`proposal_maven.py`, `proposal_gradle.py` and `proposal_python.py`. What at least two of them use is in
`proposal_common.py`. There is no subfolder: `engine_identity` counts only the `.py` files directly in `src/verrun`.

## What a module gets and returns

A module has one public function, `recognise(root, names, read, project, tracked)`, and `__all__ = ["recognise"]`. It may also have a `starter`, described below; `recognise` stays the only exported name.

- `root`: the repository folder, as a `Path`.
- `names`: the files Git tracks or would track that init may read.
- `read`: `read(name)` gives the text of a file. A long file is cut, and the text then ends in a
  `[... cut at N bytes]` marker: a module that needs the whole file must look for it, as the Gradle module does.
  It gives None for a symlink, binary data or text that looks like a credential. Treat None as unreadable.
- `project`: the project name, taken from the folder name.
- `tracked`: every file Git tracks or would track, or None. Ignore it when you do not need it.

It returns one of three things:

- a dict with `shape`, `text`, `evidence` and `commands`: the proposal;
- a sentence with the reason there is no proposal, which init shows to the person;
- None, when the repository is not of this technology and there is nothing to say.

## What a module may do

A module only proposes. It runs no command and writes no file; `starter` only returns text. A person accepts the proposal, at a terminal or
with `verrun init --accept-proposal`.
The engine alone runs the commands and judges RED and GREEN.

A module may also have `starter(project, about)` and a `STARTER` label, for `init` in an empty repository. `starter` returns the files it owns and every file as text: a source file, one passing test, a build file if the technology needs one and a `.gitignore` for its build output. The project must be recognised by the module's own `recognise`. The text lives in the module, shared parts in `proposal_common`, and `init` lists the module in `STARTERS` by hand.

A module imports only the standard library and `proposal_common`. The import test also rejects `subprocess`,
`importlib` and `__import__`, although the first two are standard library, because a module runs no command and
imports nothing by name. A helper moves into `proposal_common` only when two modules use it.

## Where it is listed, and why order matters

Add the function by hand to the tuple `TECHNOLOGIES` in `src/verrun/proposal.py`. No folder is scanned.
`propose` tries the functions in order: the first dict is the proposal, each sentence becomes part of the reason,
and None adds nothing. A repository that fits two technologies gets the first one's proposal, so put a technology
that is easy to confuse with another after it. Gradle is last for that reason.

## The tests a new technology needs

- Proposal tests like those in `tests/test_proposal.py`: one for the dict, one for each sentence it can return,
  and one for None.
- An entry for the module in `tests/test_technologies.py`: the order of `TECHNOLOGIES`, the five parameters, the
  imports and `__all__`.

## The RED test file and the suite

RED needs a report whose suite matches the approved test file, and GREEN must report the same test under the same
module, suite, class and name. Both must write JUnit XML. Using one runner for both is the simplest way.
A proposal alone cannot add a technology whose reports do not do this. pytest is one: it names every suite
`pytest`, so the suite does not match a test file.
