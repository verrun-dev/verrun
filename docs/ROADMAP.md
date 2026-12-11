# Roadmap

Nothing here is implemented. Until `v0.1.0` is released and has been tried on a real project, no feature is added.

## Before v0.1.0

1. CI green in this repository on Python 3.11 and the newest, on Linux and macOS.
2. One whole task with real models on a project other than the one Verrun grew up in.
3. Tag, GitHub release, PyPI and the Homebrew tap, as `docs/RELEASING.md` describes.

## v0.2.0: project conventions learned from verified runs

A finished task sometimes teaches something the next task should know: a compatibility rule, a pitfall in the
build, a convention a reviewer had to enforce. Today that knowledge stays in the task's reports.

### Decisions

| | |
| --- | --- |
| Where it is kept | A section "Learned project conventions" in the project's `AGENTS.md`, in Git, edited like any other text |
| Who proposes | The final reviewer, in the call it already makes: a field `learning_candidates`, an empty list by default |
| Extra model calls | None |
| Who decides | A person, always. No lesson is saved without a yes at a terminal |
| How many | At most two proposals per task; the section has a size limit |
| What it is | Advice to the agents, like the rest of `AGENTS.md`. Not policy, and not part of the policy hash |
| Not built | A database, retrieval, automatic learning, a separate command that calls a model |

Verrun adds the task ID itself. The model writes a title and one rule, nothing the engine already knows.

### What must hold

- No new model call, and no proposal after a trivial task that passed at once.
- Nothing is saved without explicit approval. Without a terminal, as in `--auto`, a proposal is kept in the
  task's local folder for later and never stops or changes the run.
- The verified candidate and its commit are never changed by a lesson.
- Saving a lesson does not weaken a baseline check, an existing approval or a security policy. A saved lesson is
  an ordinary change to a tracked file: other open tasks see a new baseline, as after any commit.
- A task uses the conventions as they were when it started, also after `resume`.
- No secrets and no raw logs in a lesson; the existing check for credential-shaped text applies.
- No duplicates and no unbounded growth.

### What the code does today, checked on 2026-12-11

Two things the design depends on are not there yet, and both belong to the work:

- **Agents do not get `AGENTS.md`.** Only the refiner sees it, and only as short excerpts around words that match
  the request (`intake.py`). The other roles get the specification, the role instruction, the file list and the
  plan; they may open `AGENTS.md` in their read-only copy, but nothing gives it to them. The section must be put
  into the prompt of every role that plans, writes or reviews, within a size limit.
- **The final reviewer does not see earlier rounds.** It gets the candidate diff and the quality results
  (`workflow.py`). A lesson usually comes from a correction, so the reviewer needs a short account of what was
  corrected and why, taken from the evidence the task already stores, without another model call.

Also to settle in the design: the result schema is closed and every field is required for every stage
(`providers.py`), so the new field needs a schema for the final review alone. `providers.py` is a guarded module;
the release that adds this gives open tasks a new policy hash, once, and says so.

### How it should be built

By Verrun, on itself, with the self-hosting profile in `profiles/verrun-engine/`.
