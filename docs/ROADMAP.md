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
the right implementation. The [Startlån pilots](startlaan.md) record a real feature and
a refactoring. The independent checks there ran after delivery.

### Evidence for a feature

A passing build establishes what ran. A missing test promised in a reviewed plan needs a correction.
An unchanged implementation file can be intentional, so [final approval](guide.md#approvals) calls it
out for inspection. A requirement missed during refinement can pass both controls. For a large change,
keep acceptance examples outside the writer's feedback and rerun them on the assembled feature.
For ordering and source prerequisites, see [offline batch checks](controller.md#offline-batch-checks).

### Measure the next change

Use a new checkout for each trial and record the engine version, source commit, provider versions
and [result report](guide.md#one-receipt-for-the-whole-request). Repeat both Startlån requests
with real providers on the release candidate. Keep the following work in this roadmap.

| Area | Next experiment | Pass condition |
| --- | --- | --- |
| First request | Start with a brief alone in a clean clone. Decline a permission, then continue after committing the shared settings. | No lost brief or duplicate planning call. Show one next command and count setup, plan confirmation, separate build questions and actual stops individually. |
| Larger requests | Pause between deliveries, close the terminal and resume by branch. Run two independent orders in separate checkouts. | Each report opens without its private clone. No references cross between orders. Keep each verified commit once and require fresh consent before running later code outside isolation. |
| Learning | Compare related and unrelated changes with local guidance enabled and disabled. Record corrections, calls, human questions and withheld test results. | Only relevant roles see fixed advice. No private diagnostics cross between tasks. Report improvements and regressions, including cases where advice made no difference. |
| Technology support | Run a mixed JVM and frontend example, then repeat the plugin checks for Go, Python and Rust. Remove one test report at a time. | The CLI and JSON agree on missing evidence. Each technology supplies its own results without changing approval policy. |
| Release | Install from Homebrew on clean macOS and Linux hosts and resume a task from the previous beta. | The same release passes both installs, a fresh run and the [upgrade checks](RELEASING.md#check-upgrades-before-publication). Unknown call outcomes and security findings still block unattended approval. |

### Learning and prompt design

[Local reminders](guide.md#learning-from-corrections) come from known events in the checkout.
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
