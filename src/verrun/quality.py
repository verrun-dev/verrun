from concurrent.futures import ThreadPoolExecutor
import difflib
import json
import os
from pathlib import Path
import re
import shutil
from stat import S_ISDIR, S_ISLNK, S_ISREG
import tempfile
import threading
import unicodedata
from dataclasses import asdict

from .core import (PLACEHOLDERS, Blocked, atomic_write, build_output, check_programs, engine_argv,
                   read_manifest, relative_path, require, safe_path, sha)
from .class_evidence import green_test_scope
from .kernel.config_primitives import complete_layout, module_consumers, module_for
from .dependency_cache import cache_environment
from .providers import environment, redact, run_process
from .build_profiles import COLOR, build_profile, java_runtimes
from . import green_preflight, progress
from .test_selectors import (PATH_IDENTITIES, approved_failures, belongs, failure_in_file, method_in_scope,
                             outside, own_test, reported_targets, selected_failure, selector_file, source_module)
from .build_execution import LocalExecution, setup_digest
from .evidence import DEFAULT_FORMAT, InvalidEvidence, parser_for
from .evidence.groups import report_key
from .evidence.junit import JUnitParser as ReportParser
from .evidence.inventory import compare as compare_inventory, inventory
from .verification import jvm_abi, single_red, skips
from .verification_coverage import DOCKER_UNAVAILABLE


def shown_name(name):
    """A file name as a message shows it: redacted, cut and on one line."""
    return "".join(char if char.isprintable() else "?" for char in redact(str(name))[:200])


def tree_state(directory, folders):
    """What is in a folder as lstat sees it, build folders left out. A link is never followed, a folder's own
    change time is not part of it."""
    def describe(path):
        mode = path.lstat().st_mode
        if S_ISLNK(mode):
            return "l", os.readlink(path)
        if S_ISREG(mode):
            return "f", mode, sha(path.read_bytes())
        return ("d" if S_ISDIR(mode) else "o"), mode

    def unreadable(error):
        raise error

    try:
        state = {".": describe(directory)}
        if state["."][0] == "d":
            for current, dirs, names in os.walk(directory, onerror=unreadable):
                place = Path(current).relative_to(directory)
                dirs[:] = sorted(item for item in dirs if not build_output((place / item).as_posix(), folders))
                for item in [*dirs, *sorted(item for item in names
                                            if not build_output((place / item).as_posix(), folders))]:
                    path = Path(current) / item
                    state[path.relative_to(directory).as_posix()] = describe(path)
    except OSError:
        raise Blocked("Could not inspect a derived build tree") from None
    return state


def claimed_file(path, paths):
    return any(path == own or (own.endswith("/") and path.startswith(own)) for own in paths)


def validate_derived_name(name, entry):
    require(name.isprintable() and redact(name) == name,
            f"A derived {entry} file name is credential-shaped or not printable")
    try:
        relative_path(name)
    except Blocked:
        raise Blocked(f"A derived {entry} file name is not a permitted repository path") from None


def stray_files(name, paths, before, after):
    """Stops the task when a derived command left, changed or removed anything but below its own paths. The folders
    above one of its paths may be made."""
    def own(entry):
        kinds = {state[0] for state in (before.get(entry), after.get(entry)) if state}
        return (claimed_file(entry, paths)
                or (kinds == {"d"} and (entry not in before or entry not in after)
                    and any(path.startswith(entry + "/") for path in paths)))

    changed = sorted(entry for entry in before.keys() | after.keys()
                     if before.get(entry) != after.get(entry) and not own(entry))
    if changed:
        more = f" and {len(changed) - 1} more" if len(changed) > 1 else ""
        raise Blocked(f"Derived command {name} wrote outside its paths and the build folders: "
                      f"{shown_name(changed[0])}{more}")


def derived_text(directory, name, entry):
    """The text of a file a derived command left. A link, a file reached through one, a file that is not a regular
    file and a file that is not UTF-8 text stop the task."""
    shown = shown_name(name)
    parts = relative_path(name).parts
    current = directory
    for part in parts[:-1]:
        current = current / part
        require(not current.is_symlink(), f"derived {entry}: {shown} is not a text file: it is reached through a link")
    path = current / parts[-1]
    require(S_ISREG(os.lstat(path).st_mode), f"derived {entry}: {shown} is not a text file: it is a link or not a regular file")
    try:
        text = path.read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        raise Blocked(f"derived {entry}: {shown} is not a text file: it is not valid UTF-8") from None
    require("\0" not in text, f"derived {entry}: {shown} is not a text file: it holds a NUL character")
    return text


def approved_text(original, item, name):
    """The approved text of a file, read from the baseline copy and held to the digest of the approval."""
    if not item or item["kind"] not in {"F", "X"}:
        return ""
    path = original / name
    require(path.is_file() and not path.is_symlink(), f"The baseline copy of {shown_name(name)} changed while a derived command ran")
    data = path.read_bytes()
    require(sha(data) == item["sha256"], f"The baseline copy of {shown_name(name)} changed while a derived command ran")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise Blocked(f"The approved baseline of {shown_name(name)} is not UTF-8 text") from None
    require("\0" not in text, f"The approved baseline of {shown_name(name)} is not a text file")
    return text


def taken_text(entry, name, workspace, original, manifest):
    """The text of one file a derived command left, or None when it is as the baseline has it. A credential-shaped
    name or added line stops the task, and the message never holds the value."""
    text = derived_text(workspace, name, entry)
    known = approved_text(original, manifest.get(name), name).splitlines()
    lines = text.splitlines()
    matcher = difflib.SequenceMatcher(None, known, lines, autojunk=False)
    for op, _, _, start, end in matcher.get_opcodes():
        if op in {"insert", "replace"}:
            for index in range(start, end):
                require(redact(lines[index]) == lines[index],
                        f"Credential-shaped added line: {name}:{index + 1} (derived {entry})")
    return text


def junit(paths):
    """The counts of the XML reports and each test that did not pass: an assertion failure or an error.

    A report is one test suite, or several under one testsuites element. An error that stops a whole test class
    has no test name
    in the report. It is named after its class, so that it can be told apart and reported.
    """
    counts = dict(tests=0, failures=0, errors=0, skipped=0)
    failures = []
    for path in sorted(paths):
        read_report(path, counts, failures)
    return counts, failures


def read_report(path, counts, failures, module=None):
    try:
        report = ReportParser().parse(path.read_bytes(), module=module or "")
    except (InvalidEvidence, OSError) as error:
        raise Blocked(f"Unexpected JUnit XML evidence: {error}") from error
    add_report(report, counts, failures)


def add_report(report, counts, failures, selector_kind="legacy"):
    for key, value in asdict(report.counts).items():
        counts[key] += value
    for suite in report.suites:
        for case in suite.cases:
            identity = case.identity
            if case.status in {"failure", "error"}:
                failures.append({"suite": identity.suite, "test": identity.name,
                                 "type": case.failure_type, "kind": case.status, "message": case.message,
                                 **({"module": identity.module} if identity.module else {}),
                                 **({"class": identity.classname, "origin": case.failure_origin or identity.origin}
                                    if selector_kind != "legacy" else {})})


def details(failure):
    """One failed test as the evidence keeps it: its class, name, kind, type and a short redacted message, and
    the module of its report when that is known and not the root. A resumed task then decides as the first run did."""
    return {"suite": failure.get("suite"), "test": failure["test"], "kind": failure.get("kind", "failure"),
            "type": failure["type"], "message": redact(failure["message"])[:300],
            **({"module": failure["module"]} if failure.get("module") else {}),
            **({key: plain(failure[key]) for key in ("class", "origin") if failure.get(key)})}


def expected_red(result, counts, failures, task, rule):
    """Whether a run of the tests alone failed the way a regression test must: on its own assertions only.

    rule is [quality.red]: the exit code a failed test run ends with, the failure types that count if the
    project lists any, and the texts the command must have printed.

    At least one test must have passed, unless the task says the RED test file is new (red_file_new is True):
    every test in a file that did not exist in the approved baseline is new, so all of them may fail.
    """
    return (marked_assertions(result, counts, failures, task, rule)
            and (counts["tests"] > counts["failures"]
                 or (task.get("red_file_new") is True and counts["tests"] == counts["failures"])))


def marked_assertions(result, counts, failures, task, rule):
    """Check the failure itself. A separate passing witness is still required for existing tests."""
    # Only assertion failures count: an error, such as a test class that cannot load, is never a RED.
    types = rule.get("failure_types")
    return (result.code == rule.get("exit_code", 1) and counts["failures"] == len(failures) > 0
            and counts["errors"] == counts["skipped"] == 0
            and all(f.get("kind", "failure") == "failure" for f in failures)
            and len({f["test"] for f in failures}) == len(failures)
            and approved_failures(task, failures, rule)
            and all((not types or f["type"] in types) and task["red_marker"] in f["message"] for f in failures)
            and all(text in result.stdout for text in rule.get("output", [])))


def passed(result, counts, *, allow_skipped=False):
    return result.code == 0 and skips.passing_group(counts, allow_skipped=allow_skipped)


def only_skipped(record):
    """Whether nothing but skipped tests made this check fail."""
    return bool(record.get("skipped") and record["exit_code"] == 0 and record.get("expected_output", True)
                and not record["failures"] and not record["errors"]
                and all(counts["tests"] for counts in record["reports"].values()))


def red_file(test_files, suite, kind="legacy"):
    """The one approved test file that holds the RED suite: its name without extension is the last part of the
    suite's dotted name (belongs). RED runs that file and nothing else, whatever language it is written in."""
    held = [path for path in test_files if selector_file(suite, path, kind)]
    require(len(held) == 1, "RED needs exactly one approved test file that holds the suite "
                            f"{suite}: its name without extension is the last part of that name")
    return held[0]


def red_file_new(task, manifest):
    """Whether every approved test file that holds the RED suite is new: it has no entry in the baseline manifest,
    or its entry says the file was missing there. False when there is no such file."""
    held = [path for path in task.get("test_files") or [] if selector_file(task.get("red_suite"), path, task.get("red_selector_kind", "legacy"))]
    return bool(held) and all((manifest.get(path) or {}).get("kind", "M") == "M" for path in held)


def red_command(task, rule, options=None):
    """[quality.red] with the task's test filled in: the command and where it leaves its reports."""
    suite = task["red_suite"]
    file = red_file(task["test_files"], suite, rule.get("selector_kind", "legacy"))
    if options is None:
        module = source_module(file) or module_for({}, file)
    elif options.get("module_layout"):
        module = module_for(options, file)
        if any("{module}" in part for part in [rule["reports"], *rule["argv"]]):
            require(module, f"RED needs a configured module for {file}")
    else:
        module = module_for({}, file)
    values = dict(zip(PLACEHOLDERS, (module, suite, Path(file).stem, file)))

    def fill(text):
        for placeholder, value in values.items():
            text = text.replace(placeholder, value)
        return text
    # A :{module}:task selector uses colons, while a report and a path argument use slashes.
    argv = [fill(part.replace(":{module}:", ":" + module.replace("/", ":") + ":")
                 if part.startswith(":{module}:") else part) for part in rule["argv"]]
    return argv, fill(rule["reports"])


def required(check, task):
    # consumer_required is what the fact was called before the checks became configuration.
    return "when" not in check or bool(task.get("production_changed", task.get("consumer_required")))


def module_check_order(options, task, checks):
    """Fail fast on changed modules and consumers, retaining every approved command and report.

    Only independent, module-specific checks may move. An aggregate check, a shared input, a
    prerequisite or an unknown report preserves the original order.
    """
    paths = [*task.get("implementation_files", ()), *task.get("test_files", ())]
    changed = {module_for(options, path) for path in paths}
    if not changed or "" in changed:
        return checks
    owners = {pattern: entry["path"] for entry in options["module_layout"]
              for field in ("unit_reports", "integration_reports") for pattern in entry.get(field, ())}
    selected = module_consumers(options, changed)
    priority = {}
    for check in checks:
        modules = {owners.get(pattern) for pattern in check.get("reports", {}).values()}
        if "needs" in check or len(modules) != 1 or None in modules:
            return checks
        module, = modules
        priority[check["name"]] = 0 if module in changed else 1 if module in selected else 2
    return sorted(checks, key=lambda check: priority[check["name"]])


def needs_new_test_method(task, manifest, additions=()):
    """A new test file or a writer addition needs discovery. Approved replacements alone do not."""
    return green_test_scope(task) and any(
        path not in manifest or manifest[path].get("kind") == "M" or path in additions
        for path in task["test_files"])


def python_report_modules(path):
    """Runners may start at a nested project root and omit its path from the module name."""
    parts = path.removesuffix(".py").split("/")
    if parts[-1] == "__init__":
        parts.pop()
    return tuple(".".join(parts[start:]) for start in range(len(parts)))


def new_test_method_files(task, baseline, candidate, *, classes=(), each=(), report_identity=None, targets=None):
    """Count distinct logical methods and return their normalized source paths."""
    declared = {item.identity for item in classes if item.path in task.get("test_files", ())}

    def matches(group, method):
        paths = task.get("test_files", ())
        if report_identity in PATH_IDENTITIES or method.owner.endswith(".py"):
            return "/".join(filter(None, (method.module, method.owner))) in paths
        if (group, method.module, method.owner.split("$", 1)[0]) in declared:
            return True
        kind = task.get("red_selector_kind")
        if kind == "python_module" or (kind == "file_path" and paths and all(p.endswith(".py") for p in paths)):
            prefix = method.module + "/" if method.module else ""
            return any(method.owner == module or method.owner.startswith(module + ".")
                       for path in paths if path.startswith(prefix)
                       for module in python_report_modules(path[len(prefix):]))
        return method_in_scope(task, method)

    original = {method for group in baseline.values() for method in group}
    found = {method for group, inventory in candidate.items() for method, count in inventory.items()
             if count > 0 and method not in original and matches(group, method)}
    files = []
    if targets:
        files = sorted(reported_targets(targets, found))
    elif each or report_identity in PATH_IDENTITIES:
        files = sorted({"/".join(filter(None, (method.module, method.owner))) for method in found})
    if each:
        missing = sorted(set(each) - set(files))
        require(not missing, "MISSING_EVIDENCE: no new test ran from " + ", ".join(missing)
                + ". Check the runner's include patterns and file names.", code="missing_evidence")
    return len(found), files


def new_test_methods(task, baseline, candidate, *, classes=(), each=(), report_identity=None):
    """Count distinct logical methods, never extra parameters or a repeat in another report group."""
    return new_test_method_files(task, baseline, candidate, classes=classes, each=each,
                                 report_identity=report_identity)[0]


def report_paths(directory, pattern):
    """The files a report pattern names in the folder a command ran in: (name from that folder, resolved path).

    No part of the way from the folder to the file may be a link, wherever the link leads: a link inside the
    workspace can name a source file or another check's report as easily as one that leads out of it. What
    is read as evidence and what is removed before a run is then always a file the command itself wrote."""
    home = directory.resolve()
    found = []
    for path in sorted(directory.glob(pattern)):
        name, current = path.relative_to(directory), directory
        for part in name.parts:
            current = current / part
            require(not current.is_symlink(), f"Report {name.as_posix()} is a link or is reached through one")
        require(path.resolve().is_relative_to(home), f"Report {name.as_posix()} leads outside the workspace")
        if path.is_file():
            found.append((name.as_posix(), path.resolve()))
    return found


def files(directory):
    return {path.relative_to(directory).as_posix() for path in directory.rglob("*")
            if path.is_symlink() or path.is_file()}


def module_of(shown, folders):
    """The module of a report: the folders above the first build folder in its path, such as shop for
    shop/build/reports/result.xml. Empty when the build folder is at the root."""
    parts = shown.split("/")[:-1]
    stop = next((index for index, part in enumerate(parts) if build_output("/".join(parts[:index + 1]), folders)),
                len(parts))
    return "/".join(parts[:stop])


def ignore_build_outputs(base, folders):
    """A shutil.copytree ignore function covering both plain folder names and root-anchored build_paths."""
    root = Path(base).resolve()
    plain_ignore = shutil.ignore_patterns(*(folder for folder in folders if "/" not in folder))
    anchored = [folder for folder in folders if "/" in folder]

    def ignore(directory, names):
        skipped = set(plain_ignore(directory, names))
        if anchored:
            rel = Path(directory).resolve().relative_to(root)
            prefix = "" if rel == Path(".") else rel.as_posix() + "/"
            for name in names:
                if build_output(prefix + name, anchored):
                    skipped.add(name)
        return skipped

    return ignore


def plain(value):
    """A part of a test's identity: redacted, on one line, and without the hash Java gives an object per run."""
    text = re.sub(r"(?<=\w@)[0-9a-f]{5,8}\b", "#", redact(str(value or "")))
    return "".join(c if c.isprintable() else "?" for c in text)


def parsed_cases(report):
    """Each outcome as the existing saved RED identity and status."""
    items = []
    for suite in report.suites:
        for case in suite.cases:
            identity = case.identity
            if identity.origin:
                place, _, owner = identity.origin.partition("::")
                owner_class, _, name = owner.rpartition(".")
                values = (place, owner_class, name)
            else:
                values = (identity.suite, identity.classname, identity.name)
            items.append((dict(zip(("module", "suite", "class", "name"),
                                   [plain(value) for value in (identity.module, *values)])), case.status))
    return items


BUILD_SAID_LINES = 5  # lines of a build's own words that a record keeps, and the characters they have together
BUILD_SAID_CHARACTERS = 600


def clean_stream(text):
    """Output of a build as printable lines: no colour, no control, bidi or zero-width character, and no credential."""
    out = []
    for character in COLOR.sub("", text).replace("\r\n", "\n"):
        if character == "\n":
            out.append(character)
        elif character.isspace():
            out.append(" ")
        elif unicodedata.category(character)[0] != "C":
            out.append(character)
    return redact("".join(out))


def build_said(argv, uses, result):
    streams = [clean_stream(result.stdout), clean_stream(result.stderr)]
    found = build_profile(argv, uses).summary(streams, BUILD_SAID_LINES)
    kept = []
    for line in found[:BUILD_SAID_LINES]:
        room = BUILD_SAID_CHARACTERS - len("\n".join(kept)) - bool(kept)
        if room < 1:
            break
        kept.append(line[:room])
    return kept


def without_failed_test(record, groups, result):
    """Whether a check failed while no test in its reports failed or was in error.

    Not when it failed only for skipped tests or a missing text (exit 0 and a test in every group), and not for
    a recognised failure of the environment."""
    if record["passed"] or record["failures"] or record["errors"] or record.get("environment_failure"):
        return False
    return bool(result.code) or any(not counts["tests"] for counts in groups.values())


def identity_text(item):
    """A test accepted in RED as a person reads it: shop com.example.CalcTest.adds. The suite is named when it is
    not the class, such as the file of a Python test."""
    suite = item["suite"] if item["suite"] != item["class"] else ""
    return " ".join(part for part in (item["module"], suite, f"{item['class']}.{item['name']}") if part)


class Quality:
    def __init__(self, cfg, cache=None, *, root=None, task_id=None, permit=None, execution=None, require_permit=False):
        self.cfg = cfg
        self.attended = True  # direct checks of local source; candidate workflows set this explicitly
        self.cache = cache  # where the consumer tests keep third-party dependencies between runs, if anywhere
        self.cancel = None  # set to stop the checks that run side by side when one of them cannot finish
        self.suite_names = {}
        self.inventories = {}  # logical baseline inventory per report group
        self.cases = {}  # the tests of each group of reports read, by the name it was collected under
        self.ran = {}  # each test and its status in each check of the GREEN that runs, by check name
        # The owner's permission for this command, in memory. With one, or when one is required, every process
        # is checked against it and the attended flag no longer decides.
        # The caller supplies this identity independently. Never infer it from the permit or a scratch copy.
        self.root = Path(root).resolve() if root else None
        self.task_id = task_id
        self.permit = permit
        self.require_permit = require_permit
        self.integration_patterns = None
        self.integration_sources = frozenset()  # candidate only, never inherited by a baseline subrun
        self.execution = execution or LocalExecution()
        if self.execution.isolated:
            versions = cfg["quality"].get("java_versions")
            if versions:
                tools = getattr(self.execution, "tools", None)
                require(tools and tuple(versions) == tools.versions, "Isolated checks cannot probe host JDKs")

    def subrun(self):
        """A Quality for a further run of the same command, such as the baseline inventory or the negative RED
        control: the same settings, cache, permission and executor, and nothing the first run collected."""
        other = Quality(self.cfg, self.cache, root=self.root, task_id=self.task_id,
                        permit=self.permit, execution=self.execution,
                        require_permit=self.require_permit)
        other.attended = self.attended
        other.cancel = self.cancel
        other.integration_patterns = self.integration_patterns
        return other

    def docker_unavailable(self, result, failures=()):
        if self.integration_patterns is None:
            return False
        return any(DOCKER_UNAVAILABLE.search(text) for text in (
            result.stdout, result.stderr, *(failure.get("message") or "" for failure in failures)))

    def operation(self, name, red=False):
        """The kind of process a check name starts, as a permit names it."""
        derived = {entry["name"] for entry in self.cfg.get("quality", {}).get("derived", [])}
        if red:
            return "red"
        if name.startswith("DIFF-"):
            return "diff"
        if name.endswith("-BASELINE"):
            return "baseline"
        if name in derived:
            return "derive"
        if name.removesuffix("-OTHER") in {entry["name"] for entry in self.cfg.get("quality", {}).get("prepare", [])}:
            return "prepare"
        return "check"

    def check_permit(self, operation):
        require(self.permit is not None, "Project commands need the owner's permission for this command; none was given")
        self.permit.validate(root=self.root, task_id=self.task_id, setup=setup_digest(self.cfg),
                             operation=operation, mode=self.execution.mode)

    def allowed(self, name, red=False):
        """Refuse before any process starts when this command may not run project commands."""
        if self.permit is not None or self.require_permit:
            self.check_permit(self.operation(name, red))
            return
        require(self.attended, "Unattended candidate checks require enforced OS isolation; use an attended run")

    def runtime_identity(self, cwd):
        """The programs and JDKs the checks run with: a changed one means saved GREEN evidence is not reused."""
        if self.permit is not None or self.require_permit:
            self.check_permit("probe")
        return self.execution.runtime_identity(self, cwd)

    def runtimes(self, cwd, versions):
        """Select JDKs using only the execution environment that owns this build."""
        if self.execution.isolated:
            if not versions:
                return {}
            self.check_permit("probe")
            return self.execution.java_runtimes(run_process)
        return java_runtimes(cwd, versions, self.cfg["quality"].get("jdk_homes"))

    def local_runtime_identity(self, cwd):
        """The runtime identity of checks that run as processes of this machine."""
        options = self.cfg["quality"]
        runtimes = dict(java_runtimes(cwd, options["java_versions"], options.get("jdk_homes")))
        programs = {name: shutil.which(name) for name in check_programs(options)}
        for check in options["checks"]:
            if jvm_abi.TOKEN in check["argv"] and check["java"] in runtimes:
                home, version = runtimes[check["java"]]
                try:
                    identity = jvm_abi.fingerprint(jvm_abi.tools_hash(jvm_abi.toolchain(home)))
                except OSError as error:
                    raise Blocked(f"{check['name']}: supply a complete JDK", code="missing_evidence") from error
                runtimes[check["java"]] = (home, version + " " + identity)
        return [{name: [path, Path(path).stat().st_mtime_ns if path else None] for name, path in programs.items()},
                {year: [str(home), version, (home / "bin/java").stat().st_mtime_ns]
                 for year, (home, version) in runtimes.items()}]

    def process(self, argv, cwd, evidence, name, runtime=None, uses=(), red=False):
        self.allowed(name, red)
        env = environment()
        with (cache_environment(self.cache, self.cfg, self.execution, self.cancel) as cache_vars,
              self.execution.scratch("verrun-check-") as temporary):
            env.update(cache_vars)
            settings = self.cfg["verrun"]
            home, scratch = Path(temporary) / "home", Path(temporary) / "tmp"
            home.mkdir(mode=0o700)
            scratch.mkdir(mode=0o700)
            env.update(HOME=str(home), TMPDIR=str(scratch), PYTHONNOUSERSITE="1")
            profile = build_profile(argv, uses)
            details = profile.configure(env, runtime, home, scratch, cwd, self.execution, run_process)
            try:
                result = self.execution.run(engine_argv(argv), cwd, runner=run_process, env=env, label=name,
                                            timeout=settings["timeout_seconds"], heartbeat=settings["heartbeat_seconds"],
                                            cancel=self.cancel, quiescent=True)
            except Blocked as error:
                if (self.integration_patterns is not None and Path(argv[0]).name == "docker"
                        and isinstance(error.__cause__, FileNotFoundError)):
                    raise Blocked("ENVIRONMENT_FAILURE: the Docker executable is unavailable") from error
                raise
        for stream in ("stdout", "stderr"):
            atomic_write(evidence / f"{name}.{stream}.log", redact(getattr(result, stream)).encode())
        record = {"gate": name, "command": argv, "exit_code": result.code, "seconds": result.duration,
                  **details}
        profile.before_reports(record, result)
        if result.code and self.docker_unavailable(result):
            record.update(environment_failure=True, integration_status="ENVIRONMENT_FAILURE")
        # A whitespace check takes no time and exits 1 for every changed file: its result line says more.
        if not name.startswith("DIFF-"):
            progress.say(f"[{name}] Exit {result.code} · {result.duration}s" + (progress.RED_ENDING if red else ""))
        return result, record

    def clear(self, directory, patterns):
        """Before a command runs, nothing is left where it will write its reports.

        A check that shares a folder with the one it needs would otherwise read what that one left behind.
        Only files inside the workspace and inside a build folder are removed."""
        folders = self.cfg["quality"]["build_directories"]
        for pattern in patterns:
            for name, path in report_paths(directory, pattern):
                require(build_output(name, folders), f"Report {name} exists before its check ran, outside a build folder")
                path.unlink()

    def capture_stdout(self, directory, item, result):
        """The destination is one exact approved report path, rechecked after the process exits."""
        if path := item.get("report_stdout"):
            require(build_output(path, self.cfg["quality"]["build_directories"]),
                    "report_stdout is outside the build folders")
            try:
                atomic_write(safe_path(directory, path), result.stdout.encode("utf-8"))
            except (OSError, UnicodeError) as error:
                raise Blocked(f"Could not capture report_stdout at {path}") from error

    def collect(self, directory, pattern, evidence, name, seen=None, *, report_format=DEFAULT_FORMAT):
        """Read fresh reports once, preserving hashes for both input and redacted evidence."""
        found = report_paths(directory, pattern)
        names, used = [source.name for _, source in found], set()
        counts, failures, cases, digests = dict(tests=0, failures=0, errors=0, skipped=0), [], [], {}
        suites = []
        folders = self.cfg["quality"]["build_directories"]
        try:
            for shown, source in found:
                require(seen is None or source not in seen, f"{name}: {shown} is counted by two groups of reports")
                if seen is not None:
                    seen.add(source)
                target = source.name if names.count(source.name) == 1 else shown.replace("/", "-")
                base, number = target, 1
                while target in used:
                    number += 1
                    target = f"{number}-{base}"
                used.add(target)
                raw = source.read_bytes()
                report = self.parser(report_format).parse(raw, module=module_of(shown, folders))
                saved = redact(raw.decode("utf-8")).encode()
                atomic_write(evidence / name / target, saved)
                digests[target] = {"original_sha256": report.original_sha256, "saved_sha256": sha(saved)}
                add_report(report, counts, failures, self.cfg["quality"].get("red", {}).get("selector_kind", "legacy"))
                cases.extend(parsed_cases(report))
                suites.extend(report.suites)
            if digests:
                atomic_write(evidence / (name + ".digests.json"),
                             json.dumps(digests, sort_keys=True).encode())
            self.suite_names[name] = list(dict.fromkeys(redact(suite.name) for suite in suites))
            self.cases[name] = cases
            self.inventories[name] = inventory(tuple(suites))
            return counts, failures
        except (InvalidEvidence, UnicodeError, OSError) as error:
            kind = "JUnit XML" if report_format == DEFAULT_FORMAT else report_format
            raise Blocked(f"{name}: invalid {kind} evidence") from error

    def runtime(self, item, runtimes):
        return runtimes[item["java"]] if "java" in item else None

    def parser(self, report_format=DEFAULT_FORMAT):
        rule = self.cfg["quality"].get("red", {})
        return parser_for(report_format, failure_text=rule.get("failure_text", "attribute"),
                          report_identity=rule.get("report_identity", "default"),
                          source_prefix=rule.get("source_prefix", ""))

    def preparation_key(self, workspace, entries):
        """Re-use preparation only inside this copy while its declared inputs and outputs still match."""
        inputs, outputs = {}, {}
        for step in entries:
            for name in step.get("inputs", ()):
                path = safe_path(workspace, name)
                require(path.is_file(), f"Prepare step {step['name']} needs {shown_name(name)}")
                inputs[name] = sha(path.read_bytes())
            for name in step.get("outputs", ()):
                path = safe_path(workspace, name.rstrip("/"))
                # Some tools choose between several possible outputs. Remember which ones they produced.
                if path.exists():
                    require(path.is_dir() if name.endswith("/") else path.is_file(),
                            f"Prepare step {step['name']} produced the wrong type for {shown_name(name)}")
                    info = path.stat()
                    outputs[name] = (info.st_ino, info.st_mtime_ns, info.st_size)
        return setup_digest(self.cfg), inputs, outputs

    def prepare(self, workspace, evidence, suffix=""):
        """Runs [[quality.prepare]] once in a fresh working copy, such as installing its dependencies. Returns None
        when every step passed or there are none, else the records to stop with: a failure is a blocked build
        environment, never something a writer can correct. A step may write only build output."""
        entries = self.cfg["quality"].get("prepare", [])
        if not entries:
            return None
        prepared = self.__dict__.setdefault("prepared", {})
        key = (Path(workspace).resolve(), suffix)
        if prepared.get(key) == self.preparation_key(workspace, entries):
            return None
        prepared.pop(key, None)
        records = []
        for entry in entries:
            name = entry["name"] + suffix
            # Hide only this step's outputs. A root file is distinct from a folder name at any depth.
            folders = self.cfg["quality"]["build_directories"]
            if "outputs" in entry:
                folders = [path if "/" in path else "./" + path for path in entry["outputs"]]
            before = tree_state(workspace, folders)
            result, record = self.process(entry["argv"], workspace, evidence, name)
            after = tree_state(workspace, folders)
            # A fresh install can create the parent of a declared output. Keep checking every
            # sibling, changed directory, link and file outside those outputs.
            created_parents = {item for item in after.keys() - before.keys()
                               if after[item][0] == "d" and any(path.startswith(item + "/") for path in folders)}
            stray = sorted(item for item in before.keys() | after.keys()
                           if before.get(item) != after.get(item) and item not in created_parents)
            require(not stray, f"Prepare step {name} wrote outside its outputs and the build folders: "
                               + ", ".join(shown_name(item) for item in stray[:3]))
            said = clean_stream(result.stdout) + "\n" + clean_stream(result.stderr)
            matched = next((text for text in entry.get("failure_output", []) if text in said), None)
            failed = bool(result.code) or matched is not None
            record.update(passed=not failed)
            if failed:
                record.update(environment_failure=True,
                              reason=(f"{name} could not prepare the working copy"
                                      + (f": it printed {matched!r}" if matched else f": exit {result.code}")),
                              build_said=build_said(entry["argv"], (), result))
                records.append(record)
                return records
            records.append(record)
        prepared[key] = self.preparation_key(workspace, entries)
        return None

    def red(self, task, workspace, evidence):
        rule = self.cfg["quality"]["red"]
        runtimes = self.runtimes(workspace, [rule["java"]]) if "java" in rule else {}
        require("java" not in rule or rule["java"] in runtimes, f"RED needs Java {rule.get('java')}")
        # Every value filled in is trusted configuration or a validated path of the task.
        argv, reports = red_command(task, rule, self.cfg["quality"])
        name = (rule["uses"][0].upper() if rule.get("uses") else "TEST") + "-RED"
        if stop := self.prepare(workspace, evidence):
            return stop
        self.clear(workspace, [reports])
        result, record = self.process(argv, workspace, evidence, name, self.runtime(rule, runtimes), rule.get("uses", ()),
                                      red=True)
        if record.get("integration_status"):
            return [dict(record, passed=False)]
        self.capture_stdout(workspace, rule, result)
        counts, failures = self.collect(workspace, reports, evidence, "red-xml",
                                        report_format=rule.get("report_format", DEFAULT_FORMAT))
        record.update(counts, assertions=[f["test"] for f in failures],
                      failure_details=[details(f) for f in failures[:10]],
                      passed=expected_red(result, counts, failures, task, rule))
        profile = build_profile(argv, rule.get("uses", ()))
        profile.after_reports(record, result)
        if self.docker_unavailable(result, failures):
            record.update(passed=False, environment_failure=True, integration_status="ENVIRONMENT_FAILURE")
        if result.code and counts["tests"] == 0 and not record.get("environment_failure"):
            streams = (clean_stream(text) for text in (result.stdout, result.stderr))
            if advice := profile.red_diagnostic(streams, task.get("test_files", ())):
                record["test_diagnostic"] = advice
        if (not record["passed"] and not record.get("environment_failure")
                and counts["tests"] == counts["failures"] == 1 and task.get("test_updates")
                and marked_assertions(result, counts, failures, task, rule)):
            # Remain failed until the workflow checks approval, exact edits and the unchanged test.
            if identity := single_red.candidate(task, failures, self.cases.get("red-xml", [])):
                record["single_assertion"] = identity
        if record["passed"]:
            accepted = []
            for item, status in self.cases.get("red-xml", []):
                if status in {"failure", "error"} and item not in accepted:
                    accepted.append(item)
            if accepted:
                record["red_tests"] = accepted
        return [record]

    def check(self, check, directory, evidence, runtime, name=None):
        """One configured check, and what its test reports say. Every group of reports must have run a test.

        A check that asks for no reports passes on its exit code, and on the texts it must print. Its record
        holds no count of tests: nothing was counted, which is not the same as no test."""
        name = name or check["name"]
        uses = check.get("uses", ())
        reports = check.get("reports", {})
        self.clear(directory, reports.values())
        result, record = self.process(check["argv"], directory, evidence, name, runtime, uses)
        if record.get("integration_status"):
            return dict(record, passed=False, reports={}, failure_details=[])
        self.capture_stdout(directory, check, result)
        totals = dict(tests=0, failures=0, errors=0, skipped=0)
        groups, failures, seen = {}, [], set()
        ran = self.ran[name] = []
        for label, pattern in reports.items():
            group = report_key(name, label)
            try:
                counts, failed = self.collect(directory, pattern, evidence, group, seen,
                                              report_format=check.get("report_format", DEFAULT_FORMAT))
            except Blocked as error:
                if pattern in (self.integration_patterns or ()):
                    raise Blocked(f"MISSING_EVIDENCE: {error}") from error
                raise
            ran += self.cases.get(group, [])
            groups[label] = counts
            failures += failed
            for key, count in counts.items():
                totals[key] += count
        printed = all(text in result.stdout for text in check.get("output", []))
        if jvm_abi.TOKEN in check["argv"] and result.code == 0:
            proof = jvm_abi.confirmed_output(
                directory.resolve(), check["argv"][-1], result.stdout, runtime,
                is_output=lambda path: build_output(path, self.cfg["quality"]["build_directories"]))
            require(proof, f"{name}: missing or changed binary evidence. Rebuild and check the artifacts.",
                    code="missing_evidence")
            record["binary_evidence"] = proof
        allow_skipped = skips.allowed(self.cfg)
        success = (all(passed(result, counts, allow_skipped=allow_skipped) for counts in groups.values())
                   if reports else result.code == 0)
        # Which tests failed and why: a correction needs more than the counts.
        record.update(totals, reports=groups, failure_details=[details(f) for f in failures[:10]],
                      passed=printed and success)
        if record["passed"] and totals["skipped"]:
            record["skips_allowed"] = True
        if not reports:
            del record["tests"]
        profile = build_profile(check["argv"], uses)
        profile.after_reports(record, result)
        if "postgresql_version" in check:
            from . import postgresql
            postgresql.confirm(record, check["postgresql_version"], result.stdout)
        if not record["passed"] and self.docker_unavailable(result, failures):
            record.update(environment_failure=True, integration_status="ENVIRONMENT_FAILURE")
        if check.get("output"):
            record["expected_output"] = printed
        if not record["passed"] and (hint := profile.hint(result.stdout)):
            record["hint"] = redact(hint)[:300]
        if without_failed_test(record, groups, result):
            # What the command said, or, when it succeeded, which groups of reports held no test.
            empty = [label for label, counts in groups.items() if not counts["tests"]]
            record["build_said"] = (["no test was reported for " + ", ".join(empty)] if not result.code and empty
                                    else build_said(check["argv"], uses, result))
            if result.code and not record.get("tests"):
                streams = [clean_stream(result.stdout), clean_stream(result.stderr)]
                if (result.code == 1 and not seen and record.get("expected_output", True)
                        and profile.production_compile_failure(streams, directory, self.integration_sources)):
                    record["production_compile_failure"] = True
                if diagnostics := profile.syntax_diagnostics(streams):
                    record["syntax_diagnostics"] = diagnostics
                    record["diagnostics_complete"] = True
        return record

    def baseline(self, check, before, evidence, runtime):
        """The same check on the approved source without the candidate, in a copy of its own.

        Only asked for when the candidate's check failed in tests the task does not write, or failed while no
        test failed. If the source fails the same way without the change, no change of the candidate can make it
        pass.
        """
        with tempfile.TemporaryDirectory(prefix="baseline-", dir=before.parent) as temporary:
            copy = Path(temporary) / "source"
            shutil.copytree(before, copy, symlinks=True,
                            ignore=ignore_build_outputs(before, self.cfg["quality"]["build_directories"]))
            stop = self.prepare(copy, evidence, "-BASELINE")
            record = stop[-1] if stop else self.check(check, copy, evidence, runtime, f"{check['name']}-BASELINE")
        return {key: record.get(key) for key in ("gate", "passed", "exit_code", "tests", "failures", "errors",
                                                  "failure_details", "hint", "build_said")}

    def after(self, checks, directory, evidence, runtime):
        """The checks that use what another check has just built, one after the other in its folder."""
        records = [self.check(check, directory, evidence, runtime) for check in checks]
        for check, record in zip(checks[:-1], records[:-1]):
            if jvm_abi.TOKEN in check["argv"] and record.get("passed"):
                require(jvm_abi.matches(directory.resolve(), check["argv"][-1], record["binary_evidence"], runtime[0]),
                        "Built artifacts changed during a later check. Rebuild and verify.", code="missing_evidence")
        return records

    def red_in_green(self, task, records):
        """Every test accepted in RED must have passed in a check of this GREEN, never in a baseline run.

        All present: the last counted check says how many, and no record is added. Otherwise one failed
        record names the tests that are not there. A GREEN is judged when the checks that ran passed, or failed
        only because tests were skipped: a skipped test did not pass. Any other failure is left to the correction.
        After a check with skipped tests the others do not run, so then only a RED test that was skipped counts."""
        wanted = task.get("red_tests")
        ran = [record for record in records if "reason" not in record]
        if not wanted or not all(record["passed"] or only_skipped(record) for record in ran):
            return
        tests = [test for record in ran for test in self.ran.get(record["gate"], [])]
        passed_tests = [item for item, status in tests if status == "passed"]
        absent = [item for item in wanted if item not in passed_tests]
        if any("reason" in record and not record.get("missing") for record in records):
            absent = [item for item in absent if (item, "skipped") in tests]
        if absent:
            records.append({"gate": "RED-IN-GREEN", "passed": False, "expected": len(wanted),
                            "absent": [identity_text(item) for item in absent]})
            return
        if not all(record["passed"] for record in records):
            return
        last = next((record for record in reversed(records)
                     if type(record.get("tests")) is int and not record["gate"].startswith("DIFF-")), None)
        if last is not None:
            last["accepted_red"] = len(wanted)

    def compare_baseline_inventory(self, baseline, *, test_moves=None):
        """Preserve exact identities unless an approved declaration proves the replacement."""
        if skips.allowed(self.cfg):
            for group, current in self.inventories.items():
                # Match exact invocations so [1] cannot be skipped in place of [2].
                prior = getattr(baseline.get(group), "skipped", {})
                if any(count > prior.get(case, 0) for case, count in getattr(current, "skipped", {}).items()):
                    raise Blocked("New or newly skipped tests in " + plain(group) +
                                  " must run and pass", code="missing_evidence")
        if test_moves is not None and test_moves != []:
            from .evidence.inventory import reconcile_test_moves

            try:
                verified = reconcile_test_moves(baseline, self.inventories, test_moves, display=plain)
            except Blocked as error:
                error.code = "missing_evidence"
                raise
            progress.say(f"[VERRUN] Test methods moved and found in the approved reports: {len(verified)}")
            return []
        reductions = []
        for group, known in sorted(baseline.items()):
            difference = compare_inventory(known, self.inventories.get(group, {}))
            if difference.missing:
                names = [identity_text({"module": item.identity.module, "suite": item.identity.owner,
                                        "class": item.identity.owner, "name": item.identity.method})
                         for item in difference.missing]
                raise Blocked("Baseline test inventory lost methods in " + plain(group) + ": " +
                              "; ".join(plain(name) for name in names[:10]), code="missing_evidence")
            reductions.extend({"group": plain(group),
                               "identity": {key: plain(value) for key, value in asdict(item.identity).items()},
                               "baseline": item.baseline, "candidate": item.candidate}
                              for item in difference.reduced)
        return reductions

    def derive(self, workspace, evidence, original, manifest):
        """Runs each [[quality.derived]] command in the candidate's folder, in the order written, and collects what
        it wrote below its own paths. Returns (records, found, left): one record per entry, as a check's; found
        maps each file to (entry name, text), and is empty unless every command passed; left names what a failed
        command left below its paths, which is not a stray write.

        A command may write only below its paths and in build folders: any other change stops the task, also when
        the command failed. A file taken is UTF-8 text without a credential-shaped added line, and no file of the
        baseline below the paths may be gone."""
        options = self.cfg["quality"]
        folders = options["build_directories"]
        if stop := self.prepare(workspace, evidence):
            return stop, {}, set()
        baseline = tree_state(original, ())
        first = tree_state(workspace, folders)
        records, found, left, failed = [], {}, set(), None
        for entry in options.get("derived", []):
            name, paths = entry["name"], entry["paths"]
            if failed:
                records.append({"gate": name, "passed": False, "reason": f"{failed} failed first"})
                continue
            record = self.check({"name": name, "argv": entry["argv"]}, workspace, evidence, None)
            require(tree_state(original, ()) == baseline,
                    f"Derived command {name} changed the approved baseline copy")
            after = tree_state(workspace, folders)
            stray_files(name, paths, first, after)
            for old, item in sorted(manifest.items()):
                if item["kind"] != "M" and claimed_file(old, paths) and not build_output(old, folders):
                    require(after.get(old, ("d",))[0] != "d", f"derived {name} removed {shown_name(old)}")
            # A claimed directory itself must remain a directory, and a claimed file cannot become a directory.
            for path in paths:
                claimed = path.removesuffix("/")
                item = after.get(claimed)
                if item is not None:
                    require((item[0] == "d") == path.endswith("/"),
                            f"derived {name}: {shown_name(claimed)} does not match its configured file or folder")
            records.append(record)
            changed = [file for file, item in after.items()
                       if item[0] != "d" and claimed_file(file, paths) and item != first.get(file)]
            for file in sorted(changed):
                validate_derived_name(file, name)
                left.add(file)
                if record["passed"]:
                    item = manifest.get(file)
                    if item and item["sha256"] == after[file][-1] and after[file][0] == "f":
                        # Keep the approved mode when the command changed only permissions.
                        target = workspace / file
                        atomic_write(target, target.read_bytes(), mode=0o700 if item["kind"] == "X" else 0o600)
                        after[file] = ("f", target.lstat().st_mode, item["sha256"])
                    else:
                        found[file] = (name, taken_text(name, file, workspace, original, manifest))
            first = after
            if not record["passed"]:
                failed = name
        return records, ({} if failed else found), (left if failed else set())

    def diff_checks(self, workspace, evidence, before, edited, *, start=1):
        return list(green_preflight.diff_records(self.process, self.cfg["quality"]["diff"], workspace,
                                                 evidence, before, edited, start=start))

    def green(self, task, workspace, evidence, before, edited, derived=None):
        options = self.cfg["quality"]
        self.ran = {}
        self.suite_names = {}
        self.inventories = {}
        preserve = task.get("kind") == "refactor" and task.get("verification") == "preserve"
        checks = [check for check in options["checks"] if required(check, task)]
        if preserve and (derived or edited) and complete_layout(options) and len(checks) > 1:
            checks = module_check_order(options, task, checks)
        records = list(derived or [])
        failed_first = next((record["gate"] for record in records if not record["passed"] and "reason" not in record), None)
        if failed_first:
            return records + green_preflight.not_run(checks, failed_first)
        if any(record.get("environment_failure") for record in records):
            return records
        diffs = self.diff_checks(workspace, evidence, before, edited) if edited else []
        records.extend(diffs)
        if failed_diff := next((item["gate"] for item in diffs if not item["passed"]), None):
            return records + green_preflight.not_run(checks, failed_diff)
        if stop := self.prepare(workspace, evidence):
            return records + stop
        first = [check for check in checks if "needs" not in check]
        users = {check["name"]: [other for other in checks if other.get("needs") == check["name"]] for check in first}
        runtimes = self.runtimes(workspace, options["java_versions"])
        available = [("java" not in check or check["java"] in runtimes) for check in first]
        self.cancel = threading.Event()
        with tempfile.TemporaryDirectory(prefix="other-checks-", dir=workspace.parent) as temporary, \
                ThreadPoolExecutor(max_workers=1) as pool:
            # A check that needs what another has built runs in that one's folder, and the next check may clean
            # the output away. So the checks after it run in a copy of the candidate meanwhile. No source
            # path is inside a build folder, so leaving those out leaves out build output only.
            copy, names = Path(temporary) / "candidate", None
            if any(users[check["name"]] and any(available[index + 1:]) for index, check in enumerate(first)):
                shutil.copytree(workspace, copy, symlinks=True,
                                ignore=ignore_build_outputs(workspace, options["build_directories"]))
                names = files(copy)
                unbuilt = read_manifest(copy, names)[0]
                if stop := self.prepare(copy, evidence, "-OTHER"):
                    return records + stop
            directory, failed, waiting, busy = workspace, None, [], {}
            try:
                for check, runnable in zip(first, available):
                    name = check["name"]
                    if not runnable:
                        records.append({"gate": name, "passed": not options["require_all_java_versions"],
                                        "reason": f"Java {check['java']} unavailable", "missing": True})
                    elif failed:
                        # The candidate goes back as it is; another check of it could only cost time.
                        records.append({"gate": name, "passed": False, "reason": f"{failed} failed first"})
                    else:
                        if directory in busy:
                            busy.pop(directory).result()  # its build output is still in use
                        runtime = self.runtime(check, runtimes)
                        records.append(self.check(check, directory, evidence, runtime))
                        if not records[-1]["passed"]:
                            failed = name
                            # workflow always makes the snapshot: the folder guard only matters for callers in tests.
                            latest = records[-1]
                            integration_stop = self.integration_patterns is not None and (
                                latest.get("environment_failure") or
                                self.integration_patterns.intersection(check.get("reports", {}).values()))
                            if not integration_stop and (outside(task, latest["failure_details"])
                                    or ("build_said" in latest and before.is_dir())):
                                records[-1]["baseline"] = self.baseline(check, before, evidence, runtime)
                        elif users[name]:
                            busy[directory] = pool.submit(self.after, users[name], directory, evidence, runtime)
                            waiting.append((len(records), busy[directory]))
                            directory = copy if names is not None else directory
                for position, future in reversed(waiting):
                    records[position:position] = future.result()
            except BaseException:
                self.cancel.set()  # the check that is still running stops with this one
                raise
            if names is not None:
                # The copy is held to what the controller requires of the candidate's own workspace.
                require(read_manifest(copy, names)[0] == unbuilt, "Quality command changed candidate files")
                require(all(name in names or build_output(name, options["build_directories"]) for name in files(copy)),
                        "Quality command wrote files outside build outputs")
        ran = {record["gate"] for record in records}
        # Not run, which is not the same as unavailable: "missing" is for a Java runtime that is not installed.
        records += [{"gate": check["name"], "passed": False, "reason": f"{check['needs']} did not pass"}
                    for check in checks if "needs" in check and check["name"] not in ran]
        if task.get("verification") == "preserve":
            for record in records:
                if record.pop("skips_allowed", False):
                    record["passed"] = False
        self.red_in_green(task, records)
        return records
