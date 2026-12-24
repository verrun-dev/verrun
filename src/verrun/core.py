import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import tempfile
import tomllib
from datetime import datetime, timezone

from . import progress
from .cli import cli
from .classification import file_rules
from .evidence import DEFAULT_FORMAT, REPORT_SUFFIXES
from .evidence.groups import group_conflict
from .build_profiles import BUILD_TOOLS
from .provider_contract import CLI_INTERFACES, valid_local, valid_model
from .test_selectors import SELECTOR_KINDS


class VerrunError(Exception):
    pass


class Blocked(VerrunError):
    pass


def require(condition, message):
    if not condition:
        raise Blocked(message)


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def json_sha(value):
    return sha(json.dumps(value, sort_keys=True, ensure_ascii=True).encode())


def relative_path(value):
    require(isinstance(value, str) and value and "\\" not in value, "Invalid repository path")
    path = PurePosixPath(value)
    require(not path.is_absolute() and str(path) == value
            and all(part not in {".", "..", ".git"} and not part.startswith(".env")
                    for part in path.parts), f"Invalid repository path: {value!r}")
    return path


QUALITY_KEYS = {"diff", "modules", "checks", "red", "build_directories", "cache_env", "require_all_java_versions",
                "jdk_homes", "derived", "build_paths", "runtime_programs", "prepare", "migrations",
                "integration_reports", "test_classes"}
DERIVED_KEYS = {"name", "argv", "paths"}
PREPARE_KEYS = {"name", "argv", "inputs", "outputs", "failure_output"}
REPORT_KEYS = {"reports", "report_format", "report_stdout"}
CHECK_KEYS = REPORT_KEYS | {"name", "argv", "java", "uses", "output", "needs", "when", "postgresql_version"}
RED_KEYS = REPORT_KEYS | {"argv", "java", "uses", "output", "failure_types", "exit_code", "suite", "assertion", "example",
            "selector_kind", "failure_text", "report_identity", "source_prefix"}
FAILURE_TEXTS = ("attribute", "attribute_or_body")
REPORT_IDENTITIES = ("default", "classname_path", "binary_name")
# Environment variables a project may point at its dependency cache. Never one that decides where programs,
# accounts or credentials come from.
RESERVED_ENV = re.compile(r"PATH|HOME|JAVA_HOME|TMPDIR|.*(KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL|AUTH|PROXY).*",
                          re.IGNORECASE)
REPLACED = {"reactor", "consumer", "java_versions", "consumer_java"}
# What a RED command may be given from the task: the top folder of its test file, the test suite as the
# report names it, the last part of that name, and the test file itself. All four are validated paths or names.
PLACEHOLDERS = ("{module}", "{suite}", "{class}", "{test_file}")
# Files of the running engine a command may be given as one whole argument. The path is filled in when the
# command starts and always leads into the engine that runs the task, never into the repository under test.
ENGINE = Path(__file__).resolve().parent
ENGINE_FILES = {"{engine_unittest_junit}": "unittest_junit.py"}
# A build tool a check can say it uses. The controller then looks for the program, records its version
# and keeps the owner's personal settings for it out of the run.


def build_entry(name, folders):
    """The entry of the build output list that holds this path, or None. A plain name is a folder at any depth;
    an entry with a / is a path from the repository root: a folder when it ends in /, else one file.
    A single file at the root uses ./ to distinguish it from a folder name."""
    parts = set(PurePosixPath(name).parts)
    for folder in folders:
        if "/" in folder:
            if (name == folder.removeprefix("./").removesuffix("/")
                    or (folder.endswith("/") and name.startswith(folder))):
                return folder
        elif folder in parts:
            return folder
    return None


def build_output(name, folders):
    """Whether a path is inside one of the folders the project lets its checks write in."""
    return build_entry(name, folders) is not None


def sources_in_build_folders(names, folders):
    """The source files that have a folder of build_directories in their path, each with that folder's name."""
    return [(name, build_entry(name, folders)) for name in sorted(names) if build_output(name, folders)]


def build_folder_problem(names, folders):
    """Why no check can run when a source file lives where the checks may write, or None. A check may write in a
    build folder and a copy leaves it out, so a task that reads or changes such a file can never be verified."""
    found = sources_in_build_folders(names, folders)
    if not found:
        return None
    name, folder = found[0]
    others = len(found) - 1
    more = f" {others} more source file{' is' if others == 1 else 's are'} in such a folder." if others else ""
    return (f"A source file is inside a folder listed in build_directories: {name} has {folder} in its path, and "
            f"build_directories names {folder} at any depth. A check may write there and a copy leaves it out. "
            f"Rename or move it, or take {folder} out of build_directories in .verrun/verrun.toml.{more}")


def require_sources_outside_build_folders(names, folders):
    problem = build_folder_problem(names, folders)
    if problem:
        raise Blocked(problem)


def strings(value):
    return isinstance(value, list) and all(isinstance(item, str) and item for item in value)


def plain(text):
    """The text without the placeholders a RED command may use."""
    for placeholder in PLACEHOLDERS:
        text = text.replace(placeholder, "")
    return text


def engine_argv(argv):
    """The command as it is started: an engine file's placeholder becomes its path in the running engine."""
    return [str(ENGINE / ENGINE_FILES[part]) if part in ENGINE_FILES else part for part in argv]


def check_command(name, item, placeholders=False):
    """A program and its arguments as a list, never a shell line, with the options every command may have."""
    argv = item.get("argv")
    require(strings(argv) and argv and not argv[0].startswith("-"),
            f"{name}: argv is a program and its arguments, as a list of strings")
    require(argv[0] not in ENGINE_FILES and all(part in ENGINE_FILES for part in argv if "{engine_" in part),
            f"{name}: a file of the engine is one whole argument after the program: " + ", ".join(ENGINE_FILES))
    require(not placeholders or not any(brace in plain(part) for part in argv if part not in ENGINE_FILES
                                        for brace in "{}"),
            f"{name}: argv may only use " + ", ".join((*PLACEHOLDERS, *ENGINE_FILES)))
    if "/" in argv[0]:
        # A script of the repository, never a path outside it. ./name is that script as a shell names it: the
        # command is started as written, and what follows the ./ is held to the rules of every repository path.
        require(relative_path(argv[0].removeprefix("./")).parts, f"Invalid repository path: {argv[0]!r}")
    require("java" not in item or (type(item["java"]) is int and item["java"] >= 11), f"{name}: invalid java")
    require(strings(item.get("uses", [])) and set(item.get("uses", [])) <= set(BUILD_TOOLS),
            f"{name}: uses can name " + ", ".join(sorted(BUILD_TOOLS)))
    require(strings(item.get("output", [])), f"{name}: output lists the texts the command must print")


def report_files(name, value, folders, placeholders=False):
    """Where a command leaves its JUnit XML: files in a build folder of the repository, the last part may hold a *.

    A report is build output. So a file that is there before the command runs can be removed, and no file the
    task covers can ever be read as a report."""
    require(isinstance(value, str) and value and "\\" not in value, f"{name}: invalid report path")
    path = PurePosixPath(plain(value) if placeholders else value)
    checked = PurePosixPath(value)
    require(not checked.is_absolute() and str(checked) == value and not any(brace in str(path) for brace in "{}")
            and all(part not in {".", "..", ".git"} and not set(part) & set("?[]") for part in checked.parts)
            and not any("*" in part for part in checked.parts[:-1]), f"{name}: invalid report path {value!r}")
    require(build_output(value, folders),
            f"{name}: the report path {value!r} is not inside a folder listed in build_directories")


def report_settings(name, item, paths):
    fmt = item.get("report_format", DEFAULT_FORMAT)
    require(isinstance(fmt, str) and fmt in REPORT_SUFFIXES, f"{name}: unsupported report_format")
    if "report_format" in item:
        require(paths and all(path.endswith(REPORT_SUFFIXES[fmt]) for path in paths),
                f"{name}: reports must match report_format {fmt}")
    if "report_stdout" in item:
        path = item["report_stdout"]
        require(len(paths) == 1 and path == paths[0] and not set(path) & set("*{}"),
                f"{name}: report_stdout must be the single exact report path")


def quality_checks(quality):
    """The commands RED and GREEN run, as the project wrote them in [quality], held to a form the controller runs.

    A check is a program with its arguments and, when it runs tests, the JUnit XML it must leave. A check
    without reports, such as a linter or a validation of the configuration, passes on its exit code. What the
    program is, is the project's decision, made in a file the policy hash covers; a task cannot add, change or
    skip a check.
    java: the JDK the command runs on. needs: an earlier check whose build output this one uses; it starts when
    that one passed, in the same folder. when = "production": only for a task that changes production code.
    """
    old = sorted(REPLACED & set(quality))
    require(not old, f"Remove {', '.join(old)} from [quality]: the checks GREEN runs are listed in "
                     "[[quality.checks]] and the RED command in [quality.red], each with its command, its JDK "
                     "and its test reports.")
    require(set(quality) <= QUALITY_KEYS, "Unsupported [quality] options: " + ", ".join(sorted(set(quality) - QUALITY_KEYS)))
    # The folders a check may write in, by name at any depth. Everything else it leaves behind is refused.
    folders = quality.setdefault("build_directories", [])
    require(strings(folders) and len(set(folders)) == len(folders)
            and all(re.fullmatch(r"[A-Za-z0-9._-]+", folder) and folder not in {".", "..", ".git"}
                    for folder in folders),
            "build_directories lists folder names, such as target or __pycache__, without a path")
    # build_paths: folders (ending in /) or files from the repository root, for output that shares a folder with
    # sources, such as .yarn/cache/ beside the tracked .yarn/releases/. They count as build output like the others.
    paths = quality.get("build_paths", [])
    require(strings(paths) and len(set(paths)) == len(paths) and all(valid_build_path(path) for path in paths),
            "build_paths lists folders ending in / or files, each a plain path from the repository root")
    folders.extend(path for path in paths if path not in folders)
    from .migrations import validate_options
    validate_options(quality)
    integration = quality.get("integration_reports", [])
    require(strings(integration) and len(set(integration)) == len(integration),
            "integration_reports lists distinct XML report patterns")
    for pattern in integration:
        report_files("integration_reports", pattern, folders)
        require(pattern.endswith(".xml"), "integration_reports requires XML")
    programs = quality.get("runtime_programs", [])
    require(strings(programs) and all(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+-]*", item) for item in programs),
            "runtime_programs lists program names, such as node, found on PATH")
    checks, red = quality.get("checks"), quality.get("red")
    require(isinstance(checks, list) and checks, "Configure at least one check in [[quality.checks]]")
    seen = {}
    for check in checks:
        require(isinstance(check, dict) and {"name", "argv"} <= set(check) <= CHECK_KEYS,
                "A check has name and argv, and may have " + ", ".join(sorted(CHECK_KEYS - {"name", "argv"})))
        name = check["name"]
        require(isinstance(name, str) and re.fullmatch(r"[A-Z][A-Z0-9]*(-[A-Z0-9]+)*", name) and name not in seen
                and not name.startswith("DIFF") and not name.endswith(("-RED", "-BASELINE"))
                and name != "INTEGRATION-EVIDENCE",
                f"Invalid or repeated check name: {name!r}")
        check_command(name, check)
        # Without reports the exit code decides. An empty table is refused: leaving the setting out is how to say it.
        if "reports" in check:
            reports = check["reports"]
            require(isinstance(reports, dict) and reports
                    and all(isinstance(label, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", label)
                            for label in reports),
                    f"{name}: reports names each group of test reports and where it is written")
            for path in reports.values():
                report_files(name, path, folders)
            require(len(set(reports.values())) == len(reports), f"{name}: two groups of reports name the same files")
        report_settings(name, check, list(check.get("reports", {}).values()))
        if "postgresql_version" in check:
            from . import postgresql
            postgresql.validate(check, quality)
        require(check.get("when", "production") == "production", f'{name}: when can only be "production"')
        if "needs" in check:
            needed = seen.get(check["needs"])
            require(needed is not None and "needs" not in needed and needed.get("java") == check.get("java"),
                    f"{name}: needs names an earlier check that runs on the same JDK and needs no other check")
        seen[name] = check
    if conflict := group_conflict(checks):
        raise Blocked(conflict)
    from . import class_evidence
    class_evidence.validate(quality.get("test_classes", []), seen)
    require(isinstance(red, dict) and {"argv", "reports"} <= set(red) <= RED_KEYS,
            "[quality.red] has argv and reports, and may have " + ", ".join(sorted(RED_KEYS - {"argv", "reports"})))
    check_command("red", red, placeholders=True)
    report_files("red", red["reports"], folders, placeholders=True)
    report_settings("red", red, [red["reports"]])
    if "source_prefix" in red:
        prefix = red["source_prefix"]
        require(isinstance(prefix, str) and len(prefix) <= 512 and red.get("report_format") == "go_json"
                and all(re.fullmatch(r"[a-zA-Z0-9_~-][a-zA-Z0-9_.~-]*", part) for part in prefix.split("/")),
                "red: invalid source_prefix for package paths")
    require(strings(red.get("failure_types", [])) and type(red.get("exit_code", 1)) is int and red.get("exit_code", 1) > 0,
            "red: failure_types lists the failure types that count, exit_code is the code a failed test run ends with")
    # What the models are told about this project's tests: one short line each, part of the approved policy.
    require(red.get("selector_kind", "legacy") in SELECTOR_KINDS, "red: invalid selector_kind")
    require(red.get("failure_text", "attribute") in FAILURE_TEXTS,
            "red: failure_text is " + " or ".join(FAILURE_TEXTS))
    require(red.get("report_identity", "default") in REPORT_IDENTITIES,
            "red: report_identity is " + " or ".join(REPORT_IDENTITIES))
    for key in ("suite", "assertion", "example"):
        text = red.get(key, "x")
        require(isinstance(text, str) and 0 < len(text) <= 200 and text.isprintable()
                and not any(brace in text.replace("{marker}", "") for brace in "{}$"),
                f"red: {key} is one short line of text" + (", where {marker} stands for the task's marker"
                                                          if key == "example" else ""))
    require("{marker}" not in red.get("suite", "") + red.get("assertion", ""), "red: only example may use {marker}")
    modules = quality.get("modules", [])
    require(strings(modules) and len(set(modules)) == len(modules)
            and all(str(relative_path(module)) == module and "/" not in module for module in modules),
            "Invalid module folders")
    require(modules or not any("{module}" in part for part in [*red["argv"], red["reports"]]),
            "red: {module} needs the module folders listed in modules")
    cache = quality.get("cache_env", "X")
    if isinstance(cache, dict):
        require(cache and all(isinstance(variable, str) and re.fullmatch(r"[A-Z][A-Z0-9_]*", variable)
                              and not RESERVED_ENV.fullmatch(variable)
                              and isinstance(folder, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", folder)
                              for variable, folder in cache.items())
                and len(set(cache.values())) == len(cache),
                "Invalid cache_env: a table of variable names and one plain folder name each")
    else:
        require(isinstance(cache, str) and re.fullmatch(r"[A-Z][A-Z0-9_]*", cache)
                and cache not in {"PATH", "HOME", "JAVA_HOME"}, "Invalid cache_env")
    prepare_entries(quality, {check["name"] for check in checks})
    return checks


def valid_build_path(path):
    """A slash distinguishes an anchored output from a plain directory name."""
    if path.startswith("./"):
        name = path[2:]
        return "/" not in name and name != "." and anchored_build_path(name)
    return "/" in path and anchored_build_path(path)


def anchored_build_path(path):
    """A plain path from the repository root for build output: a folder ending in one /, or one file."""
    if not isinstance(path, str) or path.endswith("//") or "\\" in path:
        return False
    try:
        relative_path(path.removesuffix("/"))
    except Blocked:
        return False
    return ".git" not in PurePosixPath(path).parts


def prepare_entries(quality, taken):
    """[[quality.prepare]]: commands that make a fresh working copy ready, such as installing dependencies.

    They run once per working copy before RED and GREEN, as checks do and under the same permission. A failure
    is a blocked build environment, never something a writer can correct. outputs must be build output, so
    whatever a step writes is never part of the candidate; inputs name the files it reads."""
    entries = quality.get("prepare", [])
    require(isinstance(entries, list), "quality.prepare is a list of tables: write [[quality.prepare]] for each step")
    taken = set(taken) | {"RED-IN-GREEN", "TESTS-BEFORE-IMPLEMENTATION", "INTEGRATION-EVIDENCE"}
    for entry in entries:
        keys = set(entry) if isinstance(entry, dict) else set()
        name = entry.get("name") if isinstance(entry, dict) else None
        where = f"[[quality.prepare]] entry {name if isinstance(name, str) else '(unnamed)'}"
        require({"name", "argv"} <= keys <= PREPARE_KEYS,
                f"{where}: has name and argv, and may have inputs, outputs and failure_output")
        require(isinstance(name, str) and re.fullmatch(r"[A-Z][A-Z0-9]*(-[A-Z0-9]+)*", name) and name not in taken
                and not name.startswith("DIFF") and not name.endswith(("-RED", "-BASELINE")),
                f"{where}: name is invalid, or already used by a check")
        taken.add(name)
        try:
            check_command(name, entry)
        except Blocked as error:
            raise Blocked(f"{where}: argv: {error}") from None
        for path in entry.get("inputs", []) if strings(entry.get("inputs", [])) else [None]:
            require(path is not None and anchored_build_path(path) and not path.endswith("/")
                    and not build_output(path, quality["build_directories"]),
                    f"{where}: inputs lists repository files outside build output")
        for path in entry.get("outputs", []) if strings(entry.get("outputs", [])) else [None]:
            require(path is not None and anchored_build_path(path), f"{where}: outputs lists repository paths")
            require(build_output(path.removesuffix("/"), quality["build_directories"]),
                    f"{where}: outputs {path!r} is not inside build_directories or build_paths")
        texts = entry.get("failure_output", [])
        require(strings(texts) and all(len(text) <= 200 and text.isprintable() for text in texts),
                f"{where}: failure_output lists short texts that mark a failure of the environment")


def check_programs(quality):
    """The programs the configured commands start by name: what doctor looks for on this machine."""
    commands = [*quality["checks"], quality["red"], *quality.get("prepare", [])]
    named = [item["argv"][0] for item in commands if "/" not in item["argv"][0]]
    # A derived command is a program of this machine too, unless it is a script of the repository.
    derived = [item["argv"][0] for item in quality.get("derived", []) if "/" not in item["argv"][0]]
    return list(dict.fromkeys(named + derived + [BUILD_TOOLS[tool] for item in commands for tool in item.get("uses", [])]
                              + list(quality.get("runtime_programs", []))))


def writer_edits(data):
    """The edits the writers made: a task's edits without the files a derived command wrote."""
    derived = data.get("derived") or {}
    return {path: text for path, text in data.get("edits", {}).items() if path not in derived}


def derived_owner(cfg, path):
    """The name of the [[quality.derived]] entry whose paths hold this file, or None."""
    if isinstance(path, str):
        for entry in cfg["quality"].get("derived", []):
            if any(path == own or (own.endswith("/") and path.startswith(own)) for own in entry["paths"]):
                return entry["name"]
    return None


def overlapping(first, second):
    """Whether two derived paths, each a folder ending in / or a file, are the same or one is inside the other."""
    return (first.removesuffix("/") == second.removesuffix("/") or (first.endswith("/") and second.startswith(first))
            or (second.endswith("/") and first.startswith(second)))


def derived_entries(cfg):
    """[[quality.derived]]: the files a project's own commands write, held to a form the controller can run and take.

    An entry has exactly name, argv and paths. argv follows the rules of a check's. paths are folders ending in / or
    single files, inside [workspace], outside build_directories and the documentation of [classification], and no
    two overlap. Every refusal names the entry and the setting."""
    from .classification import starts_with
    quality, rules, workspace = cfg["quality"], cfg["file_rules"], cfg["workspace"]
    entries = quality.get("derived", [])
    require(isinstance(entries, list), "quality.derived is a list of tables: write [[quality.derived]] for each command")
    taken = ({check["name"] for check in quality["checks"]} | {item["name"] for item in quality.get("prepare", [])}
             | {"RED-IN-GREEN", "TESTS-BEFORE-IMPLEMENTATION", "INTEGRATION-EVIDENCE"})
    scripts = [item["argv"][0].removeprefix("./") for item in [*quality["checks"], quality["red"]]
               if "/" in item["argv"][0]]
    for entry in entries:
        keys = set(entry) if isinstance(entry, dict) else set()
        name = entry.get("name") if isinstance(entry, dict) else None
        where = f"[[quality.derived]] entry {name if isinstance(name, str) else '(unnamed)'}"
        require(keys == DERIVED_KEYS, f"{where}: has exactly name, argv and paths"
                + (f"; missing {', '.join(sorted(DERIVED_KEYS - keys))}" if DERIVED_KEYS - keys else "")
                + (f"; not allowed: {', '.join(sorted(map(str, keys - DERIVED_KEYS)))}" if keys - DERIVED_KEYS else ""))
        require(isinstance(name, str) and re.fullmatch(r"[A-Z][A-Z0-9]*(-[A-Z0-9]+)*", name) and name not in taken
                and not name.startswith("DIFF") and not name.endswith(("-RED", "-BASELINE")),
                f"{where}: name is invalid, or already used by a derived entry or a check")
        taken.add(name)
        try:
            check_command(name, entry)
        except Blocked as error:
            raise Blocked(f"{where}: argv: {error}") from None
        if "/" in entry["argv"][0]:
            scripts.append(entry["argv"][0].removeprefix("./"))
    claimed = []
    for entry in entries:
        name = entry["name"]
        where = f"[[quality.derived]] entry {name}"
        paths = entry["paths"]
        require(strings(paths) and paths, f"{where}: paths is a non-empty list of folders ending in / or of single files")
        for path in paths:
            try:
                require(not path.endswith("//"), "A folder ends in one /")
                relative_path(path.removesuffix("/"))
            except Blocked as error:
                raise Blocked(f"{where}: paths: {error}") from None
            require(path in workspace["files"] or any(path.startswith(prefix) for prefix in workspace["prefixes"]),
                    f"{where}: paths {path!r} is outside [workspace]")
            require(not build_output(path, quality["build_directories"]),
                    f"{where}: paths {path!r} is inside a folder listed in build_directories")
            parts = PurePosixPath(path).parts
            folders = parts if path.endswith("/") else parts[:-1]
            require(path.removesuffix("/") not in rules.documentation_files
                    and not any(starts_with(folders, directory) for directory in rules.documentation_directories),
                    f"{where}: paths {path!r} is a documentation file or inside a documentation folder of [classification]")
            held = next((script for script in scripts
                         if overlapping(path, script)), None)
            require(held is None, f"{where}: paths {path!r} holds {held!r}, a script a command of the build runs")
            clash = next(((other, owner) for other, owner in claimed if overlapping(path, other)), None)
            require(clash is None, f"{where}: paths {path!r} overlaps {clash and clash[0]!r} of {clash and clash[1]}")
            claimed.append((path, name))


def safe_path(root, name):
    current = root
    for part in relative_path(name).parts:
        current = current / part
        require(not current.is_symlink(), f"Symlink is outside Verrun scope: {name}")
    return current


DOCUMENTS = ENGINE / "defaults"
SETTINGS = DOCUMENTS / "verrun.toml"
POLICY_DOCUMENTS = ("PROJECT.md", "WORKFLOW.md", *(f"policies/{name}.md" for name in
                                                  ("architecture", "quality", "security", "cost")))


def project_document(root, name):
    """A document under .verrun/, such as policies/security.md or a role's agents/tester.md: the project's own
    file when it has one, otherwise the engine's default of the same name. Returns the name an approval records
    for it, which says where it came from, and the file to read."""
    own = safe_path(root, f".verrun/{name}")
    if own.is_file():
        return f".verrun/{name}", own
    default = DOCUMENTS / relative_path(name)
    require(default.is_file(), f"Missing .verrun/{name}: the project has no such file and the engine no default")
    return f"engine:defaults/{name}", default


def atomic_write(path, data, mode=0o600):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as sink:
        temp = Path(sink.name)
        try:
            os.fchmod(sink.fileno(), mode)
            sink.write(data)
            sink.flush()
            os.fsync(sink.fileno())
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)
    fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_json(path, value):
    atomic_write(path, (json.dumps(value, indent=2, ensure_ascii=False) + "\n").encode())


# Consent to use the owner's subscriptions belongs to one checkout on one machine: only verrun.local.toml gives it.
CONSENTS = ("subscription_confirmed", "claude_authorized")


def local_overrides(cfg, root):
    local = safe_path(root, "verrun.local.toml")
    if not local.is_file():
        return
    with local.open("rb") as source:
        overrides = tomllib.load(source)
    require(set(overrides) <= {"verrun", "quality", "providers", "roles", "pipelines", "display", "init"},
            "Unsupported local configuration section")
    cfg["init"] = init_choice(cfg, overrides.get("init", {}))
    # Presentation only, and checked leniently where it is used: a wrong value never stops the verrun.
    cfg["display"] = {**cfg.get("display", {}), **overrides.get("display", {})}
    options = {"verrun": {*CONSENTS, "interactive", "context_budget_bytes", "context_budgets"},
               "quality": {"jdk_homes"}}
    for section, keys in options.items():
        changes = overrides.get(section, {})
        require(set(changes) <= keys, f"Unsupported local {section} options")
        cfg[section].update(changes)
    for name, changes in overrides.get("providers", {}).items():
        if name == "local":
            if root.name == ".verrun" and (root.parent / ".git").exists():
                require(not git_read(root.parent, "ls-files", "--cached", "--", ".verrun/verrun.local.toml"),
                        "Only untracked personal settings can select a local model server")
            require(valid_local(changes), "Invalid [providers.local]: set a read-only local-loopback endpoint "
                    "(http://127.0.0.1:PORT/v1) and default_model only")
            cfg["providers"][name] = changes
            continue
        require(name in cfg["providers"] and set(changes) <= {"executable", "default_model"},
                "Invalid local provider override")
        cfg["providers"][name].update(changes)
    role_keys = {"provider", "model", "effort", "instructions"}
    for name, changes in overrides.get("roles", {}).items():
        require(name in cfg["roles"], unknown_section(local, "roles", name, cfg["roles"]))
        require(set(changes) <= role_keys, "Invalid local role override")
        role = cfg["roles"][name]
        if changes.get("provider") in ("gemini", "local") and role["provider"] != changes["provider"]:
            role.pop("effort", None)  # Start with the new model preset.
        role.update(changes)
    for name, changes in overrides.get("pipelines", {}).items():
        # The shared configuration says which pipelines there are. Personal settings adjust one, never add one.
        require(name in cfg["pipelines"], unknown_section(local, "pipelines", name, cfg["pipelines"]))
        require(set(changes) <= {"workflow", "independence", "assign"},
                "Invalid local pipeline override")
        pipeline = cfg["pipelines"][name]
        for key, value in changes.items():
            if key == "assign":
                pipeline.setdefault("assign", {}).update(value)
            else:
                pipeline[key] = value


def init_choice(cfg, choice):
    """The provider and model the owner chose for init's drafts, from [init] in verrun.local.toml. Never a role."""
    require(isinstance(choice, dict) and set(choice) <= {"provider", "model"}
            and choice.get("provider", "codex") in cfg["providers"]
            and re.fullmatch(r"[A-Za-z0-9._-]+", choice.get("model", "unset"))
            and (("provider" in choice) == ("model" in choice)), "Invalid [init] in verrun.local.toml: "
            "provider must be one of the configured providers and model a model ID, both or neither")
    return dict(choice)


def unknown_section(local, kind, name, known):
    """A [roles.NAME] or [pipelines.NAME] in the personal settings that the project does not have: a typing
    error or a name from an older version. The names that exist are listed, since either way one is meant."""
    return (f"[{kind}.{name}] in {local.name} is not one of this project's {kind}: {', '.join(sorted(known))}. "
            "Rename it or remove it.")


def merged(base, override):
    """override laid over base: a table is merged key by key, any other value replaces the default."""
    result = dict(base)
    for key, value in override.items():
        both = isinstance(value, dict) and isinstance(result.get(key), dict)
        result[key] = merged(result[key], value) if both else value
    return result


def load_config(path, *, include_local=True):
    """The engine's default settings, the project's verrun.toml over them, and the owner's verrun.local.toml
    over that. Only the project says what its checks, workspace and classification are."""
    with path.open("rb") as source:
        project = tomllib.load(source)
    require(project.get("schema_version") == 2, "Unsupported verrun.toml schema")
    require("tasks" not in project,
            "Remove [tasks] from verrun.toml: tasks are registered in .verrun/local/tasks.")
    shared = sorted(set(CONSENTS) & set(project.get("verrun", {})))
    require(not shared, f"Remove {', '.join(shared)} from {path.name}: consent to use a subscription is personal "
                        f"and is given with {cli()} setup in verrun.local.toml.")
    # [classification] has no default either; file_rules names it, with what to put in it, when it is missing.
    missing = [name for name in ("quality", "workspace") if name not in project]
    require(not missing, f"Add [{'], ['.join(missing)}] to {path.name}: the engine has no default for the "
                         "project's checks or for the files a task may read and change.")
    with SETTINGS.open("rb") as source:
        cfg = merged(tomllib.load(source), project)
    require("local" not in cfg["providers"] and all(role.get("provider") != "local" for role in cfg["roles"].values()),
            "Local endpoints and roles are personal. Configure them only in verrun.local.toml.")
    cfg["tasks"] = {}
    cfg["init"] = {}
    if include_local:
        local_overrides(cfg, path.parent)
    budget = cfg["budget"]
    require(type(budget["additional_api_budget"]) is int and budget["additional_api_budget"] == 0
            and all(budget.get(k) is False for k in
                    ("allow_api_keys", "allow_paid_apis", "allow_overages", "allow_new_subscriptions")),
            "Only zero-additional-cost subscription mode is implemented")
    settings = cfg["verrun"]
    require(settings["require_human_approval"] is True and settings["resume"] == "checkpoint"
            and type(settings["parallel_reviews"]) is bool
            and all(type(settings[k]) is int and settings[k] > 0
                    for k in ("timeout_seconds", "heartbeat_seconds"))
            and type(settings["max_correction_iterations"]) is int
            and settings["max_correction_iterations"] >= 0,
            "Invalid Verrun policy or correction limit")
    require(all(type(settings.get(key, default)) is bool for key, default in
                (("interactive", True), *((name, False) for name in CONSENTS)))
            and type(settings.get("context_budget_bytes", 10240)) is int
            and 2048 <= settings.get("context_budget_bytes", 10240) <= 100000
            and all(type(n) is int and 2048 <= n <= 100000 for n in settings.get("context_budgets", {}).values()),
            "Invalid local consent, interactive setting or context budget")
    require(settings["local_directory"] == ".verrun/local", "State must stay in the ignored local area")
    require(CLI_INTERFACES.keys() <= cfg["providers"].keys() <= CLI_INTERFACES.keys() | {"local"},
            "Unsupported provider set")
    for name, provider in cfg["providers"].items():
        if name == "local":
            continue  # The personal override was already checked in full.
        require((provider["arguments"], provider["permissions"], provider["authentication"]) == CLI_INTERFACES[name]
                and isinstance(provider["executable"], str) and provider["executable"]
                and not provider["executable"].startswith("-"), f"Unsupported {name} CLI or permissions")
        require(valid_model(name, provider.get("default_model", "unset")),
                f"Invalid default model for {name}")
    require(cfg["providers"]["claude"]["requires_explicit_authorization"] is True,
            "Claude requires explicit authorization")
    for role in cfg["roles"]:
        profile(cfg, role)
    for name, pipeline in cfg["pipelines"].items():
        require(set(pipeline) <= {"workflow", "independence", "plan", "assign"},
                f"Unsupported pipeline setting in {name}")
        require(pipeline.get("workflow") == "tdd", f"Unknown workflow: {name}")
        require(type(pipeline.get("plan", True)) is bool, f"Invalid plan setting in {name}")
        roles = STAGE_ROLES
        require(set(pipeline.get("assign", {})) <= set(roles)
                and set(pipeline.get("assign", {}).values()) <= set(cfg["roles"]), f"Invalid stage roles in {name}")
        mode = pipeline.get("independence", "provider")
        require(mode in {"provider", "session"}, f"Unknown independence mode: {name}")
        primary = {role: profile(cfg, assigned_role(cfg, name, role))["provider"] for role in roles}
        if mode == "provider":
            require(cross_provider(primary, independent_reviewers(pipeline)),
                    f"{name} must preserve cross-provider review independence")
    require(cfg["default_pipeline"] in cfg["pipelines"], "Unknown default pipeline")
    quality = cfg["quality"]
    checks = quality_checks(quality)
    require(quality.get("diff") == ["git", "diff", "--check"], "The whitespace check is git diff --check")
    # The JDKs the commands name, in the order they first appear: what doctor looks for and GREEN runs on.
    quality["java_versions"] = list(dict.fromkeys(item["java"] for item in [*checks, quality["red"]] if "java" in item))
    require(type(quality.setdefault("require_all_java_versions", True)) is bool, "Invalid require_all_java_versions")
    require(all(v in {str(major) for major in quality["java_versions"]} and isinstance(path, str)
                and Path(path).expanduser().is_absolute() for v, path in quality.get("jdk_homes", {}).items()),
            "Local JDK homes must be absolute paths, for the Java versions the checks name")
    workspace = cfg["workspace"]
    for path in workspace["files"] + [p.rstrip("/") for p in workspace["prefixes"]]:
        relative_path(path)
        # A check may write in a build folder and a copy leaves it out: no source of a task can be there.
        require(not build_output(path, quality["build_directories"]),
                f"Workspace path is inside a folder listed in build_directories: {path}")
    require(all(p.endswith("/") for p in workspace["prefixes"]), "Workspace prefixes must end with /")
    # Read once here; verrun.local.toml has no [classification], so personal settings never change scope.
    try:
        cfg["file_rules"] = file_rules(cfg.get("classification"))
    except ValueError as error:
        raise Blocked(str(error)) from None
    # Needs [workspace] and [classification], so it is read last.
    derived_entries(cfg)
    from .openapi import check_config
    check_config(cfg)
    return cfg


STAGE_ROLES = ("planner", "orchestrator", "developer", "architect", "tester", "test_writer",
               "code_reviewer", "security_reviewer", "refiner", "documentation")


def independent_pairs(reviewers):
    """The same separation applies to settings and to roles already performed on the task."""
    yield "architect", "tester"
    yield "tester", "developer"
    yield "test_writer", "developer"
    for writer in ("planner", "orchestrator", "developer", "documentation", "test_writer"):
        for reviewer in sorted(reviewers):
            yield writer, reviewer


def cross_provider(primary, reviewers):
    """True when no writer shares a provider with a reviewer, and tests and production come from different ones."""
    return all(primary[left] != primary[right] for left, right in independent_pairs(reviewers))


def independent_reviewers(pipeline):
    """The reviewers a pipeline keeps independent of its writers. Security work goes through a pipeline with a
    plan stage and brings the security reviewer with it, so such a pipeline must be able to carry one."""
    return {"architect", "code_reviewer"} | ({"security_reviewer"} if pipeline.get("plan", True) else set())


def assigned_role(cfg, pipeline, role):
    return cfg["pipelines"][pipeline].get("assign", {}).get(role, role)


def profile(cfg, role):
    result = dict(cfg["roles"][role])
    require(result["provider"] in cfg["providers"] and valid_model(result["provider"], result["model"])
            and (result["provider"] != "local" or "effort" not in result)
            and result.get("effort") in {None, "low", "medium", "high", "xhigh", "max", "ultra"},
            f"Invalid provider, model or effort for {role}")
    require(str(relative_path(result["instructions"])).startswith("agents/"), f"Invalid role path for {role}")
    require(result.get("effort") != "ultra" or result["provider"] == "codex", f"Unsupported effort for {role}")
    return result


def selected(cfg, name):
    locations = (location for layout in cfg.get("quality", {}).get("migrations", []) for location in layout["locations"])
    return (name in cfg["workspace"]["files"] or any(name.startswith(p) for p in cfg["workspace"]["prefixes"])
            or any(name.startswith(location + "/") for location in locations))


GIT_SYSTEM_OFF = ("GIT_CONFIG_NOSYSTEM", "GIT_ATTR_NOSYSTEM")


def git_environment():
    """The environment of every Git call the engine makes. No GIT_ variable of the caller decides which repository,
    index or configuration Git reads. The two that only switch the system files off are kept: a sandbox that
    denies those files sets them, and without them Git stops there."""
    environment = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") or k in GIT_SYSTEM_OFF}
    environment.update(GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0")
    return environment


def git_read(root, *args):
    environment = git_environment()
    return subprocess.check_output(["git", "-c", "core.fsmonitor=false", *args], cwd=root, env=environment,
                                   timeout=30)


def enumerate_source(root, cfg):
    """Read both lists in one Git process. Keep byte ordering and collapse unmerged index stages."""
    raw = git_read(root, "ls-files", "-z", "-t", "--cached", "--others", "--exclude-standard")
    records = raw.split(b"\0")
    require(records.pop() == b"", "Incomplete Git file list")
    names, extras = set(), set()
    for record in records:
        # Cached, skip-worktree, unmerged, or untracked. Only the first two bytes are a tag.
        require(len(record) > 2 and record[:2] in (b"H ", b"S ", b"M ", b"? "), "Invalid Git file tag")
        path = record[2:]
        if selected(cfg, os.fsdecode(path)):
            names.add(path)
            if record.startswith(b"? "):
                extras.add(path)
    return [os.fsdecode(p) for p in sorted(names)], [os.fsdecode(p) for p in sorted(extras)]


def read_manifest(root, names):
    manifest = {}
    fingerprint = hashlib.sha256()
    for name in sorted(set(names), key=os.fsencode):
        relative = relative_path(name)
        parent = root if relative.parent == PurePosixPath(".") else safe_path(root, relative.parent.as_posix())
        path = parent / relative.name
        if path.is_symlink():
            kind, data = b"L", os.fsencode(os.readlink(path))
        elif path.is_file():
            kind, data = (b"X" if path.stat().st_mode & 0o111 else b"F"), path.read_bytes()
        else:
            kind, data = b"M", b""
        digest = hashlib.sha256(data).digest()
        fingerprint.update(os.fsencode(name) + b"\0" + kind + digest)
        manifest[name] = {"kind": kind.decode(), "sha256": digest.hex()}
    return fingerprint.hexdigest(), manifest


def identity(root, cfg):
    names, untracked = enumerate_source(root, cfg)
    fingerprint, manifest = read_manifest(root, names)
    return {"commit": git_read(root, "rev-parse", "HEAD").decode().strip(), "fingerprint": fingerprint,
            "untracked": untracked, "manifest": manifest}


def snapshot(root, destination, baseline):
    require(not destination.exists(), "Snapshot destination already exists")
    destination.mkdir(mode=0o700, parents=True)
    files = baseline["manifest"]
    for name, entry in files.items():
        source = safe_path(root, name)
        if entry["kind"] == "M":
            continue
        require(entry["kind"] in {"X", "F"} and source.is_file(), f"Unsupported snapshot entry: {name}")
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        target.chmod(0o700 if entry["kind"] == "X" else 0o600)
    require(read_manifest(destination, files)[0] == baseline["fingerprint"], "Source changed while snapshotting")


def tree_signature(root):
    names = [p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_symlink() or not p.is_dir()]
    # Scope validation also stops unexpected symlinks and build artifacts created by a reviewer.
    require(not any((root / name).is_symlink() for name in names), "Unexpected snapshot symlink")
    return read_manifest(root, names)[0]


TRANSITIONS = {
    "BACKLOG": {"REFINING", "PLANNING", "PLAN_REVIEW"},
    "REFINING": {"REFINED"},
    # TEST_IMPLEMENTATION: a pipeline without a plan stage works from the approved specification.
    "REFINED": {"PLANNING", "REFINING", "TEST_IMPLEMENTATION"},
    "PLANNING": {"PLAN_READY"},
    "PLAN_READY": {"PLAN_REVIEW"},
    "PLAN_REVIEW": {"CHANGES_REQUIRED", "PLAN_APPROVAL_REQUIRED"},
    "CHANGES_REQUIRED": {"PLAN_READY"},
    "PLAN_APPROVAL_REQUIRED": {"TEST_IMPLEMENTATION"},
    # GREEN_VERIFICATION: tests corrected after a final review on the GREEN-only route; the implementation stays.
    "TEST_IMPLEMENTATION": {"RED_VERIFICATION", "IMPLEMENTATION", "GREEN_VERIFICATION"},
    # GREEN_VERIFICATION: tests corrected after a final review failed again; the implementation is kept.
    "RED_VERIFICATION": {"IMPLEMENTATION", "TEST_IMPLEMENTATION", "GREEN_VERIFICATION"},
    # TEST_IMPLEMENTATION: on the GREEN-only route the implementation writer attributes a failed check to a test.
    "IMPLEMENTATION": {"GREEN_VERIFICATION", "TEST_IMPLEMENTATION"},
    "GREEN_VERIFICATION": {"FINAL_REVIEW", "IMPLEMENTATION", "TEST_IMPLEMENTATION"},
    "FINAL_REVIEW": {"FINAL_APPROVAL_REQUIRED", "IMPLEMENTATION", "TEST_IMPLEMENTATION"},
    "FINAL_APPROVAL_REQUIRED": {"COMPLETED"},
    "COMPLETED": set(),
}
INTERRUPTED = {"BLOCKED", "FAILED", "PAUSED", "CANCELLED"}
# The subcommands that take the task lock. The lock record names one of these and nothing else of the command line.
LOCK_COMMANDS = ("show", "diff", "worktree", "commit", "refine", "plan", "review-plan", "approve", "run", "resume",
                 "report", "pause", "cancel")
LOCK_REFUSED = "Another controller owns this task"
LOCK_RECORD_LIMIT = 256
LOCK_RECORD = re.compile(r"(\d{1,10}) (" + "|".join(map(re.escape, LOCK_COMMANDS)) + r") (F\d{3,}) "
                         r"(?:([A-Za-z0-9/]{1,32}) )?((?:[01]\d|2[0-3]):[0-5]\d) UTC\n?")


def lock_record(command, task_id):
    """The line a controller leaves in the lock file while it holds the task, or empty when it has no known command."""
    if command not in LOCK_COMMANDS or not re.fullmatch(r"F\d{3,}", str(task_id)):
        return b""
    try:
        tty = os.ttyname(0).removeprefix("/dev/")
    except (OSError, ValueError):
        tty = ""
    if not re.fullmatch(r"[A-Za-z0-9/]{1,32}", tty):
        tty = ""
    started = datetime.now(timezone.utc).strftime("%H:%M")
    return f"{os.getpid()} {command} {task_id}{' ' + tty if tty else ''} {started} UTC\n".encode("ascii")


def lock_owner(fd):
    """What a refused controller says. The record is untrusted: only a record that passes the strict pattern is shown."""
    try:
        raw = os.pread(fd, LOCK_RECORD_LIMIT + 1, 0)
        found = LOCK_RECORD.fullmatch(raw.decode("ascii")) if len(raw) <= LOCK_RECORD_LIMIT else None
    except (OSError, UnicodeDecodeError):
        found = None
    if not found:
        return LOCK_REFUSED
    pid, command, task, tty, started = found.groups()
    return (f"{LOCK_REFUSED}: verrun {command} {task}, process {pid}" + (f" on {tty}" if tty else "")
            + f", since {started} UTC. Answer it in that terminal, or stop it there.")


class State:
    def __init__(self, directory, task, pipeline=None):
        self.directory = directory
        self.command = None  # the verrun subcommand that takes the lock, for the lock record
        self.file = directory / "state.json"
        require(not self.file.is_symlink(), "Unsafe state path")
        if self.file.exists():
            self.data = json.loads(self.file.read_text())
            require(self.data["task_id"] == task["id"], "State task ID mismatch")
            require(pipeline is None or pipeline == self.data["pipeline"], "Pipeline is pinned to the task")
        else:
            self.data = {"task_id": task["id"], "pipeline": pipeline, "stage": "BACKLOG", "events": [],
                         "approvals": {}, "reviews": {}, "gates": [], "runs": [], "edits": {},
                         "plan_revisions": 0, "corrections": 0}

    @contextlib.contextmanager
    def lock(self):
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(self.directory / "lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "r+") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise Blocked(lock_owner(fd)) from error
            try:
                os.ftruncate(fd, 0)  # a record left by a controller that was killed is not ours
                record = lock_record(self.command, self.data.get("task_id"))
                if record:
                    os.pwrite(fd, record, 0)
            except OSError:
                pass
            try:
                yield
            finally:
                try:
                    os.ftruncate(fd, 0)  # still holding the flock: no stale record is left behind
                except OSError:
                    pass

    def save(self):
        write_json(self.file, self.data)

    def move(self, stage, note):
        old = self.data["stage"]
        if stage in INTERRUPTED:
            if old not in INTERRUPTED:
                self.data["resume_stage"] = old
        elif old in INTERRUPTED:
            require(stage == self.data.get("resume_stage"), "Resume must restore the last checkpoint")
        else:
            require(stage in TRANSITIONS[old], f"Invalid transition {old} → {stage}")
        self.data["stage"] = stage
        self.data["events"].append({"from": old, "to": stage, "at": now(), "note": note})
        self.save()
        progress.say(f"[VERRUN] {stage} · {note}")
