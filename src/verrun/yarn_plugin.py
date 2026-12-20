"""Staged proposal module for TypeScript/JavaScript projects using Yarn and Vitest.

Kept outside verrun/technologies/ on Wave 2 so existing technology discovery tests stay unchanged
until Wave 1 and Wave 2 are integrated. Uses only standard library modules and verrun.proposal_common,
and satisfies verrun.technologies.check_source().
"""
import json
from pathlib import Path
import re

from verrun.proposal_common import ROOT_FILES, array, existing, header, starter_documents

__all__ = ["recognise"]
ORDER = 40
STARTER_ORDER = 40
STARTER = "TypeScript with Yarn and Vitest"
BUILD_SCRIPT_LANGUAGES = ((".yarnrc.yml", "YAML"),)

SOURCE_EXTENSIONS = (".ts", ".tsx", ".js", ".jsx")
TEST_PATTERN_RX = re.compile(r"\.(test|spec)\.(?:[cm]?[jt]sx?)$")
DEFAULT_BUILD_DIRS = ("node_modules", "coverage")
BUILD_PATHS = (".yarn/cache/", ".yarn/install-state.gz", ".yarn/unplugged/", "reports/")
YARN_CONFIG_FILES = ("package.json", "tsconfig.json", ".yarnrc.yml")
INSTALL_FAILURE_OUTPUT = ("ENOTFOUND", "EAI_AGAIN", "ETIMEDOUT", "ECONNREFUSED", "YN0028")

STARTER_PACKAGE_JSON = {
    "name": "starter",
    "private": True,
    "type": "module",
    "packageManager": "yarn@4.5.0",
    "scripts": {
        "test": "vitest run",
    },
    "devDependencies": {
        "typescript": "^5.6.0",
        "vitest": "^2.1.0",
    },
}
STARTER_TSCONFIG = {
    "compilerOptions": {
        "target": "ES2022",
        "module": "ESNext",
        "moduleResolution": "Bundler",
        "strict": True,
        "noEmit": True,
    },
    "include": ["src"],
}
STARTER_WORDS = """export function wordCount(text: string): number {
  const trimmed = text.trim();
  return trimmed === "" ? 0 : trimmed.split(/\\s+/).length;
}
"""
STARTER_WORDS_TEST = """import { describe, expect, it } from "vitest";
import { wordCount } from "./words";

describe("wordCount", () => {
  it("counts words split on whitespace", () => {
    expect(wordCount("one two  three")).toBe(3);
  });
});
"""
STARTER_YARN_LOCK = "# yarn lockfile v1\n"
STARTER_YARNRC = "nodeLinker: node-modules\n"
STARTER_GITIGNORE = "node_modules/\ncoverage/\nreports/\n.yarn/cache/\n.yarn/install-state.gz\n.yarn/unplugged/\n"


def starter(project, about):
    """A minimal TypeScript project tested with Yarn and Vitest. Nothing is written here."""
    own = ("src/words.ts", "src/words.test.ts")
    package = {**STARTER_PACKAGE_JSON, "name": re.sub(r"[^a-z0-9._-]+", "-", project.lower()).strip("-") or "starter"}
    files = {
        "package.json": json.dumps(package, indent=2) + "\n",
        "yarn.lock": STARTER_YARN_LOCK,
        ".yarnrc.yml": STARTER_YARNRC,
        "tsconfig.json": json.dumps(STARTER_TSCONFIG, indent=2) + "\n",
        "src/words.ts": STARTER_WORDS,
        "src/words.test.ts": STARTER_WORDS_TEST,
        ".gitignore": STARTER_GITIGNORE,
        **starter_documents(project, about, "src/", "src/*.test.ts", "yarn vitest run",
                            "node_modules/, coverage/, reports/ and .yarn/cache/"),
    }
    return own, files


def _uses_vitest(package):
    for section in ("dependencies", "devDependencies"):
        deps = package.get(section)
        if isinstance(deps, dict) and "vitest" in deps:
            return True
    scripts = package.get("scripts")
    return isinstance(scripts, dict) and any(
        isinstance(command, str) and "vitest" in command for command in scripts.values()
    )


def _is_berry(package, tracked):
    if ".yarnrc.yml" in tracked or any(path.startswith(".yarn/releases/") for path in tracked):
        return True
    manager = package.get("packageManager")
    return isinstance(manager, str) and bool(re.match(r"yarn@[2-9]\.", manager))


def _test_patterns(tests):
    patterns = []
    for suffix in (".test.ts", ".spec.ts", ".test.tsx", ".spec.tsx", ".test.js", ".spec.js", ".test.jsx", ".spec.jsx"):
        if any(name.endswith(suffix) for name in tests):
            patterns.append(f"*{suffix}")
    return patterns


def recognise(root, names, read, project, tracked):
    if "package.json" not in names or "yarn.lock" not in tracked:
        return None
    raw = read("package.json")
    if raw is None:
        return None
    try:
        package = json.loads(raw)
    except ValueError:
        return "its package.json could not be parsed as JSON"
    if not isinstance(package, dict):
        return "its package.json is not a JSON object"
    if not _uses_vitest(package):
        return "it uses Yarn, and so far Verrun verifies Yarn projects tested with Vitest"
    code = [name for name in names if name.endswith(SOURCE_EXTENSIONS) and not name.startswith(".yarn/")]
    tests = [name for name in code if TEST_PATTERN_RX.search(name)]
    if not tests:
        return "its Yarn and Vitest project has no *.test.* or *.spec.* files"
    sources = [name for name in code if name not in tests]
    if not sources or any("/" not in name for name in sources):
        return "its Yarn and Vitest project has no separate source folder"
    build_dirs = [folder for folder in DEFAULT_BUILD_DIRS
                  if not any(folder in Path(name).parts for name in code)]
    if any(name.startswith("reports/") for name in names):
        return "it keeps files in reports/, where the test reports would be written"
    production = sorted({name.split("/", 1)[0] for name in sources})
    test_dirs = sorted({name.split("/", 1)[0] for name in tests
                        if "/" in name and name.split("/", 1)[0] not in production})
    patterns = _test_patterns(tests)
    extensions = [ext for ext in SOURCE_EXTENSIONS if any(name.endswith(ext) for name in code)]
    berry = _is_berry(package, tracked)
    install_flag = "--immutable" if berry else "--frozen-lockfile"
    install_argv = ["yarn", "install", install_flag]
    red_argv = ["yarn", "vitest", "run", "{test_file}", "--reporter=junit", "--outputFile=reports/red.xml"]
    green_argv = ["yarn", "vitest", "run", "--reporter=junit", "--outputFile=reports/junit.xml"]
    inputs = [name for name in ("package.json", "yarn.lock", ".yarnrc.yml") if name in tracked]
    workspace_files = list(dict.fromkeys([
        *existing(root, ROOT_FILES),
        *existing(root, YARN_CONFIG_FILES),
        "yarn.lock",
    ]))
    prefixes = [top + "/" for top in dict.fromkeys([*production, *test_dirs])]
    if any(path.startswith(".yarn/releases/") for path in tracked):
        prefixes.append(".yarn/releases/")
    docs = ["README.md", *existing(root, ("AGENTS.md", "CHANGELOG.md"))]
    lines = header(project) + [
        "[quality]",
        'diff = ["git", "diff", "--check"]',
        f"build_directories = {array(build_dirs)}",
        f"build_paths = {array(list(BUILD_PATHS))}",
        'runtime_programs = ["node", "yarn"]',
        'cache_env = { YARN_CACHE_FOLDER = "yarn", COREPACK_HOME = "corepack" }',
        "",
        "[[quality.prepare]]",
        'name = "YARN-INSTALL"',
        f"argv = {array(install_argv)}",
        f"inputs = {array(inputs)}",
        'outputs = ["node_modules/", ".yarn/cache/"]',
        f"failure_output = {array(list(INSTALL_FAILURE_OUTPUT))}",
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
    variant = "Yarn Berry" if berry else "Yarn Classic"
    return {
        "shape": f"a TypeScript/JavaScript project using {variant} and Vitest",
        "text": "\n".join(lines) + "\n",
        "evidence": [
            f"yarn.lock and package.json declare Vitest; {len(tests)} test file{'s' * (len(tests) > 1)} matched",
            f"{variant} install uses {install_flag}; JUnit reports go to reports/",
        ],
        "commands": [" ".join(green_argv)],
    }
