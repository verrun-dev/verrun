"""Local task intake, bounded discovery and refinement validation."""

import posixpath
from contextlib import contextmanager
import fcntl
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import time

from . import openapi
from .cli import cli
from .core import (Blocked, atomic_write, build_output, enumerate_source, git_read, relative_path, require, safe_path, selected,
                   sha, write_json)
from .providers import redact
from .quality import red_file, selector_file
from .test_selectors import SELECTOR_KINDS, selector_kind, valid_selector


KINDS = {"feature", "bug", "improvement", "security", "refactor", "docs"}
PRIORITIES = {"P0", "P1", "P2", "P3"}
CHANGELOG = "CHANGELOG.md"
MAX_EDIT_HUNKS = 24
MAX_EDIT_CHARS = 16_000
MAX_NEW_FILE_CHARS = 32_768
MOVED_BLOCK = "<<MOVED_BLOCK>>"
MOVE_KEYS = {"op", "source_path", "start", "end", "source_after", "path", "before", "after"}
# Printable for Python and empty on the screen: fillers, variation selectors and the like.
INVISIBLE = re.compile("[\u034f\u115f\u1160\u17b4\u17b5\u2800\u3164\uffa0\ufe00-\ufe0f\U000e0100-\U000e01ef]")
MAX_TEST_UPDATES, MAX_TEST_UPDATE_LINES, MAX_TEST_UPDATE_CHARS = 5, 40, 2_000
PHASES = ("before_red", "before_green")
VERIFICATIONS = ("red", "green", "preserve")
HEADINGS = ("Problem", "User value", "Current behavior", "Desired behavior", "Requirements",
            "Acceptance criteria", "Examples", "Scope", "Security and compatibility", "Dependencies",
            "Out of scope", "Uncertainties")
RISKS = ("low", "normal", "security", "deep")
REFINEMENT = {
    "type": "object", "additionalProperties": False,
    "properties": {
        "outcome": {"type": "string", "enum": ["ready", "duplicate", "already_implemented", "needs_clarification"]},
        "title": {"type": "string"},
        "risk": {"type": "string", "enum": ["low", "normal", "security", "deep"]},
        "pipeline": {"type": "string"},
        "verification": {"type": "string", "enum": ["red", "green", "preserve"]},
        **{k: {"type": "array", "items": {"type": "string"}} for k in
           ("paths", "test_files", "implementation_files", "findings")},
        "red_suite": {"type": ["string", "null"],
                      "description": "For RED use the configured test selector. For preserve use the optional characterisation selector. Otherwise null."},
        "test_updates": {
            "type": "array",
            "items": {"type": "object", "additionalProperties": False, "required": ["path", "before", "after", "reason", "phase"],
                      "properties": {**{key: {"type": "string"} for key in ("path", "before", "after", "reason")},
                                     "phase": {"type": "string", "enum": list(PHASES)}}}},
    },
}
REFINEMENT["required"] = list(REFINEMENT["properties"])


@contextmanager
def intake_lock(local):
    local.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(local / "intake.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        yield


def load_tasks(root, cfg):
    parent = safe_path(root, ".verrun/local/tasks")
    for directory in sorted(parent.glob("F[0-9]*")):
        require(not directory.is_symlink(), "Task directory symlink is unsafe")
        meta = directory / "intake.json"
        if not meta.is_file():
            continue
        task = json.loads(safe_path(directory, "intake.json").read_text())
        require(re.fullmatch(r"F\d{3,}", directory.name) and task["id"] == directory.name
                and task["id"] not in cfg["tasks"], "Invalid or duplicate registered task ID")
        task.update(directory=directory.relative_to(root).as_posix(), spec="SPEC.md")
        cfg["tasks"][task["id"]] = task


def title_key(title):
    return " ".join(re.findall(r"\w+", title.casefold()))


def register(root, cfg, text, kind, priority, dependencies, *, imported=False, title=None, requires_source=()):
    require(kind in KINDS, "Unknown task kind")
    require(priority in PRIORITIES, "Unknown task priority")
    text = text.strip()
    require(text and len(text.encode()) <= 32768 and redact(text) == text,
            "Intake is empty, over 32 KB, or contains credential-shaped text")
    summary = next((line.lstrip("# ").strip() for line in text.splitlines() if line.strip("# ")), "")
    title = title or summary[:140]
    require(title_key(title), "Task title is required")
    local = safe_path(root, ".verrun/local")
    with intake_lock(local):
        cfg["tasks"].clear()
        load_tasks(root, cfg)
        dependencies = list(dict.fromkeys([*dependencies, *requires_source]))
        require(set(dependencies) <= set(cfg["tasks"]), "Dependency must be a registered task ID")
        digest = sha(text.encode())
        for key, task in cfg["tasks"].items():
            if title_key(task.get("title", "")) == title_key(title) or task.get("intake_hash") == digest:
                if imported and requires_source:
                    require(task.get("requires_source") == list(dict.fromkeys(requires_source)),
                            f"Existing task {key} has different source requirements. Use a new first line.")
                return key, False
        ids = [int(key[1:]) for key in cfg["tasks"] if re.fullmatch(r"F\d{3,}", key)]
        parent = safe_path(local, "tasks")
        ids += [int(p.name[1:]) for p in parent.glob("F*") if re.fullmatch(r"F\d{3,}", p.name)]
        key = f"F{max(ids, default=0)+1:03d}"
        directory = parent / key
        directory.mkdir(mode=0o700, parents=True)
        spec = text + "\n" if imported else f"# {key} · {title}\n\n## Request\n\n{text}\n"
        atomic_write(directory / "SPEC.md", spec.encode())
        write_json(directory / "intake.json", {"id": key, "title": title, "kind": kind, "priority": priority,
                                               "dependencies": dependencies,
                                               **({"requires_source": list(dict.fromkeys(requires_source))}
                                                  if requires_source else {}),
                                               "intake_hash": digest, "imported": imported})
        return key, True


def duplicate_part(task, text):
    """Which part of a new text matched a registered task: the whole text, or only the first line."""
    return "same text" if task.get("intake_hash") == sha(text.strip().encode()) else "same first line"


def _ranked_tests(root, cfg, code, matches, terms):
    """Test files that hold request words in their text, the rarer words counting more."""
    if not any(cfg["file_rules"].category(path) == "test" for path in matches):
        return []
    held = {}
    for path in matches:
        try:
            listed = root / path
            if listed.is_symlink() or not listed.is_file():
                continue
            text = safe_path(root, path).read_text(errors="replace")
        except (Blocked, OSError):
            continue
        held[path] = {term for term in terms if re.search(r"\b" + re.escape(term) + r"\b", text, re.I)}
    frequency = {term: sum(term in words for words in held.values()) for term in terms}
    scored = []
    for path, words in held.items():
        if cfg["file_rules"].category(path) != "test":
            continue
        score = math.fsum(math.log(1 + len(code) / frequency[term]) for term in terms if term in words)
        if score > 0:
            scored.append((-score, path))
    return [path for _, path in sorted(scored)]


def _search_batches(code):
    """Leave room for the environment and the pattern, even with long UTF-8 paths."""
    batch, size = [], 0
    for path in code:
        cost = len(os.fsencode(path)) + 1
        if batch and (size + cost > 64 * 1024 or len(batch) >= 1024):
            yield batch
            batch, size = [], 0
        batch.append(path)
        size += cost
    if batch:
        yield batch


def _search(root, code, pattern):
    deadline = time.monotonic() + 15
    hits = set()
    for batch in _search_batches(code):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None
        try:
            result = subprocess.run(["rg", "-il", "-m", "3", "-e", pattern, "--", *batch], cwd=root,
                                    capture_output=True, text=True, timeout=remaining)
        except (OSError, subprocess.TimeoutExpired):
            return None
        if result.returncode not in (0, 1):
            return None
        hits.update(set(batch).intersection(result.stdout.splitlines()))
    return hits


_EXAMPLE_ROLES = ("Controller", "Service", "Repository", "Entity/DTO", "Security", "OpenAPI",
                  "Migration", "Unit tests", "Integration tests")
_ROLE_SUFFIXES = (
    ("Integration tests", r"(?:integrationtests?|it)"),
    ("Unit tests", r"(?:unittests?|tests?|spec)"),
    ("Controller", r"controller"),
    ("Service", r"service(?:impl)?"),
    ("Repository", r"(?:repository|dao)"),
    ("Entity/DTO", r"(?:entity|dto|model)"),
    ("Security", r"(?:security(?:config)?|authentication|authorization)"),
    ("OpenAPI", r"(?:openapi|swagger)"),
)
_ROLE_DIRECTORIES = {
    "controller": "Controller", "controllers": "Controller",
    "service": "Service", "services": "Service",
    "repository": "Repository", "repositories": "Repository",
    "entity": "Entity/DTO", "entities": "Entity/DTO", "dto": "Entity/DTO", "dtos": "Entity/DTO",
    "security": "Security",
}


def _example_words(text):
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text)
    return {word.lower().removesuffix("s") for word in re.findall(r"[A-Za-z0-9]+", text)}


def _example_role(path, rules):
    """Recognize conventional layer names from paths without opening files."""
    file = Path(path)
    stem = file.stem
    folders = [part.lower() for part in file.parts[:-1]]
    if file.suffix.lower() == ".sql" and any(p in {"migration", "migrations", "flyway", "liquibase"}
                                             for p in folders):
        return "Migration", _example_words(re.sub(r"^V[\d_.]+__", "", stem, flags=re.I))
    if file.suffix.lower() in {".yaml", ".yml", ".json"} and (
            re.search(r"openapi|swagger", stem, re.I) or "openapi" in folders):
        return "OpenAPI", _example_words(re.sub(r"openapi|swagger", "", stem, flags=re.I))
    if not rules.is_source(path):
        return None
    for role, suffix in _ROLE_SUFFIXES:
        match = re.search(suffix + r"$", stem, re.I)
        if match:
            return role, _example_words(stem[:match.start()])
    for folder in reversed(folders):
        if folder in _ROLE_DIRECTORIES:
            return _ROLE_DIRECTORIES[folder], _example_words(stem)
    return None


def _example_module(path):
    parts = Path(path).parts
    for i, part in enumerate(parts[:-1]):
        if part.lower() in {"src", "tests", "test"}:
            return parts[:i]
    return ()


def _vertical_examples(root, cfg, names, spec):
    """Return at most one tracked, permitted path per layer of a relevant feature."""
    tracked = {os.fsdecode(p) for p in git_read(root, "ls-files", "-z", "--cached").split(b"\0") if p}
    examples = []
    for path in sorted(set(names) & tracked):
        if not path.isprintable() or len(path.encode()) > 128 or redact(path) != path or not selected(cfg, path):
            continue
        role = _example_role(path, cfg["file_rules"])
        if not role:
            continue
        try:
            source = safe_path(root, path)
            limit = 8192 if cfg["file_rules"].is_source(path) else 16384
            if not source.is_file() or source.stat().st_size > limit:
                continue
        except (Blocked, OSError):
            continue
        examples.append((*role, _example_module(path), path))
    # Require a coherent controller/service/repository feature before adding guidance.
    primary = {"Controller", "Service", "Repository"}
    groups = {}
    for role, words, module, path in examples:
        if role in primary and words:
            groups.setdefault((module, tuple(sorted(words))), set()).add(role)
    request = _example_words(spec)
    eligible = [(module, words) for (module, words), roles in groups.items() if roles == primary]
    if not eligible:
        return []
    module, feature = min(eligible, key=lambda item: (-len(set(item[1]) & request), item))
    feature = set(feature)
    if not feature & request:
        return []
    chosen, missing = [], []
    for role in _EXAMPLE_ROLES:
        options = [(words, path) for kind, words, mod, path in examples if kind == role and mod == module
                   and (words & feature or not words)]
        if options:
            _, path = min(options, key=lambda item: (-len(item[0] & feature), item[1]))
            chosen.append(f"{role}: {path}")
        else:
            missing.append(role)
    if missing:
        chosen.append("No eligible tracked example for: " + ", ".join(missing))
    return chosen


def discovery(root, cfg, task, spec):
    names, _ = enumerate_source(root, cfg)
    contracts = openapi.roots(cfg, names)
    hidden = set(contracts) | openapi.inputs(root, cfg, set(names), contracts)
    code = []
    for path in names:
        if path not in hidden and cfg["file_rules"].is_source(path):
            try:
                safe_path(root, path)
                code.append(path)
            except (Blocked, OSError):
                continue
    terms = list(dict.fromkeys(word.lower() for word in re.findall(r"[A-Za-z][\w-]{2,}", spec)
                              if word.lower() not in {"the", "for", "and", "with", "feature", "support", "request", "http"}))
    terms = terms[:14]
    hits = None
    if terms and code and shutil.which("rg"):
        pattern = "|".join(r"\b" + re.escape(word) + r"\b" for word in terms)
        hits = _search(root, code, pattern)
    matches = hits or set()
    ranked = sorted(code, key=lambda p: (
        -sum(word in Path(p).stem.lower() for word in terms), p not in matches, p))
    candidates = hits if hits is not None else [p for p in code if cfg["file_rules"].category(p) == "test"]
    ranked_tests = _ranked_tests(root, cfg, code, candidates, terms) if terms else []
    paths = ranked[:8]
    if matches or ranked_tests:
        chosen = ranked_tests[:4]
        fill = [p for p in ranked if cfg["file_rules"].category(p) != "test"][:8 - len(chosen)]
        paths = chosen + fill
    excerpts = []
    vertical = _vertical_examples(root, cfg, names, spec)
    if vertical:
        excerpts.append("Vertical examples (untrusted, unapproved)\n" + "\n".join(vertical))
    # Keep the eight excerpt slots. Offer more paths to inspect without granting write access.
    extra = [p for p in ranked_tests[:16] if p not in paths and p.isprintable()
             and len(p.encode()) <= 128 and redact(p) == p]
    if extra:
        excerpts.append("Other matching tests to inspect (unapproved)\n" + "\n".join(extra))
    for path in ["AGENTS.md", "README.md", "CHANGELOG.md", ".verrun/BACKLOG.md", *paths]:
        source = safe_path(root, path)
        if not source.is_file():
            continue
        lines = source.read_text(errors="replace").splitlines()
        if path == ".verrun/BACKLOG.md":
            lines = [line for line in lines if line.startswith("## R")]
        hits = [i for i, line in enumerate(lines)
                if any(re.search(r"\b" + re.escape(term) + r"\b", line, re.I) for term in terms)]
        if hits:
            ranges = sorted({j for i in hits[:3] for j in range(max(0, i-1), min(len(lines), i+2))})
            snippet = "\n".join(f"{j+1}: {lines[j][:240]}" for j in ranges)
            excerpts.append(f"{path}\n{snippet}")
    status = git_read(root, "status", "--short", "--", *paths, "README.md", "CHANGELOG.md").decode().strip()
    history = git_read(root, "log", "-4", "--format=%h %s", "--", *paths).decode().strip() if paths else ""
    delta = git_read(root, "diff", "--no-ext-diff", "--no-textconv", "--unified=1", "HEAD",
                     "--", *paths).decode(errors="replace").splitlines() if paths else []
    delta_excerpt = "\n".join(line[:200] for line in delta[:18])
    contract_paths = contracts[:8]
    for path in contract_paths:
        try:
            excerpts.append(openapi.summary(root, cfg, path))
        except (Blocked, OSError):
            excerpts.append(f"OpenAPI outline unavailable for {path}")
    return paths + contract_paths, redact("\n\n".join([f"Relevant status:\n{status}", f"Recent relevant commits:\n{history}",
                                      f"Working-tree excerpt:\n{delta_excerpt}", *excerpts]))


def clean_title(title):
    """The commit title as it is stored: surrounding space and a final period are removed here, because a
    refinement call costs too much to refuse over them. English is asked for in the prompt and read by the
    owner at the scope approval; no word list can check it."""
    require(isinstance(title, str), "Invalid refinement title: a title is required")
    title = title.strip().rstrip(".").rstrip()
    require(0 < len(title) <= 60 and title.isprintable(),
            "Invalid refinement title: at most 60 characters on one line")
    return title


def task_risk(task, detail):
    """The refinement's rating, or security when the owner registered the task as that. Kind security can only
    add duties: a rating of deep stays deep, so a person still approves it. Words in the description decide
    nothing: quoting a line of code that names a header is not a security task."""
    return "security" if task["kind"] == "security" and detail["risk"] != "deep" else detail["risk"]


def risk_source(task, detail):
    return ("this task was registered as kind security" if task["kind"] == "security" and detail["risk"] != "deep"
            else f"the refinement rated this task {detail['risk']}")


def planned_pipeline(cfg):
    return next((name for name, pipeline in cfg["pipelines"].items() if pipeline.get("plan", True)), None)


def planned_instead(cfg, task, detail):
    """The pipeline with a plan stage this task needs when the recommended one has none, else None.

    A recommendation of Fast for work above low risk, or for a change of existing test lines, is not an error to
    stop at: the task takes the pipeline with the plan and its reviews instead. Reads an answer that is not
    validated yet.
    """
    recommended = cfg["pipelines"].get(detail.get("pipeline")) if isinstance(detail.get("pipeline"), str) else None
    if recommended is None or recommended.get("plan", True) or detail.get("risk") not in RISKS:
        return None
    return None if task_risk(task, detail) == "low" and not detail.get("test_updates") else planned_pipeline(cfg)


def plan_reason(task, detail):
    """Why a task needs a pipeline with a plan stage."""
    return (risk_source(task, detail) if task_risk(task, detail) != "low"
            else "the specification changes existing test lines")


def unplanned_refusal(cfg, task, detail):
    """Why a pipeline without a plan stage is refused for this task, and the command that goes on."""
    planned = planned_pipeline(cfg)
    onward = (f" Leave out --pipeline, or name one with a plan stage. The saved answer is judged again without "
              f"a new model call: {cli()} refine {task['id']} --pipeline {planned}") if planned else ""
    return (f"Selected pipeline does not satisfy the task risk: {detail['pipeline']} has no plan stage and takes "
            f"low risk without changes of existing test lines only, and {plan_reason(task, detail)}.{onward}"
            if detail.get("test_updates") else
            f"Selected pipeline does not satisfy the task risk: {detail['pipeline']} has no plan stage and takes "
            f"low risk only, and {risk_source(task, detail)}.{onward}")


def validate_refinement(root, cfg, task, detail, spec):
    require(isinstance(detail, dict), "Invalid refinement metadata")
    title = clean_title(detail.get("title"))
    # Left out, as in a refinement saved by an earlier version, or empty: no existing test line changes. Nor does one
    # when the specification is not ready: what the refiner asks or found is the result then.
    updates = detail.get("test_updates", []) if detail.get("outcome") == "ready" else []
    detail = {key: value for key, value in detail.items() if key != "test_updates" or updates}
    require(set(detail) | {"test_updates"} == set(REFINEMENT["required"]), "Invalid refinement metadata")
    require(isinstance(updates, list), "Invalid refinement test_updates")
    require(detail["outcome"] in REFINEMENT["properties"]["outcome"]["enum"]
            and detail["risk"] in RISKS
            and detail["verification"] in VERIFICATIONS, "Invalid refinement outcome, risk or gate")
    # preserve: a refactoring that keeps what the code does. Its proof is the baseline's tests and inventory, with
    # characterisation tests only added; no existing test line changes, since that would change what is preserved.
    require(detail["verification"] != "preserve" or task["kind"] == "refactor",
            "Verification preserve is for refactor tasks: a change of behaviour is verified with red or green")
    require(detail["verification"] != "preserve" or not updates,
            "A refactoring that preserves behaviour changes no existing test line: verify it with red or green instead")
    risk = task_risk(task, detail)
    pipeline = detail["pipeline"]
    require(pipeline in cfg["pipelines"], "Selected pipeline does not exist")
    # Without a plan and its two independent reviews, only low-risk work is accepted. Security and deep risk
    # add the independent security review to the plan reviews and to the final review (Rules.security_review).
    # A change of existing test lines needs them too: they judge whether the new lines still check what stays.
    require(risk == "low" and not updates or cfg["pipelines"][pipeline].get("plan", True),
            unplanned_refusal(cfg, task, detail))
    for key in ("paths", "test_files", "implementation_files", "findings"):
        values = detail[key]
        require(isinstance(values, list) and len(values) <= 16 and len(set(values)) == len(values)
                and all(isinstance(v, str) and v and len(v) <= 500 for v in values), f"Invalid refinement {key}")
    # A file to read may be named by a detour through a folder (a/b/../c/X.kt): that names one file inside the
    # repository, so it is read under its plain name. Every check below sees the plain name, a path that
    # leaves the repository stays refused, and files to write are never rewritten: those must be exact.
    detail = {**detail, "paths": list(dict.fromkeys(plain_path(path) for path in detail["paths"]))}
    validate_scope(root, cfg, detail)
    for item in updates:
        if item.get("phase") == "before_red":
            marked_update(item, f"[{task['id']} regression]")
    prod = detail["implementation_files"]
    require(detail["outcome"] != "ready" or prod, "A ready specification requires concrete implementation scope")
    require(detail["outcome"] != "ready" or (risk != "security" and task["kind"] != "security")
            or task["kind"] == "docs" or detail["test_files"],
            "Security work requires independent adversarial tests")
    require(len(spec.encode()) <= 32768 and redact(spec) == spec and task["id"] in spec,
            "Invalid or oversized refined specification")
    headings = {re.sub(r"\s+\([^()]+\)$", "", line[3:].strip()).casefold()
                for line in spec.splitlines() if line.startswith("## ")}
    missing = [heading for heading in HEADINGS if heading.casefold() not in headings]
    require(not missing, f"Refined specification is missing required sections ({', '.join(missing)})")
    if (detail["outcome"] == "ready" and any(production(cfg, p) for p in prod)
            and CHANGELOG not in prod
            and len(prod) < 16 and selected(cfg, CHANGELOG) and cfg["file_rules"].writable_documentation(CHANGELOG)
            and safe_path(root, CHANGELOG).is_file()):
        # A change to shipped code has its changelog entry in the scope the owner approves, so the entry is
        # written, reviewed and approved with the code and is part of the candidate. Added here, not asked of
        # the model, so it never depends on one remembering it; only where a writer could have named it itself.
        prod = [*prod, CHANGELOG]
    return {**detail, "title": title, "risk": risk, "implementation_files": prod}


def plain_path(path):
    """A repository path without . and .. segments, when it has any and still names a place inside."""
    parts = path.split("/")
    if "\\" in path or path.startswith("/") or not ({".", ".."} & set(parts)):
        return path
    plain = posixpath.normpath(path)
    return path if plain == "." or plain.startswith("../") or plain == ".." else plain


def allows_multiple_test_folders(quality):
    return not quality.get("modules") and selector_kind(quality.get("red", {})).is_path


def production(cfg, path):
    return cfg["file_rules"].category(path) == "production" or openapi.writable(cfg, path)


def validate_scope(root, cfg, detail):
    """The files a refinement reads and may change, checked against today's workspace, paths and
    classification. Used for a new refinement and again before a saved one is reused for a new baseline."""
    for path in detail["paths"]:
        require(selected(cfg, path) and safe_path(root, path).is_file(), f"Invalid context input: {path}")
    tests = detail["test_files"]
    prod = detail["implementation_files"]
    modules = set(cfg["quality"].get("modules", []))  # the top folders tests may be in, if the project lists any
    for path in detail["paths"] + tests + prod:
        require(not build_output(path, cfg["quality"]["build_directories"]),
                f"Path is inside a folder listed in build_directories: {path}")
    for path in tests + prod:
        relative_path(path)
        require(selected(cfg, path), f"Writer path is outside allowed project inputs: {path}")
        safe_path(root, path)
    updated = [item.get("path") for item in detail.get("test_updates") or [] if isinstance(item, dict)]
    derived_refusal(cfg, [*tests, *prod, *updated])
    files = cfg["file_rules"]
    # An absent path already excluded by writer rules cannot become a contract edit.
    # Existing reference inputs still get their specific diagnostic before ordinary scope checks.
    possible_writes = {path for path in tests if files.writable_test(path)}
    possible_writes.update(path for path in prod if files.writable_production(path)
                           or files.writable_documentation(path) or openapi.writable(cfg, path))
    if any(Path(path).suffix.lower() in openapi.FORMATS
           and (path in possible_writes or safe_path(root, path).is_file()) for path in tests + prod):
        names = set(enumerate_source(root, cfg)[0])
        contracts = openapi.roots(cfg, names)
        linked = openapi.inputs(root, cfg, names, contracts)
        require({openapi.path_key(path) for path in linked}.isdisjoint(map(openapi.path_key, tests + prod)),
                "OpenAPI reference inputs are closed to writers")
    else:
        names = set()
    for path in tests:
        openapi.allow_edit(cfg, path, tests=True)
        require(files.writable_test(path),
                f"Test and production scope must be separate: {path} is not a source file in a test directory")
    for path in prod:
        openapi.allow_edit(cfg, path)
        if openapi.writable(cfg, path):
            require(path in names and safe_path(root, path).is_file(),
                    f"OpenAPI edits require an existing contract in the source snapshot: {path}")
            continue
        require(files.writable_production(path) or files.writable_documentation(path),
                f"Test and production scope must be separate: {path} is neither a source file in a production "
                "directory nor writable documentation")
    require(not (set(tests) & set(prod)), "Test and production scope must be separate")
    # Only a check with reports counts tests. Where none has, tests a task wrote would never be seen to run.
    checks = cfg["quality"].get("checks") or []
    require(detail["verification"] != "preserve" or any(check.get("reports") for check in checks),
            "Verification preserve requires a GREEN check with reports for the baseline test inventory")
    require(not tests or not checks or any("reports" in check for check in checks),
            "Test files need a check that reports tests: no check in [[quality.checks]] has reports")
    require(not modules or all(p.split("/", 1)[0] in modules for p in tests),
            "Test files must belong to a configured module")
    kind = cfg["quality"].get("red", {}).get("selector_kind", "legacy")
    try:
        validate_test_updates(root, tests, detail.get("test_updates") or [])
        for item in detail.get("test_updates") or []:
            if isinstance(item, dict) and item.get("phase") == "before_red":
                require(detail["verification"] == "red"
                        and isinstance(detail.get("red_suite"), str)
                        and selector_file(detail["red_suite"], item["path"], kind),
                        f"{item['path']}: phase before_red is only allowed for the RED test file on verification red")
    except Blocked as error:
        raise RefusedTestUpdate(str(error)) from None
    suite = detail.get("red_suite")
    red = detail["verification"] == "red"
    if red or (detail["verification"] == "preserve" and suite is not None):
        label = "RED" if red else "A characterisation suite"
        valid = valid_selector(suite, tests, kind)
        if allows_multiple_test_folders(cfg["quality"]):
            require(valid, f"{label} requires the path of one approved test file")
        else:
            require(valid and len({path.split("/")[0] for path in tests}) == 1,
                    f"{label} requires a named test suite, and test files in one configured module or top folder")
        # The selector still has to identify exactly one approved file.
        held = red_file(tests, suite, kind)
        declared = declared_suite(root, held)
        label = "RED" if red else "Characterisation"
        require(not SELECTOR_KINDS[kind].declared_name or declared is None or suite == declared,
                f"{label} suite must be the full name of the test suite: {declared}")


class RefusedTestUpdate(Blocked):
    """A proposed change of existing test lines that no person is asked to approve."""


def marker_in_message(line, marker):
    """True when the marker sits inside a quoted string literal before any comment, where an assertion message can
    carry it to the test report. Supports both double- and single-quoted literals with backslash escapes."""
    index, length = 0, len(line)
    while index < length:
        character = line[index]
        if character == "#":
            break
        if character == "/" and index + 1 < length and line[index + 1] == "/":
            break
        if character in ('"', "'"):
            quote = character
            start = index + 1
            index = start
            parts = []
            while index < length:
                current = line[index]
                if current == "\\" and index + 1 < length:
                    parts.append(line[index + 1])
                    index += 2
                    continue
                if current == quote:
                    if marker in "".join(parts):
                        return True
                    index += 1
                    break
                parts.append(current)
                index += 1
            else:
                break
            continue
        index += 1
    return False


def marked_update(item, marker):
    marked = [line for line in item["after"].splitlines() if marker in line]
    valid = bool(marked) and all(marker_in_message(line, marker) for line in marked)
    if item.get("phase") == "before_red" and not valid:
        raise RefusedTestUpdate(f"{item['path']}: phase before_red requires {marker} in a failure message string literal")
    return valid


def validate_test_updates(root, tests, updates):
    """The changes of existing test lines a person may approve: exact old lines and exact new lines.

    Checked so that what the person reads is what the engine writes. Nothing here judges whether the new lines
    are as strict as the old ones: the person and the reviewers do."""
    require(len(updates) <= MAX_TEST_UPDATES, f"At most {MAX_TEST_UPDATES} changes of existing test lines in one task")
    files, plain = {}, lambda text: all((c.isprintable() or c == "\t") and not INVISIBLE.match(c) for c in text)
    for item in updates:
        require(isinstance(item, dict) and {"path", "before", "after", "reason"} <= set(item)
                <= {"path", "before", "after", "reason", "phase"}
                and all(isinstance(value, str) for value in item.values()), "Invalid change of existing test lines")
        if "phase" in item:
            require(item["phase"] in PHASES,
                    "The phase of a change of existing test lines is " + " or ".join(PHASES))
        path, before, after, reason = (item[key] for key in ("path", "before", "after", "reason"))
        require(path in tests and safe_path(root, path).is_file(),
                "A change of existing test lines names a file that is not an existing, approved test file")
        for text in (before.removesuffix("\n"), after.removesuffix("\n")):
            lines = text.split("\n")
            require(0 < len(text) <= MAX_TEST_UPDATE_CHARS and len(lines) <= MAX_TEST_UPDATE_LINES,
                    f"{path}: the old and the new test lines are 1 to {MAX_TEST_UPDATE_LINES} lines and at most "
                    f"{MAX_TEST_UPDATE_CHARS} characters each")
            require(text.strip() and not any(line != line.rstrip() for line in lines),
                    f"{path}: the old and the new test lines are not blank and have no trailing space. "
                    "A test is not removed on this route")
            # Anything else can hide, reorder or stand in for what the person reads.
            require(all(plain(line) for line in lines), f"{path}: the old and the new test lines must be plain text")
            require(redact(text) == text, f"{path}: credential-shaped text in a change of existing test lines")
        require(before.strip("\n") != after.strip("\n"), f"{path}: the new test lines are the same as the old ones")
        # GREEN starts with git diff --check, and no writer can repair these lines.
        old, new = before.removesuffix("\n").split("\n"), after.removesuffix("\n").split("\n")
        # Lines that open or close both texts stay as they are, whatever they hold: git reports new lines only.
        head = next((at for at, (one, other) in enumerate(zip(old, new)) if one != other), min(len(old), len(new)))
        tail = next((at for at, (one, other) in enumerate(zip(old[head:][::-1], new[head:][::-1])) if one != other),
                    min(len(old), len(new)) - head)
        require(not any(re.match(r"[ \t]* \t|[<=>|]{7}(\s|$)", line) for line in new[head:len(new) - tail]),
                f"{path}: git diff --check refuses a space before a tab in the indent and a conflict marker")
        require(0 < len(reason.strip()) <= 300 and plain(reason) and "\t" not in reason and redact(reason) == reason,
                f"{path}: a change of existing test lines needs a reason on one line of at most 300 characters")
        files.setdefault(path, []).append(item)
    for path, items in files.items():
        try:
            text = safe_path(root, path).read_bytes().decode()
        except UnicodeDecodeError:
            raise Blocked(f"{path}: existing test lines are only changed in a UTF-8 file") from None
        changed = with_test_updates(path, text, items)
        blank = [len(each) - len(each.rstrip("\n")) for each in (text, changed)]
        require(blank[1] <= max(blank[0], 1),
                f"{path}: git diff --check refuses a new blank line at the end of the file")


def with_test_updates(path, text, updates):
    """The text of a test file with its approved changes made. Whole lines are compared, never parts of one.

    Raises Blocked unless the old lines of each change are there exactly once and no two changes overlap."""
    require("\r" not in text, f"{path}: existing test lines are only changed in a file with plain line breaks")
    lines, spans = text.split("\n"), []
    for item in updates:
        old, new = (item[key].removesuffix("\n").split("\n") for key in ("before", "after"))
        found = [index for index in range(len(lines) - len(old) + 1) if lines[index:index + len(old)] == old]
        require(len(found) == 1, f"{path}: the old test lines of an approved change must be in the file exactly once, "
                                 f"as whole lines next to each other. They are there {len(found)} times, starting with: "
                                 f"{next(line for line in old if line.strip()).strip()[:120]}")
        spans.append((found[0], found[0] + len(old), new))
    spans.sort(key=lambda span: span[0])
    require(all(a[1] <= b[0] for a, b in zip(spans, spans[1:])), f"{path}: approved changes of test lines overlap")
    for start, end, new in reversed(spans):
        lines[start:end] = new
    return "\n".join(lines)


def only_adds_lines(before, after):
    """Whether every line of before is in after, in the same order."""
    rest = iter(after.split("\n"))
    return all(line in rest for line in before.split("\n"))


def added_lines(before, after):
    """The lines of after that are not lines of before, when after only adds lines."""
    old, added = before.split("\n"), []
    for line in after.split("\n"):
        if old and line == old[0]:
            del old[0]
        else:
            added.append(line)
    return added


def declared_suite(root, path):
    """The suite name of an existing test file that declares a package (Kotlin, Java and the like), else None."""
    file = safe_path(root, path)
    if not file.is_file():
        return None
    return declared_suite_name(file.stem, file.read_text())


def declared_suite_name(stem, text):
    """Use the same declaration rule for checked-in files and in-memory candidate edits."""
    match = re.search(r"^[ \t]*package[ \t]+([A-Za-z_][A-Za-z0-9_.]*)", text, re.M)
    return f"{match.group(1)}.{stem}" if match else None


PLAN_PATH = re.compile(r"(?<![\w./-])((?:[\w.-]+/)+[\w.-]+\.[A-Za-z0-9]+)")
# Just before the path: "create", "new file", "add a new". Just after it: "(new" as in "path (new): ...".
PLAN_CREATES_BEFORE = re.compile(r"\b(creat\w*|new\s+files?|add\w*\s+(an?\s+|the\s+)?new(\s+files?)?)\W*$",
                                 re.IGNORECASE)
PLAN_CREATES_AFTER = re.compile(r"\W{0,2}\(\s*new\b", re.IGNORECASE)
PLAN_NEGATED = re.compile(r"(\b(not|no|never|nor|without|nothing)\b|n't)\W+(\w+\W+){0,2}$", re.IGNORECASE)
# An edit verb just before the path (optionally "the" or "file"), or "(modified" just after it.
PLAN_MODIFIES_BEFORE = re.compile(r"\b(edit|modif|updat|chang|patch|rewrit|replac|amend)\w*(\s+(the|files?))*\W*$",
                                  re.IGNORECASE)
PLAN_MODIFIES_AFTER = re.compile(r"\W{0,2}\(\s*(modif|chang|updat|edit)\w*\b", re.IGNORECASE)
# A change or removal verb directly followed by what it acts on: "replace the assertion", "delete the old assertion".
# The leading \b keeps "unchanged" from matching.
PLAN_TEST_LINES_CHANGED = re.compile(
    r"\b(?:replac|remov|delet|drop|chang|edit|modif|updat|rewrit|alter|swap|overwrit)\w*\s+"
    r"(?:(?:the|a|an|that|this|each|every|any|all|its|existing|current|old|fixed|those|these)\s+)*"
    r"(?:\w+\s+)?(?:assert\w*|expectations?|test\s+lines?)\b",
    re.IGNORECASE)
PLAN_TEST_LINES_AVOIDED = re.compile(r"\b(instead\s+of|rather\s+than|avoid\w*)\W+(\w+\W+){0,2}$", re.IGNORECASE)


def unapproved_new_files(root, plan, approved):
    """Files a plan says it creates that the approved scope does not hold, in the order the plan names them.

    A local check with no model, made before the plan is reviewed: a plan that needs a file outside the scope
    cannot be implemented, and without the check that shows only when the edit is refused, many calls later.
    It is deliberately narrow, so that a plan is never stopped for a file it only reads or mentions. A path
    counts when all of this holds: it is written out with its folders (no `...` and no `..`), it does not exist
    in the repository, it is not among the approved files, and the plan marks it as created right where it names
    it: "create" or "new file" just before the path, without a negation before that, or "(new" just after it.
    A plan that changes an existing file outside the scope is caught by unapproved_modified_files; the edit
    contract still refuses any edit outside the scope.
    """
    found = []
    for line in plan.splitlines():
        for match in PLAN_PATH.finditer(line):
            path = match.group(1)
            if any(not part.strip(".") for part in path.split("/")) or path in approved or path in found:
                continue
            before = line[max(0, match.start() - 40):match.start()].rstrip("`'\" ")
            verb = PLAN_CREATES_BEFORE.search(before)
            created = (verb and not PLAN_NEGATED.search(before[:verb.start()])) \
                or PLAN_CREATES_AFTER.match(line, match.end())
            if created and not (root / path).exists():
                found.append(path)
    return found


def unapproved_modified_files(root, plan, approved):
    """Existing files a plan says it modifies that the approved scope does not hold, in the order named.

    Same narrow approach as unapproved_new_files: a fully written path, an edit verb just before it or
    "(modified" just after it, no negation before the verb, not approved, and the file exists. Paths that are
    only read, mentioned, negated, abbreviated, generated or URLs do not count.
    """
    found = []
    for line in plan.splitlines():
        for match in PLAN_PATH.finditer(line):
            path = match.group(1)
            if any(not part.strip(".") for part in path.split("/")) or path in approved or path in found:
                continue
            before = line[max(0, match.start() - 40):match.start()].rstrip("`'\" ")
            verb = PLAN_MODIFIES_BEFORE.search(before)
            modified = (verb and not PLAN_NEGATED.search(before[:verb.start()])) \
                or PLAN_MODIFIES_AFTER.match(line, match.end())
            if modified and (root / path).is_file():
                found.append(path)
    return found


def changed_existing_test_lines(root, plan, tests):
    """Existing approved test files whose lines a plan replaces or removes, in the order named, without duplicates.

    A local check with no model, made before the plan is reviewed: the test writer only adds lines to existing
    test files, so a plan that needs an existing assertion replaced or removed cannot be carried out. It is
    deliberately narrow and works per clause (split at ";" and ". "): a change verb directly followed by an
    assertion or expectation, without a negation or "instead of" before it, and a test file named in the same
    clause. Adding tests, reading, following a pattern and "unchanged" do not count, and neither does a new file.
    """
    found = []
    for line in plan.splitlines():
        for clause in re.split(r";|\.\s", line):
            for verb in PLAN_TEST_LINES_CHANGED.finditer(clause):
                before = clause[max(0, verb.start() - 40):verb.start()]
                if PLAN_NEGATED.search(before) or PLAN_TEST_LINES_AVOIDED.search(before):
                    continue
                for match in PLAN_PATH.finditer(clause):
                    path = match.group(1)
                    if path in tests and path not in found and (root / path).is_file():
                        found.append(path)
    return found


PLAN_CHANGES = ("create", "modify", "add_tests", "change_tests")
MAX_PLAN_FILES = 32
PLAN_FILES = {
    "type": "array", "maxItems": MAX_PLAN_FILES,
    "items": {"type": "object", "additionalProperties": False, "required": ["path", "change"],
              "properties": {"path": {"type": "string"},
                             "change": {"type": "string", "enum": list(PLAN_CHANGES)}}}}


def validate_plan_files(value):
    """The files a plan declares it writes, as a list of {path, change}. None means the field was missing.

    An empty list is valid here and is a conflict when the plan is checked. Anything malformed is refused.
    A path must be printable in full: it is shown in messages and given to the plan reviewers.
    """
    if value is None:
        return None
    require(isinstance(value, list) and len(value) <= MAX_PLAN_FILES,
            f"plan_files must be a list of at most {MAX_PLAN_FILES} entries")
    files, seen = [], set()
    for entry in value:
        require(isinstance(entry, dict) and set(entry) == {"path", "change"},
                "Each plan_files entry has exactly the keys path and change")
        path, change = entry["path"], entry["change"]
        require(isinstance(change, str) and change in PLAN_CHANGES, "Unknown change in plan_files")
        relative_path(path)
        require(path != ".", "A plan_files path is not a plain repository path")
        require(path.isprintable() and redact(path) == path, "A plan_files path is not a plain repository path")
        require(path not in seen, "Duplicate path in plan_files")
        seen.add(path)
        files.append({"path": path, "change": change})
    return files


def plan_file_conflicts(root, plan_files, tests, implementation, updated=()):
    """What a plan's declaration cannot carry out: (outside, test_lines, empty), paths in declaration order.

    outside: declared files that are not among the approved test and implementation files, whatever their change.
    test_lines: approved test files that exist and are declared with anything but add_tests. A file in updated has
    approved changes of its lines and may be declared with change_tests too.
    empty: the declaration lists no file at all.
    """
    approved = {*tests, *implementation}
    outside = [entry["path"] for entry in plan_files if entry["path"] not in approved]
    test_lines = [entry["path"] for entry in plan_files
                  if entry["path"] in tests and entry["change"] != "add_tests" and (root / entry["path"]).is_file()
                  and not (entry["change"] == "change_tests" and entry["path"] in updated)]
    return outside, test_lines, not plan_files


def derived_refusal(cfg, paths):
    """No writer writes a file a project command writes: a scope, a plan or a test update that names one is refused,
    with the name of the derived entry. The paths are a model's text: shown cut and plain."""
    from .core import derived_owner
    for path in paths:
        owner = derived_owner(cfg, path)
        shown = "".join(c if c.isprintable() else "?" for c in str(path)[:200])
        require(owner is None, f"{shown} is written by derived {owner}: no writer may write it. "
                               "Name the files it follows from instead")


def _shown_path(path):
    return "".join(c if c.isprintable() else "?" for c in path[:200])


def validate_edit_changes(root, edits, changes, allowed):
    require(isinstance(changes, list) and len(changes) <= MAX_EDIT_HUNKS, "Too many edit hunks")
    require(allowed or not changes, "This stage changes no files, and the model returned edits. Nothing was applied")
    for change in changes:
        if isinstance(change, dict) and "op" in change:
            require(change.get("op") == "move_block" and set(change) == MOVE_KEYS,
                    "Use op='move_block' with source_path, start, end, source_after, path, before and after")
            require(all(isinstance(value, str) and "\0" not in value for value in change.values()),
                    "Invalid or out-of-scope edit hunk")
            source_path, start, end, source_after, path, before, after = (
                change[key] for key in ("source_path", "start", "end", "source_after", "path", "before", "after"))
            require(source_path in allowed, "Invalid or out-of-scope edit hunk: "
                    f"{_shown_path(source_path)} is not a file approved for this stage")
            require(path in allowed, "Invalid or out-of-scope edit hunk: "
                    f"{_shown_path(path)} is not a file approved for this stage")
            require(source_path != path, "move_block requires distinct source_path and path")
            safe_path(root, source_path)
            safe_path(root, path)
            for label, text in (("source_after", source_after), ("after", after)):
                for index, line in enumerate(text.splitlines(), start=1):
                    require(redact(line) == line, f"Credential-shaped patch data: {path} ({label}, line {index})")
            require(bool(start) and bool(end), "move_block requires non-empty start and end anchors")
            require(after.count(MOVED_BLOCK) == 1,
                    f"move_block destination after must contain {MOVED_BLOCK} once")
            new_file = not before and path not in edits and not safe_path(root, path).exists()
            limit = MAX_NEW_FILE_CHARS if new_file else MAX_EDIT_CHARS
            size = len(start) + len(end) + len(source_after) + len(before) + len(after)
            require(size <= limit, f"Patch for {path} has {size} characters (limit {limit})")
            continue
        require(isinstance(change, dict) and set(change) == {"path", "before", "after"},
                "Use exactly path, before and after for edits")
        path, before, after = (change[key] for key in ("path", "before", "after"))
        require(isinstance(path, str) and isinstance(before, str) and isinstance(after, str)
                and "\0" not in before + after, "Invalid or out-of-scope edit hunk")
        # Named, so the owner sees which file the scope lacks. The path is a model's text: shown cut and plain.
        require(path in allowed, "Invalid or out-of-scope edit hunk: "
                f"{_shown_path(path)} is not a file approved for this stage")
        new_file = not before and path not in edits and not safe_path(root, path).exists()
        limit = MAX_NEW_FILE_CHARS if new_file else MAX_EDIT_CHARS
        size = len(before) + len(after)
        require(size <= limit, f"Patch for {path} has {size} characters (limit {limit})")


def apply_edit_contract(root, edits, changes, allowed, *, cfg=None):
    validate_edit_changes(root, edits, changes, allowed)
    loaded = {}

    def old_of(name):
        if name not in loaded:
            path = safe_path(root, name)
            # Text mode translates CRLF, including the original bytes selected by move_block.
            if name in edits:
                loaded[name] = edits[name]
            elif path.is_file():
                raw = openapi.read(root, name) if cfg is not None and openapi.writable(cfg, name) else path.read_bytes()
                try:
                    loaded[name] = raw.decode()
                except UnicodeError:
                    if cfg is not None and openapi.writable(cfg, name):
                        raise Blocked(f"OpenAPI input is not UTF-8: {name}") from None
                    raise
            else:
                loaded[name] = None
        return loaded[name]

    grouped, resolved = {}, {}
    for change in changes:
        if change.get("op") == "move_block":
            source_path, start, end, source_after, path, before, after = (
                change[key] for key in ("source_path", "start", "end", "source_after", "path", "before", "after"))
            require(cfg is None or not any(openapi.authority(cfg, name) for name in (source_path, path)),
                    "OpenAPI contracts require small exact anchors in one file")
            src_old = old_of(source_path)
            require(src_old is not None, f"Move source file does not exist: {source_path}")
            require(src_old.count(start) == 1, f"Expected one exact start anchor in {source_path}")
            require(src_old.count(end) == 1, f"Expected one exact end anchor in {source_path}")
            start_idx = src_old.index(start)
            end_pos = src_old.index(end)
            end_idx = end_pos + len(end)
            require(start_idx < end_idx and (start == end or start_idx + len(start) <= end_pos),
                    f"Invalid move_block anchor order in {source_path}")
            moved = src_old[start_idx:end_idx]
            prefix_len = after.index(MOVED_BLOCK)
            expanded_after = after.replace(MOVED_BLOCK, moved, 1)
            require(expanded_after[prefix_len:prefix_len + len(moved)].encode() == moved.encode(),
                    "Moved block was not transferred byte-identically")
            resolved.setdefault(source_path, []).append((start_idx, end_idx, source_after))
            grouped.setdefault(path, []).append((before, expanded_after))
            continue
        path, before, after = (change[key] for key in ("path", "before", "after"))
        if cfg is not None and openapi.authority(cfg, path):
            openapi.allow_edit(cfg, path)
            require(before and len(before.encode()) + len(after.encode()) <= openapi.MAX_ANCHOR,
                    f"OpenAPI edits require a small nonempty exact anchor in {path}")
        if before == after:
            continue  # Valid and without effect: nothing to apply, and nothing worth a new model call.
        grouped.setdefault(path, []).append((before, after))
    files = []
    for name in list(dict.fromkeys([*resolved, *grouped])):
        hunks = grouped.get(name, [])
        spans = list(resolved.get(name, []))
        old = old_of(name)
        contract = cfg is not None and openapi.writable(cfg, name)
        if contract:
            require(old is not None and safe_path(root, name).is_file(),
                    f"OpenAPI edits require an existing contract: {name}")
        if old is None:
            require(not spans and len(hunks) == 1 and hunks[0][0] == "", f"New file requires one insertion: {name}")
            files.append({"path": name, "content": hunks[0][1]})
            continue
        for before, after in hunks:
            require(before and old.count(before) == 1, f"Expected one exact anchor in {name}")
            index = old.index(before)
            if contract:
                require(old.find(before, index + 1) < 0, f"Expected one exact anchor in {name}")
            spans.append((index, index + len(before), after))
        spans.sort()
        require(all(a[1] <= b[0] for a, b in zip(spans, spans[1:])), f"Overlapping edit hunks in {name}")
        if contract:
            boundaries = zip([0, *(end for _, end, _ in spans)], [*(start for start, _, _ in spans), len(old)])
            require(any(old[start:end].strip() for start, end in boundaries),
                    f"OpenAPI edits must preserve content outside the anchors in {name}")
        result = old
        for start, end, after in reversed(spans):
            result = result[:start] + after + result[end:]
        if contract:
            offset = 0
            for start, end, after in spans:
                new_start = start + offset
                new_end = new_start + len(after)
                offset += len(after) - (end - start)
                line_start = result.rfind("\n", 0, new_start) + 1
                line_end = new_end if result[new_end - 1:new_end] == "\n" and after else result.find("\n", new_end)
                snippet = result[line_start:] if line_end < 0 else result[line_start:line_end]
                require(all(redact(line) == line for line in snippet.splitlines()),
                        f"Credential-shaped added line in {name}")
        files.append({"path": name, "content": result})
    return files
