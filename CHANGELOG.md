# Changelog

## 0.1.0 (preview, not released yet)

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
