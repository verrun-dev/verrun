"""verrun suggest: one model call that proposes small tasks, and only those the controller could check are shown.

It comes before `verrun new`: it finds a task, and `new` starts it. The model reads a read-only copy of the
workspace and answers once. Every suggestion must point at a file with a quote that is there exactly once, or at
a commit that exists; what cannot be found is dropped and counted. Nothing in the repository is changed, no task
is registered, read for writing or started: the search writes its own record and logs under the local directory.
"""
from pathlib import Path
import re
import shlex
import subprocess
import tempfile
import time

from . import progress, prompts, views
from .cli import cli
from .core import (Blocked, VerrunError, enumerate_source, git_read, identity, now, profile, relative_path, require,
                   safe_path, selected, sha, snapshot, tree_signature, write_json)
from .display import effort_text
from .intake import KINDS, title_key
from .metrics import engine_identity
from .providers import NAMES, ProcessFailure, effort_of, redact
from .rules import validate_findings
from .workflow import AGENTS_LIMIT, answer, read_agents, recorded_call, redact_saved, require_quota

FOLDER = "suggest"  # in the local directory: its result.json files are where the quota of every call is read
ROLE = "refiner"  # the role that turns a request into a specification also looks for requests: same model, same effort
SHOWN, ACCEPTED = 3, 5  # suggestions that are shown, and that are read from one answer
COMMITS, FIX_COMMITS = 30, 200  # recent commits in the prompt, and how far back fixes are looked for
TEXT = {"type": "string"}
EVIDENCE = {"type": "object", "additionalProperties": False, "required": ["file", "quote", "commit"],
            "properties": {"file": TEXT, "quote": TEXT, "commit": TEXT}}
SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["report", "suggestions"],
    "properties": {"report": TEXT, "suggestions": {"type": "array", "items": {
        "type": "object", "additionalProperties": False,
        "required": ["kind", "title", "evidence", "benefit", "verification", "files", "request"],
        "properties": {"kind": {"type": "string", "enum": sorted(KINDS)}, "title": TEXT,
                       "evidence": {"type": "array", "items": EVIDENCE}, "benefit": TEXT, "verification": TEXT,
                       "files": {"type": "array", "items": TEXT}, "request": TEXT}}}}}
COMMIT = re.compile(r"[0-9a-f]{7,40}")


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


def git_text(root, *args):
    return git_read(root, *args).decode("utf-8", errors="replace")


def history(root, folder):
    """The recent commits and the files that fixes have touched, as text for the prompt. The copy has no .git."""
    limit = ["--", folder] if folder else []
    recent = git_text(root, "log", f"-n{COMMITS}", "--format=%h %s", *limit).strip()
    touched = {}
    for block in git_text(root, "log", f"-n{FIX_COMMITS}", "--format=%x00%s", "--name-only", *limit).split("\0")[1:]:
        subject, *files = [line for line in block.splitlines() if line.strip()]
        if re.match(r"fix\b", subject, re.I):
            for name in files:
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
            f"the commit {commit[:40]!r} does not exist")
        subject = git_text(root, "log", "-1", "--format=%h %s", commit).strip()
        touched = git_text(root, "show", "--name-only", "--format=", commit).splitlines()
        return {"shown": "commit " + clean(subject, "commit subject"), "code": True,
                "inside": bool(folder) and any(name.startswith(folder + "/") for name in touched)}
    require_dropped(file in names and selected(cfg, file), f"the file {file[:200]!r} is not in the workspace")
    try:
        text = safe_path(root, file).read_text(encoding="utf-8")
    except (VerrunError, OSError, UnicodeDecodeError):
        raise Dropped(f"the file {file!r} could not be read") from None
    require_dropped(quote.strip() and text.count(quote) == 1,
                    f"the quote from {file} is not in that file exactly once")
    line = text[:text.index(quote)].count("\n") + 1 + (len(quote) - len(quote.lstrip("\n")))
    first = next(part.strip() for part in quote.splitlines() if part.strip())
    rules = cfg["file_rules"]  # code by its extension, or any file of a production or test folder, such as a build file
    return {"shown": f"{file}:{line} · " + clean(first[:160], "quote"),
            "code": rules.is_source(file) or rules.category(file) in {"production", "test"},
            "inside": bool(folder) and file.startswith(folder + "/")}


REQUEST_ACCEPTED = 8000  # characters of a request text; register itself takes more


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
        return redact(value)
    if isinstance(value, list):
        return [redacted(item) for item in value]
    if isinstance(value, dict):
        return {redact(key): redacted(item) for key, item in value.items()}
    return value


def require_dropped(condition, reason):
    if not condition:
        raise Dropped(reason)


def examine(root, cfg, names, item, kind, folder):
    """One suggestion as it is shown, or Dropped with the reason."""
    require_dropped(isinstance(item, dict), "it is not an object")
    found = item.get("kind")
    require_dropped(found in KINDS, f"its kind {str(found)[:40]!r} is not a task kind")
    require_dropped(kind is None or found == kind, f"its kind is {found}, and {kind} was asked for")
    texts = {}
    for key in ("title", "benefit", "verification", "request"):
        require_dropped(isinstance(item.get(key), str) and item[key].strip(), f"it has no {key}")
        texts[key] = clean_request(item[key]) if key == "request" else clean(item[key], key)
    require_dropped(isinstance(item.get("evidence"), list) and item["evidence"], "it has no evidence")
    checked = [evidence(root, cfg, names, entry, folder) for entry in item["evidence"][:6]]
    require_dropped(any(entry["code"] for entry in checked), "none of its evidence is code, a test or a commit")
    files = item.get("files")
    require_dropped(isinstance(files, list) and files and all(isinstance(name, str) for name in files),
                    "it names no files it expects to change")
    for name in files:
        try:
            relative_path(name)
        except VerrunError:
            raise Dropped(f"the file {name[:200]!r} it expects to change is not a repository path") from None
        require_dropped(selected(cfg, name), f"the file {name} it expects to change is outside the workspace")
    if folder:
        for name in files:
            require_dropped(name.startswith(folder + "/"), f"it expects to change {name}, outside {folder}/")
        require_dropped(any(entry["inside"] for entry in checked),
                        f"none of its evidence is a file in {folder}/ or a commit that touched it")
    return {"kind": found, **texts, "evidence": [entry["shown"] for entry in checked], "files": list(files)}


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


def search(root, cfg, local, providers, kind, scope, *, quiet=False):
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
    dirty = bool(git_read(root, "status", "--porcelain").strip())
    prompt = prompt_for(root, cfg, local, kind, folder)
    home = safe_path(local, FOLDER)
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    run_dir = Path(tempfile.mkdtemp(prefix=f"suggest-{ROLE}-", dir=home))
    label = run_dir.relative_to(root).as_posix()
    schema = run_dir / "schema.json"
    write_json(schema, SCHEMA)
    work = run_dir / "snapshot"
    snapshot(root, work, base)
    signature = tree_signature(work)
    start, timer = now(), time.monotonic()
    quiet or progress.say(f"[MODEL] suggest · {ROLE} · {model['provider']}/{model['model']} · {effort_text(effort_of(model))} "
                 "· looks for small tasks worth starting · one call")
    record = {"stage": "suggest", "role": ROLE, "slot": ROLE, "provider": model["provider"],
              "requested_model": model["model"], "effort": effort_of(model), "started_at": start,
              "artifact_directory": label, "prompt_bytes": len(prompt.encode()), "engine": engine_identity(),
              "type": kind, "path": folder, "baseline_commit": base["commit"], "uncommitted_changes": dirty}
    found = {"commit": base["commit"], "uncommitted_changes": dirty, "type": kind, "path": folder, "calls": 1,
             "provider": NAMES.get(model["provider"], model["provider"]), "model": model["model"], "record": label,
             "suggestions": [], "dropped": [], "failure": None}
    try:
        with recorded_call(run_dir, record, work, model, timer, lambda file: file.relative_to(root).as_posix()):
            _, payload, report = answer(providers, ROLE, model, prompt, work, schema, run_dir, record, signature)
            write_json(run_dir / "answer.json", redacted({**payload, "report": report}))
            require(isinstance(payload.get("suggestions"), list), "The answer has no list of suggestions")
            entries = known_tasks(root, cfg, local)
            for number, item in enumerate(payload["suggestions"], start=1):
                try:
                    require_dropped(number <= ACCEPTED, f"more than {ACCEPTED} suggestions were returned")
                    kept = examine(root, cfg, names, item, kind, folder)
                    kept["known"] = known_match(cfg, entries, kept["title"], kept["request"])
                    found["suggestions"].append(kept)
                except Dropped as reason:
                    found["dropped"].append(f"suggestion {number}: {reason}")
            record.update(suggestions=len(found["suggestions"]), dropped=found["dropped"])
    except (Blocked, ProcessFailure) as error:
        # One call was started and is recorded. No second one is made, whatever came back.
        kind_of = getattr(error, "kind", None)
        found["failure"] = "the call ran out of time" if kind_of == "timeout" else str(error) or kind_of
        found["suggestions"], found["dropped"] = [], []
    return found


def command_line(item):
    return f"{cli()} new {item['kind']} {shlex.quote(item['request'])}"


def text(found):
    where = f" in {found['path']}/" if found["path"] else ""
    asked = f"{found['type']} suggestions" if found["type"] else "suggestions"
    lines = [f"Verrun suggest · {asked}{where}",
             f"Built on commit {found['commit'][:9]}"
             + (", with uncommitted changes in the working tree." if found["uncommitted_changes"] else
                ", with a clean working tree."),
             f"One model call was made ({found['provider']} {found['model']}). Its record is in {found['record']}."]
    if found["failure"]:
        return "\n".join([*lines, "", f"No suggestions: {found['failure']}",
                          f"The call was used and no other was made. What came back is in {found['record']}."])
    shown = found["suggestions"][:SHOWN]
    if not shown:
        lines += ["", "No suggestions. That is a valid answer: nothing held that was small, useful and backed by "
                      "evidence the controller could find."]
    for number, item in enumerate(shown, start=1):
        kind = "bug · possible defect, not reproduced" if item["kind"] == "bug" else item["kind"]
        lines += ["", f"{number}. {item['title']}  [{kind}]"]
        if item["known"]:
            lines.append(f"   Already a task: {item['known']['id']}, {item['known']['status']}")
        lines += [f"   Evidence      {entry}" for entry in item["evidence"]]
        lines += [f"   Benefit       {item['benefit']}", f"   Verification  {item['verification']}",
                  f"   Files         {', '.join(item['files'])}", f"   Start it      {command_line(item)}"]
    more = len(found["suggestions"]) - len(shown)
    if more > 0:
        lines += ["", f"{more} more held and {'is' if more == 1 else 'are'} not shown: at most {SHOWN} are."]
    if found["dropped"]:
        lines += ["", f"{len(found['dropped'])} suggestion{'' if len(found['dropped']) == 1 else 's'} dropped, "
                      "because the controller could not confirm them:",
                  *("  " + reason for reason in found["dropped"])]
    lines += ["", "Nothing was registered or started. A suggestion becomes a task only when you run its command."]
    return "\n".join(lines)
