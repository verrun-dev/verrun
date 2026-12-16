# Changelog

## Unreleased

- A formatting slip in a final reviewer's finding no longer stops the task: line breaks and tabs become spaces, a credential is redacted, and up to 50 findings of up to 2 000 characters are kept and counted in the verdict. The terminal shows the first 300 characters of each, blocking ones first, and says where the rest is. A finding with a wrong structure, an unknown severity, control characters or nothing left but a credential still stops the review. The changed rules change the policy hash: open tasks need a new baseline approval.
- A test correction can change a new test file with small edits. The earlier proposal of a test file that the task creates is kept and shown to its writer, also when a final review sends the tests back, so a large test file no longer has to be written again in full within the limit for new files. One edit with an empty before text still replaces the whole file. A test file that was there before the task works as before: its proposal is dropped, and its existing lines stay protected. The writer is now told what was dropped and must be sent again. The changed rules change the policy hash: open tasks need a new baseline approval.
- A writer's answer whose edits are too large, too many or wrongly formed goes back to that writer with the reason, within the correction and call limits, instead of stopping the task. Edits outside the approved scope, through a symlink, in a stage that changes no files or with credential-shaped text stop the task as before, also when the answer has a correctable error too. Credential-shaped text is now found in every part of an edit, not only in its `before` and `after` text.
- A plan now declares the files it writes. The planner and the orchestrator return `plan_files`, one path and change (`create`, `modify`, `add_tests` or `change_tests`) per file, and the controller checks that declaration before every plan review instead of reading the plan's prose. A file outside the approved scope, a change to existing test lines or an empty declaration stops the plan before any reviewer is called, with every such file named. Plan reviewers compare the declaration with the plan text. A plan without a declaration is checked as before. The new prompts and the change to `intake.py` change the policy hash, so open tasks on an upgraded engine need a new baseline approval.
- The final code reviewer can suggest up to two project conventions in the existing review call. They stay pending in local task evidence and appear in `verrun report ID`. Verrun leaves `AGENTS.md` unchanged. The new prompt and validation rules change the policy hash. Open tasks need `approve ID --baseline` after an upgrade.

- Verrun’s own isolated build now includes the documentation instructions its package test reads. This workspace change requires a new baseline for open tasks in this repository.
- `verrun report ID` now shows tokens by role alongside provider totals. The JSON benchmark adds `tokens_by_role` and keeps `tokens` grouped by provider.
- In this repository, documentation tasks have dedicated writing instructions, a document-only scope and a factual review against the source. These project instructions change the policy hash for tasks on Verrun itself.
- The refiner distinguishes internal implementation choices from design decisions when recommending Fast. The prompt changes the policy hash. Open tasks on an upgraded engine need a new baseline approval.
- Developing Verrun with Verrun no longer needs a second repository: the settings are in `.verrun/` here, so an installed release runs a task on Verrun in this checkout, on the ordinary paths `src/` and `tests/`. `docs/DOGFOODING.md` has the checks that the controller is the installed release and not this checkout. `profiles/verrun-engine/` moved to `.verrun/`, and the source distribution leaves out `.verrun/local/` and `.verrun/verrun.local.toml`.
- `verrun status ID` shows the subscription limits Claude reported with the task's last call: the five-hour and seven-day windows, when each resets, and whether extra usage is off. They come from the output of the call itself: no extra call, no credential read. Only an explicit `rejected` status with a future reset blocks a call before it starts. The stop shows the reset time and consumes no approved call. No controller module an approval depends on changed, so open tasks keep their policy hash.

## 0.1.1 (preview), 2026-12-12

- Every role gets the project's `AGENTS.md` in its prompt, up to 4096 bytes, marked as the project's own text that changes no rule, verdict or scope. A longer file is cut with a notice; a missing, empty or linked file leaves the prompt as it was. Credential-shaped text is replaced before the cut. The refiner keeps its excerpts as well. A task keeps the text it got with its baseline, through every stage and after `resume`, and takes the file again only with a new baseline; a task approved before this version gets none until then.
- Two new prompt files change the policy hash: a task that was open before this needs `approve ID --baseline` once.
- The shared defaults review on `claude-opus-5-5` instead of `claude-fable-5-2` (architect, code reviewer, security reviewer, still with effort high). On Claude plans Fable has a tighter allowance of its own, and three review roles used it up on ordinary tasks. A project that wants Fable names it per role in `.verrun/verrun.local.toml`; to save quota, set the reviewers to `claude-sonnet-5-5` there. The settings are part of the policy hash: an open task on the defaults needs `approve ID --baseline` once.
- An edit to a file outside the approved scope is refused with the file's name in the message.
- A heuristic preflight check of the plan, before any reviewer is called: a plan that names a new file outside the approved scope stops, with the file named. It reads the plan's text without a model and counts a path only where the plan marks it as new ("create", "new file", "(new)") and the path is neither in the repository nor among the approved files. It is not a full scope validation: a plan that changes an existing file outside the scope, or names a new file some other way, passes it. The edit contract is unchanged and still refuses every edit outside the approved files.
- The self-hosting profile lets a task be approved to change the engine's prompt wording: `.txt` under `engine/src/verrun/prompts`, and no other text file.
- README and roadmap for the launch: Homebrew first under Install, status badges, one subscription is enough, an excerpt of a whole run, what RED, independent review and "not a sandbox" mean, and the next steps in order.

## 0.1.0 (preview), 2026-12-12

The first version under the name Verrun and as an installable package. Before this the tool was "AI Software Factory" inside the httpkt repository; `docs/MIGRATING.md` says what changed and what does not carry over.

- The command `verrun`, Python 3.11+, standard library only.
- `verrun init` proposes build and test settings for Maven projects and for Python projects tested with `unittest`, written only after a yes at a terminal, or with `init --accept-proposal` where nobody can answer.
- `verrun setup --provider codex|claude|gemini` puts every role on one signed-in provider, for an owner with one subscription or a project kept to one. The proposed roles and models are shown before anything is written, and it needs a terminal. Reviews then run in separate sessions of that provider, not in separate providers; `verrun models` and the scope approval say which applies. A role moved to Gemini uses the model's preset and does not keep the effort it had.
- Fast and Standard pipelines, hard model-call budgets, executed RED and GREEN checks, independent reviews, approvals bound to the exact scope and candidate, checkpoints, local commits on `verrun/<ID>`. No merge, no push, no API keys.

Fixed after the first run with real models on another project:

- `init` writes a draft as Markdown when the model returns it as a quoted JSON string, and refuses one that is still a single line of escapes.
- A document `init` writes is added to `[workspace].files` and `[classification].documentation_files` in the settings it proposed. Settings someone has edited are left alone, with a note on what to add.
- A model remembered for `init` no longer makes `setup` skip the question about which providers to use.
- `refine` reads a file named with a `..` detour under its plain path. Files a writer may change must still be exact, and a path that leaves the repository is refused.
- `resume ID --auto` refines a task that is not refined yet, as `new --auto` does.
- The plan and review prompts say that the stage changes no files. Edits returned there are refused with a message that says so.
- A commit in a project with its code straight under `src` gets no scope: `feat: Add lookup`, not `feat(src): Add lookup`.
- After a stop at `--max-calls`, the text says to run the shown command with a higher limit.
- Reading the settings changed for the Gemini move, in a module the policy hash covers: a task that was open before this version needs `approve ID --baseline` once.
- The guide, the self-hosting profile and the tests use generic examples: nothing names the project Verrun grew up in.
