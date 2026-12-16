"""verrun check: the project's build checks on the working tree as it stands, with no model and no task.

It answers one question before a task is started: does [quality] say something this machine can run and the
controller can read? The checks run as a GREEN runs them, in a copy of the source. Nothing here is evidence of a
task: no task is read or written, and the logs are kept in one folder that the next run replaces.
"""
from contextlib import redirect_stdout
from pathlib import Path
import shutil
import sys
import tempfile
import time
import xml.etree.ElementTree as ET

from .cli import cli
from .core import Blocked, build_folder_problem, build_output, identity, read_manifest, require, safe_path, snapshot
from .quality import Quality

FOLDER = "check"  # in the local directory, beside the folders of the tasks and never one of them
RED = "not tried: verrun check runs the checks of [[quality.checks]], and [quality.red] needs the test file of a task"
SHOWN = 12  # the names of a list that are printed; --json has them all


def tree_changes(work, names, before, folders):
    """What commands did to the copy they ran in: the source files that are no longer what was copied there, and
    the files left outside the build folders. A task's checks and verrun check hold a copy to the same two rules."""
    after = read_manifest(work, names)[1]
    changed = sorted(name for name in names if after[name] != before[name])
    present = (path.relative_to(work).as_posix() for path in work.rglob("*") if path.is_file() or path.is_symlink())
    return changed, sorted(name for name in present if name not in names and not build_output(name, folders))


class TreeQuality(Quality):
    """The checks as GREEN runs them. The second run a GREEN makes of the approved source, to see whether a test
    outside the task failed there too, is left out: here there is no candidate, only the tree."""

    def baseline(self, check, before, evidence, runtime):
        return None


def suites(folder):
    """The report files of one group as they were collected, and the suite names those reports write."""
    files = sorted(path for path in folder.iterdir() if path.is_file()) if folder.is_dir() else []
    names = []
    for path in files:
        root = ET.parse(path).getroot()
        names += [suite.get("name", "") for suite in ([root] if root.tag == "testsuite" else root.findall("testsuite"))]
    return [path.name for path in files], list(dict.fromkeys(names))


def group(check, label, counts, evidence):
    """One group of reports of a check that ran: what was read, and in plain words why it does not pass."""
    files, names = suites(evidence / (f"{check['name']}-" + label.replace("/", "-")))
    problem = (f"no report matched {check['reports'][label]}" if not files else
               "the reports ran no test" if not counts["tests"] else
               f"{counts['skipped']} skipped: a skipped test has not passed" if counts["skipped"]
               and not counts["failures"] and not counts["errors"] else None)
    return {"label": label, "pattern": check["reports"][label], "files": files, **counts, "suites": names,
            "problem": problem}


def entry(record, check, evidence):
    if "reason" in record:
        return {"name": record["gate"], "ran": False, "passed": False, "reason": record["reason"]}
    groups = [group(check, label, counts, evidence) for label, counts in record["reports"].items()]
    return {"name": record["gate"], "ran": True, "passed": bool(record["passed"]), "exit_code": record["exit_code"],
            "seconds": record["seconds"], "command": record["command"], "jdk": record.get("jdk"),
            "printed_expected_output": record.get("expected_output"),
            "could_not_fetch": bool(record.get("environment_failure")), "groups": groups,
            "failures": record["failure_details"]}


def run(root, cfg, local, cache, *, quiet=False):
    """Copy the working tree, run every configured check in the copy, and say what each did. quiet: the lines a
    running check prints go to standard error, so that standard output can hold one JSON document."""
    options = cfg["quality"]
    folders = options["build_directories"]
    base = identity(root, cfg)
    names = set(base["manifest"])
    found = {"root": str(root), "source_files": len(names), "source_problem": build_folder_problem(names, folders),
             "checks": [], "changed_source_files": [], "written_outside_build_directories": [], "stopped": None,
             "red": RED, "logs": None, "seconds": 0.0, "passed": False}
    if found["source_problem"]:
        return found
    home = safe_path(local, FOLDER)
    home.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="run-", dir=home) as temporary:
        work, evidence = Path(temporary) / "tree", Path(temporary) / "logs"
        evidence.mkdir()
        snapshot(root, work, base)
        require(identity(root, cfg) == base, "Source changed during copying")
        before = read_manifest(work, names)[1]
        quality = TreeQuality(cfg, cache)
        try:
            with redirect_stdout(sys.stderr if quiet else sys.stdout):
                records = quality.green({"production_changed": True}, work, evidence, Path(temporary) / "none", {})
        except Blocked as error:
            records, found["stopped"] = [], str(error)
        checks = {check["name"]: check for check in options["checks"]}
        found["checks"] = [entry(record, checks[record["gate"]], evidence) for record in records
                           if record["gate"] in checks]
        found["changed_source_files"], found["written_outside_build_directories"] = tree_changes(
            work, names, before, folders)
        # One folder of logs, replaced by every run: the output of each command and the reports that were read.
        kept = home / "logs"
        shutil.rmtree(kept, ignore_errors=True)
        shutil.move(evidence, kept)
    found["logs"] = kept.relative_to(root).as_posix()
    found["seconds"] = round(time.monotonic() - started, 1)
    found["passed"] = bool(found["checks"]) and all(item["passed"] for item in found["checks"]) and not (
        found["stopped"] or found["changed_source_files"] or found["written_outside_build_directories"])
    return found


def listed(names):
    return ", ".join(names[:SHOWN]) + (f" and {len(names) - SHOWN} more" if len(names) > SHOWN else "")


def check_lines(item):
    if not item["ran"]:
        return [f"  {item['name']}  not run · {item['reason']}"]
    lines = [f"  {item['name']}  {'passed' if item['passed'] else 'FAILED'} · exit {item['exit_code']} · "
             f"{item['seconds']}s" + (f" · {item['jdk']}" if item["jdk"] else "")]
    if item["could_not_fetch"]:
        lines.append("    Maven could not fetch an artifact: a task would stop here for you, not for a writer")
    if item["printed_expected_output"] is False:
        lines.append("    the command did not print the text its output setting requires")
    for found in item["groups"]:
        counted = (f"{found['tests']} tests · {found['failures'] + found['errors']} failed · {found['skipped']} skipped"
                   f" · {len(found['files'])} report file{'' if len(found['files']) == 1 else 's'}")
        lines.append(f"    {found['label']}: {found['problem'] or counted}"
                     + (f" ({counted})" if found["problem"] and found["files"] else ""))
        if found["suites"]:
            lines.append(f"      suites: {listed(found['suites'])}")
    for failed in item["failures"][:SHOWN]:
        lines.append(f"    failed: {failed.get('suite') or ''} · {failed['test']} ({failed.get('type') or failed['kind']})"
                     + (f": {failed['message']}" if failed.get("message") else ""))
    return lines


def text(found):
    lines = [f"Verrun check · {found['root']}",
             "The checks of [quality] on a copy of the working tree: no model call, no task, no RED or GREEN evidence.",
             "", "Source",
             f"  {found['source_files']} files copied" if not found["source_problem"] else
             "  NOT USABLE · " + found["source_problem"]]
    if found["source_problem"]:
        return "\n".join([*lines, "", "Result: FAILED · no check was run", "", "Next",
                          f"  Move the file or change build_directories, then: {cli()} check"])
    lines += ["", "Checks", *(line for item in found["checks"] for line in check_lines(item))]
    if found["stopped"]:
        lines.append(f"  stopped: {found['stopped']}")
    lines += ["", "Files",
              "  Written outside build_directories: " + (listed(found["written_outside_build_directories"]) or "none"),
              "  Source files changed by a check: " + (listed(found["changed_source_files"]) or "none"),
              "", "RED", "  " + found["red"],
              "", f"Logs: {found['logs']} (replaced by the next run)",
              f"Result: {'PASSED' if found['passed'] else 'FAILED'} · {found['seconds']}s"]
    return "\n".join(lines)
