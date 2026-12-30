"""`verrun lessons` shows what a project has learned, when it is used and how to leave it out. It only reads.

A saved lesson is shared in .verrun/lessons.toml and is shown in full. A suggestion is private to this checkout
until its owner saves it. Only its task is named here: the review that asks about it shows the text.
"""
from .. import lesson_review, lessons, ui
from ..cli import cli
from ..commit import candidate_evidence
from ..core import Blocked, STAGE_ROLES, enumerate_source, require, safe_path
from ..log_safety import redact_history
from ..metrics import read_state
from ..policy.candidate import candidate_digest
from ..providers import redact
from ..rules import validate_learning

SHOWN = 4  # the names of a list that are printed
DAMAGED = "its saved state is damaged or unsafe to read"
EXPIRED = "its final approval no longer matches its saved result, so nothing can be saved from it"
INVALID = "its saved suggestion is not valid, so nothing can be saved from it"


def run(root, cfg, local):
    """Print the overview. Returns 1 when the saved lessons cannot be read, otherwise 0."""
    on, entries, problem = lesson_review.enabled(cfg), [], None
    try:
        entries = lesson_review.read(root)
    except Blocked as error:  # says where the reader stopped, and repeats nothing from the file
        problem = str(error)
    except RecursionError:
        problem = f"Cannot read valid {lessons.LESSONS_PATH}. It is nested too deep. Check the file before continuing."
    offered, covered, unavailable = suggestions(cfg, local, entries)
    print("\n".join(["", ui.header("lessons", root, "What earlier tasks taught this project. No model call, no change."),
                     "", *setting_lines(on), "", *saved_lines(root, cfg, on, entries, problem),
                     "", *suggestion_lines(offered, covered, unavailable, on, problem)]))
    if on and not (entries or offered or unavailable or problem):
        print(ui.next_steps([f'{cli()} new "what you want" --auto']))
    return 1 if problem else 0


def note(text):
    return ui.wrap(text, indent="  ")


def listed(names):
    return ", ".join(names[:SHOWN]) + (f" and {len(names) - SHOWN} more" if len(names) > SHOWN else "")


def setting_lines(on):
    return [ui.heading(f"Repository lessons are {'on' if on else 'off'} in this checkout"),
            note("New tasks here get the active lessons that fit them and can suggest new ones. To leave them out, "
                 "for yourself only:" if on else
                 "New tasks here get no lessons, and you are not asked to save any. To use them again:"),
            ui.command(f"{cli()} config lessons {'off' if on else 'on'}"),
            note("A task that has started goes on as it began, also when you resume it.")]


def saved_lines(root, cfg, on, entries, problem):
    if problem:
        return [ui.heading("Saved lessons · unavailable"), note(problem),
                *([note("New tasks stop until the file is corrected or lessons are turned off.")] if on else [])]
    if not entries:
        return [ui.heading("Saved lessons · none yet"),
                note("With lessons on, the final review of a task can suggest one. Later tasks get it only after you "
                     "save it.")]
    active, retired = ([entry for entry in entries if entry["status"] == status] for status in lessons.STATUSES)
    lines = [ui.heading(f"Saved lessons · {len(active) or 'none'} active")]
    if active:
        lines.append(note("A lesson is advice for the models in later tasks. It gives no permission and replaces no "
                          "approval. One model call gets at most five: those about the files of the task first, then "
                          "those about files nearby. While the files are not known yet, others can be used too."))
        if not on:
            lines.append(note("No new task here gets any of them while lessons are off."))
        gone = {entry["id"] for entry in without_files(root, cfg, active)}
        for entry in active:
            lines += ["", *lesson_lines(entry, entry["id"] in gone)]
        lines += ["", note(f'To stop one lesson for everyone, set its status to "retired" in {lessons.LESSONS_PATH} '
                           "and commit the file.")]
        if len(active) >= lessons.MAX_ACTIVE_LESSONS:
            lines.append(note(f"{len(active)} lessons are active, the most there can be. Retire one before you save "
                              "another."))
    if retired:
        lines.append(note("Retired, given to no new task: " + listed([entry["id"] for entry in retired])))
    return lines


def without_files(root, cfg, active):
    """The lessons that name files of which none is left. Git also lists a file deleted since the last commit."""
    if not any(entry["paths"] for entry in active):
        return []
    names, _ = enumerate_source(root, cfg)
    return lessons.missing_lessons(active, {name for name in names
                                            if (root / name).is_file() or (root / name).is_symlink()})


def lesson_lines(entry, gone):
    text = f"{entry['title']} {entry['rule']}"
    if redact(redact_history(text)) != text:
        return [f"  {entry['id']} · hidden, because its text looks like a credential"]
    files = ("one of " if len(entry["paths"]) > 1 else "") + listed(entry["paths"])
    when = "any task" if not files else f"a task adds {files}. No such file exists now" if gone else \
        f"a task is about {files}"
    roles = "every role" if set(entry["roles"]) == set(STAGE_ROLES) else ", ".join(entry["roles"])
    return [ui.wrap(f"{entry['id']} · {entry['title']} · from {entry['task_id']}", "    ", indent="  "),
            ui.wrap(entry["rule"], indent="    "),
            ui.wrap(f"When  {when}", " " * 10, indent="    "),
            ui.wrap(f"For   {roles}", " " * 10, indent="    ")]


def suggestions(cfg, local, entries):
    """The completed tasks with a suggestion that no one has saved. Three lists: what the review offers, as task ID,
    count and how many repeat a retired lesson; the tasks an active lesson covers; and why others are unavailable."""
    offered, covered, unavailable = [], [], []
    for task in cfg["tasks"].values():
        key = task["id"]
        try:
            data = saved_state(local, key)
        except (Blocked, OSError, ValueError, RecursionError):
            unavailable.append(f"{key} · {DAMAGED}")
            continue
        if data is None or data["stage"] != "COMPLETED":
            continue
        try:
            waiting = [item for item in data.get("learning_candidates") or [] if item.get("status") == "pending"]
            if not waiting:
                continue
            approved = candidate_evidence(data, candidate_digest(data))["final_approval"] == "recorded"
            valid = proposals(waiting, key)
            paths = [*data["refinement"]["test_files"], *data["refinement"]["implementation_files"]]
        except (Blocked, AttributeError, KeyError, TypeError, ValueError):
            unavailable.append(f"{key} · {INVALID}")
            continue
        if not approved:
            unavailable.append(f"{key} · {EXPIRED}")
            continue
        new = [item for item in valid if not lesson_review.redundant_or_conflicting(item, paths, entries, inline=False)]
        repeated = [item for item in new if lesson_review.redundant_or_conflicting(item, paths, entries, inline=True)]
        if new:
            offered.append((key, len(new), len(repeated)))
        else:
            covered.append(key)
    return offered, covered, unavailable


def saved_state(local, key):
    """The state of a task, or None when it is registered and not started."""
    path = safe_path(local, f"{key}/state.json")
    if not path.exists():
        return None
    data = read_state(path)
    require(data.get("task_id") == key and isinstance(data.get("stage"), str), DAMAGED)
    return data


def proposals(waiting, key):
    """The checks lesson_review.publish makes of the suggestions themselves, before it shows them."""
    require(all(item.get("task_id") == key for item in waiting), INVALID)
    return validate_learning([{"title": item.get("title"), "rule": item.get("rule")} for item in waiting])


def suggestion_lines(offered, covered, unavailable, on, problem):
    count = sum(new for _, new, _ in offered)
    lines = [ui.heading(f"Suggestions from completed tasks · {count or 'none'} waiting")]
    if offered:
        first = ("Turn lessons on before you save one." if not on else
                 f"{lessons.LESSONS_PATH} must be corrected before you save one." if problem else
                 "Run its command in a terminal: it shows the exact text and asks first.")
        lines.append(note(f"A suggestion is private to this checkout. No task gets it before you save it. {first} "
                          "Verrun does not record a no, so one you declined is still listed."))
        lines.append("")
        for key, new, repeated in offered:
            again = f"{repeated} with the same rule" if new > 1 else "the same rule"
            lines.append(f"  {key} · {new} suggestion{'s' if new > 1 else ''}"
                         + (f", {again} as a retired lesson" if repeated else ""))
            if on and not problem:
                lines.append(ui.command(f"{cli()} approve {key} --lessons"))
    if covered or unavailable:
        lines.append("")
    if covered:
        lines.append(note("Not offered, because an active lesson has the same rule or title: " + listed(covered)))
    return lines + [note(line) for line in unavailable]
