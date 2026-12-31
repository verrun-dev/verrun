"""verrun init --review-checks: how the accepted checks differ from what init would propose today.

init proposes [quality], [workspace] and [classification] once and never looks again. This reads the same proposal
for the repository as it is now, compares it with .verrun/verrun.toml value by value, and changes the file only with
a yes: each differing value is replaced in the text of the file, and every other line stays byte for byte. No command
of the project is run, no model is called, and nothing outside the tables below is touched.
"""
from copy import deepcopy
import json
from pathlib import Path
import re
import tempfile
import tomllib
from typing import NamedTuple

from . import classification, initialize, ui, verification_coverage
from .cli import cli
from .core import atomic_write

SHARED = initialize.SHARED
TABLES = ("quality", "quality.red", "workspace", "classification")
QUALITY_FIELDS = {"modules", "module_layout", "build_directories", "build_paths", "runtime_programs", "cache_env"}
ARRAYS = ("quality.checks", "quality.prepare", "quality.module_layout")
INSTALL_STEPS = frozenset({"YARN-INSTALL", "NPM-INSTALL", "PNPM-INSTALL"})
HEADER = re.compile(r"^\s*(\[\[?)\s*([^\[\]#]+?)\s*\]\]?\s*(#.*)?$")
UNTESTED = re.compile(r"no test files under src/test in (.+?):")


def dig(document, dotted):
    for part in dotted.split("."):
        document = document.get(part) if isinstance(document, dict) else None
    return document if isinstance(document, dict) else {}


def entries_of(document):
    """Match commands by table and name, retaining the position in each file for line edits."""
    found = {}
    for table in ARRAYS:
        parent, key = table.rsplit(".", 1)
        entries = dig(document, parent).get(key)
        if isinstance(entries, list):
            for index, entry in enumerate(entries):
                if isinstance(entry, dict) and isinstance(entry.get("name"), str):
                    found[table, entry["name"]] = index, entry
    return found


def groups_of(value):
    return set(value) if isinstance(value, dict) else set()


def why(table, key, accepted, today, evidence):
    """A plain sentence where the proposal carries evidence for the difference, otherwise None."""
    if key == "reports" and isinstance(accepted, dict) and isinstance(today, dict):
        untested = {name.strip() for line in evidence for found in UNTESTED.findall(line) for name in found.split(",")}
        said = [f"{name} has no test" if name in untested else f"today's proposal has no report group for {name}"
                for name in sorted(groups_of(accepted) - groups_of(today))]
        said += [f"{name} has a test now, so a report group for it is proposed" for name in sorted(groups_of(today) - groups_of(accepted))]
        return "; ".join(said) or None
    if table == "classification" and key == "documentation_files" and "CHANGELOG.md" in (today or []) \
            and "CHANGELOG.md" not in (accepted or []):
        return "CHANGELOG.md exists in this repository, so a task may change it"
    if table == "classification" and key == "source_extensions":
        return next((line for line in evidence if line.startswith("resource files")), None)
    return None


def table_differences(table, loc_accepted, loc_today, accepted, today, evidence):
    found = []
    for key in sorted(set(accepted) | set(today)):
        # Compare [quality] settings only once. Nested tables and owner policy have their own scope.
        if table == "quality" and key not in QUALITY_FIELDS:
            continue
        if key in accepted and key in today and accepted[key] == today[key]:
            continue
        found.append({"table": table, "key": key, "in_accepted": key in accepted, "in_today": key in today,
                      "accepted": accepted.get(key), "today": today.get(key), "loc_accepted": loc_accepted,
                      "loc_today": loc_today, "why": why(table.split("[")[0], key, accepted.get(key),
                                                         today.get(key), evidence)})
    return found


def compare(accepted, today, evidence):
    """The differences and the named commands found on only one side of the comparison."""
    mine, new = entries_of(accepted), entries_of(today)
    old_installs = [(key, value) for key, value in mine.items()
                    if key not in new and key[0] == "quality.prepare" and key[1] in INSTALL_STEPS]
    new_installs = [(key, value) for key, value in new.items()
                    if key not in mine and key[0] == "quality.prepare" and key[1] in INSTALL_STEPS]
    pair = (old_installs[0], new_installs[0]) if len(old_installs) == 1 and len(new_installs) == 1 else None
    paired_old = {pair[0][0]} if pair else set()
    paired_new = {pair[1][0]} if pair else set()
    found = []
    for (table, name), (index, entry) in new.items():
        if (table, name) in mine:
            old_index, old_entry = mine[table, name]
            found += table_differences(f"{table}[{name}]", (table, old_index), (table, index),
                                       old_entry, entry, evidence)
        elif (table, name) in paired_new:
            (_, old_name), (old_index, old_entry) = pair[0]
            found += table_differences(f"{table}[{old_name}]", (table, old_index), (table, index),
                                       old_entry, entry, evidence)
    for table in TABLES:
        found += table_differences(table, (table, 0), (table, 0), dig(accepted, table), dig(today, table), evidence)
    kept = [key for key in mine if key not in new and key not in paired_old]
    added = {key: entry for key, (_, entry) in new.items() if key not in mine and key not in paired_new}
    return found, kept, added


def segment(lines, header, nth):
    """The first and one past the last line of the nth table or array entry called header, or None."""
    seen, start = -1, None
    for number, line in enumerate(lines):
        found = HEADER.match(line)
        if not found:
            continue
        if start is not None:
            return start, number
        if re.sub(r"\s+", "", found.group(2)) == header and (found.group(1) == "[[") == (header in ARRAYS):
            seen += 1
            start = number if seen == nth else None
    return (start, len(lines)) if start is not None else None


class Assignment(NamedTuple):
    number: int
    indent: str
    text: str
    comment: str


def layout_block(lines, value):
    """Only replace a contiguous generated graph. Leave comments, custom tables and inline TOML intact."""
    if not isinstance(value, list) or not value:
        return None
    first = segment(lines, "quality.module_layout", 0)
    last = segment(lines, "quality.module_layout", len(value) - 1)
    if not first or not last:
        return None
    block = "".join(lines[first[0]:last[1]]).rstrip()
    try:
        if "#" in block or tomllib.loads(block) != {"quality": {"module_layout": value}}:
            return None
    except tomllib.TOMLDecodeError:
        return None
    return Assignment(first[0], "", "\n".join(block.splitlines()), "")


def assignment(lines, header, nth, key, value):
    """A complete single assignment or a contiguous group of generated, uncommented report keys."""
    if header == "quality" and key == "module_layout":
        return layout_block(lines, value)
    place = segment(lines, header, nth)
    if place is None:
        return None
    for number in range(place[0] + 1, place[1]):
        if key == "reports" and isinstance(value, dict) and lines[number].lstrip().startswith("reports."):
            # Never consume an owner's comments, interleaved settings or a partial group.
            block = [line.rstrip("\r\n") for line in lines[number:min(number + len(value), place[1])]]
            indent = block[0][:len(block[0]) - len(block[0].lstrip())]
            expected = [f"reports.{json.dumps(name)} = {json.dumps(path)}" for name, path in value.items()]
            if block != [indent + line for line in expected]:
                return None
            return Assignment(number, indent, "\n".join(expected), "")
        match = re.match(rf"^(\s*){re.escape(key)}\s*=\s*(.*?)\s*$", lines[number].rstrip("\r\n"))
        if not match:
            continue
        body = lines[number].rstrip("\r\n")
        wanted = {key: value}
        try:
            if tomllib.loads(body) != wanted:
                return None
        except tomllib.TOMLDecodeError:
            return None
        cut = len(body)
        for at in (i for i, char in enumerate(body) if char == "#"):
            try:
                if tomllib.loads(body[:at]) == wanted:
                    cut = at
                    break
            except tomllib.TOMLDecodeError:
                continue
        text = re.match(rf"^\s*{re.escape(key)}\s*=\s*(.*?)\s*$", body[:cut]).group(1)
        return Assignment(number, match.group(1), f"{key} = {text}", body[cut:].strip())
    return None


def lines_of(text):
    return text.splitlines(keepends=True)


def frontend_insertion(lines, item):
    """Anchor a missing frontend setting immediately after its explicit table header."""
    from .technologies._jvm_setup import proposed_programs
    field = item["table"], item["key"]
    if field != ("classification", "production_sources") and not (
            field == ("quality", "runtime_programs") and proposed_programs(item["today"])):
        return None
    place = segment(lines, *item["loc_accepted"])
    if not place or not lines[place[0]].endswith("\n"):
        return None
    # A header-shaped line inside a multiline string is not a safe insertion point.
    try:
        tomllib.loads("".join(lines[:place[0] + 1]))
    except tomllib.TOMLDecodeError:
        return None
    return Assignment(place[0] + 1, "", "", "")


def plan(found, accepted_text, today_text):
    """Each difference as a replacement or a suggestion to apply by hand."""
    mine, new = lines_of(accepted_text), lines_of(today_text)
    for item in found:
        key = item["key"]
        old = assignment(mine, *item["loc_accepted"], key, item["accepted"]) if item["in_accepted"] else None
        now = assignment(new, *item["loc_today"], key, item["today"]) if item["in_today"] else None
        item["shown_accepted"] = old.text if old else f"{key} = {json.dumps(item['accepted'])}"
        item["shown_today"] = now.text if now else f"{key} = {json.dumps(item['today'])}"
        if item["table"] == "quality" and key == "module_layout" and not item["in_accepted"]:
            old = Assignment(len(mine), "", "", "")
        elif now and not item["in_accepted"]:
            old = frontend_insertion(mine, item)
        item["writable"] = bool(old and now)
        item["line"] = item["shown_today"] if item["in_today"] else None
        if old and now:
            item["number"] = old.number
            item["length"] = len(old.text.splitlines())
            item["line"] = "\n".join(old.indent + line for line in now.text.splitlines())
            if old.comment:
                item["line"] += "  " + old.comment
    return found


def text_of_difference(item):
    lines = [f"{item['table']} · {item['key']} differs from today's proposal"]
    if item["key"] == "module_layout" and item["writable"] and item["in_accepted"]:
        # An edge change should stand out even in a large reactor.
        old, new = ({row["path"]: row for row in item[side]} for side in ("accepted", "today"))
        for path in sorted(old.keys() | new.keys()):
            before, after = old.get(path, {}), new.get(path, {})
            for key in sorted(before.keys() | after.keys()):
                if before.get(key) == after.get(key):
                    continue
                if key in before:
                    lines.append(f"  - {path} · {key} = {json.dumps(before[key])}")
                if key in after:
                    lines.append(f"  + {path} · {key} = {json.dumps(after[key])}")
        if old == new:
            lines.append("  Module order changed to " + ", ".join(new))
        return "\n".join(lines)
    if item["in_accepted"]:
        lines.extend("  - " + line for line in item["shown_accepted"].splitlines())
    if item["in_today"]:
        lines.extend("  + " + line for line in item["shown_today"].splitlines())
    elif item["in_accepted"]:
        lines.append("  + (today's proposal does not set it)")
    if item["why"]:
        lines.append(f"  because {item['why']}" if not item["why"].startswith("resource") else f"  because: {item['why']}")
    return "\n".join(lines)


def by_hand_text(item):
    where = item["table"].split("[")[0]
    if item["line"]:
        return f"  in [{where}]{' (the entry ' + item['table'].split('[')[1][:-1] + ')' if '[' in item['table'] else ''}: {item['line']}"
    return f"  in [{where}]: remove the line that sets {item['key']}"


def _match_accepted(matches, accepted):
    """Select the unique matching proposal whose named commands match accepted settings."""
    if not isinstance(accepted, dict):
        return None
    accepted_entries = set(entries_of(accepted))
    by_entries = [item for item in matches
                  if (wanted := set(entries_of(tomllib.loads(item["text"])))) and wanted <= accepted_entries]
    return by_entries[0] if len(by_entries) == 1 else None


def _ask_proposal(matches, ask, out):
    out(ui.heading("Multiple build and test configurations match"))
    for number, item in enumerate(matches, 1):
        out(f"  {number}. {item['shape']}")
        for line in item["commands"]:
            out(ui.reference(line) if ui.terminal() else ui.command(line))
    names = [item["shape"].casefold() for item in matches]
    choices = {str(i): item for i, item in enumerate(matches, 1)}
    choices.update({name: item for name, item in zip(names, matches)
                    if names.count(name) == 1 and not name.isdigit()})
    for attempt in range(3):
        answer = ask(ui.prompt_text(f"› Choose a proposal to compare against (1-{len(matches)} or name, Enter to skip):") + " ")
        answer = answer.strip().casefold()
        if answer in choices:
            return choices[answer]
        if answer in {"", "n", "no", "skip"}:
            break
        if attempt < 2:
            out(ui.badge("warn", "Choose a listed proposal or press Enter to skip."))
    return ("skipped", "No proposal selected. Nothing was written.", matches)


def today_of(root, accepted=None, *, ask=None, as_json=False, out=print):
    matches = initialize.run_proposals(root, initialize.candidates(root), initialize.tracked(root))
    if isinstance(matches, str):
        return matches
    if len(matches) == 1:
        return matches[0]
    matched = _match_accepted(matches, accepted)
    if matched is not None:
        return matched
    if ask is not None and not as_json:
        return _ask_proposal(matches, ask, out)
    shapes = ", ".join(item["shape"] for item in matches)
    return ("ambiguous", f"multiple build configurations match ({shapes})", matches)


def reclassifies_tests(root, accepted, proposed):
    """An inference about project layout must never turn an accepted test into production code."""
    old, new = (dig(doc, "classification") for doc in (accepted, proposed))
    if all(old.get(key) == new.get(key) for key in ("test_directories", "test_patterns", "production_sources")):
        return False
    try:
        before = classification.file_rules(old)
        after = classification.file_rules(new)
    except ValueError:
        return True  # cannot rule out losing tests
    return any(before.category(name) == "test" and after.category(name) == "production"
               for name in initialize.tracked(root))


def open_tasks(root, cfg):
    """The IDs of the tasks that are not finished: they need verrun approve ID --baseline once after a change."""
    local = root / cfg["verrun"]["local_directory"]
    found = []
    for directory in sorted((local / "tasks").glob("F[0-9]*")) if (local / "tasks").is_dir() else []:
        try:
            stage = json.loads((local / directory.name / "state.json").read_text()).get("stage")
        except (OSError, ValueError):
            continue
        if stage not in {"CANCELLED", "COMPLETED"}:
            found.append(directory.name)
    return found


def write(root, engine, expected, found, today_text, out):
    """Replace each writable value, check that the file is still what was compared, and load the result."""
    path = root / SHARED
    if (root / ".verrun").is_symlink() or path.is_symlink() or not path.is_file():
        out(f"Not written: {SHARED} is not a regular file.")
        return 1
    before = path.read_bytes()
    if before != expected:
        out(f"Not written: {SHARED} changed after it was compared. Run --review-checks again.")
        return 1
    lines = lines_of(before.decode())
    for item in found:
        if item["writable"]:
            start = item["number"]
            stop = start + item["length"]
            if not item["length"]:
                ending = "\r\n" if lines[start - 1].endswith("\r\n") else "\n"
                if item["key"] == "module_layout":
                    lines.append(ending + item["line"].replace("\n", ending) + ending)
                else:
                    lines[start - 1] += item["line"] + ending
                continue
            end = lines[stop - 1]
            ending = end[len(end.rstrip("\r\n")):]
            # Keep list indices stable for all remaining edits, even when a group grows or shrinks.
            lines[start] = item["line"].replace("\n", ending or "\n") + ending
            for number in range(start + 1, stop):
                lines[number] = ""
    candidate = "".join(lines).encode()
    # Validate the complete candidate configuration against local overrides before touching the file on disk.
    try:
        with tempfile.TemporaryDirectory(prefix="verrun-review-checks-") as folder:
            copy = Path(folder)
            (copy / ".verrun").mkdir(mode=0o700)
            (copy / SHARED).write_bytes(candidate)
            local = root / initialize.LOCAL_FILE
            if local.is_file() and not local.is_symlink():
                (copy / initialize.LOCAL_FILE).write_bytes(local.read_bytes())
            initialize.load_project(copy, engine)
    except Exception as error:
        out(f"Not written: the changed file did not load ({error}). The old content is back.")
        return 1
    if (root / ".verrun").is_symlink() or path.is_symlink() or not path.is_file() or path.read_bytes() != expected:
        out(f"Not written: {SHARED} changed after it was compared. Run --review-checks again.")
        return 1
    atomic_write(path, candidate, path.stat().st_mode & 0o777)
    try:
        initialize.load_project(root, engine)
    except Exception as error:  # defense in depth: if the live checkout still refuses, restore the original
        atomic_write(path, before, path.stat().st_mode & 0o777)
        out(f"Not written: the changed file did not load ({error}). The old content is back.")
        return 1
    return 0


def run(root, engine, *, ask=None, as_json=False, out=print):
    if not as_json:
        out(ui.header("init --review-checks", root, "Compare accepted checks with today's proposal. Nothing is run."))
    code = _review(root, engine, ask, as_json, out)
    if not as_json:
        out(ui.footer("error", "Review aborted", rule=True) if code else ui.footer("ok", "Review complete"))
    return code


def _review(root, engine, ask, as_json, out):
    from .technologies._jvm_coverage import removes_integration_reports
    from .technologies._jvm_workspace import (companion_selector, options_removal_warning, options_warning,
                                             selector_update, standard_selector)
    from .technologies._pom import frontend_report

    path = root / SHARED
    if (root / ".verrun").is_symlink() or path.is_symlink():
        message = f"{SHARED} is a link: Verrun does not change a file through a link."
        out(json.dumps({"error": message}) if as_json else message)
        return 1
    coverage = verification_coverage.repository(root, initialize.candidates(root))
    if not path.is_file() or initialize.context_only(root):
        message = (f"{SHARED} holds no accepted checks yet: run {initialize.command(root, engine)} init first, "
                   "then --review-checks.")
        result = coverage.describe("UNVERIFIED", coverage.problem)
        if not as_json:
            out(verification_coverage.text(result))
        out(json.dumps({"error": message, "verification_coverage": result}) if as_json else message)
        return 1
    expected = path.read_bytes()
    try:
        accepted = tomllib.loads(expected.decode())
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        message = f"{SHARED} could not be read: {error}"
        out(json.dumps({"error": message}) if as_json else message)
        return 1
    accepted_quality = {"checks": [], **accepted.get("quality", {})}
    accepted_checks = accepted_quality["checks"]
    accepted_coverage = deepcopy(coverage)
    verification_coverage.integration_requirements(accepted_coverage, accepted_quality)
    problem = accepted_coverage.setup_problem(accepted_checks)
    result = accepted_coverage.describe("MANUAL CONFIGURATION" if problem else "UNVERIFIED", problem)
    if not as_json:
        out(verification_coverage.text(result))
    # A review of existing settings must never introduce an opt-in integration override.
    if accepted_coverage.skip_override and problem:
        today = problem
    else:
        today = today_of(root, accepted, ask=ask, as_json=as_json, out=out)
    if isinstance(today, tuple):
        kind, reason, matches = today
        if as_json:
            out(json.dumps({
                "proposal": None,
                "reason": reason,
                "choices": [{"shape": item["shape"], "commands": item["commands"]} for item in matches],
                "differences": [],
                "verification_coverage": result,
            }, indent=2))
        elif kind == "skipped":
            out(reason)
        else:
            shapes = ", ".join(item["shape"] for item in matches)
            out(f"Multiple build and test configurations match {SHARED}: ({shapes}). "
                f"Run {initialize.command(root, engine)} init --review-checks in a terminal to choose one.")
        return 0
    if isinstance(today, str):
        message = f"No build and test checks are proposed for this repository: {today}."
        if today.startswith("no installed technology recognises"):
            message += ("\nIf you used a trusted external plugin, restore VERRUN_TECHNOLOGIES "
                        "in this shell and run init --review-checks again.")
        out(json.dumps({"proposal": None, "reason": today, "differences": [],
                        "verification_coverage": result}) if as_json else message)
        return 0
    todays = tomllib.loads(today["text"])
    proposed_checks = todays["quality"]["checks"]
    verification_coverage.integration_requirements(coverage, {**accepted_quality, **todays["quality"]})
    downgrade = coverage.setup_problem(proposed_checks)
    proposed_reports = {c["name"]: c.get("reports", {}) for c in proposed_checks}
    removes_extra = any(verification_coverage.EXTRA_TEST_PATTERN.search(pattern)
                        and pattern not in proposed_reports[c["name"]].values()
                        for c in accepted_checks if c["name"] in proposed_reports
                        for pattern in c.get("reports", {}).values())
    if removes_extra or removes_integration_reports(accepted_checks, proposed_checks):
        downgrade = downgrade or "Today's proposal would remove an accepted integration report group"
    if any(frontend_report(label, pattern) and proposed_reports[c["name"]].get(label) != pattern
           for c in accepted_checks if c["name"] in proposed_reports
           for label, pattern in c.get("reports", {}).items()):
        downgrade = downgrade or "Today's proposal would remove an accepted frontend report group"
    if not downgrade and reclassifies_tests(root, accepted, todays):
        downgrade = "Today's proposal could reclassify accepted tests as production code"
    if downgrade:
        message = downgrade + ". Review the build and report configuration by hand."
        out(json.dumps({"proposal": None, "reason": message, "differences": [],
                        "verification_coverage": result}) if as_json else message)
        return 0
    found, kept, added = compare(accepted, todays, today["evidence"])
    plan(found, expected.decode(), today["text"])
    warning = options_warning(root, accepted)
    for item in found:
        if reason := options_removal_warning(item):
            item.update(writable=False, why=reason, keep=True)
        if ((item["table"], item["key"]) == ("quality.red", "argv") and companion_selector(todays["quality"])
                and not standard_selector(accepted_quality)):
            item.update(writable=False, why="keep the existing custom RED command and review its test filter by hand")
    if any(item["table"] == "quality" and item["key"] == "module_layout" for item in found):
        # The graph, report commands and module inputs describe one build. Never apply a partial change.
        if any(not item["writable"] and item["table"] != "classification" for item in found):
            # The old full checks may already cover every prerequisite. In that case offer
            # just the selector on the existing command, leaving the entire graph untouched.
            selector = selector_update(accepted_quality, todays["quality"])
            for item in found:
                if selector and item["writable"] and (item["table"], item["key"]) == ("quality.red", "argv"):
                    item["today"] = selector
                    item["why"] = "the existing full checks cover these dependencies. Only the RED filter will change"
                    plan([item], expected.decode(), "[quality.red]\nargv = " + json.dumps(selector))
                else:
                    item["writable"] = False
    cfg = initialize.load_project(root, engine)
    if as_json:
        notes = {"warnings": [warning]} if warning else {}
        out(json.dumps({"proposal": today["shape"], "verification_coverage": result, **notes, "differences": [
            {key: item[key] for key in ("table", "key", "accepted", "today", "in_accepted", "in_today", "why", "writable")}
            for item in found], "yours_kept": [name for _, name in kept],
            "only_in_todays_proposal": [name for _, name in added]}, indent=2))
        return 0
    if warning:
        out(ui.badge("warn", warning))
    if not found and not added:
        out("The accepted checks are what init proposes today." + "".join(f"\nYours, kept: {name}" for _, name in kept))
        return 0
    out(ui.wrap(f"Compared {SHARED} with the proposal for {today['shape']}.") + "\n")
    out("\n\n".join(text_of_difference(item) for item in found))
    for table, name in kept:
        out(f"\n{table}[{name}] · yours, kept: today's proposal has no entry by that name in this table.")
    by_hand = [by_hand_text(item) for item in found if not item["writable"] and not item.get("keep")]
    for (table, name), entry in added.items():
        by_hand.append(f"  [[{table}]] name = {json.dumps(name)}: today's proposal includes {json.dumps(entry)}")
    if by_hand:
        out("\nChange by hand:\n" + "\n".join(by_hand))
    writable = [item for item in found if item["writable"]]
    if not writable:
        return 0
    if ask is None:
        out(f"\nNothing was written: nobody can answer here. Run {cli()} init --review-checks in a terminal to change them.")
        return 0
    out("")
    if not ui.ask_yes_no(ask, f"Change these lines in {SHARED}?", out=out):
        out("Nothing was written.")
        return 0
    code = write(root, engine, expected, found, today["text"], out)
    if code:
        return code
    out(f"Written: {len(writable)} line{'s' * (len(writable) > 1)} of {SHARED}.")
    tasks = open_tasks(root, cfg)
    if tasks:
        out("Open tasks need verrun approve ID --baseline once: " + ", ".join(tasks))
    return 0
