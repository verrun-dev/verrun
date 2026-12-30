# Draft a plan from Markdown

In a configured repository with a Git commit, run these commands at the repository root.
The first writes a new file. The second previews the plan. Neither registers a task, starts
a build or calls a model.

```sh
verrun feature --file REQUEST.md --draft-plan PLAN.json --kind refactor
verrun feature --plan PLAN.json --kind refactor
```

Omit `--kind refactor` for a new feature. The kind belongs to the command, so repeat it
when you preview and prepare a refactoring. Use `--json` to get the draft summary as JSON.

## Example REQUEST.md

Choose exact paths in your project's configured workspace. For a Python project with
source in `src/` and tests in `tests/`, a request could look like this.

```md
# Keep the public total API stable

## Add an amount type
Preserve sums above 2,147,483,647.
- src/amount.py
- tests/test_amount.py

## Migrate the calculator
Use the new amount type without changing rounding.
- src/calc.py
- tests/test_calc.py
```

Use one `##` heading per part in delivery order. Each `- ` line lists one existing or new
file, optionally in backticks. Include both implementation and test paths in every part.
Use paragraphs for notes. Text before the first part applies to all parts. The input is
UTF-8 Markdown up to 32 KiB. Leave out fenced code and wildcards.

The draft infers test files from project rules, assigns one requirement ID per part and
marks existing and reused files in `carries`. Each part requires the preceding part's
source and the latest writer of any reused file. Verrun checks the draft with the same
validator as `feature --plan`. It creates a new JSON file in an existing directory under
the repository root. Hidden paths, symlinks and existing files are refused.

Review the order, coverage, file lists and tests. Adjust the JSON if parts share requirements
or need different dependencies. Preview again after editing. File validation cannot establish
that a test proves its requirement. Preparation still needs your committed acceptance check.
