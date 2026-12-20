# Native test evidence

Run `verrun init`, inspect the proposed commands, then run `verrun check`. In an existing
project, `verrun init --review-checks` shows the differences before changing settings.
The same engine reads reports in RED, baseline checks and GREEN. A passing exit code
needs a nonempty report in each declared group, with no failures, errors or skips.
The regression that failed in RED must pass under the same identity in GREEN.

## Configuration

Set `report_format` independently in `[quality.red]` and each `[[quality.checks]]` table.
The default is `"junit"` for XML. Other options are `"go_json"` for newline-delimited
JSON (`.json`, `.jsonl` or `.ndjson`) and `"trx"` for `.trx` files. Normal report paths
are inside the configured build outputs. To capture command output, set `report_stdout`
to exactly the same path as the command's sole report. Wildcards and substitutions
are disallowed for that path. Verrun writes the fresh stream atomically before reading it.

Nested XML suites can mix child suites and direct cases. Each suite's required
`tests`, `failures` and `errors` counters cover the entire subtree. Verrun checks
each total against observed results, counts each case once and preserves the suite
path in its identity. Unowned failures, contradictory totals and retry outcomes
block verification. XML declarations containing a DTD are refused.

## Go

Choose the Go starter or open a single module containing `go.mod`, production code
and `*_test.go` files. Both phases run `go test -json -count=1 -mod=readonly ./...`.
The [event stream](https://pkg.go.dev/cmd/test2json) identifies tests by package and name.
A package or build failure without an assertion counts as an error. Put the RED
marker in a direct `t.Error` or `t.Fatal` message in the approved file. Its source
line and the module path in `source_prefix` establish ownership. Helper-only failures
and cascading subtest failures without a source location cannot establish RED.
The module and compiler caches use separate project-local folders.

Files directly at the repository root are individually listed in the workspace.
`classification.production_files` explicitly names root source files that the
production writer may edit. Rerun the settings review after adding root files.
Multi-module workspaces and vendored dependencies require manual configuration.

## C# and .NET

Use SDK-style C# projects in separate folders, one test project with a single target
framework, and the [VSTest runner](https://learn.microsoft.com/en-us/dotnet/core/tools/dotnet-test-vstest).
The proposal runs the test project directly with the built-in TRX logger, including
when a solution exists. Use a unique test class name matching its filename and the
fully qualified class as the RED suite. The test runner must expose its class and
method in the result or test definition. Custom display names can require explicit
configuration. `NotExecuted` cases count as skipped even if the SDK's `notExecuted`
counter is zero. Total, executed and individual outcomes must agree.

## Rust

The proposal supports one Cargo package, a tracked `Cargo.lock`, production code
under `src/` and separate integration targets in `tests/NAME.rs`. Move tests out of
inline `#[cfg(test)]` blocks before using them as RED tests. Install cargo-nextest
and add the following to `.config/nextest.toml` before running `verrun init`.

```toml
nextest-version = "0.9.143"

[profile.default.junit]
path = "tests.xml"
report-skipped = "all"
```

The [nextest XML settings](https://nexte.st/docs/machine-readable/junit/) require
an explicit choice to include skips. Use the default store and an unfiltered
default profile. Verrun selects the test binary for RED and runs the full nextest
profile for GREEN with retries disabled. The generated report lives under
`target/nextest/default/`. Install the toolchain and cargo-nextest where the
isolated build can find them without your normal home directory.
