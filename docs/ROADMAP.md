# Roadmap

## What a 1.0 beta needs to demonstrate

A small bug fix should go from one request to a verified local commit without a detour. A feature
that spans several modules should leave the owner able to tell which requirements were exercised,
which changes depend on each other and where to resume. The following are acceptance goals.
Use the [changelog](../CHANGELOG.md) to check what has shipped.

| Priority | Test | What would count as success |
| --- | --- | --- |
| 1. Check the original request | Raise a free shipping threshold to 600. Try 599, 600 and 601. Save and reload the receipt. | An independent check catches an exclusive boundary or a price that was never stored, even when all writer tests pass. |
| 2. Recover without starting over | Interrupt a model call, a build and the step before the local commit. Start each case with the CLI and resume from a fresh terminal. | Keep approved work and usable evidence. Ask the owner about unknown call outcomes. A retry produces at most one verified commit. |
| 3. Deliver larger features | Split a change across an API, persistence and a caller. Try a stale dependency, a moved test and a retry after a timeout. | Check the source of each dependency and exercise the assembled result. A repeated request has only one effect. |
| 4. Make the first run clear | Try `init`, `setup` and `check` in a clean checkout and one with local settings. Test a declined permission, a mixed build and a missing input. | Each ending explains what was saved, what remains blocked and one command that makes progress. Retain the user's other settings. |
| 5. Learn from verified changes | Repeat related, unrelated and contradictory tasks in the same repository with and without lessons. | Reduce corrections and user questions without raising the rate of incorrect deliveries. Show the sample size and exceptions. |

### Reproduce the shipping check

Run the [shipping acceptance tests](../tests/test_shipping_acceptance.py) from the repository root
with `python3 -B -m unittest discover -s tests -p test_shipping_acceptance.py`.
These tests use simulated model responses and a local substitute for the sandbox. The project tests,
separate acceptance program, Git operations and report reload run for real in temporary repositories.

The writer checks 599 and 601. All three candidates pass. The owner supplies a committed
`--acceptance` program outside the writer's workspace. It also tries 600, then reads the saved fee
after each checkout. The feature runs this program in a fresh clone before returning a branch.

| Candidate | Independent result | What a new CLI process sees |
| --- | --- | --- |
| Free shipping only above 600 | Wrong fee at 600 | Paused, no result branch |
| Correct fee returned, previous fee still on disk | Saved receipt disagrees | Paused, no result branch |
| Free shipping from 600 and each fee saved | All three examples pass | Completed, one commit on the result branch |

This exercises the handoff to a separate owner check. It does not measure how often a model chooses
the right implementation. The [Startlån refactoring](startlaan.md) shows a real multi-provider run
with project checks and no separate acceptance program.

### Evidence for a feature

A passing build establishes what ran. A missing test promised in a reviewed plan needs a correction.
An unchanged implementation file can be intentional, so [final approval](guide.md#approvals) calls it
out for inspection. A requirement missed during refinement can pass both controls. For a large change,
keep acceptance examples outside the writer's feedback and rerun them on the assembled feature.
For ordering and source prerequisites, see [offline batch checks](controller.md#offline-batch-checks).

### Learning and prompt design

[Repository lessons](guide.md#repository-lessons) are small, human-approved pieces of advice. A rule
about one package belongs with that project's lessons. Stable instructions for all contributors belong
in `AGENTS.md`. Keep experimental observations separate from both. Count a useful outcome separately
from a prompt that included a lesson. Compare against simply reading the existing tests first.

Give each role the evidence it needs to decide. Compare complete rendered prompts on the same inputs.
Track bytes, actual model calls, retries and incorrect deliveries separately. Scripted responses are
useful for reproducing a failure. Confirm any claim about how often models avoid it with real runs.

### How to split the engine

Keep terminal presentation, workflow decisions and language-specific test evidence separate. For each
extraction, compare the old and new decisions on the same recorded inputs, including refusals and
interruptions. Keep the approval checks around the extracted code and verify that the installed package
includes it. See [what invalidates an approval](guide.md#what-invalidates-an-approval).

---

The following notes record the original preview plans. They describe what was known at the time.
For a later assessment, see the [December 24 review in Norwegian](VEIKART-2026-12-24.md).

## v0.1.0, released as a preview on 2026-12-12

Done: CI green on Python 3.11 and the newest, on Linux and macOS; one whole task with real models on another
project, run by the author; the tag and the GitHub release; the Homebrew tap, with the formula installed and
tested from it.

Still open from that list:

1. A run with a real provider by someone other than the author.
2. A run with real models of `setup --provider` and of `init --accept-proposal`, which came in after the pilot.
3. PyPI, as `docs/RELEASING.md` describes.

## v0.1.1, released as a preview on 2026-12-12

`AGENTS.md` in every role's prompt, kept per baseline; the name of a refused file in the message; a local check
that stops a plan which creates a file outside the approved scope before any reviewer is called; reviews on Opus
instead of Fable by default. `setup --provider` (one subscription for every role) and `init --accept-proposal`
were already in v0.1.0.

## v0.1.2, released as a preview on 2026-12-16

Verrun develops Verrun: the tasks from F002 on ran in this repository, most of them with `--auto`, and several were
finished by hand after they reached a limit. What they taught is most of this release: a refused edit goes back to
its writer with the reason, a plan declares the files it writes, review notes that do not block, stops when a
correction makes no progress, and evidence bound to the rules it was made with. New commands: `verrun check`,
`verrun suggest` and `verrun report --stats`. `init` proposes checks for a Gradle project with the wrapper.

## Priorities recorded at v0.1.2

1. **A run by someone other than the author.** Three to five people on their own projects with v0.1.2: where it
   stopped, what it cost in calls and what was unclear.
2. **Fewer calls for small tasks.** Fast as the route small tasks actually get. A plan whose declared files are
   outside the approved scope still stops the task; sending that finding to the plan's revision instead is the
   next step.
3. **Use from a phone.** With the remote tools that exist and the commands as they are; no app and no server.
4. **Gradle.** A proposal from `init` and a tested example, as for Maven. Delivered for a Java project with one
   Gradle project: init proposes the wrapper as the checks, and `verrun check` and the RED run are tried on a
   real build. Still open: a Kotlin project and a build with several projects tried the same way, a whole task
   in CI's fake-provider tests, and recognising a failed download as a blocked build environment.
5. **v0.2.0**, below.

Known limits that are not on that list: `main.py` and `workflow.py` are large and are split only when a change
is made harder by it; a change in how `codex`, `claude` or `agy` behave can break a run, and only the tests with
fake providers run in CI.

## Original proposal for v0.2.0 project conventions

A finished task sometimes teaches something the next task should know: a compatibility rule, a pitfall in the
build, a convention a reviewer had to enforce. Today that knowledge stays in the task's reports.

### Decisions

| | |
| --- | --- |
| Where it is kept | `.verrun/lessons.toml` in the project, in Git: one entry per lesson with a title, a rule, the roles it is for and the files it is about. First planned as a section of `AGENTS.md`; a file of its own lets each role get only the lessons for its files |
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

### What the code does today, checked on 2026-12-11 and 2026-12-12

Three things the design depends on are not there yet, and all belong to the work:

- **Delivered: agents get the start of `AGENTS.md`, since 2026-12-12.** Every role's prompt carries the first 4096 bytes
  of it (`agents_wording` in `workflow.py`). A task keeps the text it got with its baseline, also after `resume`, and
  takes the file again only with a new baseline. Still to settle: the section of learned conventions must be
  inside that limit or get its own.
- **No role gets the policies or the project instructions.** A prompt holds the engine's rules, the role's own
  file under `agents/`, the specification and the stage's context (`compact_prompt` in `workflow.py`).
  `PROJECT.md`, `WORKFLOW.md` and `policies/*.md` are part of the policy hash, so changing them invalidates
  approvals, but no model is given them. The default `agents/reviewer.md` asks for a review against "the
  policies" all the same. Decide which of them a role needs, give it those within the size limit, and make the
  role files name only what the role receives.
- **The final reviewer does not see earlier rounds.** It gets the candidate diff and the quality results
  (`workflow.py`). A lesson usually comes from a correction, so the reviewer needs a short account of what was
  corrected and why, taken from the evidence the task already stores, without another model call.

Also to settle in the design: the result schema is closed and every field is required for every stage
(`providers.py`), so the new field needs a schema for the final review alone. `providers.py` is a guarded module;
the release that adds this gives open tasks a new policy hash, once, and says so.

### Until then

A project rule reaches a model for certain only from the role's file: a project that wants its architecture
rules followed writes them in its own `.verrun/agents/architect.md` and `.verrun/agents/developer.md`, which
replace the engine's defaults of the same name.

## After v0.1.0: sharper default role instructions

The default role files say what each role delivers and where it may write, and little about what good work looks
like. Four of them get one or two sentences each, in one commit, when no task is open: the role files are part of
the policy hash.

| Role | To add |
| --- | --- |
| Developer | Follow the pattern of the code next to the change and reuse the helpers already there. Keep error handling explicit: no swallowed failures, no dependency or abstraction the task did not ask for |
| Architect | Flag abstraction the task does not need, hidden coupling, dependencies that point the wrong way and duplication of what exists |
| Tester | Tests stay deterministic, with no real network and no timing that can flake. One reason to fail per test, and no existing assertion is weakened |
| Final reviewer | Readability for the next person, dead code, error handling and departures from the project's conventions. Name only documents the reviewer is given |

The refiner, the orchestrator and the security reviewer stay as they are.

The defaults stay free of any one school of design. SOLID, domain-driven design and the like suit some projects
and mislead in others, such as infrastructure as code or a small script: a project that wants them says so in its
own files. The files stay short. Whether the longer ones give better candidates is not measured; try them on one
task before and after.

### How it should be built

By Verrun, on itself: an installed release runs the task in this repository, with the settings in `.verrun/` ([Developing Verrun with Verrun](DOGFOODING.md)).
