"""Yarn Classic and Berry projects with Vitest, including a TypeScript starter."""
import json
import re

from verrun.proposal_common import existing, starter_documents
from verrun.technologies._js import manifest, vitest

__all__ = ["recognise"]
ORDER = 40
STARTER_ORDER = 40
STARTER = "TypeScript with Yarn and Vitest"
BUILD_SCRIPT_LANGUAGES = ((".yarnrc.yml", "YAML"),)

CACHE = ".yarn/cache/"
BUILD_PATHS = (".yarn/install-state.gz", ".yarn/unplugged/")
PNP_FILES = (".pnp.cjs", ".pnp.loader.mjs", ".pnp.data.json")
YARN_CONFIG_FILES = ("package.json", "tsconfig.json", ".yarnrc.yml")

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


def _is_berry(package, tracked):
    if ".yarnrc.yml" in tracked or any(path.startswith(".yarn/releases/") for path in tracked):
        return True
    manager = package.get("packageManager")
    return isinstance(manager, str) and bool(re.match(r"yarn@(?:[2-9]|\d{2,})\.", manager))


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
    package = manifest(raw, "yarn", allow_script=True)
    if not isinstance(package, dict):
        return package
    berry = _is_berry(package, tracked)
    # Zero-Installs stores its dependencies in Git. Keep those archives in the
    # verified workspace and let the project choose its own cache location.
    zero_install = berry and any(path.startswith(CACHE) and path.endswith(".zip") for path in tracked)
    cache_output = [] if zero_install else [CACHE]
    cache_env = {}
    if not zero_install:
        cache_env["YARN_CACHE_FOLDER"] = "yarn"
    if berry:
        # Even a repository tracking archives may still use Berry's default global
        # cache. Keep it available after the install step loses its temporary HOME.
        cache_env["YARN_GLOBAL_FOLDER"] = "yarn-global"
    cache_env["COREPACK_HOME"] = "corepack"
    build_paths = [*cache_output, *BUILD_PATHS]
    if berry:
        build_paths.append(".yarn/build-state.yml")
        build_paths.extend("./" + name for name in PNP_FILES)
    install_flag = "--immutable" if berry else "--frozen-lockfile" if locked else "--pure-lockfile"
    install_argv = ["yarn", "install", install_flag]
    inputs = [name for name in ("package.json", "yarn.lock", ".yarnrc.yml") if name in tracked]
    files = [*existing(root, YARN_CONFIG_FILES), "yarn.lock"]
    prefixes = []
    for prefix in (".yarn/releases/", ".yarn/patches/", ".yarn/plugins/"):
        if artifacts := sorted(name for name in tracked if name.startswith(prefix)):
            prefixes.append(prefix)
            inputs.extend(artifacts)
    if zero_install:
        prefixes.append(CACHE)
    reason = "yarn.lock and Vitest in package.json" if locked else "Yarn Classic starter with pinned direct dependencies"
    return vitest(root, names, project, tracked, variant="Yarn Berry" if berry else "Yarn Classic",
                  install=install_argv, inputs=inputs, runner=["yarn", "vitest"], cache=cache_env,
                  outputs=build_paths, files=files, extra_prefixes=prefixes, failures=["YN0028"], reason=reason)
