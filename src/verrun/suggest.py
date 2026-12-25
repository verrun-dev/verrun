"""verrun suggest: one model call that proposes small tasks, and only those the controller could check are shown.

It comes before `verrun new`: it finds a task, and `new` starts it. The model reads a read-only copy of the
workspace and answers once. Every suggestion must point at a file with a quote that is there exactly once, or at
a commit that exists; what cannot be found is dropped and counted. Nothing in the repository is changed, no task
is registered, read for writing or started: the search writes its own record and logs under the local directory.
"""
import json
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import tempfile
import time

from . import openapi, progress, prompts, ui, use_case, use_case_editor, views
from .cli import cli
from .core import (Blocked, VerrunError, enumerate_source, git_read, identity, now, profile, relative_path, require,
                   safe_path, selected, sha, snapshot, tree_signature, write_json)
from .display import effort_text
from .intake import KINDS, RISKS, title_key
from .metrics import engine_identity
from .provider_adapters.local import matches, unique
from .providers import NAMES, ProcessFailure, effort_of, redact
from .rules import validate_findings
from .suggest_menu import ACCEPTED, SHOWN, menu
from .test_selectors import suggest_selector
from .workflow import AGENTS_LIMIT, answer, printable, read_agents, recorded_call, redact_saved, require_quota

FOLDER = "suggest"  # in the local directory: its result.json files are where the quota of every call is read
ROLE = "refiner"  # the role that turns a request into a specification also looks for requests: same model, same effort
COMMITS, FIX_COMMITS = 30, 200  # recent commits in the prompt, and how far back fixes are looked for
TEXT = {"type": "string"}
EVIDENCE = {"type": "object", "additionalProperties": False, "required": ["file", "quote", "commit"],
            "properties": {"file": TEXT, "quote": TEXT, "commit": TEXT}}
ANALYSIS_GUIDANCE = (
    "For analysis, return null unless this is a ready, low-risk bug fix or improvement with a fully specified "
    "request, complete file scope and a regression test that can fail on an assertion before the fix. Inspect "
    "callers and existing tests. The change must fit in one production file and one test file, with at most one "
    "documentation file. The test work must only add tests without replacing or removing existing lines. "
    "Defer if scope, risk, design, or the "
    "test selector is uncertain. Work involving authentication, authorization, credentials, secrets, redaction, "
    "access control or encryption needs a separate refinement. For eligible work give the assessed risk, "
    "recommended configured pipeline and the exact RED test selector."
)
ANALYSIS = {
    "description": ANALYSIS_GUIDANCE,
    "anyOf": [{"type": "null"}, {
        "type": "object", "additionalProperties": False, "required": ["risk", "pipeline", "red_suite"],
        "properties": {"risk": {"type": "string", "enum": list(RISKS)}, "pipeline": TEXT, "red_suite": TEXT},
    }],
}
SUGGESTION = {
    "type": "object", "additionalProperties": False,
    "required": ["kind", "title", "evidence", "benefit", "verification", "first", "stop", "files", "request",
                 "analysis"],
    "properties": {"kind": {"type": "string", "enum": sorted(KINDS)}, "title": TEXT,
                   "evidence": {"type": "array", "items": EVIDENCE}, "benefit": TEXT, "verification": TEXT,
                   "first": TEXT, "stop": TEXT, "files": {"type": "array", "items": TEXT}, "request": TEXT, "analysis": ANALYSIS},
}
SAFE_STEP = {"first": "Do first", "stop": "Stop if"}  # shown when the model has something to say; older records lack both
SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["report", "suggestions"],
    "properties": {"report": TEXT, "suggestions": {"type": "array", "items": SUGGESTION}},
}
COMMIT = re.compile(r"[0-9a-f]{7,40}")


def saved_calls(local):
    """The calls verrun suggest made, read from the result.json files in its folder: how many, how many failed,
    and the files that could not be read. A link is skipped, and a missing folder gives no calls."""
    found = {"calls": 0, "failed": 0, "unreadable": []}
    home = Path(local) / FOLDER
    if home.is_symlink() or not home.is_dir():
        return found
    for folder in sorted(home.iterdir()):
        path = folder / "result.json"
        if folder.is_symlink() or not folder.is_dir() or path.is_symlink() or not path.is_file():
            continue
        try:
            record = json.loads(path.read_text())
            if not isinstance(record, dict):
                raise ValueError("the file is not a JSON object")
        except (OSError, ValueError, RecursionError):
            found["unreadable"].append(str(path))
            continue
        found["calls"] += 1
        found["failed"] += "failure" in record
    return found


class Dropped(Exception):
    """Why one suggestion is not shown."""


def arguments(root, cfg, kind, path):
    """The type and the folder a search is limited to, checked before anything is called. Returns the folder as
    a repository path without a final slash, or None, and the names of the source files of the workspace."""
    require(kind is None or kind in KINDS, f"Unknown type {kind!r}: use one of " + ", ".join(sorted(KINDS)))
    names, _ = enumerate_source(root, cfg)
    if path is None:
        return None, names
    folder = path.rstrip("/")
    try:
        relative_path(folder)
        found = safe_path(root, folder).is_dir()
    except VerrunError:
        found = False
    require(found and folder not in {"", "."}, f"--path {path!r} is not a folder of this repository")
    require(any(name.startswith(folder + "/") for name in names),
            f"--path {path}: no source file of the workspace is in that folder")
    return folder, names


PLAIN_NAMES = ("-c", "core.quotePath=false")  # file names as they are, not quoted and escaped


def git_text(root, *args):
    return git_read(root, *args).decode("utf-8", errors="replace")


def history(root, folder):
    """The recent commits and the files that fixes have touched, as text for the prompt. The copy has no .git."""
    limit = ["--", folder] if folder else []
    recent = git_text(root, "log", f"-n{COMMITS}", "--format=%h %s", *limit).strip()
    touched = {}
    listed = git_text(root, *PLAIN_NAMES, "log", f"-n{FIX_COMMITS}", "--format=%x00%s%x01", "--name-only", *limit)
    for block in listed.split("\0")[1:]:
        subject, _, files = block.partition("\1")  # a commit can have no message, and no files
        if re.match(r"fix\b", subject, re.I):
            for name in filter(str.strip, files.splitlines()):
                touched[name] = touched.get(name, 0) + 1
    fixed = sorted(touched.items(), key=lambda item: (-item[1], item[0]))[:15]
    where = f" under {folder}" if folder else ""
    return redact("\n".join([f"The last commits{where}, newest first:", recent or "(none)", "",
                             f"Files{where} that commits starting with fix have touched, with how many:",
                             *([f"{count} {name}" for name, count in fixed] or ["(none)"])]))


def known_tasks(root, cfg, local):
    return views.task_list(root, cfg, local)


def prompt_for(root, cfg, local, kind, folder):
    agents = read_agents(root)
    guidance = []
    if agents:
        text = agents["text"] + ("\n\n" + prompts.fill("project-guidance-cut", limit=AGENTS_LIMIT) if agents["cut"] else "")
        guidance = [prompts.fill("project-guidance", text=text)]
    known = "\n".join(f"- {item['id']} ({item['status']}): {item['title']}" for item in known_tasks(root, cfg, local))
    scope = (f"Limit every suggestion to the folder {folder}/: the files it is expected to touch are in that folder, "
             "and its evidence includes a file in that folder or a commit that touched it. You still see the whole "
             "workspace, so that the project's shared conventions and the neighbouring modules are known to you."
             if folder else "A suggestion may concern any part of the workspace.")
    return "\n\n".join([prompts.fill("rules"), *guidance, prompts.fill(
        "suggest/suggest", scope=scope, limit=ACCEPTED, kinds=", ".join(sorted(KINDS)),
        kind_rule=f", every one of kind {kind}" if kind else "", known=redact(known) or "(none)",
        history=history(root, folder))])


def clean(text, what):
    """A text of the model as it may be shown: held to the form a reviewer's finding is held to."""
    try:
        return validate_findings([{"text": text, "severity": "note"}])[0]["text"]
    except VerrunError as error:
        raise Dropped(f"its {what} is not plain text the controller can show ({error})") from None


def evidence(root, cfg, names, item, folder):
    """One checked item: what is shown for it, whether it is code or history, and whether it lies in the folder."""
    file, quote, commit = (item.get(key) if isinstance(item, dict) else None for key in ("file", "quote", "commit"))
    require_dropped(all(isinstance(value, str) for value in (file, quote, commit)), "an evidence item is not text")
    require_dropped(bool(file) != bool(commit), "an evidence item is neither a file with a quote nor a commit")
    if commit:
        require_dropped(COMMIT.fullmatch(commit) and subprocess.run(
            ["git", "cat-file", "-e", f"{commit}^{{commit}}"], cwd=root, capture_output=True).returncode == 0,
            f"the commit {named(commit, 40)} does not exist")
        subject = git_text(root, "log", "-1", "--format=%h %s", commit, "--").strip()
        touched = git_text(root, *PLAIN_NAMES, "show", "--name-only", "--format=", commit, "--").splitlines()
        return {"shown": "commit " + clean(subject, "commit subject"), "code": True,
                "inside": bool(folder) and any(name.startswith(folder + "/") for name in touched)}
    require_dropped(file in names and selected(cfg, file), f"the file {named(file, 200)} is not in the workspace")
    try:
        path = safe_path(root, file)
        require_dropped(path.stat().st_size <= EVIDENCE_FILE, f"the file {file!r} is too large to search for a quote")
        text = path.read_bytes().decode("utf-8")  # as it is on disk: no line ending is translated
    except (VerrunError, OSError, UnicodeDecodeError):
        raise Dropped(f"the file {file!r} could not be read") from None
    at = text.find(quote) if quote.strip() else -1
    require_dropped(at >= 0 and text.find(quote, at + 1) < 0, f"the quote from {file!r} is not in that file exactly once")
    parts = quote.split("\n")
    blank = next(number for number, part in enumerate(parts) if part.strip())  # lines of the quote before its text
    line = text[:at].count("\n") + 1 + blank
    rules = cfg["file_rules"]  # code by its extension, or any file of a production or test folder, such as a build file
    # Redacted before it is cut: a credential that the cut would halve is not shown as its first half.
    return {"shown": f"{file}:{line} · " + clean(redact_saved(parts[blank].strip())[:160], "quote"),
            "code": rules.is_source(file) or rules.category(file) in {"production", "test"},
            "inside": bool(folder) and file.startswith(folder + "/")}


REQUEST_ACCEPTED = 8000  # characters of a request text; register itself takes more
EVIDENCE_FILE = 2 * 1024 * 1024  # bytes of a file that is searched for a quote
FILES_ACCEPTED = 20  # files one suggestion may expect to change
# The line the engine adds, with no model call, to a suggestion whose files are all test files.
TEST_ONLY_LINE = ("This change only adds tests: a new test that passes at once confirms the behaviour, "
                  "and no production change is needed.")
# What a model's answer can make the checks raise besides Dropped. It ends one suggestion, never the command.
UNREADABLE = (TypeError, ValueError, KeyError, AttributeError, OSError, subprocess.SubprocessError, VerrunError)


def named(text, limit):
    """What a reason quotes of the model's text: redacted before it is cut, so no part of a credential is left."""
    return repr(redact_saved(str(text))[:limit])


def reason_text(text):
    """A reason as it is shown and saved. It can quote what the model wrote: on one line, with no character a
    terminal acts on, and with no credential."""
    return redact_saved(printable(" ".join(str(text).split())))[:400]


def clean_request(text):
    """The text for verrun new with its lines kept: each line held to what clean holds a text to, after a
    credential that runs over several lines is redacted in the whole."""
    require_dropped(len(text) <= REQUEST_ACCEPTED, f"its request is over {REQUEST_ACCEPTED} characters")
    lines = []
    for line in redact_saved(text).strip().splitlines():
        if line.strip():
            lines.append(clean(line, "request"))
        elif lines and lines[-1]:
            lines.append("")
    return "\n".join(lines)


def redacted(value):
    """The answer as it is saved: every text in it redacted, its form kept."""
    if isinstance(value, str):
        return redact_saved(value)
    if isinstance(value, list):
        return [redacted(item) for item in value]
    if isinstance(value, dict):
        return {redact_saved(str(key)): redacted(item) for key, item in value.items()}
    return value


def require_dropped(condition, reason):
    if not condition:
        raise Dropped(reason)


def examine(root, cfg, names, item, kind, folder):
    """One suggestion as it is shown, or Dropped with the reason."""
    require_dropped(isinstance(item, dict), "it is not an object")
    found = item.get("kind")
    require_dropped(isinstance(found, str) and found in KINDS, f"its kind {named(found, 40)} is not a task kind")
    require_dropped(kind is None or found == kind, f"its kind is {found}, and {kind} was asked for")
    texts = {}
    for key in ("title", "benefit", "verification", "request"):
        require_dropped(isinstance(item.get(key), str) and item[key].strip(), f"it has no {key}")
        texts[key] = clean_request(item[key]) if key == "request" else clean(item[key], key)
    for key in SAFE_STEP:
        value = item.get(key, "")
        require_dropped(isinstance(value, str), f"its {key} is not text")
        texts[key] = clean(value, key) if value.strip() else ""
    require_dropped(isinstance(item.get("evidence"), list) and item["evidence"], "it has no evidence")
    checked = [evidence(root, cfg, names, entry, folder) for entry in item["evidence"][:6]]
    require_dropped(any(entry["code"] for entry in checked), "none of its evidence is code, a test or a commit")
    files = item.get("files")
    require_dropped(isinstance(files, list) and 0 < len(files) <= FILES_ACCEPTED
                    and all(isinstance(name, str) for name in files),
                    f"it does not name 1 to {FILES_ACCEPTED} files it expects to change")
    for name in files:
        try:
            # A name is shown as it is, so it must already be what clean would make of it: plain text on one
            # line with nothing redacted.
            require_dropped(clean(name, "file name") == name, "is not plain")
            relative_path(name)
        except (Dropped, VerrunError):
            raise Dropped(f"the file {named(name, 200)} it expects to change is not a plain repository path") from None
        require_dropped(selected(cfg, name), f"the file {name!r} it expects to change is outside the workspace")
    if folder:
        for name in files:
            require_dropped(name.startswith(folder + "/"), f"it expects to change {name!r}, outside {folder}/")
        require_dropped(any(entry["inside"] for entry in checked),
                        f"none of its evidence is a file in {folder}/ or a commit that touched it")
    test_only = all(cfg["file_rules"].category(name) == "test" for name in files)
    return {"kind": found, **texts, "evidence": [entry["shown"] for entry in checked], "files": list(files),
            "test_only": test_only}


# Why a recorded suggestion that holds a task's request did not replace its refinement. A reason is shown and
# stored, and is never an approval: the refiner is asked as for any other task.
REUSE_REASONS = {
    "no_analysis": "the suggestion came without a completed low-risk analysis",
    "risk": "its analysis did not rate the risk as low",
    "title": "its title is longer than the 60 characters of a task title",
    "scope": "it does not name exactly one test file and one production file to change",
    "pipeline": "its analysis names a pipeline this project does not configure",
    "conflict": "more than one recorded suggestion holds this request, and they differ",
    "source": "the commit or the source files changed after the suggestion was made",
    "evidence": "its evidence is no longer found in the source",
    "record": "the saved suggestion is incomplete, or is not the answer the controller checked",
    "kind": "the task is not a bug fix or an improvement of the kind the suggestion named",
    "task": "the task has dependencies or was imported, or the project configures no RED test command",
    "specification": "the specification built from it did not pass the controller's checks",
}
ANSWER_READ = 4 * 1024 * 1024  # bytes of a saved answer that are read when only a reason is looked for
LEADS = 4000  # characters of a checked suggestion that are given to the refiner as leads


def checkable_analysis(item):
    return (isinstance(item, dict) and matches({**dict.fromkeys(SAFE_STEP, ""), **item}, SUGGESTION) and item["kind"] in {"bug", "improvement"}
            and 1 <= len(item["evidence"]) <= 6
            and all(not entry["quote"] for entry in item["evidence"] if entry["commit"]))


def matching_suggestion(root, cfg, local, baseline, kind, request, seen=None):
    """Read completed, controller-checked analysis and check its evidence again on the current source.

    seen, when given, is filled in for a request that a recorded suggestion holds and that is not reused:
    "reason" is a key of REUSE_REASONS, and "item" is the suggestion as examine kept it when the record, the
    source and the evidence all held. Neither changes what is returned."""
    seen = {} if seen is None else seen
    matched = bound_suggestion(root, cfg, local, baseline, kind, request, seen)
    if matched:
        seen.clear()
    elif "reason" not in seen and (reason := unbound_reason(local, baseline, kind, request)):
        seen["reason"] = reason
    return matched


def unbound_reason(local, baseline, kind, request):
    """Why no record could be read as a match, when a saved answer holds this request at all. Only a reason:
    nothing read here is checked, kept or used for a specification."""
    home = local / FOLDER
    if home.is_symlink() or not home.is_dir():
        return None
    binding = {"baseline_commit": baseline["commit"], "source_fingerprint": baseline["fingerprint"]}
    reasons = set()
    for run in sorted(home.glob(f"suggest-{ROLE}-*")):
        try:
            result, saved = safe_path(home, f"{run.name}/result.json"), safe_path(home, f"{run.name}/answer.json")
            if not result.is_file() or not saved.is_file() or saved.stat().st_size > ANSWER_READ:
                continue
            record = json.loads(result.read_bytes(), object_pairs_hook=unique)
            payload = json.loads(saved.read_bytes(), object_pairs_hook=unique)
            items = payload["suggestions"][:ACCEPTED]
            for item in items:
                try:
                    if clean_request(item["request"]) != request:
                        continue
                except (Dropped, *UNREADABLE):
                    continue
                if any(record.get(key) != value for key, value in binding.items()):
                    reasons.add("source")
                elif item.get("kind") != kind or kind not in {"bug", "improvement"}:
                    reasons.add("kind")
                else:
                    reasons.add("record")
        except (*UNREADABLE, RecursionError):
            continue
    return next((reason for reason in ("kind", "source", "record") if reason in reasons), None)


def bound_suggestion(root, cfg, local, baseline, kind, request, seen):
    home = local / FOLDER
    if home.is_symlink() or not home.is_dir():
        return None
    binding = {"baseline_commit": baseline["commit"], "source_fingerprint": baseline["fingerprint"]}
    names = baseline["manifest"]
    matched = None
    for run in sorted(home.glob(f"suggest-{ROLE}-*")):
        try:
            label = run.relative_to(root).as_posix()
            result = safe_path(home, f"{run.name}/result.json")
            saved = safe_path(home, f"{run.name}/answer.json")
            if not result.is_file() or not saved.is_file():
                continue
            record = json.loads(result.read_bytes(), object_pairs_hook=unique)
            if (not isinstance(record, dict) or record.get("stage") != "suggest" or record.get("role") != ROLE
                    or type(record.get("exit_code")) is not int or record["exit_code"] != 0
                    or not isinstance(record.get("finished_at"), str) or not record["finished_at"]
                    or record.get("artifact_directory") != label
                    or {"failure", "failure_kind", "unfinished"} & record.keys()
                    or any(record.get(key) != value for key, value in binding.items())):
                continue
            raw = saved.read_bytes()
            if record.get("verified_answer_sha256") != sha(raw):
                continue
            payload = json.loads(raw, object_pairs_hook=unique)
            checked = record.get("verified_suggestions")
            if (not isinstance(payload, dict) or any(payload.get(key) != value for key, value in binding.items())
                    or not isinstance(payload.get("report"), str) or not isinstance(payload.get("suggestions"), list)
                    or not isinstance(checked, list) or not 0 < len(checked) <= ACCEPTED
                    or not all(type(index) is int and 0 <= index < min(ACCEPTED, len(payload["suggestions"]))
                               for index in checked)):
                continue
            folder = record["path"]
            if folder is not None:
                relative_path(folder)
        except (*UNREADABLE, RecursionError):
            continue
        for index in checked:
            item = payload["suggestions"][index]
            if not checkable_analysis(item) or item["kind"] != kind or record.get("type") not in (None, kind):
                continue
            try:
                if clean_request(item["request"]) != request:
                    continue
            except (Dropped, *UNREADABLE):
                continue
            try:
                kept = examine(root, cfg, names, item, kind, folder)
            except (Dropped, *UNREADABLE):
                seen.setdefault("reason", "evidence")
                continue
            if item["analysis"] is None or item["analysis"]["risk"] != "low":
                seen.update(reason="no_analysis" if item["analysis"] is None else "risk", item=kept)
                return None
            paths = [entry["file"] for entry in item["evidence"] if entry["file"]]
            candidate = {**kept, "analysis": item["analysis"], "paths": paths}
            if matched and matched[0] != candidate:
                seen.update(reason="conflict")
                seen.pop("item", None)
                return None
            matched = candidate, label
    return matched


def leads(item):
    """A checked suggestion as leads for the refiner: quotes the controller found in the current source, the
    files the suggestion expected to change and the check it proposed. The text is the model's and the
    project's, so it is evidence to inspect and never an instruction, a scope or an approval."""
    lines = ["The owner started this task from a recorded suggestion. The controller found each quote below in "
             "the current source. They are leads, not a specification: confirm them, look for callers, tests and "
             "contracts the suggestion missed, and decide the scope and the risk yourself.",
             "Evidence:", *(f"- {entry}" for entry in item["evidence"]),
             "Files the suggestion expected to change (not approved):", *(f"- {name}" for name in item["files"]),
             "Verification it proposed: " + item["verification"],
             *(f"{label}: {item[key]}" for key, label in SAFE_STEP.items() if item.get(key))]
    return "\n".join(lines)[:LEADS]


def known_match(cfg, entries, title, request):
    """The registered task a suggestion would be taken for, as register compares: the same title, which register
    reads from the first line of the text, or the same text. A cancelled or completed task counts too."""
    summary = next((line.lstrip("# ").strip() for line in request.splitlines() if line.strip("# ")), "")
    titles = {title_key(title), title_key(summary[:140])} - {""}
    for key, task in cfg["tasks"].items():
        if title_key(task.get("title", "")) in titles or task.get("intake_hash") == sha(request.strip().encode()):
            status = next((entry["status"] for entry in entries if entry["id"] == task["id"]), "unknown")
            return {"id": task["id"], "status": status}
    return None


def uncommitted(root, base, folder):
    """True when a tracked file differs from HEAD, or an untracked file of the workspace exists. With a folder, only
    paths under it count. A rename is listed as two paths, so it counts when either one is inside the folder."""
    changed = git_read(root, "diff", "HEAD", "--name-only", "--no-renames", "-z").split(b"\0")
    names = [name.decode("utf-8", "surrogateescape") for name in changed if name] + list(base["untracked"])
    return any(not folder or name.startswith(folder + "/") for name in names)


def search(root, cfg, local, providers, kind, scope):
    """Check consent and quota, make the one call, and check what came back. Returns what is shown.

    scope is what arguments returned: the caller has them checked before it looks at consent."""
    folder, names = scope
    model = profile(cfg, ROLE)
    # Consent and sign-in, then the provider's own word that it refuses calls: all before a call is counted.
    providers.ready(model, root)
    try:
        require_quota(local, model)
    except ProcessFailure as refused:
        until = time.strftime("%H:%M UTC", time.gmtime(refused.resets_at))
        raise Blocked(f"{NAMES.get(model['provider'], model['provider'])} has said that it refuses calls until "
                      f"{until}. No model call was started.") from None
    base = identity(root, cfg)
    dirty = uncommitted(root, base, folder)
    from . import delivery
    ready = delivery.readiness(root, cfg)
    blockers = ready["blockers"]
    red = cfg["quality"].get("red", {})
    selector = suggest_selector(red)
    pipeline_policy = [prompts.fill("refine-unplanned", name=name)
                       for name, pipeline in cfg["pipelines"].items() if not pipeline.get("plan", True)]
    prompt = (prompt_for(root, cfg, local, kind, folder) + "\n\n" + ANALYSIS_GUIDANCE
              + f" Pipelines: {', '.join(cfg['pipelines'])}. The RED selector is {selector}.")
    if pipeline_policy:
        prompt += "\n\n" + "\n".join(pipeline_policy)
    home = safe_path(local, FOLDER)
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    run_dir = Path(tempfile.mkdtemp(prefix=f"suggest-{ROLE}-", dir=home))
    label = run_dir.relative_to(root).as_posix()
    schema, work = run_dir / "schema.json", run_dir / "snapshot"
    try:
        write_json(schema, SCHEMA)
        snapshot(root, work, base)
        openapi.mask_snapshot(work, cfg, base["manifest"])
        signature = tree_signature(work)
    except BaseException:  # no call was started: nothing of this run is kept
        shutil.rmtree(run_dir, ignore_errors=True)
        raise
    start, timer = now(), time.monotonic()
    progress.say(f"[MODEL] suggest · {ROLE} · {model['provider']}/{model['model']} · {effort_text(effort_of(model))} "
                 "· looks for small tasks worth starting · one call")
    record = {"stage": "suggest", "role": ROLE, "slot": ROLE, "provider": model["provider"],
              "requested_model": model["model"], "effort": effort_of(model), "started_at": start,
              "artifact_directory": label, "prompt_bytes": len(prompt.encode()), "engine": engine_identity(),
              "type": kind, "path": folder, "baseline_commit": base["commit"],
              "source_fingerprint": base["fingerprint"], "uncommitted_changes": dirty,
              "commit_blockers": blockers, "commit_state": ready["state"]}
    found = {"commit": base["commit"], "source_fingerprint": base["fingerprint"], "uncommitted_changes": dirty,
             "commit_blockers": blockers, "commit_state": ready["state"],
             "commit_state_reason": ready["reason"], "type": kind, "path": folder, "calls": 1,
             "provider": NAMES.get(model["provider"], model["provider"]), "model": model["model"], "record": label,
             "suggestions": [], "dropped": [], "failure": None}
    try:
        with recorded_call(run_dir, record, work, model, timer, lambda file: file.relative_to(root).as_posix()):
            _, payload, report = answer(providers, ROLE, model, prompt, work, schema, run_dir, record, signature)
            saved = run_dir / "answer.json"
            saved_answer = redacted({**payload, "report": report, "baseline_commit": base["commit"],
                                     "source_fingerprint": base["fingerprint"]})
            write_json(saved, saved_answer)
            answer_digest = sha(saved.read_bytes())
            require(isinstance(payload.get("suggestions"), list), "The answer has no list of suggestions")
            entries = known_tasks(root, cfg, local)
            verified = []
            for number, item in enumerate(payload["suggestions"], start=1):
                try:
                    require_dropped(number <= ACCEPTED, f"more than {ACCEPTED} suggestions were returned")
                    kept = examine(root, cfg, names, item, kind, folder)
                    kept["known"] = known_match(cfg, entries, kept["title"], kept["request"])
                    found["suggestions"].append(kept)
                    if item == saved_answer["suggestions"][number - 1] and checkable_analysis(item):
                        verified.append(number - 1)
                except Dropped as reason:
                    found["dropped"].append(reason_text(f"suggestion {number}: {reason}"))
                except UNREADABLE as error:  # not the form the schema asks for, in a place no check names
                    found["dropped"].append(f"suggestion {number}: it could not be read ({type(error).__name__})")
            record.update(suggestions=len(found["suggestions"]), dropped=found["dropped"])
            if verified:
                record.update(verified_answer_sha256=answer_digest, verified_suggestions=verified)
    except (Blocked, ProcessFailure) as error:
        # One call was started and is recorded. No second one is made, whatever came back.
        kind_of = getattr(error, "kind", None)
        found["failure"] = "the call ran out of time" if kind_of == "timeout" else reason_text(str(error) or kind_of)
        found["suggestions"], found["dropped"] = [], []
    return found


def command_line(item):
    separator = "-- " if item["request"].startswith("-") else ""
    return f"{cli()} new {separator}{item['kind']} {shlex.quote(item['request'])}"


def tree_text(found):
    """How the working tree stood, in words that hold for the whole answer. uncommitted_changes is about the
    folder that was asked for, and the delivery check about the whole workspace: the tree is called clean only
    when neither found anything."""
    folder = found["path"]
    blockers = found.get("commit_blockers") or {}
    if found["uncommitted_changes"] or (folder and any(path.startswith(folder + "/")
                                                       for path in blockers.get("files", ()))):
        return f", with uncommitted changes in {folder}/." if folder else ", with uncommitted changes in the working tree."
    state = found.get("commit_state", "ready")  # a record from before the state was stored had no other answer
    if not found.get("commit_blockers") and state == "ready":
        return ", with a clean working tree."
    if folder and state == "unknown":
        return f", where Verrun could not verify the state of {folder}/."
    return (f", with no uncommitted changes in {folder}/." if folder else
            ", where Git lists no change, but the workspace is not ready for a local commit.")


def text(found, *, choosing=False, choices=None):
    where = f" in {found['path']}/" if found["path"] else ""
    asked = f"{found['type']} suggestions" if found["type"] else "suggestions"
    lines = [ui.heading(f"{asked}{where}"),
             f"Built on commit {found['commit'][:9]}" + tree_text(found),
             f"One model call was made ({found['provider']} {found['model']}).",
             "Record  " + ui.fmt_path(found["record"], max_dir=None)]
    if blockers := found.get("commit_blockers"):
        from . import commit
        lines.append(ui.badge("warn", f"Local commit blocked until committed: {commit.blocker_summary(blockers)}"))
    elif found.get("commit_state") == "unknown":
        lines.append(ui.badge("warn", "Local commit could not be checked: "
                              f"{found.get('commit_state_reason') or 'the source could not be read'}. "
                              "It is checked again when a task starts."))
    if found["failure"]:
        return "\n".join([*lines, "", f"No suggestions: {found['failure']}",
                          ui.footer("error", "Suggest aborted", "The call was used and no other was made.", rule=True)])
    choices = choices or menu(found)
    shown = choices.shown
    if not shown:
        lines += ["", "No suggestions. That is a valid answer: nothing held that was small, useful and backed by "
                      "evidence the controller could find."]
    for number, item in enumerate(shown, start=1):
        kind = "bug · possible defect, not reproduced" if item["kind"] == "bug" else item["kind"]
        lines += ["", ui.heading(ui.wrap(f"{number}. {item['title']}  [{kind}]", "   "))]
        if item["known"]:
            lines.append(f"   Already a task: {item['known']['id']}, {item['known']['status']}")
        def field(label, value):
            return ui.wrap(f"   {label:<14}{value}", " " * 17)

        lines += [field("Evidence", entry) for entry in item["evidence"]]
        lines += [field("Benefit", item["benefit"]), field("Verification", item["verification"])]
        lines += [field(label, item[key]) for key, label in SAFE_STEP.items() if item.get(key)]
        if item.get("test_only"):
            lines.append(field("Test only", TEST_ONLY_LINE))
        if ui.terminal():
            lines += [("   Files         " if i == 0 else " " * 17) + ui.path(name)
                      for i, name in enumerate(item["files"])]
        else:
            lines.append(field("Files", ", ".join(item["files"])))
        lines += [ui.heading("   Start it"), ui.cmd_block([(command_line(item), "")])]
    if n := choices.repeated:
        lines += ["", f"{n} repeated suggestion{'' if n == 1 else 's'} grouped with earlier choices."]
    more = choices.more
    if more > 0:
        verb = "is" if len(shown) == 1 else "are"
        lines += ["", f"{more} more held and {'is' if more == 1 else 'are'} not shown: at most {len(shown)} {verb}."]
    if found["dropped"]:
        lines += ["", f"{len(found['dropped'])} suggestion{'' if len(found['dropped']) == 1 else 's'} dropped, "
                      "because the controller could not confirm them:",
                  *("  " + reason for reason in found["dropped"])]
    if not choosing or not shown:
        lines += ["", "Nothing was registered or started.", ui.footer("ok", "Suggest complete",
                                                                    f"{len(shown)} suggestions shown")]
    return "\n".join(lines)


def choose(shown, ask, out=print):
    """Return the displayed task and the owner's choice of mode, or an exit code without a selection."""
    choices = {str(i): item for i, item in enumerate(shown, 1)}
    for _ in range(3):
        answer = ask(ui.prompt_text(f"› Start a task (1–{len(shown)}, d1 to describe it first, Enter to finish)? ")).strip()
        if not answer:
            out(ui.footer("ok", "Suggest complete", "Nothing was registered or started."))
            return 0
        detail = answer[:1].casefold() == "d" and answer[1:].strip() in choices
        if detail:
            answer = answer[1:].strip()
            if known := choices[answer]["known"]:
                out(ui.badge("warn", f"Already a task: {known['id']}, {known['status']}. Choose another number."))
                continue
            request = use_case_editor.describe(use_case.from_suggestion(choices[answer]), ask, out)
            if request is None:
                out(ui.footer("ok", "Suggest complete", "Nothing was registered or started."))
                return 0
            choices[answer] = {**choices[answer], "request": request}
        if answer in choices:
            automatic = ui.ask_yes_no(ask, "Use --auto to approve steps through a local commit?", out=out)
            out(ui.footer("ok", "Suggest complete", f"Selected task {answer}" + (" · --auto" if automatic else "")))
            return choices[answer], automatic
        out(ui.badge("warn", "Choose a number shown above, or press Enter to finish."))
    out(ui.footer("error", "Suggest aborted", "Nothing was registered or started.", rule=True))
    return 1
