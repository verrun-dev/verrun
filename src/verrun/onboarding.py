"""Environment checks and first-time setup: what is installed, what is missing, what to do about it.

Version, help and module checks only. Nothing here calls a model, reads a credential or changes a setting
without the developer's explicit yes. Outside the policy hash.
"""
import json
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

from .cli import cli
from .core import (STAGE_ROLES, Blocked, VerrunError, assigned_role, atomic_write, cross_provider,
                   independent_reviewers, load_config, profile, require, safe_path)
from .display import PURPOSE, TOOLS, VIEWERS, find_tool, install_hint, settings
from .provider_adapters import format_flags
from .providers import (ADAPTERS, CATALOG, INVALID_MODE, NAMES, SIGN_IN_REQUIRED, SIGNED_IN, UNVERIFIED,
                        credential_names, executable_for, metadata, sign_in_environment, sign_in_status, effort_of)
from .core import build_folder_problem, check_programs, enumerate_source, git_read
from .build_profiles import INSTALL, java_runtimes
from .intake import intake_lock
from .log_safety import diagnostic_line
from . import lesson_review, progress, setup_consent, ui
from .setup_consent import CONSENTS


EXPECTED_FLAGS = {
    "codex": ["--ignore-user-config", "--sandbox", *format_flags("codex").values(), "--ephemeral", "--model"],
    "claude": ["--restricted", "--tools", "--strict-mcp-config", format_flags("claude")["schema"], "--effort", "--permission-prompts"],
    "gemini": ["--sandbox", *format_flags("gemini").values(), "--settings", "--model"],
}
MINIMUM = {"codex": (0, 173, 0), "claude": (2, 1, 321), "gemini": (1, 5, 23)}
LOCAL_FILE = ".verrun/verrun.local.toml"
EXAMPLE_FILE = ".verrun/verrun.local.example.toml"
LOCAL_HEADER = ["# Personal Verrun settings for this machine. Gitignored.",
                "# Never store tokens, keys or account identifiers here."]
# The personal settings init writes where a project has no example of its own. Every example is a setting a
# repository without build verification can use: consents, the model init drafts with, a provider's CLI.
GENERIC_STARTER = """\
# Personal Verrun settings for this checkout, created by init. Git ignores this file.
# Never store tokens, keys or account names here.

# Consents for this checkout. setup asks for them, and takes them back on request.
# subscription_confirmed: your subscriptions may be used, with paid overages and extra API spending off.
# claude_authorized: Verrun may use your Claude subscription in this repository until you set it to false.
[verrun]
subscription_confirmed = false
claude_authorized = false

# The provider and model that draft README.md and AGENTS.md. init and setup write this when you ask them to.
# provider is codex, claude or gemini; model is a model ID that provider lists for your account.
# [init]
# provider = "codex"
# model = "MODEL-ID"

# Another name or path for a provider's official CLI.
# [providers.gemini]
# executable = "agy"
"""


def starter_text(root):
    """The personal settings init creates: the project's example when it has one, else the generic starter.

    Consents start as no in both. Nothing in it names an account, a token or a model the owner chose.
    """
    example = root / EXAMPLE_FILE
    if not example.is_file() or example.is_symlink():
        return GENERIC_STARTER
    lines = example.read_text().splitlines()
    proposed = "\n".join(["# Personal Verrun settings for this checkout, created by init from verrun.local.example.toml.",
                          "# Git ignores this file. Never store tokens, keys or account identifiers here.",
                          *lines[1:]]) + "\n"
    # A repository example cannot opt this machine into a loopback service.
    return GENERIC_STARTER if "local" in tomllib.loads(proposed).get("providers", {}) else proposed


def untouched(root, text):
    """True when personal settings still say what init's starter says: setup then asks as the first time does.

    Compared as settings, not as text, so a changed comment does not count and a changed value does.
    """
    def plain(settings):
        # Lessons say nothing about providers either, also when nothing else is left of [verrun].
        if "verrun" in settings:
            kept = {key: value for key, value in settings["verrun"].items() if key != "lessons"}
            settings["verrun"] = kept or dict.fromkeys(CONSENTS, False)
        return settings

    try:
        # [init] is the model init was told to remember for drafting documents. It says nothing about which
        # providers the tasks use, so a file with only that added is still the starter.
        own = {name: value for name, value in tomllib.loads(text).items() if name != "init"}
        # Before init has made a local file, config lessons starts from an empty header.
        # A repository example may add display settings that were never copied here.
        saved = plain(own)
        return saved == plain(tomllib.loads(GENERIC_STARTER)) or saved == plain(tomllib.loads(starter_text(root)))
    except tomllib.TOMLDecodeError:
        return False


def override_lines(text):
    """The owner's own settings in a personal file, one per line, consents left out (setup shows those)."""
    lines = []

    def walk(prefix, table):
        for key, value in table.items():
            name = f"{prefix}.{key}" if prefix else key
            if isinstance(value, dict):
                walk(name, value)
            elif name.removeprefix("verrun.") not in CONSENTS:
                lines.append(f"  {name} = {json.dumps(value)}")

    walk("", tomllib.loads(text))
    return lines


def consent_text(settings):
    """The project's consents in one line, as setup and doctor show them."""
    return " · ".join(f"{name}: {'yes' if settings.get(name, False) else 'no'}" for name in CONSENTS)


def warning(text):
    return ui.style(ui.wrap("⚠ " + text, indent="  "), progress.YELLOW)


def setup_preview(root, current, proposed, given, *, sections=(), reduced=(), exists=False):
    """What saving would change, shown before the question that saves it and wrapped for narrow terminals."""
    def state(label, cfg):
        return ui.wrap(f"{label}: {', '.join(used_providers(cfg)) or 'none'} · {consent_text(cfg['verrun'])}",
                       indent="  ")

    project = ui.single_line(Path(root).name or str(root))
    lines = ["", ui.heading(ui.wrap(f"Proposed changes · {LOCAL_FILE}")),
             ui.wrap(f"{'Updating' if exists else 'Creating'} {LOCAL_FILE} for project {project}.", indent="  "),
             state("Current", current), state("Proposed", proposed)]
    lines += [ui.wrap(f"{name:<22} = true", indent="  ") for name in given]
    lines += [ui.wrap(line) if ui.visible_length(line) > ui.width() else line for line in sections]
    if reduced:
        lines.append(warning("Review independence is reduced to separate sessions on one provider in "
                             + ", ".join(reduced) + ". Every scope approval shows this."))
    return "\n".join(lines)


def capabilities(root, cfg, name):
    spec = cfg["providers"][name]
    if name == "local":
        models = ADAPTERS[name].catalog(spec["endpoint"], root)
        requested = {role["model"] for role in cfg["roles"].values() if role["provider"] == name}
        require((requested or {spec["default_model"]}) <= models, "Requested model missing from the local catalog")
        return spec["endpoint"], "local API"
    executable = executable_for(spec)
    version = metadata([executable, "--version"], root)
    match = re.search(r"(\d+)\.(\d+)\.(\d+)", version.stdout)
    help_args = spec["arguments"] if name == "codex" else []
    help_result = metadata([executable, *help_args, "--help"], root)
    missing = [flag for flag in EXPECTED_FLAGS[name] if flag not in help_result.stdout + help_result.stderr]
    if version.code or help_result.code or not match or missing or tuple(map(int, match.groups())) < MINIMUM[name]:
        raise Blocked(f"{name} version or required flags unavailable: {', '.join(missing)}")
    return executable, match.group()


def source_problem(root, cfg):
    """Why no check of this project can run as its files lie now, or None. Git's list of file names is read and
    nothing is hashed, so doctor stays fast."""
    if "workspace" not in cfg or not (root / ".git").exists():
        return None  # no checks are configured yet, or no repository: nothing says which files are source
    try:
        names, _ = enumerate_source(root, cfg)
    except (subprocess.SubprocessError, OSError):
        return None  # Git could not list the files: a task would say so
    return build_folder_problem(names, cfg["quality"].get("build_directories", []))


def repository_state(root):
    """Where this checkout stands, for the next step: whether HEAD resolves and whether a task is registered.

    commit is True or False, or None when it is unknown (no .git here, or Git could not say). tasks follows the
    files load_tasks reads, listed without parsing them. A read-only Git query with fixed arguments and a file
    listing: no model call, no build, no check.
    """
    commit = None
    if (root / ".git").exists():
        try:
            git_read(root, "rev-parse", "--verify", "--quiet", "HEAD")
            commit = True
        except subprocess.CalledProcessError as error:
            commit = False if error.returncode == 1 else None
        except (subprocess.SubprocessError, OSError):
            commit = None
    try:
        tasks = any(not directory.is_symlink() and directory.is_dir() and re.fullmatch(r"F\d{3,}", directory.name)
                    and (directory / "intake.json").is_file()
                    for directory in (root / ".verrun" / "local" / "tasks").glob("F[0-9]*"))
    except OSError:
        tasks = False
    return {"commit": commit, "tasks": tasks}


def build_programs(root, quality, which):
    """Find build programs and the installed modules invoked directly with Python's -m option."""
    programs = {name: which(name) for name in check_programs(quality)}
    commands = [*quality["checks"], quality["red"], *quality.get("prepare", []), *quality.get("derived", [])]
    for command in commands:
        program, *args = command["argv"]
        if not re.fullmatch(r"python(?:3(?:\.\d+)?)?", program) or "-m" not in args:
            continue
        index = args.index("-m")
        if index + 1 == len(args) or any(not arg.startswith("-") or arg in {"-c", "--"} for arg in args[:index]):
            continue
        module = args[index + 1]
        label = f"{program} -m {module}"
        executable = programs.get(program)
        # A dotted name would import its parent. Never run the project's arguments or import its code.
        if not executable or label in programs or not module.isidentifier() or module in sys.stdlib_module_names:
            continue
        programs[label] = None
        try:
            path = Path(executable)
            if not path.is_absolute() or path.resolve().is_relative_to(root.resolve()):
                continue
            # Preserve the virtual environment's interpreter path. -I excludes the CWD, PYTHONPATH and user site.
            probe = "import importlib.util, sys; sys.exit(importlib.util.find_spec(sys.argv[1]) is None)"
            with tempfile.TemporaryDirectory() as folder:
                result = metadata([executable, "-I", "-B", "-c", probe, module], Path(folder))
            if result.code == 0:
                programs[label] = executable
        except (OSError, VerrunError):
            pass
    return programs


def survey(root, cfg, which=shutil.which, *, auth=False):
    """What this machine has, as data: doctor prints it, setup acts on it, --json returns it.

    auth: also ask each installed CLI that a role uses whether it is signed in. Without it no sign-in is
    reported, so nothing is shown as confirmed that was not checked.
    """
    providers = {}
    used = used_providers(cfg)
    for name in cfg["providers"]:
        try:
            path, version = capabilities(root, cfg, name)
            providers[name] = {"ok": True, "version": version, "path": path}
        except VerrunError as error:
            providers[name] = {"ok": False, "detail": str(error)}
        if name == "local" and providers[name]["ok"]:
            providers[name]["sign_in"] = {"state": CATALOG, "detail": "local loopback"}
        elif auth and providers[name]["ok"] and name in used:
            check_sign_in(root, name, providers[name])
    required = cfg["quality"]["java_versions"]
    runtimes = java_runtimes(root, required, cfg["quality"].get("jdk_homes"))
    _, problems = settings(cfg.get("display"))
    return {
        "python": sys.version.split()[0],
        "required": {name: which(name) for name in ("git",)},
        "providers": providers,
        # The programs the configured checks start by name, and the JDKs they name.
        "build": {**build_programs(root, cfg["quality"], which),
                  "java": {str(v): (runtimes[v][1] if v in runtimes else None) for v in required}},
        # A source file where the checks may write: no task could be verified, so it is said before one starts.
        "source_problem": source_problem(root, cfg),
        # Whether a commit exists and a task is registered: the next step follows the repository.
        "repository": repository_state(root),
        "recommended": {**{name: find_tool(name, which) for name in TOOLS}, "rg": which("rg")},
        "install_hint": install_hint([name for name in TOOLS if not find_tool(name, which)], which),
        "local_configuration": (root / LOCAL_FILE).is_file(),
        "pipelines": sorted(cfg["pipelines"]),
        "subscription_confirmed": cfg["verrun"].get("subscription_confirmed", False),
        "claude_authorized": cfg["verrun"].get("claude_authorized", False),
        "used": used,
        "auth_checked": auth,
        "display_problems": problems,
        "credential_names_excluded": credential_names(),
    }


def used_providers(cfg):
    """The providers that run at least one role in these settings."""
    return sorted({item["provider"] for item in cfg["roles"].values()})


def check_sign_in(root, name, item):
    """Ask an installed CLI whether it is signed in, with its own status command and no model call."""
    state, detail = sign_in_status(name, item["path"], root)
    item["sign_in"] = {"state": state, "detail": detail}


def healthy(found):
    return bool(found["required"]["git"] and all(path for name, path in found["build"].items() if name != "java")
                and ("local" not in found.get("used", []) or found["providers"]["local"]["ok"])
                and any(item["ok"] for item in found["providers"].values()))


def missing_sections(found):
    """The doctor sections that keep this machine from being healthy, by their headings."""
    return [name for name, missing in (
        ("Required", not found["required"]["git"]),
        ("AI providers (one is enough)", not any(item["ok"] for item in found["providers"].values())),
        ("Build checks", not all(path for name, path in found["build"].items() if name != "java"))) if missing]


def missing_consents(settings, providers):
    problems = {setup_consent.SUBSCRIPTION: "subscription use not confirmed",
                setup_consent.CLAUDE: "Claude not authorized for this project"}
    return [problems[name] for name in setup_consent.missing(settings, providers)]


def setup_problems(found):
    """What keeps this machine from running a task, once sign-ins were checked (doctor --auth, setup).

    Only the providers a role uses count. A status that is unknown counts as much as a missing sign-in.
    Without the check there is nothing to say: plain doctor reports no sign-in as confirmed.
    """
    if not found.get("auth_checked"):
        return []
    problems = [] if healthy(found) else ["required tools missing"]
    problems += [f"java {version} missing" for version, detail in found["build"]["java"].items() if not detail]
    for name in found["used"]:
        item = found["providers"][name]
        state = item.get("sign_in", {}).get("state", "not checked") if item["ok"] else "not installed"
        if state not in {SIGNED_IN, CATALOG}:
            problems.append(f"{name}: {state}")
    return problems + missing_consents(found, found["used"])


def ready(found):
    """doctor's exit code and the JSON verdict: 0 is ready to run a task as far as was checked."""
    found["problems"] = setup_problems(found)
    found["ready"] = healthy(found) and not found["problems"] and not found.get("source_problem")
    return found["ready"]


def first_commit_steps(message):
    """An untracked file may be private, even in a project with a brand new .gitignore."""
    return ["git status --short", "git add --interactive", "git diff --cached --name-only",
            f'git commit -m "{message}"']


def next_steps(found):
    """The one recommendation, as commands: install, check again, sign in to agy, run setup, or follow the
    repository: commit the files first, then check, then start a task."""
    states = {found["providers"][name].get("sign_in", {}).get("state") for name in found.get("used", [])}
    gemini = found["providers"].get("gemini", {}).get("sign_in", {}).get("state")
    if not healthy(found) or any(problem.startswith("java") for problem in setup_problems(found)):
        if found.get("source_problem"):
            return [f"Install what is marked MISSING. Move the file or change build_directories, then: {cli()} doctor --auth"]
        return [f"Install what is marked MISSING, then: {cli()} doctor --auth"]
    if found.get("source_problem"):
        return [f"Move the file or change build_directories, then: {cli()} doctor"]
    if UNVERIFIED in states:
        return [f"{cli()} doctor --auth"]
    if "gemini" in found.get("used", []) and gemini in {SIGN_IN_REQUIRED, INVALID_MODE}:
        return ["agy", f"{cli()} setup"]
    if setup_problems(found) or missing_consents(found, found.get("used", ())):
        return [f"{cli()} setup"]
    new = f'{cli()} feature "Describe your change"'
    repository = found.get("repository") or {}
    if repository.get("commit") is False:
        return [*first_commit_steps("Initial commit"), f"{cli()} check"]
    if repository.get("commit") is True and not repository.get("tasks"):
        return [f"{cli()} check", new]
    return [new]


def doctor_text(root, found, next_step=True, checks=None, *, verbose=False):
    """The human-readable survey. Formatting never changes the raw paths or sign-in facts in JSON."""
    from .cli_commands import engine_version

    def binary(path):
        return ui.fmt_path(path, max_dir=None if verbose else 36) if path else None

    def line(name, value, missing=""):
        prefix = f"  {name:<8} "
        if value:
            return prefix + value
        message = ui.wrap("MISSING · " + progress.printable(missing), indent=" " * len(prefix))
        return prefix + ui.style(message[len(prefix):], progress.RED)

    lines = [ui.header("doctor", root, "Version, help and module checks only. No model call or account usage check."),
             "", ui.heading("Required"), line("verrun", engine_version.identity(verbose=verbose)),
             line("python", found["python"]),
             line("git", binary(found["required"]["git"]), "install Git"),
             "", ui.heading("AI providers" if "local" in found["providers"]
                            else "AI providers (at least one signed-in official CLI)")]
    for name, item in found["providers"].items():
        value = f"{item['version']} · {binary(item['path'])}" if item["ok"] else None
        row = line(name, value, item.get("detail", ""))
        if item["ok"]:
            sign_in = item.get("sign_in")
            if sign_in:
                state = sign_in["state"]
                colour = progress.GREEN if state in {SIGNED_IN, CATALOG} else progress.YELLOW
                status = ui.style(progress.printable(f"{state} ({sign_in['detail']})"), colour)
            else:
                status = ui.muted("sign-in not checked")
            row += (" · " if ui.visible_length(row + status) + 3 <= ui.width()
                    else "\n           ") + status
        lines.append(row)
    if not found.get("auth_checked") and found.get("used") != ["local"]:
        lines += ["  Check sign-ins with", ui.command(f"{cli()} doctor --auth")]
    lines += ["", ui.heading("Build checks (needed for RED and GREEN)")]
    if not found["build"]["java"] and len(found["build"]) == 1:
        lines.append(ui.wrap("none configured: this project's verrun.toml does not say how to build and test it",
                             indent="  "))
    for name, path in found["build"].items():
        if name != "java":
            python, separator, module = name.partition(" -m ")
            hint = f"install {module} for {python}" if separator else f"install {name} for the configured check"
            lines.append(line(name, binary(path), INSTALL.get(name, hint)))
    lines += [line(f"java {version}", detail, "install this JDK to verify candidates")
              for version, detail in found["build"]["java"].items()]
    if found.get("source_problem"):
        lines.append(ui.style(ui.wrap("NOT USABLE · " + found["source_problem"], indent="  "), progress.RED))
    if checks:
        action = f"{cli()} check"
        lines.append(line("Checks", checks.removesuffix(": " + action)))
        if checks.endswith(": " + action):
            lines.append(ui.command(action))
    lines += ["", ui.heading("Recommended (Verrun works without them, output is then plain text)")]
    lines += [line(name, binary(found["recommended"][name]), PURPOSE[name]) for name in TOOLS]
    lines.append(line("rg", binary(found["recommended"]["rg"]), "faster, better targeted refinement context"))
    if hint := found["install_hint"]:
        lines.append(ui.command(hint) if hint.startswith("brew install ") else ui.wrap(hint, indent="  "))
    if found.get("used") == ["local"]:
        lines += ["", ui.heading("Project authorization"), "  Local models only. No cloud subscription required."]
    else:
        lines += ["", ui.heading("Project authorization"),
                  "  Subscription use    " + (ui.badge("ok", "confirmed") if found["subscription_confirmed"]
                                            else ui.badge("warn", "not confirmed")),
                  "  Claude              " + (ui.badge("ok", "authorized") if found["claude_authorized"]
                                            else ui.badge("warn", "not authorized")),
                  "  Sign-in, account consent and task approval are separate decisions."]
    if missing_consents(found, found.get("used", ())):
        lines.append(ui.command(f"{cli()} setup"))
    lines += ["", ui.heading("Configuration"),
              f"  Personal settings: {ui.path(LOCAL_FILE)} " + ("(present)" if found["local_configuration"]
                                                               else "(none yet)")]
    lines += [ui.wrap(f"Display setting ignored: {problem}", indent="  ") for problem in found["display_problems"]]
    lines += [ui.wrap(f"Pipelines, the steps a task goes through: {', '.join(found['pipelines'])}", indent="  "),
              ui.wrap("Models, who runs each role (provider, model, effort), the same in every pipeline", indent="  "),
              ui.command(f"{cli()} models"),
              ui.wrap("Credential variables kept away from agents: "
                      + (", ".join(found["credential_names_excluded"]) or "none detected"), indent="  ")]
    problems = setup_problems(found)
    if found.get("source_problem"):
        problems = [*problems, "a source file is inside a build folder"]
    # The normal command has evaluated ready() on this very survey. A context-only checkout still
    # needs build configuration before doctor can succeed, even with every tool installed.
    complete = found.get("ready", healthy(found) and not problems and next_step)
    if found.get("auth_checked"):
        status = "READY" if complete else "SETUP REQUIRED"
        tone = progress.GREEN_BOLD if complete else progress.BOLD_YELLOW
        lines += ["", ui.style("Status: " + status, tone)]
        lines += [ui.wrap(problem, indent="  ") for problem in problems]
        if found.get("used") != ["local"]:
            lines.append(ui.wrap("A valid sign-in does not show that paid overages, purchased credits and extra usage "
                                 "are off. Check each account.", indent="  "))
    elif not healthy(found):
        lines += ["", ui.wrap("Not ready: install what is marked MISSING under " + " and ".join(missing_sections(found)) + ".")]
    if found.get("source_problem") and not found.get("auth_checked"):
        lines += ["", "Not ready: a source file is inside a build folder, see Build checks."]
    if ui.terminal() and not ui.in_ci():
        lines[1:] = [ui.panel("\n".join(lines[1:]), "Diagnostics", rules_only=True)]
    lines += ["", ui.footer("ok", "Doctor complete") if complete else ui.footer("warn", "Doctor incomplete")]
    if next_step:
        lines.append(ui.next_steps(next_steps(found)))
    return "\n".join(lines)


ROLE_ORDER = ("refiner", "planner", "architect", "tester", "orchestrator", "security_reviewer", "test_writer",
              "developer", "documentation", "code_reviewer")


def pipeline_roles(pipeline):
    """The roles a pipeline can call, each with when it is called (None: for every task)."""
    roles = dict.fromkeys(("refiner", "test_writer", "developer", "code_reviewer"))
    roles["documentation"] = "when only documentation changes"
    if pipeline.get("plan", True):
        roles.update(dict.fromkeys(("planner", "architect", "tester")))
        roles["orchestrator"] = "when a plan review asks for changes"
        roles["security_reviewer"] = "security or deep risk only"
    return roles


def pipeline_steps(pipeline):
    """The owner's steps through a pipeline, in order, in one line."""
    steps = ["approve specification"]
    if pipeline.get("plan", True):
        steps += ["plan", "plan reviews", "approve plan"]
    steps += ["tests", "change", "build checks", "final review", "approve result"]
    return " → ".join(steps) + ("" if pipeline.get("plan", True) else " · low risk only")


def models_text(cfg, names):
    """Two separate answers: who runs each role, and which steps each pipeline has."""
    used = {}
    for role in ROLE_ORDER:
        for name in names:
            when = pipeline_roles(cfg["pipelines"][name])
            if role in when:
                item = profile(cfg, assigned_role(cfg, name, role))
                used.setdefault((role, item["provider"], item["model"], effort_of(item) or "model preset"),
                                []).append((name, when[role]))
    table = [("role", "provider", "model", "effort", "used in")]
    for row, where in used.items():
        notes = {note for _, note in where}
        text = ", ".join(name if len(notes) == 1 or not note else f"{name} ({note})" for name, note in where)
        table.append((*row, text + (f" · {next(iter(notes))}" if len(notes) == 1 and None not in notes else "")))
    widths = [max(len(row[column]) for row in table) for column in range(4)]
    lines = ["[VERRUN] Models · who runs each role. Set per role, the same in every pipeline.",
             *("  " + "  ".join([*(row[column].ljust(widths[column]) for column in range(4)), row[4]]) for row in table)]
    if any(row[3] == "model preset" for row in table):
        lines.append("  model preset: the provider has no effort setting, the model name carries the level.")
    lines += ["  Change one: [roles.NAME] provider, model, effort in .verrun/verrun.local.toml (yours) "
              "or verrun.toml (shared).",
              "[VERRUN] Pipelines · the steps a task goes through. Chosen per task, never changes a model or its effort."]
    width = max(len(name) for name in names)
    for name in names:
        pipeline = cfg["pipelines"][name]
        independence = "separate sessions" if pipeline.get("independence") == "session" else "separate providers"
        lines.append(f"  {name.ljust(width)}  {pipeline_steps(pipeline)} · reviews in {independence}")
    lines.append(f"  Choose one: the refinement recommends per task, and {cli()} refine ID --pipeline "
                 + "|".join(sorted(cfg["pipelines"])) + " decides.")
    return lines


def show_models(root, cfg, args):
    pipelines = sorted(cfg["pipelines"])
    if args.pipeline and args.pipeline not in cfg["pipelines"]:
        raise Blocked(f"Unknown pipeline: {args.pipeline}. There are: {', '.join(pipelines)}")
    names = [args.pipeline] if args.pipeline else pipelines
    progress.say_panel("\n".join(models_text(cfg, names)), panel="Models and pipelines")
    failed = False
    if args.catalog:
        selected = {(item["provider"], item["model"], item.get("effort")): item
                    for name in names for role in pipeline_roles(cfg["pipelines"][name])
                    for item in [profile(cfg, assigned_role(cfg, name, role))]}
        for (provider, model, _), item in selected.items():
            try:
                executable, _ = capabilities(root, cfg, provider)
                progress.say(f"[{provider.upper()}] {model} · {ADAPTERS[provider].check(executable, root, item)}")
            except VerrunError as error:
                progress.say(f"[{provider.upper()}] {error}")
                failed = True
    return int(failed)


def local_configuration(cfg, usable):
    """A personal verrun.local.toml for a developer who uses only the providers in `usable`.

    Roles on other providers move to the first usable one with its default model and a stated effort. A pipeline that then
    has a writer and its reviewer on one provider is switched to separate review sessions, and says so.
    Returns the file text and the pipelines whose review independence was reduced.
    """
    lines, reduced = local_sections(cfg, usable)
    return "\n".join([*LOCAL_HEADER, *lines]) + "\n", reduced


def local_sections(cfg, usable):
    """The lines local_configuration adds below its header, and the pipelines with reduced independence."""
    target = usable[0]
    model = cfg["providers"][target].get("default_model")
    if any(name not in usable for name in cfg["providers"]) and not model:
        raise Blocked(f"Set default_model for {target} in verrun.toml first")
    lines = []
    moved = [role for role, item in cfg["roles"].items() if item["provider"] not in usable]
    for role in moved:
        lines += ["", f"[roles.{role}]", f'provider = "{target}"', f'model = "{model}"']
        if ADAPTERS[target].default_effort:
            # This provider runs a role that names no effort at its own default, which is high. A moved role
            # therefore says its effort in the file: its own, or medium when its old provider had none to name.
            effort = cfg["roles"][role].get("effort", "medium")
            if effort == "ultra" and target != "codex":
                effort = "high"
            lines.append(f'effort = "{effort}"')
    reduced = []
    for name, pipeline in cfg["pipelines"].items():
        primary = {role: (target if assigned_role(cfg, name, role) in moved
                          else profile(cfg, assigned_role(cfg, name, role))["provider"])
                   for role in STAGE_ROLES}
        if (pipeline.get("independence", "provider") == "provider"
                and not cross_provider(primary, independent_reviewers(pipeline))):
            lines += ["", f"[pipelines.{name}]", 'independence = "session"']
            reduced.append(name)
    return lines, reduced


def validated(root, text):
    """Load the shared configuration together with the proposed personal file, exactly as Verrun will."""
    with tempfile.TemporaryDirectory() as temporary:
        directory = Path(temporary)
        shutil.copyfile(root / ".verrun/verrun.toml", directory / "verrun.toml")
        (directory / "verrun.local.toml").write_text(text)
        return load_config(directory / "verrun.toml")


def save_local(root, before, text, *, shared_before=None):
    """Replace the personal settings with `text`, if they still read `before` (None: there was no file).

    The new text must load with the shared configuration first. It replaces the file in one step and keeps
    its permissions, so a refused, failed or interrupted write leaves the old file as it was. A file that
    changed since it was read is never overwritten with what was read, and a symlink is never followed.
    """
    safe_path(root, LOCAL_FILE)  # reject a symlink before reading shared settings, and check again after waiting
    validated(root, text)
    # Keep the final comparison and replacement together across setup, config and lesson publication.
    with intake_lock(safe_path(root, ".verrun/local")):
        local = safe_path(root, LOCAL_FILE)
        current = local.read_text() if local.exists() else None
        require(current == before, f"{LOCAL_FILE} changed while this command ran. Nothing was written: run it again.")
        if shared_before is not None:
            require((root / ".verrun/verrun.toml").read_bytes() == shared_before,
                    ".verrun/verrun.toml changed while this command ran. Nothing was written: run it again.")
        atomic_write(local, text.encode(), stat.S_IMODE(local.stat().st_mode) if local.exists() else 0o600)


def ask_missing(settings, providers, ask, out=print, *, offer_selection=False):
    """Return explicit grants, or None to choose providers before granting any permission."""
    given = {}
    for name in setup_consent.missing(settings, providers):
        choose = offer_selection and name == setup_consent.SUBSCRIPTION
        if choose:
            out(ui.wrap("Press b to choose providers before giving permission.", indent="  "))
        answer = ui.ask_yes_no(ask, CONSENTS[name][0], enter=setup_consent.ENTER[name], out=out,
                               allow_back=choose)
        if answer is None:
            return None
        if answer:
            given[name] = True
        elif name == setup_consent.SUBSCRIPTION and "claude" in providers:
            out(warning("Cloud calls are blocked without subscription permission. "
                        "Claude permission alone cannot enable them."))
    return given


def confirm_personal_settings(ask, out):
    out(ui.wrap("Type y or yes to save. Press Enter to discard these changes.", indent="  "))
    return ui.ask_yes_no(ask, f"Write {LOCAL_FILE}?", enter="discard changes", out=out)


def take_back(settings, ask, out=print):
    """The saved permissions the owner names to take back. Enter, and an answer that names none, keeps them all."""
    choices = setup_consent.take_back_choices(settings)
    answer = ui.ask_choice(ask, "Keep or take back a permission?",
                           [choice[:2] for choice in choices], out=out)
    return next((names for name, _, names in choices if name == answer), [])


def with_consents(text, changes):
    for name, value in changes.items():
        text = with_setting(text, "verrun", name, value)
    return text


def with_setting(text, section, key, value):
    """The personal settings with one key set in one section, or taken out for None. Every other line stays.

    A line such as [verrun] can also stand inside a string, and a value can be written in ways no line search
    sees. So each line that fits is tried, and only a text that reads back as the old settings with exactly this
    change is returned.
    """
    wanted = tomllib.loads(text)
    table = wanted
    for name in section.split("."):
        table = table.setdefault(name, {})
    if table.get(key) == value:  # also None for a key that is not there
        return text
    if value is None:
        del table[key]
    else:
        table[key] = value
    line = [] if value is None else [f"{key} = {json.dumps(value)}"]  # JSON text and lists of it are valid TOML
    header, own = rf"\s*\[\s*{re.escape(section)}\s*\]\s*(#.*)?", rf"\s*{re.escape(key)}\s*="
    lines = text.removesuffix("\n").split("\n")
    tries = []
    for start in (index for index, item in enumerate(lines) if re.fullmatch(header, item)):
        tries += [[*lines[:at], *line, *lines[at + 1:]] for at in range(start + 1, len(lines)) if re.match(own, lines[at])]
        tries.append([*lines[:start + 1], *line, *lines[start + 1:]])
    tries.append([*lines, "", f"[{section}]", *line])
    for proposed in ("\n".join(item) + "\n" for item in tries):
        try:
            if tomllib.loads(proposed) == wanted:
                return proposed
        except tomllib.TOMLDecodeError:
            pass
    raise Blocked(f"Nothing was changed. {cli()} cannot change {key} in {LOCAL_FILE} without touching something else. "
                  + (f"Write {line[0]}" if line else f"Take {key} out") + f" under [{section}] there yourself.")


def configure(root, cfg, words, out=print):
    """Show the personal settings, or change one: ./verrun config diff-viewer intellij."""
    local = root / LOCAL_FILE
    usage = [f"  {cli()} config diff-viewer " + "|".join(name for name in VIEWERS if name != "custom"),
             f"  {cli()} config diff-viewer custom <command> [{{before}} {{after}}]"]
    follow = f"  {cli()} config worktree on|off"
    advice = f"  {cli()} config lessons on|off"
    acceptance = f"  {cli()} config acceptance FILE|off"
    # Save against the exact version being edited, including any existing consents.
    before = local.read_text() if local.is_file() else None
    current = before if before is not None else "\n".join(LOCAL_HEADER) + "\n"
    if not words:
        display, _ = settings(cfg.get("display"))
        viewer = display["diff_viewer"]
        out(f"Personal settings · {LOCAL_FILE}" + ("" if local.is_file() else " (not created yet)"))
        out(f"  diff-viewer  {viewer} · {VIEWERS[viewer]}"
            + (" · " + " ".join(display["diff_viewer_command"]) if viewer == "custom" else ""))
        out(f"  worktree     {display['worktree']} · " + (
            "each task's candidate is also written to a Git worktree you can open in your IDE"
            if display["worktree"] == "on" else "a candidate is shown only when you ask for it"))
        out("  lessons      " + ("on · new tasks get matching lessons from .verrun/lessons.toml and can suggest new ones"
                                 if lesson_review.enabled(cfg) else
                                 "off · new tasks get no lessons and suggest none"))
        out("  acceptance   " + diagnostic_line(str(cfg.get("verrun", {}).get("feature_acceptance", "off")))[:200]
            + " · independent check for new private plans")
        from .verification.isolated_java import can_configure
        if can_configure(cfg.get("quality", {})):
            out(f"  sandbox      optional offline tools for this checkout · {cli()} config sandbox [off]")
        out(f"  workflow     {cli()} config workflow · choose automatic, fast or planned work")
        out(f"  profile      {cli()} config profile · see automatic approvals and choose a profile")
        pipelines = sorted(cfg["pipelines"])
        out(f"  pipelines    {', '.join(pipelines)} · the steps a task goes through, chosen per task")
        out(f"  models       provider, model and effort per role, the same in every pipeline · {cli()} models")
        out("\n".join(["", "Change where you review a candidate before the final approval:", *usage,
                       "Without {before} and {after}, a custom command gets the two folders as its last arguments.",
                       "", "Follow a task as local changes in your IDE while Verrun works:", follow,
                       "", "Use repository lessons in new tasks, or leave them out:", advice,
                       "", "Choose a committed acceptance program for future plans:", acceptance,
                       "", "Change who runs a role: edit [roles.NAME] (provider, model, effort) in " + LOCAL_FILE + ".",
                       f"Choose a pipeline for a task: {cli()} refine ID --pipeline " + "|".join(pipelines)]))
        return 0
    setting, choice, command = words[0], (words[1] if len(words) > 1 else None), list(words[2:])
    if setting == "acceptance":
        require(choice and not command, acceptance.strip())
        path = None if choice == "off" else choice
        if path is not None:
            from . import commit
            from .features.acceptance import lock
            lock(root, cfg, path, commit.text(root, "rev-parse", "--verify", "HEAD", local_only=True))
        text = with_setting(current, "verrun", "feature_acceptance", path)
        if text != current:
            save_local(root, before, text)
        out(f"Acceptance for new private plans: {choice}. Saved plans keep their own checks.")
        return 0
    if setting == "worktree" and choice in {"on", "off"} and not command:
        save_local(root, before, with_setting(current, "display", "worktree", choice))
        out(f"IDE worktree: {choice}. Saved in {LOCAL_FILE}; no task or approval is affected."
            + ("\nFrom the next run, each task's candidate is also written to a Git worktree beside this "
               "repository. Existing worktrees stay until you remove them." if choice == "on" else
               f"\nExisting worktrees stay until you remove them with {cli()} worktree ID --remove."))
        return 0
    if setting == "lessons" and choice in {"on", "off"} and not command:
        # Without the line lessons are on, and an engine from before the setting can still read the file.
        text = with_setting(current, "verrun", "lessons", None if choice == "on" else False)
        if choice == "on" and not lesson_review.enabled(validated(root, text)):  # the shared file says off
            text = with_setting(current, "verrun", "lessons", True)
        if text != current:
            save_local(root, before, text)
        saved = f"Saved in {LOCAL_FILE}" if text != current else "No change was needed"
        out(f"Repository lessons: {choice}. {saved}; no task or approval is affected.\n"
            + ("Tasks you start from now on get matching lessons and can suggest new ones."
               if choice == "on" else "Tasks you start from now on get no lessons, and you are not asked to save any.")
            + "\nA task that has started goes on as it began, also when you resume it.")
        return 0
    if setting != "diff-viewer" or choice not in VIEWERS or bool(command) != (choice == "custom"):
        out("\n".join(["Nothing was changed. Use one of:", *usage, follow, advice, acceptance]))
        return 1
    text = with_setting(current, "display", "diff_viewer", choice)
    if command:
        text = with_setting(text, "display", "diff_viewer_command", command)
    save_local(root, before, text)
    out(ui.wrap(f"Diff viewer: {choice} · {VIEWERS[choice]}. Saved in {LOCAL_FILE}. Tasks and approvals unchanged."))
    return 0


def offer_sign_in(root, found, yes, run, out, then=None, provider=None):
    """For each CLI a role uses that is not signed in: its official sign-in, after an explicit yes.

    The CLI opens the browser and keeps its own tokens; Verrun only asks its status again afterwards.
    agy has no sign-in subcommand, so it gets the documented steps instead. No time limit: it is the owner's.
    """
    for name, item in found["providers"].items():
        if provider is not None and name != provider:
            continue
        if item.get("sign_in", {}).get("state") not in {SIGN_IN_REQUIRED, INVALID_MODE}:
            continue
        login = ADAPTERS[name].login
        if login is None:
            out(ui.wrap(f"{NAMES[name]} uses Google OAuth. Sign in with your personal Google account, then retry.")
                + "\n" + ui.cmd_block([("agy", ""), (then or cli() + " setup", "")]))
        elif yes(f"Sign in to {NAMES[name]} using your browser?"):
            try:  # the terminal stays the owner's; only the environment is narrowed to what a sign-in needs
                done = run([item["path"], *login], env=sign_in_environment())
            except OSError:
                out(f"Could not start the {NAMES[name]} sign-in.")
                continue
            if done.returncode:
                out(f"The {NAMES[name]} sign-in ended with exit code {done.returncode}.")
            check_sign_in(root, name, item)  # only this check says whether it worked
            out(f"{NAMES[name]}: {item['sign_in']['state']} ({item['sign_in']['detail']}).")
        else:
            out(f"{NAMES[name]} stays signed out. Verrun stops before any call to it until you sign in.")


def environment_text(found, quality=None):
    from .technologies._jvm_setup import frontend_summary

    lines = [ui.heading("Environment & sign-in")]
    for name, item in found["providers"].items():
        state = item.get("sign_in", {}).get("state", "not checked") if item["ok"] else "MISSING"
        level = "ok" if state in {SIGNED_IN, CATALOG} else "warning" if item["ok"] else "error"
        label = "catalog ready" if state == CATALOG else state
        detail = ui.fmt_path(item["path"]) if item["ok"] else ""
        row = f"  {ui.heading(name.ljust(8))} {ui.muted(item.get('version', '').ljust(9))} "
        row += ui.status(label, level=level, width=14)
        if detail:
            row += ("  " if ui.visible_length(row + detail) + 2 <= ui.width() else "\n    ") + detail
        lines.append(row.rstrip())
    frontend = frontend_summary(quality or {})
    tools = frontend.tools if frontend else {}
    for name, path in {**found["required"], **found["build"]}.items():
        if name != "java" and name not in tools and not path:
            lines.append(f"  {name:<18} " + ui.badge("error", "MISSING"))
    for version, detail in found["build"]["java"].items():
        state = ui.badge("ok", "available") if detail else ui.badge("error", "MISSING")
        short = re.search(r"\d+(?:\.\d+)+", detail or "")
        lines.append(f"  java {version:<3}  {short.group() if short else '':<9} {state}")
    if frontend:
        states = [ui.heading("Frontend")]
        for name, label in tools.items():
            state = ui.badge("ok", "available") if found["build"].get(name) else ui.badge("error", "MISSING")
            states.append(f"{label} {state}")
        row = "  " + " · ".join(states)
        lines.append(row if ui.visible_length(row) <= ui.width() else "  " + "\n    ".join(states))
        lines.append(ui.wrap(ui.single_line(frontend.message), indent="    "))
        if any(not found["build"].get(name) for name in tools):
            lines.append(ui.wrap(frontend.hint, indent="    "))
    if found.get("source_problem"):
        lines.append(ui.style(ui.wrap("NOT USABLE · " + found["source_problem"], indent="  "), progress.RED))
    lines += [ui.muted("  For full diagnostics run"), ui.command(f"{cli()} doctor --auth")]
    return "\n".join(lines)


def _roles_by_provider(cfg, working):
    return {name: [role for role, item in cfg["roles"].items() if item["provider"] == name] for name in working}


def ask_providers(cfg, working, ask, out, statuses=None):
    """Only select providers here. Subscription and Claude consent need their own explicit yes."""
    roles = _roles_by_provider(cfg, working)
    return ui.ask_providers(ask, working, cfg["providers"], roles, statuses or {}, out=out)


def setup(root, cfg, *, ask=None, run=subprocess.run, which=shutil.which, out=print, provider=None,
          offer_display=True, first_request=False):
    """Guided first-time setup. `ask` is None when nobody can answer: then nothing is changed."""
    require(provider is None or ask is not None, f"Run {cli()} setup --provider {provider} in a terminal.")
    shared_before = (root / ".verrun/verrun.toml").read_bytes()
    out(ui.header("setup", root, "Check sign-in, assign roles and save your consents. No model call."))
    out("")
    local = root / LOCAL_FILE
    existing = local.read_text() if local.is_file() else None
    starter = existing is not None and untouched(root, existing)
    own = existing is not None and not starter
    if provider == "local":
        require(provider in cfg["providers"], f"Configure [providers.local] in {LOCAL_FILE} before selecting local")
        # Selecting an entirely local setup never needs a cloud account or a cloud sign-in probe.
        default = cfg["providers"][provider]["default_model"]
        roles = {key: (role if role["provider"] == provider else {"provider": provider, "model": default})
                 for key, role in cfg["roles"].items()}
        cfg = {**cfg, "roles": roles}
    found = survey(root, cfg, which, auth=ask is not None)
    # The first setup can select an installed CLI that runs no shared role yet.
    for name, item in found["providers"].items():
        selectable = name == provider if provider else found.get("auth_checked") and (existing is None or starter)
        if selectable and item["ok"] and "sign_in" not in item:
            check_sign_in(root, name, item)
    out(ui.panel(environment_text(found, cfg["quality"]), rules_only=True))
    out("")
    yes = lambda question: ui.ask_yes_no(ask, question, out=out)

    def abort(code=1):
        ready(found)
        detail = "nothing written to " + ui.path(LOCAL_FILE) + ui.next_steps([f"{cli()} setup"])
        out("\n" + ui.footer("error", "Setup aborted", detail, rule=True))
        return code

    def save_permissions(changes):
        out("Saving in " + ui.path(LOCAL_FILE))
        for name, value in changes.items():
            out(f"  {name:<22} = {str(value).lower()}")
        save_local(root, existing, with_consents(existing, changes), shared_before=shared_before)
        out("Saved.")

    def settle(current, text, *, moved=False, sections=(), reduced=(), offer_selection=False):
        """Ask for missing permissions, or return "choose" to revisit the proposed providers.

        A new file and moved roles are shown first and need a yes to Write. In a file that is already the owner's,
        a permission is saved with its own yes. A setup that still lacks one is saved only when the owner names that.
        """
        review = moved or not own
        proposed = validated(root, text)
        settings, providers = proposed["verrun"], used_providers(proposed)
        given, enter = {}, "back"
        if lines := setup_consent.introduction(settings, providers, review=review, switching=provider is not None):
            out("\n".join(["", ui.heading("Consents"), *(ui.wrap(line, indent="  ") for line in lines)]))
        while True:
            answers = ask_missing({**settings, **given}, providers, ask, out, offer_selection=offer_selection)
            if answers is None:
                return "choose"
            offer_selection = False
            given.update(answers)
            if not given and not moved:
                return "unchanged"
            final = with_consents(text, given)
            lacks = setup_consent.missing({**settings, **given}, providers)
            if review:
                out(setup_preview(root, current, validated(root, final), given, sections=sections, reduced=reduced,
                                  exists=existing is not None))
            if lacks:
                out(warning(setup_consent.blocked(lacks, providers)))
                answer = ui.ask_choice(ask, "This setup is not finished. What now?",
                                       setup_consent.unfinished_choices(lacks), out=out,
                                       default=enter if given else "stop")
            elif review:
                answer = "save" if confirm_personal_settings(ask, out) else "stop"
            else:
                answer = "save"
            if answer != "back":
                break
            enter = "stop"  # Enter goes back once, for a slip. The second no is a no.
        if answer != "save":
            return "stopped"
        if review:
            save_local(root, existing, final, shared_before=shared_before)
            out(ui.file_status("written", LOCAL_FILE))
        else:
            save_permissions(given)
        return "saved"

    try:
        offer_sign_in(root, found, yes, run, out, provider=provider)
    except KeyboardInterrupt:
        out("\nSign-in interrupted. Nothing was saved.")
        return abort(130)
    working = [name for name, item in found["providers"].items() if item["ok"] and
               (not found.get("auth_checked") or item.get("sign_in", {}).get("state") in {SIGNED_IN, CATALOG})]
    outcome = None  # nobody was asked
    if provider is not None:
        item = found["providers"][provider]
        if not item["ok"] or item.get("sign_in", {}).get("state") not in {SIGNED_IN, CATALOG}:
            out(item.get("detail", "Start the local model server and retry.") if provider == "local" else
                f"{provider} needs a usable, signed-in CLI before setup can select it.")
            return abort()
        base = existing if existing is not None else "\n".join(LOCAL_HEADER) + "\n"
        current = validated(root, base)
        sections, _ = local_sections(current, [provider])
        settings = tomllib.loads("\n".join(sections))
        text = base
        for section, group in settings.items():
            for name, values in group.items():
                if section == "roles" and values.get("provider") in {"gemini", "local"}:
                    text = with_setting(text, f"roles.{name}", "effort", None)
                for key, value in values.items():
                    text = with_setting(text, f"{section}.{name}", key, value)
        proposed = validated(root, text)
        out(ui.wrap(f"Proposed provider for this project: {provider}."))
        out("\n".join(ui.wrap(line, "    ") for line in models_text(proposed, sorted(proposed["pipelines"]))))
        outcome = settle(current, text, moved=text != base)
    elif own and ask is not None:
        existing = local.read_text()  # what the file says now, not what this command started with
        out(ui.wrap(f"Personal settings · {ui.path(LOCAL_FILE)} (project {ui.single_line(Path(root).name or str(root))})"))
        if kept := override_lines(existing):
            out("  Your settings, kept as they are:\n" + "\n".join(kept))
        current = validated(root, existing)
        out(ui.wrap("Active providers: " + (", ".join(used_providers(current)) or "none"), indent="  "))
        out(ui.wrap(consent_text(current["verrun"]), indent="  "))
        outcome = settle(current, existing)
        taken = dict.fromkeys(take_back(current["verrun"], ask, out) if outcome == "unchanged" else [], False)
        if taken:
            if lacks := setup_consent.missing({**current["verrun"], **taken}, used_providers(current)):
                out(warning(setup_consent.blocked(lacks, used_providers(current))))
            save_permissions(taken)
            outcome = "saved"
    elif own:
        out("To change consents in your personal settings, run in a terminal")
        out(ui.command(f"{cli()} setup"))
    elif not working:
        out(ui.wrap("Install and sign in to at least one of the official CLIs (codex, claude, agy)."))
        ready(found)
        out(ui.footer("warn", "Setup incomplete", "no available provider"))
        out(ui.next_steps(next_steps(found)))
        return 1
    elif ask is None:
        out(f"To {'complete' if starter else 'create'} {ui.path(LOCAL_FILE)}, run in a terminal")
        out(ui.command(f"{cli()} setup"))
    else:
        statuses = {name: found["providers"][name].get("sign_in", {}).get("state", "not checked") for name in working}
        base = existing.rstrip("\n") if starter else "\n".join(LOCAL_HEADER)
        assigned = used_providers(cfg)
        # Only propose the project's exact roles. Moving roles or reducing review
        # independence still requires the ordinary provider selection first.
        if (first_request and set(assigned) == set(working)
                and setup_consent.SUBSCRIPTION in setup_consent.missing(cfg["verrun"], assigned)
                and not local_sections(cfg, working)[0]):
            out(ui.heading("Project providers & roles"))
            out(ui.role_table(working, _roles_by_provider(cfg, working), statuses))
            outcome = settle(cfg, base + "\n", offer_selection=True)
        if outcome in (None, "choose"):
            usable = ask_providers(cfg, working, ask, out, statuses)
            if not usable:
                return abort()
            sections, reduced = local_sections(cfg, usable)
            text = "\n".join([base, *sections]) + "\n"
            out("  " + ui.badge("ok", "Selected " + ", ".join(usable)))
            outcome = settle(cfg, text, moved=bool(sections), sections=sections, reduced=reduced)
    if outcome == "stopped":
        return abort()
    if outcome == "unchanged" and own:
        out("Consents unchanged. Nothing was written.")
    elif outcome == "unchanged":
        out(ui.wrap("Provider roles unchanged. No new permission saved."
                    + (f" {LOCAL_FILE} stays as init wrote it." if starter else "")))
        if lacks := setup_consent.missing(cfg["verrun"], used_providers(cfg)):
            calls = "Cloud" if setup_consent.SUBSCRIPTION in lacks else "Claude"
            out(ui.wrap(f"{calls} calls still need permission. You can run {cli()} check without it."))
    # A setup chained from the first request keeps the existing display settings.
    missing = [name for name in TOOLS if not found["recommended"][name]]
    offer_display = offer_display and not first_request
    if offer_display and missing:
        hint = found["install_hint"]
        out(f"Optional display tools are missing ({', '.join(missing)}).")
        if hint.startswith("brew install "):
            out(ui.command(hint))
        else:
            out(hint)
        if which("brew") and hint.startswith("brew install ") and yes("Run this install command now?"):
            done = run(hint.split())
            out("Installed." if done.returncode == 0 else "The installation failed. Try the command above manually.")
    chosen = tomllib.loads(local.read_text()).get("display", {}) if local.is_file() else {}
    # A viewer in init's starter is only an example until the owner chooses one.
    if offer_display and ask is not None and ("diff_viewer" not in chosen or starter):
        options = [(name, detail) for name, detail in VIEWERS.items() if name != "custom"]
        out("\n" + ui.heading("Diff viewer"))
        answer = ui.ask_choice(ask, "Where should candidate diffs open?", options, out=out)
        if answer is None:
            out(ui.footer("warn", "Setup incomplete", "diff viewer unchanged"))
            out(ui.next_steps([f"{cli()} setup"]))
            return 1
        if answer != "terminal":
            configure(root, cfg, ["diff-viewer", answer], out)
        else:
            out("  " + ui.badge("ok", "Reviewing in the terminal."))
            out(ui.wrap("To see how to change the viewer later, run", indent="  "))
            out(ui.command(f"{cli()} config"))
    saved = load_config(root / ".verrun/verrun.toml")  # what setup saved, not what it started with
    found.update(subscription_confirmed=saved["verrun"].get("subscription_confirmed", False),
                 claude_authorized=saved["verrun"].get("claude_authorized", False), used=used_providers(saved))
    for name in found["used"]:
        item = found["providers"][name]
        if found.get("auth_checked") and item["ok"] and "sign_in" not in item:
            check_sign_in(root, name, item)  # it runs a role now, and nobody had asked it
    # Setup that ends by naming itself as the next step says why: the last question asked is not the reason.
    open_points = setup_problems(found) or missing_consents(found, found["used"])
    complete = ready(found) and not open_points
    if ask is not None and (permissions := setup_consent.saved_permissions(saved["verrun"], found["used"])):
        out("\n" + ui.wrap(permissions))
    if complete and first_request:
        # The caller continues the parsed request and supplies the next step.
        return 0
    if complete:
        out("\n" + ui.footer("ok", "Setup complete", "ready to check"))
    else:
        out("\n" + ui.footer("warn", "Setup incomplete"))
        for problem in open_points:
            out(ui.wrap(problem, indent="  "))
        for line in setup_consent.guidance(found, found["used"]):
            out(ui.wrap(line, indent="  "))
    out(ui.next_steps(next_steps(found)))
    return 0 if complete else 1
