"""Yarn Classic and Berry projects with Vitest, including a TypeScript starter."""
import json
from pathlib import Path
import re

from verrun.proposal_common import ROOT_FILES, array, existing, header, starter_documents

__all__ = ["recognise"]
ORDER = 40
STARTER_ORDER = 40
STARTER = "TypeScript with Yarn and Vitest"
BUILD_SCRIPT_LANGUAGES = ((".yarnrc.yml", "YAML"),)

SOURCE_EXTENSIONS = (".ts", ".tsx", ".js", ".jsx", ".mts", ".cts", ".mjs", ".cjs")
TEST_PATTERN_RX = re.compile(r"\.(test|spec)\.(?:[cm]?[jt]sx?)$")
RUNNER_CONFIG = re.compile(r"(?:vite|vitest)\.config\.[cm]?[jt]s")
DEFAULT_BUILD_DIRS = ("node_modules", "coverage")
CACHE = ".yarn/cache/"
BUILD_PATHS = (".yarn/install-state.gz", ".yarn/unplugged/")
PNP_FILES = (".pnp.cjs", ".pnp.loader.mjs", ".pnp.data.json")
YARN_CONFIG_FILES = ("package.json", "tsconfig.json", ".yarnrc.yml")
INSTALL_FAILURE_OUTPUT = ("ENOTFOUND", "EAI_AGAIN", "ETIMEDOUT", "ECONNREFUSED", "YN0028")

STARTER_PACKAGE_JSON = {
    "name": "starter",
    "private": True,
    "type": "module",
    "packageManager": "yarn@1.22.22",
    "scripts": {
        "test": "vitest run",
    },
    "devDependencies": {
        "typescript": "5.6.3",
        "vitest": "2.1.9",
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
STARTER_GITIGNORE = "node_modules/\ncoverage/\nreports/\n.yarn/cache/\n.yarn/install-state.gz\n.yarn/unplugged/\n"


def _package(project):
    name = re.sub(r"[^a-z0-9._-]+", "-", project.lower()).strip("-._")[:214] or "starter"
    return {**STARTER_PACKAGE_JSON, "name": name}


def starter(project, about):
    """A minimal TypeScript project tested with Yarn and Vitest. Nothing is written here."""
    files = {
        "package.json": json.dumps(_package(project), indent=2) + "\n",
        "tsconfig.json": json.dumps(STARTER_TSCONFIG, indent=2) + "\n",
        "src/words.ts": STARTER_WORDS,
        "src/words.test.ts": STARTER_WORDS_TEST,
    }
    return tuple(files), {
        **files,
        ".gitignore": STARTER_GITIGNORE,
        **starter_documents(project, about, "src/", "src/*.test.ts", "yarn install && yarn test",
                            "node_modules/, coverage/, reports/ and .yarn/cache/"),
    }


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
    return isinstance(manager, str) and bool(re.match(r"yarn@(?:[2-9]|\d{2,})\.", manager))


def _test_patterns(tests):
    return sorted({"*" + TEST_PATTERN_RX.search(name).group() for name in tests})


def recognise(root, names, read, project, tracked):
    if "package.json" not in names:
        return None
    tracked = set(names if tracked is None else tracked)
    locked = "yarn.lock" in tracked
    raw = read("package.json")
    if raw is None:
        return None
    # Only the exact starter can install without a lock. A placeholder lock cannot
    # satisfy a frozen install and a normal install would modify the source copy.
    if not locked and (raw != json.dumps(_package(project), indent=2) + "\n"
                       or not {"src/words.ts", "src/words.test.ts", "tsconfig.json"} <= set(names)
                       or any((root / path).exists() or (root / path).is_symlink()
                              for path in ("yarn.lock", ".yarnrc.yml", "package-lock.json", "pnpm-lock.yaml"))):
        return None
    try:
        package = json.loads(raw)
    except ValueError:
        return "its package.json could not be parsed as JSON"
    if not isinstance(package, dict):
        return "its package.json is not a JSON object"
    if not _uses_vitest(package):
        return "it uses Yarn, and so far Verrun verifies Yarn projects tested with Vitest"
    runner_configs = [name for name in names if RUNNER_CONFIG.fullmatch(name)]
    code = [name for name in names if name.endswith(SOURCE_EXTENSIONS) and not name.startswith(".yarn/")
            and name not in runner_configs and name not in PNP_FILES]
    tests = [name for name in code if TEST_PATTERN_RX.search(name)]
    if not tests:
        return "its Yarn and Vitest project has no *.test.* or *.spec.* files"
    sources = [name for name in code if name not in tests]
    if not sources or any("/" not in name for name in sources):
        return "its Yarn and Vitest project has no separate source folder"
    if any("node_modules" in Path(name).parts for name in tracked):
        return "it tracks files under node_modules/, where Yarn installs dependencies"
    build_dirs = [folder for folder in DEFAULT_BUILD_DIRS
                  if not any(folder in Path(name).parts for name in tracked)]
    if any(name.startswith("reports/") for name in tracked):
        return "it keeps files in reports/, where the test reports would be written"
    production = sorted({name.split("/", 1)[0] for name in sources})
    test_dirs = sorted({name.split("/", 1)[0] for name in tests
                        if "/" in name and name.split("/", 1)[0] not in production})
    patterns = _test_patterns(tests)
    extensions = [ext for ext in SOURCE_EXTENSIONS if any(name.endswith(ext) for name in code)]
    berry = _is_berry(package, tracked)
    # Zero-Installs stores its dependencies in Git. Keep those archives in the
    # verified workspace and let the project choose its own cache location.
    zero_install = berry and any(path.startswith(CACHE) and path.endswith(".zip") for path in tracked)
    cache_output = [] if zero_install else [CACHE]
    cache_env = []
    if not zero_install:
        cache_env.append('YARN_CACHE_FOLDER = "yarn"')
    if berry:
        # Even a repository tracking archives may still use Berry's default global
        # cache. Keep it available after the install step loses its temporary HOME.
        cache_env.append('YARN_GLOBAL_FOLDER = "yarn-global"')
    cache_env.append('COREPACK_HOME = "corepack"')
    build_paths = [*cache_output, *BUILD_PATHS]
    if berry:
        build_paths.append(".yarn/build-state.yml")
        build_paths.extend("./" + name for name in PNP_FILES)
    outputs = ["node_modules/", *(name.removeprefix("./") for name in build_paths)]
    build_paths.append("reports/")
    install_flag = "--immutable" if berry else "--frozen-lockfile" if locked else "--pure-lockfile"
    install_argv = ["yarn", "install", install_flag]
    red_argv = ["yarn", "vitest", "run", "{test_file}", "--reporter=junit", "--outputFile=reports/red.xml"]
    green_argv = ["yarn", "vitest", "run", "--reporter=junit", "--outputFile=reports/junit.xml"]
    inputs = [name for name in ("package.json", "yarn.lock", ".yarnrc.yml") if name in tracked]
    workspace_files = list(dict.fromkeys([
        *existing(root, ROOT_FILES),
        *existing(root, YARN_CONFIG_FILES),
        *runner_configs, *(name for name in tests if "/" not in name), "yarn.lock",
    ]))
    prefixes = [top + "/" for top in dict.fromkeys([*production, *test_dirs])]
    for prefix in (".yarn/releases/", ".yarn/patches/", ".yarn/plugins/"):
        if artifacts := sorted(name for name in tracked if name.startswith(prefix)):
            prefixes.append(prefix)
            inputs.extend(artifacts)
    if zero_install:
        prefixes.append(CACHE)
    docs = ["README.md", *existing(root, ("AGENTS.md", "CHANGELOG.md"))]
    lines = header(project) + [
        "[quality]",
        'diff = ["git", "diff", "--check"]',
        f"build_directories = {array(build_dirs)}",
        f"build_paths = {array(build_paths)}",
        'runtime_programs = ["node", "yarn"]',
        "cache_env = { " + ", ".join(cache_env) + " }",
        "",
        "[[quality.prepare]]",
        'name = "YARN-INSTALL"',
        f"argv = {array(install_argv)}",
        f"inputs = {array(inputs)}",
        f"outputs = {array(outputs)}",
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
            ("yarn.lock and Vitest in package.json" if locked else "Yarn Classic starter with pinned direct dependencies")
            + f" · {len(tests)} test file{'s' * (len(tests) > 1)} matched",
            f"{variant} install uses {install_flag}; JUnit reports go to reports/",
        ],
        "commands": [" ".join(green_argv)],
    }
