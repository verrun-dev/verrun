"""Shared JavaScript and TypeScript file discovery and Vitest evidence settings."""
import json
from pathlib import Path
import re

from verrun.proposal_common import ROOT_FILES, array, existing, header

SOURCE_EXTENSIONS = (".ts", ".tsx", ".js", ".jsx", ".mts", ".cts", ".mjs", ".cjs")
TEST_PATTERN_RX = re.compile(r"\.(test|spec)\.(?:[cm]?[jt]sx?)$")
RUNNER_CONFIG = re.compile(r"(?:vite|vitest)\.config\.[cm]?[jt]s")
TOOL_CONFIG = re.compile(r"(?:eslint|playwright)\.config\.[cm]?[jt]s")
INSTALL_FAILURES = ("ENOTFOUND", "EAI_AGAIN", "ETIMEDOUT", "ECONNREFUSED")


def manifest(raw, manager, *, allow_script=False):
    """A packageManager declaration disambiguates repositories with multiple lock files."""
    if raw is None:
        return None
    try:
        package = json.loads(raw)
    except ValueError:
        return "its package.json could not be parsed as JSON"
    if not isinstance(package, dict):
        return "its package.json is not a JSON object"
    if manager and "packageManager" in package and not str(package["packageManager"]).startswith(manager + "@"):
        return None
    for section in ("dependencies", "devDependencies"):
        deps = package.get(section)
        if isinstance(deps, dict) and "vitest" in deps:
            return package
    scripts = package.get("scripts")
    if allow_script and isinstance(scripts, dict) and any(
            isinstance(command, str) and "vitest" in command for command in scripts.values()):
        return package
    return f"its {manager} project needs Vitest in package.json"


def node_project(root, names, read, project, tracked, *, lock, install, cache, outputs=(), config=()):
    """Use the Vitest entry point installed from the project's lock. Never fetch a runner with npx."""
    tracked = set(names if tracked is None else tracked)
    if "package.json" not in names:
        return None
    manager = install[0]
    if lock not in tracked:
        # Emit the family-wide diagnostic once. A matching starter or another proposal takes precedence.
        locks = {"npm": "package-lock.json", "yarn": "yarn.lock", "pnpm": "pnpm-lock.yaml"}
        if manager == "npm" and not tracked.intersection(locks.values()):
            package = manifest(read("package.json"), None)
            if isinstance(package, dict):
                declared = str(package.get("packageManager", "")).split("@", 1)[0]
                wanted = locks.get(declared, "package-lock.json, yarn.lock or pnpm-lock.yaml")
                return f"package.json declares Vitest without a lockfile. Add {wanted} and run verrun init again"
        return None
    package = manifest(read("package.json"), manager)
    if not isinstance(package, dict):
        return package
    if package.get("workspaces") or any(name.endswith("/package.json") for name in tracked):
        return f"its {manager} workspace needs explicit checks for each package"
    if any(name.startswith(outputs) for name in tracked):
        return f"it tracks files where {manager} would store dependencies"
    inputs = ["package.json", lock, *(name for name in config if name in tracked)]
    return vitest(root, names, project, tracked, variant=manager, install=install, inputs=inputs,
                  runner=["node", "node_modules/vitest/vitest.mjs"], cache=cache, outputs=outputs,
                  files=[*inputs, *existing(root, ("tsconfig.json",))],
                  reason=f"{lock} and Vitest in package.json")


def vitest(root, names, project, tracked, *, variant, install, inputs, runner, cache, outputs, files,
           reason, extra_prefixes=(), failures=()):
    """The manager supplies its installation contract. File selection and reports stay identical."""
    runner_configs = [name for name in names if RUNNER_CONFIG.fullmatch(name)]
    code = [name for name in names if name.endswith(SOURCE_EXTENSIONS) and not name.startswith(".")
            and name not in runner_configs and not TOOL_CONFIG.fullmatch(name)]
    tests = [name for name in code if TEST_PATTERN_RX.search(name)]
    if not tests:
        return f"its {variant} and Vitest project has no *.test.* or *.spec.* files"
    test_set = set(tests)
    sources = [name for name in code if name not in test_set]
    if not sources or any("/" not in name for name in sources):
        return f"its {variant} and Vitest project has no separate source folder"
    if any("node_modules" in Path(name).parts for name in tracked):
        return "it tracks files under node_modules/, where dependencies are installed"
    build_dirs = ["node_modules"]
    if not any("coverage" in Path(name).parts for name in tracked):
        build_dirs.append("coverage")
    if any(name.startswith("reports/") for name in tracked):
        return "it keeps files in reports/, where the test reports would be written"
    production = sorted({name.split("/", 1)[0] for name in sources})
    test_dirs = sorted({name.split("/", 1)[0] for name in tests
                        if "/" in name and name.split("/", 1)[0] not in production})
    patterns = sorted({"*" + TEST_PATTERN_RX.search(name).group() for name in tests})
    extensions = [ext for ext in SOURCE_EXTENSIONS if any(name.endswith(ext) for name in code)]
    red_argv = [*runner, "run", "{test_file}", "--reporter=junit", "--outputFile=reports/red.xml"]
    green_argv = [*runner, "run", "--reporter=junit", "--outputFile=reports/junit.xml"]
    workspace_files = list(dict.fromkeys([
        *existing(root, ROOT_FILES), *files, *runner_configs, *(name for name in tests if "/" not in name),
    ]))
    prefixes = [top + "/" for top in dict.fromkeys([*production, *test_dirs])]
    prefixes.extend(extra_prefixes)
    build_paths = [*outputs, "reports/"]
    prepare_outputs = ["node_modules/", *(name.removeprefix("./") for name in outputs)]
    cache_env = [f'{key} = "{folder}"' for key, folder in cache.items()]
    docs = ["README.md", *existing(root, ("AGENTS.md", "CHANGELOG.md"))]
    lines = header(project) + [
        "[quality]",
        'diff = ["git", "diff", "--check"]',
        f"build_directories = {array(build_dirs)}",
        f"build_paths = {array(build_paths)}",
        f'runtime_programs = ["node", "{install[0]}"]',
        "cache_env = { " + ", ".join(cache_env) + " }",
        "",
        "[[quality.prepare]]",
        f'name = "{install[0].upper()}-INSTALL"',
        f"argv = {array(install)}",
        f"inputs = {array(inputs)}",
        f"outputs = {array(prepare_outputs)}",
        f"failure_output = {array([*INSTALL_FAILURES, *failures])}",
        "",
        "[quality.red]",
        f"argv = {array(red_argv)}",
        'reports = "reports/red.xml"',
        'selector_kind = "file_path"',
        'failure_text = "attribute_or_body"',
        'report_identity = "classname_path"',
        'suite = "the exact repository-relative test file"',
        'assertion = "a Vitest expect assertion"',
        'example = \'expect(actual, "{marker} reason").toBe(expected)\'',
        "",
        "[[quality.checks]]",
        'name = "VITEST"',
        f"argv = {array(green_argv)}",
        'reports = { tests = "reports/junit.xml" }',
        "",
        "[workspace]",
        f"files = {array(workspace_files)}",
        f"prefixes = {array(prefixes)}",
        "",
        "[classification]",
        f"source_extensions = {array(extensions)}",
        f"production_directories = {array(production)}",
        f"test_directories = {array(test_dirs)}",
        f"test_patterns = {array(patterns)}",
        'documentation_extensions = [".md"]',
        f"documentation_files = {array(docs)}",
        "documentation_directories = []",
    ]
    return {
        "shape": f"a TypeScript/JavaScript project using {variant} and Vitest",
        "text": "\n".join(lines) + "\n",
        "evidence": [
            f"{reason} · {len(tests)} test file{'s' * (len(tests) > 1)} matched",
            f"Install with {' '.join(install)}. JUnit reports go to reports/",
        ],
        "commands": [" ".join(green_argv)],
    }
