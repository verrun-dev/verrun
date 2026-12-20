"""Single-package Rust projects with named integration binaries and nextest XML."""
import re
import tomllib

from verrun.proposal_common import CUT, ROOT_FILES, array, classification, existing, header

__all__ = ["recognise"]
ORDER = 80
CONFIG = ".config/nextest.toml"
VERSION = "0.9.143"


def _table(text):
    if not text or CUT.search(text):
        return {}
    try:
        return tomllib.loads(text)
    except (ValueError, RecursionError):
        return {}


def _report(settings):
    # Older versions silently omit ignored tests. Keep the version floor in
    # project configuration so the command itself checks the installed runner.
    version = settings.get("nextest-version")
    if isinstance(version, dict):
        version = version.get("required")
    if (not isinstance(version, str) or not re.fullmatch(r"[0-9]{1,6}(\.[0-9]{1,6}){2}", version)
            or tuple(map(int, version.split("."))) < (0, 9, 143)):
        return None, f"{CONFIG} needs nextest-version = \"{VERSION}\" or newer to report skipped tests"
    profiles = settings.get("profile")
    profile = profiles.get("default") if isinstance(profiles, dict) else None
    if not isinstance(profile, dict) or "default-filter" in profile or "overrides" in profile or "store" in settings:
        return None, f"{CONFIG} needs an unfiltered default profile with the default store"
    report = profile.get("junit")
    if not isinstance(report, dict) or report.get("report-skipped") != "all":
        return None, f'{CONFIG} needs report-skipped = "all" under [profile.default.junit]'
    path = report.get("path")
    if not isinstance(path, str) or not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*\.xml", path):
        return None, f'{CONFIG} needs a simple XML filename as [profile.default.junit].path'
    return "target/nextest/default/" + path, None


def recognise(root, names, read, project, tracked):
    if "Cargo.toml" not in names:
        return None
    paths = set(names if tracked is None else tracked)
    manifest = _table(read("Cargo.toml"))
    if "workspace" in manifest or any(p.endswith("/Cargo.toml") for p in paths):
        return "a Cargo workspace needs per-package reports and separate test targets"
    package = manifest.get("package")
    if not isinstance(package, dict):
        return "its Cargo.toml must declare one readable [package]"
    if any(p.startswith("target/") for p in paths):
        return "the project tracks files under target/, where Cargo writes build output"
    tests = [p for p in paths if re.fullmatch(r"tests/[A-Za-z0-9_][A-Za-z0-9_-]*\.rs", p)]
    if not tests:
        return "separate tests/*.rs files are required because inline #[cfg(test)] tests share production files"
    if "test" in manifest or package.get("autotests") is False:
        return "its explicit Cargo targets need custom test-file ownership rules"
    if any(p.startswith("tests/") and p.endswith(".rs") and p not in tests for p in paths):
        return "the nextest proposal requires direct integration targets under tests/*.rs"
    if not any(p.startswith("src/") and p.endswith(".rs") for p in paths):
        return "its Rust package needs production files in src/"
    if "Cargo.lock" not in paths:
        return "commit Cargo.lock so nextest can use --locked without modifying the source copy"
    if CONFIG not in paths:
        return f"configure the native JUnit report in {CONFIG} as described in docs/evidence-formats.md"
    report, reason = _report(_table(read(CONFIG)))
    if reason:
        return reason
    files = ["Cargo.toml", "Cargo.lock", CONFIG, *existing(root, ROOT_FILES),
             *sorted(paths & {"build.rs", "rust-toolchain", "rust-toolchain.toml", ".cargo/config.toml"})]
    prefixes = ["src/", "tests/", *(folder for folder in ("examples/", "benches/")
                                  if any(p.startswith(folder) for p in paths))]
    green = ["cargo", "nextest", "run", "--profile", "default", "--locked", "--no-fail-fast", "--retries", "0"]
    red = [*green, "--test", "{class}"]
    lines = header(project) + [
        "[quality]", 'diff = ["git", "diff", "--check"]', 'build_directories = ["target"]',
        'cache_env = { CARGO_HOME = "cargo" }', 'runtime_programs = ["cargo-nextest", "rustc"]', "",
        "[quality.red]", f"argv = {array(red)}", f'reports = "{report}"', 'exit_code = 100',
        'selector_kind = "file_path"', 'report_identity = "binary_name"', 'failure_text = "attribute_or_body"',
        'failure_types = ["test failure", "test failure with exit code 101"]',
        'suite = "the direct integration target file tests/NAME.rs"',
        'assertion = "a Rust assertion macro in a separate integration test"',
        'example = \'assert_eq!(actual, expected, "{marker} unexpected total")\'', "",
        "[[quality.checks]]", 'name = "NEXTEST"', f"argv = {array(green)}",
        f'reports = {{ tests = "{report}" }}', "",
        "[workspace]", f"files = {array(files)}", f"prefixes = {array(prefixes)}", "",
        *classification(root, [".rs"], ["src"], ["tests"]),
    ]
    return {"shape": "a Rust package tested with cargo nextest", "text": "\n".join(lines) + "\n",
            "evidence": [f"{len(tests)} integration targets in tests/ alongside Cargo.toml and Cargo.lock",
                         f"{CONFIG} sets the XML report at {report}"],
            "commands": [" ".join(green)]}
