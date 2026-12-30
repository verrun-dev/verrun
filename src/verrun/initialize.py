"""verrun init: make a repository ready for Verrun, without a model wherever that is possible.

init reads the repository it is run in, never the one Verrun is installed in: it shows what the repository
holds and which files say so, makes sure the personal settings exist and are ignored by Git, and checks
README.md and AGENTS.md. Only a missing or empty document can lead to a model call, one for both, after the
owner chose a provider and a model, signed in and said yes to exactly that call.

No command found in the repository is run. Outside the policy hash: init plans no task and approves nothing.
"""
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import tomllib

from . import init_dialog, init_display, progress, project_start, prompts, proposal_runtime, ui
from .cli import LOCAL, cli, started_as
from .proposal import propose
from .proposal_runtime import run_proposal, run_proposals
from .proposal_common import STARTER_ALLOWED
from .core import (SETTINGS, VerrunError, Blocked, atomic_write, git_environment, init_choice, load_config, require,
                   safe_path, write_json)
from .display import Display
from .init_dialog import Checks, fitted
from .intake import intake_lock
from .source_reading import BINARY, LIMITS, SECRET, SKIPPED_FOLDERS, readable, text_of
from .onboarding import (CONSENTS, LOCAL_FILE, ask_missing, capabilities, check_sign_in, missing_consents,
                         offer_sign_in, first_commit_steps, override_lines, starter_text, take_back, untouched,
                         used_providers, with_consents, with_setting)
from .providers import ADAPTERS, CATALOG, NAMES, SIGNED_IN, Providers, redact

ENGINE = Path(__file__).resolve().parents[2]  # the checkout Verrun runs from: its provider interfaces
SHARED = ".verrun/verrun.toml"
EARLIER = ".ai-factory"  # the folder of Factory, the name this tool had before it was Verrun


def check_earlier_settings(root):
    """Only a shared Factory configuration requires migration. Never open its personal state."""
    folder = root / EARLIER
    require(not folder.is_symlink(), f"Cannot check the old settings through a symlink: {EARLIER}")
    try:
        (folder / "factory.toml").lstat()
    except (FileNotFoundError, NotADirectoryError):
        return
    except OSError as error:
        raise Blocked(f"Cannot check {EARLIER}/factory.toml: {error.strerror}") from error
    raise Blocked(earlier_settings(root))


def warn_on_restart(root, out):
    """Distinguish a missing tracked setup from a first install, without loading deleted settings."""
    if (root / SHARED).exists():
        return
    if git(root, "ls-files", "--deleted", "-z", "--", SHARED).stdout:
        out(ui.wrap("Git still tracks the deleted .verrun/verrun.toml. A fresh init proposes new settings. "
                    "It cannot recover custom checks, role files or project documents. "
                    "Review git diff -- .verrun before committing."))


def earlier_settings(root):
    """What to say in a repository that still has Factory's folder: Verrun reads and changes nothing in it."""
    return (f"{root} has settings from Factory, the earlier name of Verrun, in {EARLIER}/. Verrun does not read "
            "them and has changed nothing. Approvals and open tasks do not carry over: finish or cancel them with "
            "the Factory checkout that made them, then move the settings:\n"
            f"  git mv {EARLIER} .verrun\n"
            "  git mv .verrun/factory.toml .verrun/verrun.toml\n"
            "  mv .verrun/factory.local.toml .verrun/verrun.local.toml   (if you have one)\n"
            "In verrun.toml and verrun.local.toml, rename the table [factory] to [verrun] and every "
            f"{EARLIER} to .verrun; in .verrun/.gitignore, /factory.local.toml to /verrun.local.toml.")
IGNORE_FILE = ".verrun/.gitignore"
IGNORED = ("/verrun.local.toml", "/local/")
DRAFT = ".verrun/local/init/draft.json"
DOCUMENTS = {"README.md": "readme", "AGENTS.md": "agents"}
FEW_SOURCE_FILES = 10  # below this many source and test files, the draft prompt says that style is seen in few files
CONTEXT_ONLY = "unsupported"  # build_verification in a shared file init wrote: no complete task can run yet

# What only the owner knows about a repository with no source and no test file yet: asked before the draft call,
# at most five, each one skipped with Enter. (key, question, the document it is asked for, or None for both)
QUESTIONS = (
    ("purpose", "What should this project solve, and for whom?", "README.md"),
    ("use", "How will it be used: a web application, an API, a command, a library?", "README.md"),
    ("technology", "Which language, framework and build tool will it use?", None),
    ("services", "Which database or external services will it depend on?", None),
    ("rules", "What must a coding agent always do, or never do, in this project?", "AGENTS.md"),
)
ANSWER_LIMIT = 400  # characters of one answer that reach the prompt

SCHEMA = {"type": "object", "additionalProperties": False,
          "properties": {"readme": {"type": ["string", "null"]}, "agents": {"type": ["string", "null"]}},
          "required": ["readme", "agents"]}

BUILD_FILES = {"pyproject.toml", "setup.py", "setup.cfg", "requirements.txt", "requirements-dev.txt", "Pipfile",
               "tox.ini", "noxfile.py", "pom.xml", "build.gradle", "build.gradle.kts", "settings.gradle",
               "settings.gradle.kts", "package.json", "Cargo.toml", "go.mod", "Makefile", "CMakeLists.txt",
               "Gemfile", "composer.json"}
LANGUAGES = {".py": "Python", ".kt": "Kotlin", ".kts": "Kotlin", ".java": "Java", ".ts": "TypeScript",
             ".tsx": "TypeScript", ".js": "JavaScript", ".jsx": "JavaScript", ".go": "Go", ".rs": "Rust",
             ".cs": "C#", ".rb": "Ruby", ".php": "PHP", ".scala": "Scala", ".swift": "Swift", ".c": "C",
             ".h": "C", ".cpp": "C++", ".hpp": "C++", ".sh": "Shell"}
TEST_NAME = re.compile(r"(^test_.*\.py$|_test\.(py|go)$|Tests?\.(kt|java|cs|scala)$|\.(test|spec)\.[jt]sx?$)")


def git(root, *args, check=True):
    environment = git_environment()
    result = subprocess.run(["git", "-c", "core.fsmonitor=false", *args], cwd=root, env=environment,
                            capture_output=True, timeout=30)
    if check and result.returncode:
        raise Blocked(f"git {' '.join(args)} failed in {root}: {result.stderr.decode(errors='replace').strip()}")
    return result


def git_root(directory):
    """The top of the Git repository `directory` is in, or None outside one."""
    try:
        result = git(directory, "rev-parse", "--show-toplevel", check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return Path(os.fsdecode(result.stdout.strip())).resolve() if result.returncode == 0 else None


def target_root(cwd, engine=ENGINE):
    """The repository a task command works on: the checkout the owner stands in, and None outside any Git
    repository. Another checkout or worktree of the engine's own repository is a repository like any other:
    the engine that runs is never taken for the code it works on, which is what lets a stable engine work on
    a candidate of itself."""
    return git_root(cwd)


def command(root, engine=ENGINE, cwd=None):
    """How the owner starts Verrun from where they stand: ./verrun at the top of Verrun's own checkout,
    its full path anywhere else, a subfolder or another worktree included, so a Next line runs as shown."""
    return cli() if cwd is None and cli() != LOCAL else started_as(LOCAL, engine, cwd)


# ---------------------------------------------------------------- configuration

def context_only(root):
    """True when the shared settings are the minimal ones init writes: Verrun can read the repository,
    draft its documents and keep personal settings, but cannot verify a build, so it runs no complete task."""
    path = root / SHARED
    if not path.is_file():
        return False
    with path.open("rb") as source:
        return tomllib.load(source).get("build_verification") == CONTEXT_ONLY


def accepted_checks(root):
    """The checks of [quality] in the shared .verrun/verrun.toml, one line per check, as configured (not run).
    Only the shared file is read, never verrun.local.toml. [] when there is nothing to give a model: no file,
    an unreadable one, the context-only settings, or no usable [[quality.checks]] entry."""
    try:
        with (root / SHARED).open("rb") as source:
            shared = tomllib.load(source)
    except (OSError, ValueError):
        return []
    if shared.get("build_verification") == CONTEXT_ONLY:
        return []
    quality = shared.get("quality")
    entries = quality.get("checks") if isinstance(quality, dict) else None
    if not isinstance(entries, list):
        return []
    lines = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        argv = entry.get("argv")
        if not isinstance(argv, list) or not argv or not all(isinstance(part, str) for part in argv):
            continue
        name = entry.get("name")
        line = f"  {name if isinstance(name, str) and name else 'check'}: {' '.join(argv)}"
        if redact(line) == line:  # as for the files: what looks like a credential is never sent
            lines.append(line)
    return lines


def shared_text(root):
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", root.name).strip("-") or "project"
    return "\n".join([
        "# Shared Verrun settings for this repository. Commit this file.",
        "# Personal settings, such as your provider and model, are in verrun.local.toml, which Git ignores.",
        "schema_version = 2",
        f'project = "{name}"',
        "# Verrun can read this repository, draft README.md and AGENTS.md, and keep your personal settings.",
        "# It cannot run a complete task here yet: no build checks are saved. verrun init proposes them.",
        f'build_verification = "{CONTEXT_ONLY}"',
    ]) + "\n"


def load_context(root, engine=ENGINE, *, include_local=True):
    """The settings of a context-only repository: its own minimal shared file, the provider interfaces of
    the engine's defaults without their model IDs, and the owner's personal settings."""
    with (root / SHARED).open("rb") as source:
        shared = tomllib.load(source)
    require(shared.get("schema_version") == 2 and shared.get("build_verification") == CONTEXT_ONLY
            and set(shared) <= {"schema_version", "project", "build_verification"},
            f"Unsupported {SHARED}: this repository's shared settings hold more than init can read")
    with SETTINGS.open("rb") as source:  # the engine's own defaults: no project's settings are read for this
        base = tomllib.load(source)
    cfg = {"project": shared.get("project"), "context_only": True, "tasks": {}, "display": {}, "init": {},
           "providers": {name: {k: v for k, v in spec.items() if k != "default_model"}
                         for name, spec in base["providers"].items()},
           "verrun": {"timeout_seconds": base["verrun"]["timeout_seconds"],
                       "heartbeat_seconds": base["verrun"]["heartbeat_seconds"], "interactive": True}}
    local = safe_path(root, LOCAL_FILE)
    if not include_local or not local.is_file():
        return cfg
    with local.open("rb") as source:
        overrides = tomllib.load(source)
    require(set(overrides) <= {"verrun", "providers", "init", "display"},
            f"{LOCAL_FILE} has a section this repository cannot use yet: only [verrun], [init], [providers.NAME] "
            "and [display] apply where build verification is not supported")
    verrun = overrides.get("verrun", {})
    require(set(verrun) <= {*CONSENTS, "interactive", "lessons"} and all(type(v) is bool for v in verrun.values()),
            "Invalid [verrun] in verrun.local.toml")
    cfg["verrun"].update(verrun)
    for name, changes in overrides.get("providers", {}).items():
        require(name in cfg["providers"] and set(changes) <= {"executable"}
                and isinstance(changes.get("executable", "x"), str) and changes.get("executable", "x")
                and not changes.get("executable", "x").startswith("-"), "Invalid provider override in verrun.local.toml")
        cfg["providers"][name].update(changes)
    cfg["init"] = init_choice(cfg, overrides.get("init", {}))
    cfg["display"] = dict(overrides.get("display", {}))
    return cfg


def context_report(root, engine=ENGINE):
    """Settings for the commands that only read, doctor and models, in a context-only repository: the owner's
    providers and consents, the engine's default roles and pipelines, and no build checks, since the project has
    not said what they are."""
    with SETTINGS.open("rb") as source:
        defaults = tomllib.load(source)
    cfg = load_context(root, engine)
    return {**cfg, "roles": defaults["roles"], "pipelines": defaults["pipelines"],
            "providers": {name: {**defaults["providers"][name], **spec} for name, spec in cfg["providers"].items()},
            "quality": {"java_versions": [], "checks": [], "red": {"argv": ["/not-configured"]}}}


NO_CHECKS = ("After adding the missing build files, run verrun init again. "
             "To run tasks here, replace .verrun/verrun.toml with one that has [quality], [workspace] and "
             "[classification], as the Python example in Verrun's guide, docs/guide.md, shows.")


def load_project(root, engine=ENGINE):
    return load_context(root, engine) if context_only(root) else load_config(root / SHARED)


def checked(root, engine, text):
    """Load the shared settings with a proposed personal file, exactly as the next command will."""
    with tempfile.TemporaryDirectory() as temporary:
        copy = Path(temporary)
        (copy / ".verrun").mkdir()
        (copy / SHARED).write_bytes((root / SHARED).read_bytes())
        (copy / LOCAL_FILE).write_text(text)
        return load_context(copy, engine) if context_only(root) else load_config(copy / SHARED)


def save_personal(root, engine, before, text):
    """Replace the personal settings with `text` if they still read `before`; the result must load first."""
    safe_path(root, LOCAL_FILE)
    checked(root, engine, text)
    with intake_lock(safe_path(root, ".verrun/local")):
        local = safe_path(root, LOCAL_FILE)
        current = local.read_text() if local.exists() else None
        require(current == before, f"{LOCAL_FILE} changed while this command ran. Nothing was written: run it again.")
        atomic_write(local, text.encode(), 0o600)


def create_only(path, data, mode=0o644):
    """Write a file that does not exist yet. False, and nothing written, when it exists by now."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as sink:
        temporary = Path(sink.name)
        os.fchmod(sink.fileno(), mode)
        sink.write(data)
        sink.flush()
        os.fsync(sink.fileno())
    try:
        os.link(temporary, path)  # fails when the name exists: a file someone else made is never replaced
        return True
    except FileExistsError:
        return False
    finally:
        temporary.unlink(missing_ok=True)


def ignored(root, name):
    return git(root, "check-ignore", "-q", name, check=False).returncode == 0


def ensure_ignored(root, out):
    """Make Git ignore the personal settings and the local state before either exists. Existing rules stay;
    missing lines are added to .verrun/.gitignore, which belongs in version control."""
    names = (LOCAL_FILE, ".verrun/local/state.json")
    if all(ignored(root, name) for name in names):
        return False
    path = safe_path(root, IGNORE_FILE)
    before = path.read_text() if path.is_file() else ""
    missing = [line for line in IGNORED if line not in before.splitlines()]
    if missing:
        text = before + ("" if not before or before.endswith("\n") else "\n") + "\n".join(missing) + "\n"
        atomic_write(path, text.encode(), 0o644)
        out(fitted(f"  {IGNORE_FILE}  · added {'  '.join(missing)}", "    ", paths=[IGNORE_FILE]))
    for name in names:
        require(ignored(root, name), f"Git does not ignore {name} even with {IGNORE_FILE}: another rule or a "
                                     "tracked file keeps it in version control. Nothing personal was written.")
    return bool(missing)


def prepare_settings(root, engine, out):
    """The shared and personal settings init needs. Returns what happened to each file, for the summary."""
    done = {}
    require(not (root / ".verrun").is_symlink(), "Symlink is outside Verrun scope: .verrun")
    shared = safe_path(root, SHARED)
    if shared.is_file():
        done[SHARED] = "kept"
    else:
        require(not shared.exists(), f"{SHARED} is not a file")
        created = create_only(shared, shared_text(root).encode())
        done[SHARED] = "created" if created else "kept"
    done[IGNORE_FILE] = "updated" if ensure_ignored(root, out) else "kept"
    local = safe_path(root, LOCAL_FILE)
    if local.is_file():
        done[LOCAL_FILE] = "kept"
    else:
        require(not local.exists(), f"{LOCAL_FILE} is not a file")
        text = starter_text(root)
        checked(root, engine, text)
        done[LOCAL_FILE] = "created" if create_only(local, text.encode(), 0o600) else "kept"
    return done


def settings_now(shared):
    """The shared settings as they are on disk now, or None without a file."""
    try:
        return shared.read_bytes()
    except (FileNotFoundError, IsADirectoryError):
        return None


def changed_since(shared, before):
    """What someone else did to the shared settings since they read `before`: created, changed, deleted or None."""
    now = settings_now(shared)
    if now == before:
        return None
    return "created" if before is None else "deleted" if now is None else "changed"


def save_checks(shared, before, text):
    """Save the accepted checks where the settings still are what the owner was asked about: no file, or the
    reading-only one in `before`. Otherwise nothing is written, and what happened to the file is returned."""
    if happened := changed_since(shared, before):
        return happened
    if before is None:
        return None if create_only(shared, text.encode()) else "created"
    atomic_write(shared, text.encode(), 0o644)
    return None


def coverage_problem(root, names):
    """A function from a proposal to why its checks cannot verify the repository, or None. A build can have test
    reports that are mandatory: checks without them would be refused by the repository gate."""
    if not {"pom.xml", "build.gradle", "build.gradle.kts"} & set(names):
        return lambda item: None
    from .verification_coverage import repository
    coverage = repository(root, names)
    if not coverage.required:
        return lambda item: None
    return lambda item: coverage.setup_problem(tomllib.loads(item["text"])["quality"]["checks"])


def offer_checks(root, ask, out, accept=False, verbose=False):
    """Before the shared settings are written: propose the project's checks, workspace and classification.

    The proposal names commands Verrun would run in every task, so only a yes at a terminal makes it the
    project's settings. It is offered where there are no shared settings yet, or only the ones init wrote for
    reading. Nothing is run here. Returns what became of the proposal, which is true only when it was written.
    At a terminal the question follows a summary, and v shows the whole file before the answer. The file is
    printed in full first with verbose, in a log, and with accept: the command was typed with --accept-proposal.
    That is the owner's yes, given in the command, for where no question can be asked.
    Settings that someone else creates, changes or deletes before the answer are left as they are then."""
    shared = safe_path(root, SHARED)
    before = settings_now(shared)

    def changed(happened):
        out(fitted(init_dialog.changed_meanwhile(SHARED, happened)))
        return Checks.CHANGED

    def later():
        """A no leaves the settings as init found them, also where someone else has changed them by now."""
        if happened := changed_since(shared, before):
            return changed(happened)
        out(ui.wrap(init_dialog.CHECKS_LEFT) + "\n")
        return Checks.LATER

    if shared.exists() and not context_only(root):
        return Checks.KEPT
    names, listed = candidates(root), tracked(root)
    matches = run_proposals(root, names, listed)
    if isinstance(matches, str):
        if only_documents(listed):
            out(fitted("There is nothing to build or test here yet, so no build checks are proposed.\n"))
            return Checks.EMPTY
        out(fitted(f"No build and test checks are proposed for this repository: {matches}.\n"))
        return Checks.NONE
    problem_with = coverage_problem(root, names)
    if len(matches) > 1 and ask is not None and not accept:  # a choice that could not be saved is no choice
        able = [item for item in matches if not problem_with(item)]
        for item in matches if able else ():
            if item not in able:
                out(fitted(init_dialog.not_offered(item["shape"])))
        matches = able or matches[:1]
    found = matches[0]
    if len(matches) > 1:
        out(ui.heading("Multiple build and test configurations match"))
        for number, item in enumerate(matches, 1):
            out(f"  {number}. {item['shape']}")
            for line in item["commands"]:
                out(ui.reference(line) if ui.terminal() else ui.command(line))
        if ask is None:
            message = f"Run {command(root)} init in a terminal to choose a configuration."
            if accept:
                raise Blocked("--accept-proposal cannot choose between multiple proposals. " + message)
            out(message)
            return Checks.UNASKED
        labels = [item["shape"].casefold() for item in matches]
        choices = {str(i): item for i, item in enumerate(matches, 1)}
        choices.update({name: item for name, item in zip(labels, matches)
                        if labels.count(name) == 1 and not name.isdigit()})
        for attempt in range(3):
            answer = ask(ui.prompt_text(f"› Choose a proposal (1-{len(matches)} or name, Enter to skip):") + " ")
            answer = answer.strip().casefold()
            if not answer or answer in choices:
                break
            if attempt < 2:
                out(ui.badge("warn", "Choose a listed proposal or press Enter to skip."))
        if answer not in choices:
            return later()
        found = choices[answer]
    load_config_text(found["text"])  # before anyone is asked
    proposed = tomllib.loads(found["text"])
    quality = proposed["quality"]
    if problem := problem_with(found):
        out(fitted(f"These checks cannot verify the repository. {problem}."))
        return Checks.NONE
    out(ui.heading(fitted(f"Proposed build and test checks · this looks like {found['shape']}", "  ")))
    for line in found["evidence"]:
        reason = "  because: " + line
        out(ui.wrap(reason, "           ") if ui.terminal() else reason)
    text = found["text"].splitlines()
    whole = "\n".join("    " + (ui.heading(line) if line.startswith("[") else line) for line in text)
    brief = ui.terminal() and not ui.in_ci() and ask is not None and not accept and not verbose
    if not brief:
        out(f"Proposed {ui.path(SHARED)} · nothing written yet\n" if ui.terminal()
            else f"Proposed {SHARED}, nothing written yet:\n")
        out(whole)
    from .technologies._jvm_workspace import options_warning
    if warning := options_warning(root, proposed):
        out(ui.badge("warn", warning))
    folders = list(quality.get("build_directories", []))
    folders.extend(path[:-1] for path in quality.get("build_paths", []) if path.endswith("/"))
    unignored = [folder for folder in dict.fromkeys(folders)
                 if folder != "__pycache__" and not ignored(root, f"{folder}/x")]
    if unignored:
        out(fitted(f"\n  Note: Git does not ignore {', '.join(folder + '/' for folder in unignored)} here. Add "
                   f"{'it' if len(unignored) == 1 else 'them'} to .gitignore before the first task.", "    "))
    from .technologies._jvm_coverage import keeps_integration_enabled
    enable_integration = any(keeps_integration_enabled(check) for check in quality["checks"])
    override = ("Maven Failsafe has skipITs=true. The proposed full check enables integration tests "
                "with -DskipITs=false. They may start containers or use external services. "
                "Saving the settings runs no tests and leaves the POM unchanged.")
    if enable_integration and (accept or ask is None or not ui.terminal()):
        out(ui.badge("warn", override))
        if accept or ask is None:
            out("Run verrun init interactively to approve this override. Nothing was accepted.")
            return Checks.UNASKED
    if ask is None and not accept:
        out(f"\nNot accepted: nobody can answer here. Run {command(root)} init in a terminal to accept it, or "
            f"{command(root)} init --accept-proposal to accept it as shown.\n")
        return Checks.UNASKED
    if ui.terminal():
        summary = init_display.checks(SHARED, quality, workspace=proposed.get("workspace"),
                                      classification=proposed.get("classification"))
        out("\n" + ui.panel(summary, rules_only=True) + "\n")
        if enable_integration:  # beside the question it belongs to
            out(ui.badge("warn", ui.wrap(override, "  ", width=ui.width() - 2)) + "\n")
    else:
        out("\n" + ui.heading("Commands for each task in a copy of the repository"))
        for line in found["commands"]:
            out(ui.command(line))
        out("  Verrun also runs the check for one test class or file.")
    if accept:
        out("Accepted with --accept-proposal.")
    else:
        def answers(unread=0):
            if ui.terminal():
                out(init_dialog.checks_rows(SHARED, reading_only=before is not None, unread=unread) + "\n")

        def view():
            out("\n" + whole + "\n")
            answers()

        answers(len(text) if brief else 0)
        if not ui.ask_yes_no(ask, init_dialog.checks_question(enable_integration), out=out,
                             enter=init_dialog.NOT_NOW, view=view if brief else None):
            return later()
    require(not shared.is_symlink() and not (root / ".verrun").is_symlink(),
            "Symlink is outside Verrun scope: .verrun")
    if happened := save_checks(shared, before, found["text"]):
        return changed(happened)
    if ui.terminal():
        saved = fitted(f"Saved  {SHARED}  ·  Review and commit this file.", "       ", paths=[SHARED])
        out(ui.style("Saved", progress.GREEN_BOLD) + saved.removeprefix("Saved"))
    else:
        out(ui.file_status("written", SHARED) + "  · Read it through and commit it.\n")
    return Checks.SAVED


# ---------------------------------------------------------------- discovery

def tracked(root):
    """Every file present on disk that Git tracks or would track: unstaged deletions and ignored files never count."""
    listed = git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard").stdout.split(b"\0")
    deleted = set(git(root, "ls-files", "-z", "--deleted").stdout.split(b"\0"))
    return sorted({os.fsdecode(item) for item in listed if item and item not in deleted})


def candidates(root):
    """All readable paths for proposals. Only the overview samples this inventory."""
    names = [name for name in tracked(root) if readable(name)]
    if len(names) > LIMITS["names"]:
        # Keep build descriptors and root files ahead of the general sample.
        names.sort(key=lambda name: (name.rsplit("/", 1)[-1] not in BUILD_FILES, "/" in name))
    return names


def kind(name):
    base = name.rsplit("/", 1)[-1]
    if name.startswith(".github/workflows/") and base.endswith((".yml", ".yaml")) or name in {
            ".gitlab-ci.yml", "azure-pipelines.yml", ".circleci/config.yml", "Jenkinsfile"}:
        return "ci"
    if proposal_runtime.script_language(name) is not None or (base in BUILD_FILES and name.count("/") <= 1):
        return "build"
    suffix = Path(base).suffix
    if suffix in LANGUAGES:
        parts = name.split("/")
        return "tests" if TEST_NAME.search(base) or any(p in {"test", "tests", "spec", "__tests__"} for p in parts[:-1]) \
            else "sources"
    return None


def commands_in(name, text):
    """Commands a file itself names: CI steps, Makefile targets, package scripts, shell blocks in Markdown."""
    found = []
    if kind(name) == "ci":
        lines = text.splitlines()
        for index, line in enumerate(lines):
            match = re.match(r"^(\s*)(?:-\s*)?run:\s*(.*)$", line)
            if not match:
                continue
            value = match.group(2).strip()
            if value and value[0] not in "|>":
                found.append(value.strip("'\""))
                continue
            indent = len(match.group(1))
            for following in lines[index + 1:index + 8]:
                if following.strip() and len(following) - len(following.lstrip()) <= indent:
                    break
                if following.strip() and not following.strip().startswith("#"):
                    found.append(following.strip())
    elif name.rsplit("/", 1)[-1] == "Makefile":
        found += [f"make {target}" for target in re.findall(r"^([A-Za-z][\w.-]*)\s*:(?!=)", text, re.M)
                  if target in {"test", "tests", "check", "build", "lint", "format", "all"}]
    elif name.rsplit("/", 1)[-1] == "package.json":
        try:
            package = json.loads(text)
            scripts = package.get("scripts", {})
            # A declared package manager owns its commands. Its proposal supplies the exact runner.
            if not isinstance(scripts, dict) or not str(package.get("packageManager", "npm@")).startswith("npm@"):
                return []
        except (json.JSONDecodeError, AttributeError):
            scripts = {}
        found += ["npm test" if script == "test" else f"npm run {script}" for script in scripts
                  if script in {"test", "build", "lint", "check"}]
    elif name.endswith(".md"):
        for block in re.findall(r"```(?:sh|bash|shell|console|zsh)\n(.*?)```", text, re.S):
            found += [line.strip().removeprefix("$ ") for line in block.splitlines()
                      if line.strip() and not line.strip().startswith("#")][:8]
    return found


def suggestions(names, texts):
    """Build and test commands the files point to but do not name. Shown as suggestions, never as facts."""
    built = set(names)
    joined = "\n".join(texts.get(name, "") for name in names if kind(name) == "build")
    tests = [name for name in names if kind(name) == "tests"]
    found = []
    if built & {"pyproject.toml", "setup.py", "setup.cfg"} or any(name.endswith(".py") for name in tests):
        if "pytest" in joined:
            found.append(("python -m pytest", "pytest is named in a build file"))
        elif tests and any(re.search(r"^\s*(?:import\s+unittest\b(?!\.)|from\s+unittest\s+import\s+TestCase\b)",
                                    texts.get(name, ""), re.M)
                           for name in tests):
            folder = tests[0].split("/")[0] if "/" in tests[0] else "."
            found.append((f"python -m unittest discover -s {folder}", "the tests import unittest"))
        elif tests:
            found.append(("python -m pytest", "Python tests found; no runner is named"))
    if "pom.xml" in built:
        found.append(("mvn test", "pom.xml"))
    if built & {"build.gradle", "build.gradle.kts"}:
        found.append(("./gradlew test" if "gradlew" in built else "gradle test", "a Gradle build file"))
    if "Cargo.toml" in built:
        found.append(("cargo test", "Cargo.toml"))
    if "go.mod" in built:
        found.append(("go test ./...", "go.mod"))
    return found


def document_state(root, name):
    """missing, empty or present, from at most the first LIMITS["document"] bytes.

    A document larger than that counts as present whatever its first part holds: what lies beyond the limit is
    unknown, so it is never called empty and never offered for replacement.
    """
    path = safe_path(root, name)
    if path.is_symlink():
        raise Blocked(f"{name} is a symlink. init reads and writes only regular files.")
    if not path.exists():
        return "missing"
    if not path.is_file():
        raise Blocked(f"{path} is a folder, not a file. init leaves it alone; move it or replace it with a file, "
                      "then run init again.")
    limit = LIMITS["document"]
    if path.stat().st_size > limit:
        return "present"
    with path.open("rb") as source:
        data = source.read(limit + 1)
    return "present" if len(data) > limit or data.strip() else "empty"


def discover(root):
    """What the repository holds, read without running anything, and the evidence for it."""
    names = candidates(root)[:LIMITS["names"]]
    documents = {name: document_state(root, name) for name in DOCUMENTS}
    groups = {key: [name for name in names if kind(name) == key] for key in ("build", "ci", "tests", "sources")}
    depth = lambda name: (name.count("/"), name)
    chosen = (sorted(groups["build"], key=depth)[:LIMITS["build"]] + sorted(groups["ci"])[:LIMITS["ci"]]
              + sorted(groups["tests"], key=depth)[:LIMITS["tests"]]
              + sorted(groups["sources"], key=depth)[:LIMITS["sources"]])
    texts, total, skipped = {}, 0, []
    for name in [*(n for n, state in documents.items() if state == "present"), *chosen]:
        # The budget is checked before each read: what does not fit any more is left out, not read.
        limit = min(LIMITS["document"] if name in DOCUMENTS else LIMITS["file"], LIMITS["total"] - total)
        text = text_of(root, name, limit) if limit >= 512 else None
        if text is None:
            skipped.append(name)
            continue
        texts[name] = text
        total += len(text.encode())
    observed = []
    for name, text in texts.items():
        for line in commands_in(name, text):
            if (line, name) not in observed:
                observed.append((line, name))
    languages = Counter(proposal_runtime.script_language(name) or LANGUAGES[Path(name).suffix]
                        for name in names if Path(name).suffix in LANGUAGES)
    # A test command the repository names itself makes a suggestion unnecessary.
    tested = any(re.search(r"\btest|pytest|unittest|\bcheck\b", line) for line, _ in observed)
    return {"root": root, "files": len(names), "languages": languages.most_common(), "groups": groups,
            "documents": documents, "texts": texts, "skipped": skipped, "observed": observed[:20],
            "suggested": [] if tested else suggestions(names, texts)}


def file_summary(names, modules):
    """Keep short paths clickable. Long lists count the files actually in this section."""
    if len(names) == 1 or (len(names) <= 6 and len(", ".join(names)) <= 60):
        return "  ".join(ui.path(name) for name in names)
    folders = (name.partition("/")[0] for name in names)
    counts = Counter(folder if folder in modules else "root" for folder in folders)
    rows = [f"{len(names)} files"]
    if not modules:
        return rows[0]
    for name, count in sorted(counts.items()):
        part = f"{name} ({count})"
        if len(rows[-1]) + len(part) > 60:
            rows.append("    " + part)
        else:
            rows[-1] += " · " + part
    return "\n".join(rows)


def terminal_overview(found, launcher, verbose):
    """Keep repository examples distinct from the commands the owner can act on."""
    groups = found["groups"]
    languages = ", ".join(f"{name} ({count})" for name, count in found["languages"]) or "none recognised"
    below = " " * 13  # a line that continues does so under its value
    documents = "  Documents  " + "  ·  ".join(f"{name} ({state})" for name, state in found["documents"].items())
    lines = [ui.heading("Repository") + f"  ·  {found['files']} files",
             fitted(f"  Languages  {languages}", below),
             fitted(f"  Files      {len(groups['sources'])} source  ·  {len(groups['tests'])} test"
                    f"  ·  {len(groups['build'])} build  ·  {len(groups['ci'])} CI", below),
             fitted(documents, below, paths=found["documents"]),
             fitted(f"  Evidence   {len(found['texts'])} files read  ·  {len(found['observed'])} command references"
                    "  ·  none run", below)]
    if found["skipped"]:
        lines.append("  " + ui.badge("warn", f"{len(found['skipped'])} files skipped during discovery"))
    if not verbose:
        details, about = f"{launcher} init --verbose", "file lists and examples"
        beside = len(f"  Details    {details}  ·  {about}") <= ui.width()  # or below: the command stays on one line
        lines.append("  Details    " + ui.heading(details) + ("  ·  " if beside else "\n" + below) + about)
        return "\n".join(lines)
    for title, names in (("Build files", groups["build"]), ("CI", groups["ci"]), ("Tests", groups["tests"]),
                         ("Source", groups["sources"]), ("Evidence read", found["texts"]), ("Skipped", found["skipped"])):
        if names:
            lines += ["", ui.heading(title), *("  " + ui.path(name) for name in names)]
    for key, title in (("observed", "Examples from files · not run"), ("suggested", "Inferred examples · not verified")):
        if found[key]:
            lines += ["", ui.heading(title)]
            for text, source in found[key]:
                label = ui.path(source) if key == "observed" else ui.single_line(source)
                lines.append("  " + label + "  |" + ui.reference(text))
    return "\n".join(lines)


def overview_text(found, *, for_display=True):
    # Draft prompts get plain evidence, independent of the terminal and its layout.
    heading = ui.heading if for_display else str
    modules = {name.split("/", 1)[0] for name in found["groups"]["build"] if "/" in name}
    lines = [heading(f"Repository · {found['root']}"),
             f"  Files read by Git rules: {found['files']} tracked or new and not ignored"]
    languages = ", ".join(f"{name} ({count})" for name, count in found["languages"]) or "none recognised"
    lines.append(f"  Languages: {languages}")
    for key, label in (("build", "Build files"), ("ci", "CI"), ("tests", "Tests"), ("sources", "Source")):
        items = found["groups"][key]
        if for_display:
            shown = file_summary(items, modules)
        else:
            shown = ", ".join(items[:6]) + (f" and {len(items) - 6} more" if len(items) > 6 else "")
        lines.append(f"  {label}: {shown or 'none found'}")
    if for_display and ui.terminal():
        lines.append("  " + " · ".join(f"{ui.path(name)}  {state}" for name, state in found["documents"].items()))
    else:
        lines.append("  " + " · ".join(f"{name}: {state}" for name, state in found["documents"].items()))
    for key, label in (("observed", "Commands written in the repository (found, not run):"),
                       ("suggested", "Suggested, not found in the repository and not verified:")):
        if key == "suggested" and not found[key]:
            continue
        lines.append(heading(label))
        if not found[key]:
            lines.append("  none found")
        for line, source in found[key]:
            if for_display:
                lines += [ui.reference(line) if ui.terminal() else ui.command(line),
                          "      · " + (ui.path(source) if key == "observed" else source)]
            else:
                lines.append(f"  {line}  · {source}")
    read = file_summary(found["texts"], modules) if for_display else ", ".join(found["texts"])
    lines.append("Evidence read: " + (read or "none"))
    return "\n".join(lines)


def evidence(found, checks=(), answers=()):
    """The text a model gets: the overview and the files it rests on. Nothing else from the repository.
    checks: the lines of accepted_checks, given as configured and not run.
    answers: (question, answer) pairs the owner gave at init, marked as stated by a person and not found."""
    parts = [overview_text(found, for_display=False).replace(str(found["root"]), found["root"].name)]
    counted = len(found["groups"]["sources"]) + len(found["groups"]["tests"])
    if counted < FEW_SOURCE_FILES:
        parts.append(f"\nThis repository has few source files ({counted}). Write any style you see in the code as "
                     "observed in few files, not as a rule.")
    for name, text in found["texts"].items():
        parts.append(f"\n===== {name} =====\n{text}")
    if checks:
        parts.append(f"\n===== {SHARED} [quality] =====\nChecks in {SHARED}, accepted by a person as the checks "
                     "of this project (configured, not run):\n" + "\n".join(checks))
    if answers:
        parts.append("\n===== Answers from the owner =====\nGiven at init by the person who owns this repository, "
                     "not found in it. They say what the project is meant to become: write them as its stated purpose, "
                     "its intended technology and the owner's rules. Do not describe them as something the repository "
                     "already holds, and add no command, version or detail the owner did not give.\n"
                     + "\n".join(f"{question}\n  {answer}" for question, answer in answers))
    return "\n".join(parts)


# ---------------------------------------------------------------- provider, model and sign-in

def installed(root, cfg):
    found = {}
    for name in cfg["providers"]:
        if name == "local":
            continue  # Document drafting uses the separate, subscription-only [init] choice.
        try:
            found[name] = capabilities(root, cfg, name)[0]
        except VerrunError:
            continue
    return found


def ready_to_call(root, cfg, name, executable, yes, run, out, then):
    """Ask the CLI whether it is signed in, and offer its official sign-in when it is not. No model call."""
    item = {"ok": True, "path": executable}
    check_sign_in(root, name, item)
    offer_sign_in(root, {"providers": {name: item}}, yes, run, out, then=then)
    state, detail = item["sign_in"]["state"], item["sign_in"]["detail"]
    out(f"{NAMES[name]}: {state} ({detail}).")
    return state in {SIGNED_IN, CATALOG}


def model_choices(root, name, executable):
    """The models a provider's CLI lists without inference: Codex's bundled catalog, agy's account catalog.
    Claude has no such list, so it gets an explicit model ID."""
    try:
        if name == "codex":
            return ADAPTERS["codex"].catalog(executable, root)
        if name == "gemini":
            return {model: [] for model in sorted(ADAPTERS["gemini"].catalog(executable, root))}
    except VerrunError:
        return {}
    return {}


def choose(root, cfg, ask, run, out, then, *, offer_to_remember=True):
    """One provider and one model, chosen by the owner. Returns (model profile, remember it?) or (None, False).

    A choice saved in [init] is used as it is; the owner changes it there. offer_to_remember: init asks whether
    to save a new choice; setup saves it as part of what it writes, after its own yes.
    """
    yes = lambda question: ui.ask_yes_no(ask, question, out=out)
    remembered = cfg.get("init", {})
    tools = installed(root, cfg)
    if remembered.get("provider") in tools:
        name, model = remembered["provider"], remembered["model"]
        out(f"Provider and model from {LOCAL_FILE}: {NAMES[name]} / {model} (change them under [init] there)")
        if not ready_to_call(root, cfg, name, tools[name], yes, run, out, then):
            return None, False
        return profile_for(root, name, tools[name], model), True
    if not tools:
        out("None of the official CLIs is installed: codex, claude or agy (Gemini). Install one, then run init again.")
        return None, False
    names = list(tools)
    if len(names) == 1:  # nothing to choose between: say which one it is and go on
        name = names[0]
        out(f"Provider: {NAMES[name]}, the only supported CLI installed here.")
    else:
        name = ui.ask_choice(ask, "Which provider should write the drafts?", names, out=out)
        if name is None:
            out("No provider was selected. Nothing was started.")
            return None, False
    if not ready_to_call(root, cfg, name, tools[name], yes, run, out, then):
        return None, False
    listed = model_choices(root, name, tools[name])
    default = cfg["providers"][name].get("default_model")
    if listed:
        out(f"Models {NAMES[name]} lists for this account (read from the CLI, no model call):")
        out("\n".join(f"  {index}. {model}" for index, model in enumerate(list(listed)[:25], 1)))
    else:
        out(f"{NAMES[name]} has no model list Verrun can read without a model call. Enter a model ID"
            + (", such as claude-opus-5-5" if name == "claude" else "") + ".")
    options = {str(i): model for i, model in enumerate(list(listed)[:25], 1)}
    for attempt in range(3):
        answer = ask(ui.prompt_text("› Model" + (f" (default: {default})" if default else "") + ": ")).strip()
        model = options.get(answer, answer or default)
        if model and re.fullmatch(r"[A-Za-z0-9._-]+", model) and (not listed or model in listed):
            break
        if attempt < 2:
            out(ui.badge("warn", "Enter a listed model name or number." if listed else "Enter a model ID."))
    else:
        out("No usable model. Nothing was started.")
        return None, False
    keep = yes(f"Remember {NAMES[name]} / {model} in {LOCAL_FILE} for the next time?") if offer_to_remember else True
    return profile_for(root, name, tools[name], model, listed), keep


def profile_for(root, name, executable, model, listed=None):
    """The call's settings. Codex gets an effort its catalog lists for the model, high where it can."""
    item = {"provider": name, "model": model}
    if name == "codex":
        levels = (listed if listed is not None else model_choices(root, name, executable)).get(model) or ["high"]
        item["effort"] = "high" if "high" in levels else levels[-1]
    return item


def load_config_text(text):
    """The engine's own check of proposed settings, before they are shown or written."""
    with tempfile.TemporaryDirectory() as folder:
        (Path(folder) / "verrun.toml").write_text(text)
        load_config(Path(folder) / "verrun.toml", include_local=False)


def include_documents(root, written, out):
    """After init wrote README.md or AGENTS.md: the settings init proposed name them too.

    The proposal is made before the documents are drafted, so it lists only the ones that existed then. Where
    the shared settings are still that proposal apart from its two lists of documents, the lists are brought up
    to date. Settings someone has edited are left alone, and the owner is told what to add."""
    shared = safe_path(root, SHARED)
    if not written or not shared.is_file() or context_only(root):
        return
    matches = run_proposals(root, candidates(root), tracked(root))
    current = shared.read_text()
    if isinstance(matches, str) or any(item["text"] == current for item in matches):
        return
    lists = lambda line: line.startswith(("files = ", "documentation_files = "))
    now = current.splitlines()
    compatible = []
    for item in matches:
        new = item["text"].splitlines()
        if len(now) == len(new) and all(a == b or (lists(a) and lists(b)) for a, b in zip(now, new)):
            compatible.append(item["text"])
    if len(compatible) == 1:
        load_config_text(compatible[0])
        atomic_write(shared, compatible[0].encode(), 0o644)
        out(fitted(f"Updated {SHARED}: {' and '.join(written)} added to [workspace].files and "
                   "[classification].documentation_files."))
    else:
        out(fitted(f"{SHARED} was not changed. Add {' and '.join(written)} to [workspace].files and to "
                   "[classification].documentation_files there, so that tasks read and may update "
                   f"{'it' if len(written) == 1 else 'them'}."))


def remember(root, engine, model, out):
    local = safe_path(root, LOCAL_FILE)
    before = local.read_text()
    text = with_setting(with_setting(before, "init", "provider", model["provider"]), "init", "model", model["model"])
    save_personal(root, engine, before, text)
    out(fitted(f"Saved in {LOCAL_FILE}: [init] provider = {model['provider']}, model = {model['model']}"))


# ---------------------------------------------------------------- documents

def wanted_documents(found):
    return [name for name, state in found["documents"].items() if state in {"missing", "empty"}]


def owner_questions(found, wanted):
    """The questions init asks before a draft, or none: only where the repository has no source and no test file
    to read, so that its files cannot say what the project is. A question is left out when it is about a document
    that is not drafted, and the one about technology when a build file already answers it."""
    if found["groups"]["sources"] or found["groups"]["tests"]:
        return []
    return [(key, question) for key, question, document in QUESTIONS
            if (document is None or document in wanted) and not (key == "technology" and found["groups"]["build"])]


def clean_answer(text):
    """One answer as one line of printable text, no longer than ANSWER_LIMIT."""
    return " ".join("".join(char if char.isprintable() else " " for char in text).split())[:ANSWER_LIMIT].rstrip()


def ask_owner(found, wanted, ask, out):
    """Ask what the repository cannot show. Returns (question, answer) pairs for the answers given; Enter skips
    a question. An answer that looks like a credential is left out and said so. Nothing is saved."""
    questions = owner_questions(found, wanted)
    if not questions:
        return []
    out("\n" + ui.wrap("This repository has no source code yet, so a draft can only say what you tell it. "
                       f"{len(questions)} short question{'s' if len(questions) > 1 else ''}; "
                       "press Enter to skip one."))
    answers = []
    for number, (_, question) in enumerate(questions, 1):
        answer = clean_answer(ask(ui.prompt_text(fitted(f"› {number}/{len(questions)} {question}", "  ")) + " "))
        if not answer:
            continue
        if redact(answer) != answer:
            out(ui.badge("warn", "That answer looks like it holds a credential. It is left out of the draft."))
            continue
        answers.append((question, answer))
    return answers


def prompt_for(engine, found, wanted, checks=None, answers=()):
    if checks is None:
        checks = accepted_checks(found["root"])
    kept = [name for name in DOCUMENTS if name not in wanted and name in found["texts"]]
    existing = ("" if not kept else
                f"\n{' and '.join(kept)} already exists and stays as it is. It is part of the evidence; keep the new "
                "document consistent with it.\n")
    instruction = (f" The checks listed under {SHARED} in the evidence were accepted by a person as the checks of "
                   "this project: give their commands as the build and test commands, and do not mark them as not "
                   "yet verified. They are configured, not run: do not claim that the build or the tests pass."
                   if checks else "")
    return prompts.fill("init/documents", documents=" and ".join(wanted), existing=existing,
                        evidence=evidence(found, checks, answers), checks=instruction)


def plain(text):
    """The draft as Markdown. A model sometimes returns the document encoded once more, as a JSON string in
    quotes with \\n for its line breaks: that is decoded. None for text that is still one line of escapes."""
    for _ in range(2):
        stripped = text.strip()
        if not (len(stripped) > 1 and stripped[0] == stripped[-1] == '"'):
            break
        try:
            decoded = json.loads(stripped)
        except json.JSONDecodeError:
            break
        if not isinstance(decoded, str):
            break
        text = decoded
    return None if "\n" not in text.strip() and "\\n" in text else text


def draft(root, cfg, model, prompt, wanted):
    """The one model call. The model returns text; Verrun decides which two files it may become."""
    with tempfile.TemporaryDirectory(prefix="verrun-init-") as temporary:
        folder = Path(temporary)
        schema = folder / "schema.json"
        schema.write_text(json.dumps(SCHEMA))
        work = folder / "empty"  # the call sees no repository, only the evidence in its prompt
        work.mkdir()
        result = Providers(cfg, subscription=True, claude=True).invoke("init", model, prompt, work, schema)
    data = result.data
    require(isinstance(data, dict) and not result.error,
            f"{NAMES[model['provider']]} returned no usable drafts ({result.error or 'no structured result'}). "
            "Nothing was written.")
    drafts = {}
    for name in wanted:
        text = data.get(DOCUMENTS[name])
        require(isinstance(text, str) and text.strip() and len(text.encode()) <= 65536,
                f"The draft of {name} is empty or larger than 64 KB. Nothing was written.")
        text = plain(text)
        require(text is not None and text.strip(),
                f"The draft of {name} came back as one line of escaped text, not as Markdown. Nothing was written. "
                "Run init again for a new draft.")
        require(redact(text) == text, f"The draft of {name} holds something that looks like a credential. "
                                      "Nothing was written.")
        drafts[name] = text if text.endswith("\n") else text + "\n"
    return drafts


def saved_draft(root, digest, wanted):
    path = safe_path(root, DRAFT)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text())
    except json.JSONDecodeError:
        return None
    if data.get("prompt_sha256") != digest or sorted(data.get("documents", {})) != sorted(wanted):
        return None
    documents = {name: plain(text) if isinstance(text, str) else None for name, text in data["documents"].items()}
    return None if None in documents.values() else {**data, "documents": documents}


def write_documents(root, drafts, found, out):
    """Write each draft only where the document is still missing or still empty. A file someone wrote
    in the meantime is kept as it is, and said so."""
    written, kept = [], []
    for name, text in drafts.items():
        path = safe_path(root, name)
        if found["documents"][name] == "missing":
            done = create_only(path, text.encode())
        else:
            try:  # still empty, read no further than the limit; anything else put there meanwhile is kept
                done = document_state(root, name) == "empty"
            except Blocked:
                done = False
            if done:
                atomic_write(path, text.encode(), 0o644)
        (written if done else kept).append(name)
    for name in kept:
        out(f"{name} was written by someone else while the draft was made. Your file is kept; the draft is still "
            f"in {DRAFT}.")
        found["documents"][name] = "present, written by someone else meanwhile and kept"
    return written, kept


def offer_documents(root, engine, cfg, found, ask, run, out, screen):
    """Missing or empty README.md and AGENTS.md: draft them now with one model call, or leave them to the owner."""
    wanted = wanted_documents(found)
    yes = lambda question: ui.ask_yes_no(ask, question, out=out)
    for name in wanted:
        if found["documents"][name] == "empty":
            out(f"{name} exists but is empty. Verrun replaces an empty file only with your yes below, "
                "and only while it is still empty.")
    checks = accepted_checks(root)
    prompt = prompt_for(engine, found, wanted, checks)
    digest = hashlib.sha256(prompt.encode()).hexdigest()
    earlier = saved_draft(root, digest, wanted)
    drafts = None
    if earlier and yes(f"A draft from an earlier init ({earlier['provider']} / {earlier['model']}) matches the "
                       "repository as it is now. Show it again, without a new model call?"):
        drafts = earlier["documents"]
    if drafts is None:
        out("\n" + init_dialog.documents_rows(found["documents"], len(wanted)))
        yourself = f"write {'it' if len(wanted) == 1 else 'them'} yourself"
        for attempt in (1, 2):
            answer = ask(ui.prompt_text("? Draft now or write yourself? [d/W]:", enter=yourself) + " ").strip().lower()
            if answer in {"d", "draft"}:
                break
            if answer in {"w", "write", ""}:
                return False
            if attempt == 1:
                out(ui.badge("warn", "Answer d (draft now) or w (write yourself)."))
            else:
                out(fitted(f"Not understood, so it counts as w: {yourself}, now or later."))
                return False
        then = command(root, engine) + " init"
        model, keep = choose(root, cfg, ask, run, out, then)
        if model is None:
            return False
        # The answers go into the prompt of this one call and nowhere else. The saved draft is still found by
        # the prompt without them, which says what the repository holds.
        answers = ask_owner(found, wanted, ask, out)
        if answers:
            prompt = prompt_for(engine, found, wanted, checks, answers)
        sent = (list(found["texts"]) + ([SHARED] if checks else [])
                + ([f"your {len(answers)} answer{'s' if len(answers) > 1 else ''}"] if answers else []))
        claude = model["provider"] == "claude"
        out(fitted("\n".join([
            "", f"One model call drafts {' and '.join(wanted)}.",
            f"  Provider: {NAMES[model['provider']]} · model {model['model']}"
            + (f" · effort {model['effort']}" if "effort" in model else ""),
            f"  Evidence sent: {', '.join(sent) or 'the overview only'} ({len(prompt.encode()) // 1024 + 1} KB)",
            f"  This uses your {NAMES[model['provider']]} subscription quota. Paid overages and extra API spending "
            "must be off in your account; a sign-in cannot show that.",
            "  Your yes covers this one call" + (" and authorizes your Claude subscription for it" if claude else "")
            + ". setup asks about later tasks."]), "    "))
        if not yes("Run this model call?"):
            out("No model was called. Nothing was written.")
            return False
        if keep:
            remember(root, engine, model, out)
        drafts = draft(root, cfg, model, prompt, wanted)
        write_json(safe_path(root, DRAFT), {"prompt_sha256": digest, "provider": model["provider"],
                                            "model": model["model"], "documents": drafts,
                                            "created": datetime.now(timezone.utc).isoformat(timespec="seconds")})
    for name, text in drafts.items():
        # Rendered as the rest of Verrun shows Markdown: Glow on a terminal that has it, the source otherwise.
        out(f"\n----- Draft {name} ({len(text.splitlines())} lines) -----")
        screen.markdown(text.rstrip() + "\n")
        out(f"----- End of {name} -----")
    if not yes(f"Save {' and '.join(drafts)} in {root.name}?"):
        out(fitted(f"Nothing was written. The draft stays in {DRAFT}; init offers it again while the repository is "
                   "unchanged."))
        return False
    written, kept = write_documents(root, drafts, found, out)
    if written:
        out(fitted("Wrote " + " and ".join(written) + (". Read it through before you commit it." if len(written) == 1
                                                        else ". Read them through before you commit them.")))
        include_documents(root, written, out)
    if not kept:
        safe_path(root, DRAFT).unlink(missing_ok=True)
    for name in written:
        found["documents"][name] = "written by init"
    return not kept


# ---------------------------------------------------------------- a starter for an empty repository

def only_documents(names):
    return all(name in STARTER_ALLOWED or name.startswith(".verrun/") for name in names)


def starter_wanted(root):
    """True when Git tracks or would track nothing but the allowed documents and files under .verrun/."""
    return only_documents(tracked(root))


def present(root, name):
    path = root / name
    return path.exists() or path.is_symlink()


def starter_clash(root, own):
    """Why the starter must not be written, or None: a source, test or build file of its own exists on disk (also
    an ignored one), or Git ignores its path, so that git add would leave the file out."""
    for name in own:
        if present(root, name):
            return f"{name} already exists. Move it aside, or start the project yourself."
    for name in own:
        if ignored(root, name):
            return (f"Git ignores {name}, so git add would leave it out. Change the ignore rule, or start the "
                    "project yourself.")
    return None


def missing_folders(root, names):
    """The folders the given files would need that do not exist yet."""
    found = set()
    for name in names:
        folder = (root / name).parent
        while folder != root and not folder.exists() and not folder.is_symlink():
            found.add(folder)
            folder = folder.parent
    return found


def unwind(root, written, folders, out):
    """Remove what this run created, newest first, and the folders it made if they are empty.
    A name leaves `written` only when its file is gone."""
    for name in reversed(list(written)):
        try:
            path = safe_path(root, name)
            if path.is_file() and not path.is_symlink():
                path.unlink()
            written.remove(name)
        except (OSError, VerrunError):
            out(f"{name} could not be removed again: remove it yourself.")
    for folder in sorted(folders, key=lambda item: len(item.parts), reverse=True):
        try:
            folder.rmdir()
        except OSError:
            pass


def ask_subject(default, ask, out):
    """What the starter's example is about, as a type name. Enter or three unusable answers take the default."""
    for _ in range(3):
        answer = clean_answer(ask(ui.prompt_text(
            f"› What is the first thing the service manages? One English word (Enter for {default}):") + " "))
        if not answer:
            break
        if subject := project_start.subject_name(answer):
            return subject
        out(ui.badge("warn", "Use one or two English words with letters only, such as Order or Delivery note. "
                             "Names Java or Spring already uses cannot be chosen."))
    return default


def offer_starter(root, ask, out, written):
    """An empty repository at a terminal: offer a small working project, written only after a yes.
    Every file created is added to `written`, so that a caller that sees Ctrl-C knows what exists.
    Returns "written" when files were written, "declined" when the confirmation was not a yes (nothing at all
    is written then), and False when no starter was written for another reason."""
    out(fitted("This repository is empty: Git tracks nothing here but documents and Verrun's own files."))
    out(fitted("Verrun can put a small working project here to start from. Choose one:"))
    starters = proposal_runtime.starters()
    choices = {module.STARTER: module for module in starters}
    out(fitted("Press Enter to skip the starter and use your own project.\n"))
    named = project_start.named_in_documents({name: text_of(root, name, LIMITS["document"]) or "" for name in DOCUMENTS
                                              if present(root, name)}, choices)
    if named:
        out(fitted(f"{named[1]} mentions {named[2]}, so {named[0]} may fit."))
    answer = ui.ask_choice(ask, "Your choice", [*choices, "skip"], default="skip", out=out, attempts=1)
    if answer not in choices:
        return False
    module = choices[answer]
    subject = ask_subject(module.subject, ask, out) if module.subject else ""
    options = [key for key, question in module.questions if ui.ask_yes_no(ask, question, out=out)]
    own, everything = module.starter(root.name, "", subject, options)
    clash = starter_clash(root, own)
    if clash:
        out(f"No starter was written: {clash}\n")
        return False
    for name in everything:  # a kept document that is a link or a folder would fail init after the starter is written
        path = root / name
        if present(root, name) and (path.is_symlink() or not path.is_file()):
            out(f"No starter was written: {name} exists and is not a regular file. Move it aside, or start the "
                "project yourself.\n")
            return False
    about = ""
    if not present(root, "AGENTS.md"):
        question = fitted("› What should agents know about this project? (Enter to skip):", "  ")
        about = ask(ui.prompt_text(question) + " ")
    _, files = module.starter(root.name, about, subject, options)
    kept = [name for name in files if present(root, name)]
    for name in kept:
        out(f"{name} exists and is kept.")
    new = {name: text for name, text in files.items() if name not in kept}
    for name in new:
        safe_path(root, name)  # a refusal comes before anything is shown
    out(fitted(f"\nThese files would be written for {module.STARTER}. Nothing is run, downloaded or committed."))
    *rows, dependencies = project_start.plan(root.name, files, kept, BUILD_FILES)
    for text in [*rows, fitted(dependencies, " " * 16)]:  # file names and commands stay on one line each
        out(text)
    for name, text in new.items():
        out(f"\n----- {name} -----")
        out(text.rstrip("\n"))
    out("")
    if not ui.ask_yes_no(ask, "Create these files?", out=out):
        out(fitted("No starter was written. Nothing in this repository was changed."))
        return "declined"
    clash = starter_clash(root, own)  # something may have appeared while the files were shown
    if clash:
        out(f"No starter was written: {clash}\n")
        return False
    for name in new:
        safe_path(root, name)  # a symlink made while the files were shown is refused before anything is created
    folders = missing_folders(root, new)
    try:
        for name, text in new.items():
            if not create_only(safe_path(root, name), text.encode()):
                unwind(root, written, folders, out)
                out(f"No starter was written: {name} appeared while the files were being written and is kept as "
                    "it is. What this run had created was removed again.\n")
                return False
            written.append(name)
    except BaseException:
        unwind(root, written, folders, out)
        raise
    out(fitted("Written: " + ", ".join(written) + "\n"))
    return "written"


def committed(root):
    return git(root, "rev-parse", "--verify", "-q", "HEAD", check=False).returncode == 0


def report_commit(root, engine, started, out):
    """After a starter was written into a repository with no commit yet: how to commit it."""
    if started and not committed(root):
        if not context_only(root):
            out("\nYou can check this starter now.")
        out("Commit the new files before the first task.")
        out(fitted("Use add untracked to select project files. Leave out .env files and personal settings. "
                   "Check the staged names before committing."))
        out(ui.cmd_block((line, "") for line in first_commit_steps("Start the project")))
        if not context_only(root):
            out(fitted("After setup, describe the first task. Nothing is registered before you have read the result."))
            out(ui.command(f'{command(root, engine)} new feature "What you want" --describe'))


# ---------------------------------------------------------------- the command

def summary(root, engine, found, settings, cfg, decision, *, chain=False):
    """The files, what Verrun can do here now, and what comes next. decision: what became of the build checks."""
    cmd = command(root, engine)
    full = not cfg.get("context_only")
    setup_done = not setup_needed(root, engine)
    lines = ["", ui.heading("Status")]
    descriptions = {SHARED: "shared settings, belongs in version control",
                    IGNORE_FILE: "ignore rules for personal settings and local state",
                    LOCAL_FILE: "your personal settings, ignored by Git"}
    if ui.terminal():
        files = init_display.files(found["documents"], settings, {
            SHARED: "shared · version control" if full else "reading only · no build checks",
            IGNORE_FILE: "Git rules", LOCAL_FILE: "personal · Git ignored"})
        lines[1:] = [ui.panel("\n".join(files))]
    else:
        lines += [f"  {name.ljust(10)} {state}" for name, state in found["documents"].items()]
        lines += [f"  {name}: {state} · {descriptions[name]}" for name, state in settings.items()]
    missing = [name for name, state in found["documents"].items() if state in {"missing", "empty"}]
    if missing:
        names = " and ".join(missing)
        lines += ["", ui.wrap(f"{init_dialog.absent(found['documents'])}. "
                             "You can continue to setup and add the documents later.")]
        lines += ([ui.wrap(f"Write {names} yourself or request a draft with"), ui.command(f"{cmd} init")] if full
                  else [ui.wrap(f"Write {names} yourself, or run init again for a draft.")])  # the command comes below
    else:
        lines += ["", ui.style("Documentation and personal settings are ready.", progress.GREEN_BOLD)]
    lines.append(ui.wrap(init_dialog.can_run(setup_done, committed(root)) if full
                         else init_dialog.cannot_run(decision)))
    complete = not missing or chain
    detail = ui.fmt_path(SHARED) + (" kept" if settings[SHARED] == "kept" else " written")
    incomplete = "warn", "Init incomplete", "documentation still missing"  # init then returns 1
    if not full:
        *ending, again = init_dialog.ENDINGS[decision]
        if ending[0] == "ok" and not complete:
            ending = incomplete
        lines += ["", init_dialog.status(*ending), ui.wrap(again)]
        lines += [] if chain else [ui.command(f"{cmd} init")]  # otherwise it follows the setup question
    else:
        lines += ["", ui.footer("ok", "Init complete", detail) if complete else ui.footer(*incomplete)]
    if not chain:
        lines.append(ui.next_steps([f"{cmd} check" if full and setup_done else f"{cmd} setup"]))
    return lines, complete


def init(root, engine=ENGINE, *, ask=None, run=subprocess.run, out=print, screen=None, accept=False, chain=False,
         verbose=False):
    """ask: None where nobody can answer. Then init inspects and reports, and never calls a model.
    screen: where a draft is previewed; by default the display the owner's settings describe."""
    out(ui.header("init", root, "Reads the repository without running its commands. "
                               "No model is called without your yes.") + "\n")
    created = []
    if ask is not None and starter_wanted(root):
        try:
            outcome = offer_starter(root, ask, out, created)
        except (KeyboardInterrupt, EOFError):
            if created:
                out(fitted("\nInterrupted while the starter was written. Created: " + ", ".join(created)
                           + ". The starter is incomplete: finish it yourself or delete these files."))
            else:
                out("\nInterrupted. No starter was written.")
            out(ui.footer("error", "Init aborted", "interrupted", rule=True))
            return 130
        if outcome == "declined":
            out(ui.wrap("Init stops here with exit code 1. Run it again to choose another starter, or press Enter at "
                        "that question to go on without one."))
            out(ui.command(f"{command(root, engine)} init"))
            return 1
    started = bool(created)
    found = discover(root)
    out(terminal_overview(found, command(root, engine), verbose) if ui.terminal() and not ui.in_ci()
        else overview_text(found))
    out("")
    warn_on_restart(root, out)
    try:
        decision = offer_checks(root, ask, out, accept, verbose)
    except (KeyboardInterrupt, EOFError):
        out(ui.wrap("\nInterrupted. " + "The starter files are kept. " * started
                    + "No settings were changed. Run init again to continue."))
        out(ui.footer("error", "Init aborted", "nothing saved", rule=True))
        return 130
    if decision is Checks.CHANGED:  # what was shown and answered is no longer what is there: write nothing more
        out(ui.wrap("Run init again to start from what is there now."))
        out(ui.command(f"{command(root, engine)} init"))
        return 1
    settings = prepare_settings(root, engine, out)
    if decision is Checks.SAVED:
        settings[SHARED] = "written from the proposal you accepted"
    cfg = load_project(root, engine)
    for name, state in found["documents"].items():
        if state == "present":
            found["documents"][name] = "present, kept as it is"
    if wanted_documents(found) and ask is not None and not started:  # no model draft on the starter path
        try:
            offer_documents(root, engine, cfg, found, ask, run, out, screen or Display(cfg.get("display")))
        except (KeyboardInterrupt, EOFError):
            out(fitted("\nInterrupted. Nothing was written to your documents. Run init again to continue."))
            out(ui.footer("error", "Init aborted", "settings kept", rule=True))
            return 130
    report_commit(root, engine, started, out)
    lines, complete = summary(root, engine, found, settings, cfg, decision, chain=chain and ask is not None)
    out("\n".join(lines))
    return 0 if complete else 1


def continue_to_setup(root, engine, ask, out=print):
    """Offer setup in a terminal, also when the owner writes the documents or saves the build checks later. An
    interrupted question ends the command here: init has saved what it was told to, so nothing was aborted."""
    offer = init_dialog.setup_offer(context_only(root), setup_needed(root, engine))
    following = ui.next_steps([f"{command(root, engine)} {offer.following}"])
    out("\n" + ui.wrap(offer.about))
    try:
        if ui.ask_yes_no(ask, "Continue to setup now?", default=offer.default, enter=offer.enter, out=out):
            out("")
            return True
    except (KeyboardInterrupt, EOFError):
        out("\nSetup was not started. What init saved is kept.")
        out(following)
        raise SystemExit(130) from None
    out(ui.wrap(offer.declined))
    out(following)
    return False


def setup_needed(root, engine):
    """A skipped setup must not let a chained command run without the project's consents."""
    cfg = load_project(root, engine)
    used = [cfg["init"].get("provider")] if cfg.get("context_only") else used_providers(cfg)
    return bool(missing_consents(cfg["verrun"], used))


# ---------------------------------------------------------------- setup where no task can run yet

def context_setup(root, engine=ENGINE, *, ask=None, run=subprocess.run, out=print):
    """setup for a repository without build verification: one provider and model, its sign-in, the consents.

    A personal file that says nothing yet is filled in as the first time; one with the owner's own settings
    is shown and kept, and only the choices changed here are written, line by line.
    """
    cmd = command(root, engine)
    out(ui.header("setup", root, "Choose a provider and model, check sign-in and save your consents. "
                                "No model call is made. Build checks are not configured.") + "\n")
    prepare_settings(root, engine, out)
    cfg = load_project(root, engine)
    local = safe_path(root, LOCAL_FILE)
    before = local.read_text()
    starter = untouched(root, before)
    if not starter:
        own = override_lines(before)
        out(f"Personal settings: {LOCAL_FILE} exists" + (". Your settings, kept as they are:\n" + "\n".join(own)
                                                         if own else "."))
    consents = " · ".join(f"{name}: {'yes' if cfg['verrun'].get(name) else 'no'}" for name in CONSENTS)
    out("  " + consents)
    if ask is None:
        out(ui.footer("warn", "Setup incomplete", "run setup in a terminal to choose a provider and save consents"))
        out(ui.next_steps([f"{cmd} setup"]))
        return 1
    yes = lambda question: ui.ask_yes_no(ask, question, out=out)
    try:
        model, keep = choose(root, cfg, ask, run, out, cmd + " setup", offer_to_remember=False)
    except KeyboardInterrupt:
        out("\n" + ui.footer("error", "Setup aborted", "sign-in interrupted", rule=True))
        return 130
    if model is None:
        out(ui.footer("error", "Setup aborted", "no provider or model selected", rule=True))
        return 1
    text = before
    if keep or cfg["init"].get("provider") == model["provider"]:
        text = with_setting(with_setting(text, "init", "provider", model["provider"]), "init", "model", model["model"])
    settings, provider = cfg["verrun"], model["provider"]
    out("\n" + ui.heading("Consents"))
    if missing_consents(settings, [provider]):
        out(ui.wrap("Check that paid overages and extra API spending are disabled. Enter answers no.", indent="  "))
    # A yes gives the one permission its question names. Taking one back is a choice by name, so no y can mean that.
    given = ask_missing(settings, [provider], ask, out)
    text = with_consents(text, given or dict.fromkeys(take_back(settings, ask, out), False))
    if text != before:
        out("\n" + ui.heading("Proposed changes") + " · " + ui.path(LOCAL_FILE))
        out("\n".join(f"  {line}" for line in text.splitlines() if line not in before.splitlines()) or "  (values only)")
        if yes(f"Write {LOCAL_FILE}?"):
            save_personal(root, engine, before, text)
            out(ui.file_status("written", LOCAL_FILE))
        else:
            out(ui.footer("error", "Setup aborted", "nothing written to " + ui.fmt_path(LOCAL_FILE), rule=True))
            return 1
    else:
        out("Nothing changed. Nothing was written.")
    saved = load_project(root, engine)
    found = discover(root)
    missing = wanted_documents(found)
    chosen = saved["init"].get("provider")
    lines = ["", ui.heading("Status"),
             f"  Provider and model: {(NAMES[chosen] + ' / ' + saved['init']['model']) if chosen else 'not chosen'}",
             "  Subscription use confirmed: " + ("yes" if saved["verrun"].get("subscription_confirmed") else "no"),
             "  " + " · ".join(f"{name}: {state}" for name, state in found["documents"].items()),
             ui.wrap("Verrun cannot run a complete task in this repository yet. Configure build and test checks first.")]
    complete = chosen and not missing_consents(saved["verrun"], [chosen])
    lines += ["", ui.footer("ok", "Setup complete", "provider and consents saved") if complete else
              ui.footer("warn", "Setup incomplete", "SETUP REQUIRED · consent missing")]
    if missing:
        lines += ["", ui.heading("Next"), ui.cmd_block([(f"{cmd} init", "draft or check " + " and ".join(missing))])]
    out("\n".join(lines))
    return 0 if complete else 1
