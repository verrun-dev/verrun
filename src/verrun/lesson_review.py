"""Repository lessons are hints from an earlier task. Publishing them is a separate owner decision."""
from difflib import unified_diff
import json

from . import lessons, progress
from .cli import cli
from .core import Blocked, STAGE_ROLES, json_sha, load_config, require, safe_path
from .discovery import listed_paths
from .intake import intake_lock
from .providers import redact
from .rules import validate_learning


def read(root):
    try:
        return lessons.load_lessons(root)
    except (Blocked, TypeError, ValueError, OSError) as error:
        # The diagnostic from the reader can contain untrusted file contents: say only where it stopped.
        where = lessons.locate_invalid(root)
        raise Blocked(f"Cannot read valid {lessons.LESSONS_PATH}. {where + ' ' if where else ''}"
                      "Check the file before continuing.") from error


def enabled(cfg):
    """[verrun] lessons in the personal settings. Without the line lessons are on, as before there was one."""
    return cfg["verrun"].get("lessons", True)


def pin(flow):
    """Give a task the active lessons as it starts. An empty list says that it started with lessons off."""
    if "attempt" in flow.data:
        return  # reverify keeps the original task's choice, including the absence of a snapshot
    if not enabled(flow.cfg):
        flow.data["lesson_context"] = []
    elif found := active(flow.root):
        flow.data["lesson_context"] = found
    else:
        flow.data.pop("lesson_context", None)


def declined(data):
    """Whether this task started with lessons off. Its reviewer is then never asked for new ones, also after a
    resume with lessons on. A task from an engine without the setting has no empty list and goes on as it began."""
    return data.get("lesson_context") == []


def say_if_kept(flow):
    """A started task goes on as it began. Say so when the owner has changed the setting since."""
    began, now = (("on" if on else "off") for on in (not declined(flow.data), enabled(flow.cfg)))
    if "baseline" in flow.data and began != now:
        progress.say(f"[VERRUN] {flow.task['id']} started with repository lessons {began} and goes on that way. "
                     f"They are {now} for new tasks.")


def active(root):
    """Pin validated active lessons alongside the initial source snapshot. Never include pending suggestions."""
    return [item for item in read(root) if item["status"] == "active"]


def fingerprint(entry):
    """Usage counts can change between selection and publication. The rule and its applicability must match."""
    return json_sha({k: v for k, v in entry.items() if k not in {"uses", "last_used_task"}})


def secondary_leads(evidence, listed=None):
    """The files the refiner is shown only as leads: the lists in the discovery evidence and the co-change hints.

    The evidence is text, and holds excerpts of files. With listed, the source paths of the baseline, a line
    of it is a lead only when it names one of them."""
    found = [path for path in listed_paths(evidence.get("Targeted discovery", "")) if listed is None or path in listed]
    for key, text in evidence.items():
        if key.startswith("Git co-change hints"):
            found += [line.split(" changed with ", 1)[0] for line in text.splitlines() if " changed with " in line]
    return found


def existing(flow):
    """The source paths of the approved baseline of this task, or None before there is one."""
    manifest = (flow.data.get("baseline") or {}).get("manifest")
    return {name for name, info in manifest.items() if info.get("kind") != "M"} if manifest else None


def context(flow, role, evidence, used, fit=None):
    pinned = flow.data.get("lesson_context")
    if pinned is None:
        # Older approvals never acquire instructions that were absent when given.
        if "baseline" in flow.data or flow.data["approvals"] or not enabled(getattr(flow, "cfg", {"verrun": {}})):
            return ""
        pinned = active(flow.root)
    if not pinned:
        return ""
    detail = flow.data.get("refinement") or flow.task
    paths = [path for key in ("paths", "test_files", "implementation_files") for path in detail.get(key, ())]
    leads = []
    if role == "refiner":
        for key in (
            "Existing tests to inspect (unapproved)",
            "Suggested context paths",
            "Read-only context paths (closed to implementation_files and test_files; use paths only)",
        ):
            paths.extend(evidence.get(key, "").splitlines())
        leads = secondary_leads(evidence, existing(flow))
    selected, text, matched = lessons._select_with_fit(
        [lessons.validate_lesson(item) for item in pinned], role=role, paths=paths, leads=leads,
        existing=existing(flow), file_rules=getattr(flow, "cfg", {}).get("file_rules"), max_items=5, max_bytes=1024)
    if used is not None:
        used.update({item["id"]: fingerprint(item) for item in selected})
    if fit is not None:
        fit.update({item["id"]: fingerprint(item) for item in matched})
    return text


def usage(data, entries, *, field="lessons"):
    """Verified responses only. Both shown lessons and unshown matches are recorded before the call starts."""
    seen = {pair for run in data["runs"] if run.get("verdict") and not run.get("unfinished")
            and not run.get("failure_kind") and not run.get("failure")
            for pair in run.get(field, {}).items()}
    return [entry["id"] for entry in entries if entry["status"] == "active"
            and (entry["id"], fingerprint(entry)) in seen and entry["id"] not in data.get("lessons_counted", [])]


def retirement_candidates(flow, entries, used):
    """Limit both retirement reasons to unused lessons unchanged since the task began."""
    pinned = {item["id"]: item for item in flow.data.get("lesson_context", [])}
    unused = [item for item in entries if item == pinned.get(item["id"]) and item["id"] not in used]
    stale = lessons.stale_lessons(unused, current_task=flow.task["id"])
    listed = existing(flow)
    if listed is None:
        return stale, []
    # The workspace manifest predates files added by this task.
    detail = flow.data.get("refinement") or flow.task
    own = [path for key in ("test_files", "implementation_files") for path in detail.get(key, ())]
    gone = [item for item in lessons.missing_lessons(unused, listed)
            if not any(lessons.covers(pattern, path) for pattern in item["paths"] for path in own)]
    return stale, gone


STALE_REASON = f"No use or file match saved in {lessons.LESSONS_PATH} for at least {lessons.STALE_TASK_WINDOW} tasks"
STALE_NOTE = ("These lessons may still have appeared in prompts. "
              "Saving a file match alone keeps a lesson current without adding a use.")


def still_on(flow):
    """The setting as it is now, for a message only. A settings file being edited never stops a finished task."""
    try:
        return enabled(load_config(flow.root / ".verrun/verrun.toml"))
    except (Blocked, TypeError, ValueError, OSError):
        return enabled(flow.cfg)


def announce(flow):
    """Completion leaves the repository unchanged. Point the owner at the optional review."""
    data = flow.data
    pinned = data.get("lesson_context", [])
    if not (pinned or data.get("learning_candidates")):
        return
    key = flow.task["id"]
    current = usage(data, pinned) + usage(data, pinned, field="lessons_fit")
    stale, gone = retirement_candidates(flow, pinned, current)
    if stale:
        progress.say(f"[VERRUN] {STALE_REASON} · " + ", ".join(item["id"] for item in stale) + "\n" + STALE_NOTE)
    if gone:
        progress.say("[VERRUN] Names no file among the source files this task began with · "
                     + ", ".join(item["id"] for item in gone))
    if stale or gone or current or data.get("learning_candidates"):
        progress.say(f"[VERRUN] Review repository lessons with {cli()} approve {key} --lessons")


def read_source(root):
    path = safe_path(root, lessons.LESSONS_PATH)
    require(not path.exists() or path.is_file(), f"Expected a file at {lessons.LESSONS_PATH}")
    return path.read_bytes() if path.exists() else None


def offer_retirement(flow, draft, used, confirm):
    """Group both reasons in one offer. Only the final diff can authorise a write."""
    stale, gone = retirement_candidates(flow, draft, used)
    if not (stale or gone):
        return
    lines = []
    if stale:
        lines.extend([STALE_REASON, STALE_NOTE])
        lines.extend(f"  {item['id']} · {item['title']} · {item['rule']}" for item in stale)
    missing = [item for item in gone if item not in stale]
    if missing:
        lines.append("No matching file in this task's starting sources")
        lines.extend(f"  {item['id']} · {item['title']} · {item['rule']}" for item in missing)
    if confirm("\n" + "\n".join(lines) + "\nInclude retirement of these lessons in the proposed change? [y/N] "):
        for item in stale + missing:
            lessons.retire_lesson(flow.root, item["id"], draft=draft)


def redundant_or_conflicting(proposal, paths, entries, *, inline):
    """A rule can have several titles. An active title can cover different, disjoint paths."""
    def normalized(text):
        return " ".join(text.casefold().split())

    title, rule = normalized(proposal["title"]), normalized(proposal["rule"])
    for old in entries:
        if (inline or old["status"] == "active") and normalized(old["rule"]) == rule:
            return True
        if old["status"] == "active" and normalized(old["title"]) == title:
            if not paths or not old["paths"] or any(lessons.covers(pattern, path)
                                                    for pattern in old["paths"] for path in paths):
                return True
    return False


def allowed(flow, inline):
    """The setting as it is now. The owner can turn lessons off in another terminal, also while a question is open."""
    on = enabled(load_config(flow.root / ".verrun/verrun.toml"))
    require(on or inline, f"Repository lessons are off in this checkout. Nothing was changed. Turn them on with "
                          f"{cli()} config lessons on, then run this again.")
    return on


def publish(flow, confirm, *, inline=False):
    """Review the exact file change, then serialize the final check and atomic write across tasks."""
    data, key = flow.data, flow.task["id"]
    if not allowed(flow, inline):
        return False
    require(data["stage"] == "COMPLETED", "Only a completed task can publish repository lessons")
    flow.prepare(write=False)
    require(flow.has_approval("final") and data.get("verified_candidate") == flow.candidate_hash(),
            "The final approval no longer matches this candidate")
    pending = [item for item in data.get("learning_candidates", []) if item.get("status") == "pending"]
    if inline and not pending:
        return False
    before_state = flow.state.file.read_bytes()
    require(json.loads(before_state) == data, "The task changed before review. Start again.")
    before = read_source(flow.root)
    entries = read(flow.root)
    used = usage(data, entries)
    fit = usage(data, entries, field="lessons_fit")
    draft = lessons.mark_lessons_used(entries, used, task_id=key, fit_ids=fit)
    require(all(item.get("task_id") == key for item in pending), "A learning candidate belongs to another task")
    proposals = validate_learning([{"title": item.get("title"), "rule": item.get("rule")} for item in pending])
    if not inline:
        offer_retirement(flow, draft, used + fit, confirm)
    paths = sorted(set(flow.task["test_files"] + flow.task["implementation_files"]))
    accepted = []
    for item, proposal in zip(pending, proposals):
        if redundant_or_conflicting(proposal, paths, draft, inline=inline):
            continue
        lessons.record_lesson(flow.root, task_id=key, **proposal, roles=STAGE_ROLES, paths=paths, draft=draft)
        accepted.append(item)
    if inline and not accepted:
        return False  # usage and retirement alone are reviewed only with approve --lessons
    if draft == entries:
        progress.say("[VERRUN] No lesson changes to publish.")
        return False

    original = (before or b"").decode("utf-8")
    rendered = lessons.format_lessons_toml(draft)
    diff = "\n".join(unified_diff(original.splitlines(), rendered.splitlines(),
                                  "a/" + lessons.LESSONS_PATH, "b/" + lessons.LESSONS_PATH, lineterm=""))
    if unshown := sorted(set(fit) - set(used)):
        diff = f"File matches left out of the prompt (no use added) · {', '.join(unshown)}\n{diff}"
    require(redact(diff) == diff and all(c.isprintable() or c in "\n\t" for c in diff),
            "Cannot safely display the proposed lesson change")
    question = "Save" if inline else "Write exactly this change"
    if not confirm(f"\n{key} · Repository lessons for future model calls\n{diff}\n"
                   f"{question} to {lessons.LESSONS_PATH}? [y/N] "):
        progress.say("[VERRUN] Repository lessons unchanged."
                     + (f" To stop these questions: {cli()} config lessons off" if inline else ""))
        return False

    # Other tasks can publish too. Keep the shared lock only for the write, never while waiting for input.
    with intake_lock(flow.state.directory.parent):
        if not allowed(flow, inline):
            progress.say("[VERRUN] Repository lessons were turned off meanwhile. Nothing was saved.")
            return False
        require(before_state == flow.state.file.read_bytes() and before == read_source(flow.root),
                "The task or repository lessons changed during confirmation. Review the changes again.")
        lessons.save_lessons(flow.root, draft)
        if used:
            data.setdefault("lessons_counted", []).extend(used)
        for item in accepted:
            item["status"] = "accepted"
        flow.state.save()
    progress.say(f"[VERRUN] Updated {lessons.LESSONS_PATH}. Review and commit this file separately.")
    return True
