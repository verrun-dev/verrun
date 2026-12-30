# Check an existing JVM consumer

Use this optional check for a trusted project with a classpath build and an installed JDK.
The first example targets a Maven reactor. The project supplies its own frozen artifacts.
The checker never downloads dependencies, compiles consumers or resolves transitive libraries.

## Project configuration

For the standard or fast pipeline, put this check **after** an existing check named
`BUILD` that packages the candidate on Java 21. Set `require_all_java_versions = true`
in `[quality]`. Include `target` in `build_directories`. Include the entire `compat/`
folder in `[workspace].prefixes` and keep it outside the writer directories. Review the old
JARs before adding them. The consumer runs code with the same permissions as the other checks.

```toml
[[quality.checks]]
name = "BINARY-COMPAT"
needs = "BUILD"
java = 21
when = "production"
argv = ["python3", "-I", "-B", "{engine_jvm_abi}", "compat/spec.json"]
```

In candidate GREEN, `when = "production"` skips this step on tasks with no production
change. A full `verrun check` runs it. A warm precheck can reuse that source evidence.
The explicit build and the candidate still need their own evidence. No extra check is
added to projects without this configuration.

## Freeze the inputs

Build the supported release once. Compile each client against that release and package
the resulting class files as a JAR. For a Kotlin client, include the matching standard
library in the runtime list. Preserve the jars, record their SHA-256 digests and commit
the manifest with the files. Replace each placeholder below with 64 lowercase hex digits.

```json
{
  "baseline": {"compat/api-v1.jar": "BASELINE_SHA256"},
  "consumers": {"compat/old-clients.jar": "CONSUMERS_SHA256"},
  "runtime": {"compat/stdlib.jar": "STDLIB_SHA256"},
  "candidate": ["api/target/api-v2.jar", "core/target/core-v2.jar"],
  "probes": [
    {"main": "JavaClient", "expected": "84"},
    {"main": "KotlinClientKt", "expected": "Hi world"}
  ]
}
```

The two classpaths contain the clients, then exactly one library set, then the
runtime jars in manifest order. Use an empty object for a Java-only runtime with
no third-party dependencies. Do not put an old library among the runtime dependencies.
The checker rejects overlapping classes on one classpath, manifest classpath
extensions and versioned classes. The input filenames must be plain relative paths.
Use separate fixtures when a method exists in only some supported releases.

## Interpret a result

For a configured project, the checker runs each old client against both versions.
It requires a zero exit code and exact standard output, allowing one trailing newline.
It also compares exported classes, public and protected members, JVM descriptors,
static dispatch and generated methods visible to `javap -protected -s`, including
Kotlin default-argument helpers. The checks cover binary linkage and the specific
behaviors exercised. They do not establish source compatibility, general behavioral
equivalence, Kotlin metadata semantics, inherited member resolution or module-path
compatibility. A changed declaration can fail conservatively even if an inherited
replacement would still work.

The named gate records input, tool, verifier and output hashes. GREEN ties its log to
the candidate, policy and baseline using the ordinary checkpoint. Inspect the gate in
`verrun check --json`, task status, the report and the final review. A required failed
or missing gate cannot be accepted as an external evidence gap. A saved log is
tamper-evident relative to the trusted checkpoint. Its digest alone cannot authenticate a publisher.

When the exact built artifacts are still available, run the checker from the same
engine revision in the build root to compare their hashes with a saved stdout log.

```sh
python3 -I -B /path/to/src/verrun/verification/jvm_abi.py compat/spec.json --verify /path/to/BINARY-COMPAT.stdout.log
```

## Repeat the offline trial

Run from a Verrun source checkout on JDK 21 with `JAVA_HOME` set, `mvn` 3.9 and
`kotlinc` on PATH. The local Maven repository must already contain the versions in
`PLUGINS` in the trial script and their dependencies. The destination must be new.

```sh
python3 -B tests/run_jvm_abi.py build/abi-trial
```

The script compiles two versions of the Kotlin fixture with the local compiler, packages
them with Java classes using Maven offline and compiles each consumer once before building
the candidate. Expected failures are checked for their specific error. Inspect
`results.json` and `evidence/gate.json`. This opt-in trial is separate from unittest discovery.
