"""verrun check: the project's build checks on the working tree as it stands, with no model and no task.

It answers one question before a task is started: does [quality] say something this machine can run and the
controller can read? The checks run as a GREEN runs them, in a copy of the source. Nothing here is evidence of a
task: no task is read or written, and the logs are kept in one folder that the next run replaces.
"""
from contextlib import contextmanager, redirect_stdout
import fcntl
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import xml.etree.ElementTree as ET

from . import baseline_cache, checkpoints, precheck_cache, readiness, ui, verification_coverage
from .build_execution import setup_digest
from .cli import cli
from .evidence.groups import report_key
from .core import (Blocked, VerrunError, build_folder_problem, build_output, enumerate_source, git_read,
                   identity, read_manifest, require, safe_path, snapshot)
from .quality import Quality, only_skipped
from .build_profiles import fetcher
from .verification import skips

FOLDER = "check"  # in the local directory, beside the folders of the tasks and never one of them
RED = "not tried: verrun check runs the checks of [[quality.checks]], and [quality.red] needs the test file of a task"
EMPTY_GROUP = ("no report matched", "the reports ran no test")  # a group the owner may not have meant to ask for
SHOWN = 12  # the names of a list that are printed; --json has them all


def tree_changes(work, names, before, folders):
    """What commands did to the copy they ran in: the source files that are no longer what was copied there, and
    the files left outside the build folders. A task's checks and verrun check hold a copy to the same two rules."""
    after = read_manifest(work, names)[1]
    changed = sorted(name for name in names if after[name] != before[name])
    present = (path.relative_to(work).as_posix() for path in work.rglob("*") if path.is_file() or path.is_symlink())
    return changed, sorted(name for name in present if name not in names and not build_output(name, folders))


def validate_permit(quality, root, cfg, task_id, operation):
    """Check the executor's identity and the calling workflow's independently of one another."""
    quality.check_permit(operation)
    quality.permit.validate(root=root, task_id=task_id, setup=setup_digest(cfg),
                            mode=quality.execution.mode, operation=operation)


class TreeQuality(Quality):
    """The checks as GREEN runs them, each remembered as it finishes: when a later check stops the run, what the
    earlier ones did is still shown. A check that uses what another built runs in a copy GREEN makes and removes,
    so the files of each folder are compared right after the check that ran there."""

    def __init__(self, cfg, cache, names, before, *, subrun=None):
        if subrun is None:
            super().__init__(cfg, cache)
        else:
            super().__init__(cfg, subrun.cache, root=subrun.root, task_id=subrun.task_id,
                             permit=subrun.permit, execution=subrun.execution, require_permit=subrun.require_permit)
            self.attended, self.cancel = subrun.attended, subrun.cancel
            self.integration_patterns = subrun.integration_patterns
        self.names, self.before = names, before
        self.finished, self.changed, self.written = [], set(), set()

    def baseline(self, check, before, evidence, runtime):
        """The second run a GREEN makes of the approved source, to see whether a test outside the task failed
        there too, is left out: here there is no candidate, only the tree."""
        return None

    def check(self, check, directory, evidence, runtime, name=None):
        try:
            record = super().check(check, directory, evidence, runtime, name)
            self.finished.append(record)
            return record
        finally:
            self.compare(directory)

    def compare(self, directory):
        changed, written = tree_changes(directory, self.names, self.before, self.cfg["quality"]["build_directories"])
        self.changed.update(changed)
        self.written.update(written)


@contextmanager
def one_run(home):
    """One verrun check at a time in a repository: they share the folder of logs. What a run that was killed left
    behind is removed by the next one."""
    with open(home / "lock", "w") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise Blocked(f"Another {cli()} check is running in this repository") from None
        for left in home.glob("run-*"):
            shutil.rmtree(left, ignore_errors=True)
        yield


def suites(folder):
    """The report files of one group as they were collected, and the suite names those reports write."""
    files = sorted(path for path in folder.iterdir() if path.is_file()) if folder.is_dir() else []
    names = []
    for path in files:
        root = ET.parse(path).getroot()
        names += [suite.get("name", "") for suite in ([root] if root.tag == "testsuite" else root.findall("testsuite"))]
    return [path.name for path in files], list(dict.fromkeys(names))


def group(check, label, counts, evidence, suite_names=None, *, allow_skipped=False):
    """One group of reports of a check that ran: what was read, and in plain words why it does not pass."""
    key = report_key(check["name"], label)
    folder = evidence / key
    if suite_names is None:
        files, names = suites(folder)
    else:
        # Use the validated names, never reinterpret redacted log bytes as a report.
        files = sorted(p.name for p in folder.iterdir() if p.is_file()) if folder.is_dir() else []
        names = suite_names.get(key, [])
    problem = (f"no report matched {check['reports'][label]}" if not files else
               "the reports ran no test" if not counts["tests"] else
               f"{counts['skipped']} skipped: a skipped test has not passed" if counts["skipped"]
               and not allow_skipped and not counts["failures"] and not counts["errors"] else None)
    return {"label": label, "pattern": check["reports"][label], "files": files, **counts, "suites": names,
            "problem": problem, **({"skips_allowed": True} if allow_skipped and counts["skipped"] else {})}


def entry(record, check, evidence, suite_names=None):
    if "reason" in record:
        # A JDK that is not installed and not required: a GREEN counts that check as passed, and so does this.
        return {"name": record["gate"], "ran": False, "passed": bool(record["passed"]), "reason": record["reason"]}
    groups = [group(check, label, counts, evidence, suite_names, allow_skipped=record.get("skips_allowed") is True)
              for label, counts in record["reports"].items()]
    return {"name": record["gate"], "ran": True, "passed": bool(record["passed"]), "exit_code": record["exit_code"],
            "seconds": record["seconds"], "command": record["command"], "jdk": record.get("jdk"),
            "printed_expected_output": record.get("expected_output"),
            **({"binary_evidence": record["binary_evidence"]} if "binary_evidence" in record else {}),
            "could_not_fetch": bool(record.get("environment_failure")), "groups": groups,
            "failures": record["failure_details"],
            **({"integration_status": record["integration_status"]} if "integration_status" in record else {})}


def report_problem(coverage, checks, records):
    """Explain observed outcomes without treating reports from a failed check as proof."""
    groups = [group for item in checks for group in item.get("groups", ())]
    if failure := verification_coverage.first_failure(records):
        unmatched = sorted({group["pattern"] for group in groups if not group["files"]})
        return failure + (" · No report matched " + ", ".join(unmatched) if unmatched else "")
    skipped = [group for group in groups if group["skipped"]]
    if not skipped or not all(record["passed"] or only_skipped(record) for record in records):
        return None
    # A later check may not have run after the first skipped test.
    received = {group["pattern"] for group in groups if group["files"] and group["tests"]}
    if set(coverage.required.values()) - received:
        return None
    total = sum(group["skipped"] for group in skipped)
    counts = ", ".join(f"{group['skipped']} in {group['label']}" for group in skipped)
    return f"{total} skipped test{'' if total == 1 else 's'} · {counts}"


def source_identity(root, cfg):
    """A starter can be checked before its first commit. It cannot seed a task checkpoint."""
    try:
        git_read(root, "rev-parse", "--verify", "--quiet", "HEAD")
    except subprocess.CalledProcessError as error:
        if error.returncode != 1:
            raise Blocked("The working tree could not be read. Run check inside a Git repository.") from None
        names, extras = enumerate_source(root, cfg)
        fingerprint, manifest = read_manifest(root, names)
        return {"commit": None, "untracked": extras, "fingerprint": fingerprint, "manifest": manifest}
    return identity(root, cfg)


def run(root, cfg, local, cache, *, quiet=False, quality=None, task_id=None):
    """Copy the working tree, run every configured check in the copy, and say what each did. quiet: the lines a
    running check prints go to standard error, so that standard output can hold one JSON document."""
    if quality is not None:
        validate_permit(quality, root, cfg, task_id, "probe")
        validate_permit(quality, root, cfg, task_id, "check")
    options = cfg["quality"]
    folders = options["build_directories"]
    base = source_identity(root, cfg)
    names = set(base["manifest"])
    found = {"root": str(root), "source_files": len(names), "source_problem": build_folder_problem(names, folders),
             "checks": [], "changed_source_files": [], "written_outside_build_directories": [], "stopped": None,
             "red": RED, "logs": None, "seconds": 0.0, "passed": False, "readiness": None}
    if found["source_problem"]:
        found["verification_coverage"] = verification_coverage.Coverage().describe("UNVERIFIED",
                                                                                  found["source_problem"])
        return found
    home = safe_path(local, FOLDER)
    home.mkdir(parents=True, exist_ok=True)
    kept = home / "logs"
    require(not kept.is_symlink(), f"{kept.relative_to(root).as_posix()} is a link: remove it")
    started, began = time.monotonic(), readiness.moment()
    with one_run(home), tempfile.TemporaryDirectory(prefix="verrun-workspace-check-") as temporary:
        # An interrupted or failed retry invalidates the previous pass, even for identical inputs.
        readiness.location(local).unlink(missing_ok=True)
        proof = None
        work, evidence = Path(temporary) / "tree", Path(temporary) / "logs"
        evidence.mkdir()
        try:
            snapshot(root, work, base)
            require(source_identity(root, cfg) == base, "Source changed during copying")
            copied = {name for name, info in base["manifest"].items() if info["kind"] != "M"}
            coverage = verification_coverage.repository(work, copied)
            integration = verification_coverage.integration_requirements(coverage, options)
            setup_problem = coverage.setup_problem(options["checks"])
            quality = TreeQuality(cfg, cache, names, read_manifest(work, names)[1],
                                  subrun=quality.subrun() if quality is not None else None)
            if integration:
                quality.integration_patterns = set(coverage.required.values())
            key, stamp = (None, None) if setup_problem else precheck_cache.inputs(root, cfg, base, quality)
            checks = {check["name"]: check for check in options["checks"]}
            records = []
            if setup_problem:
                found["stopped"] = setup_problem
            else:
                try:
                    with redirect_stdout(ui.progress_stream(quiet)):
                        records = quality.green({"production_changed": True}, work, evidence, Path(temporary) / "none", {})
                except VerrunError as error:
                    # Keep completed checks when a later command or report could not be read.
                    records, found["stopped"] = quality.finished, str(error)
            # Preparation can stop the build before the first named check. Retain its failure so that
            # the previous passing readiness record cannot outlive a failed run on the same source.
            for record in records:
                if record["gate"] not in checks and not record["passed"]:
                    found["stopped"] = found["stopped"] or record.get("reason") or f"{record['gate']} failed"
                    break
            found["checks"] = [entry(record, checks[record["gate"]], evidence, quality.suite_names) for record in records
                               if record["gate"] in checks]
            evidence_problem = None if setup_problem else verification_coverage.evidence_problem(
                coverage, found["checks"], checks)
            if evidence_problem and all(item["passed"] for item in found["checks"]):
                found["stopped"] = found["stopped"] or evidence_problem
            integration_status = None
            if integration:
                if setup_problem:
                    integration_status, problem = "CONFIGURATION_REQUIRED", setup_problem
                elif (found["stopped"] or "").startswith(("ENVIRONMENT_FAILURE:", "MISSING_EVIDENCE:")):
                    integration_status, problem = found["stopped"].split(": ", 1)
                else:
                    integration_status, problem = verification_coverage.task_evidence(
                        coverage, options["checks"], records, evidence)
                if problem:
                    reason = None
                    if integration_status == "MISSING_EVIDENCE" and not found["stopped"]:
                        reason = report_problem(coverage, found["checks"], records)
                    found["stopped"] = reason or f"{integration_status}: {problem}"
            try:
                quality.compare(work)
            except VerrunError as error:
                found["stopped"] = found["stopped"] or str(error)
            found["changed_source_files"] = sorted(quality.changed)
            found["written_outside_build_directories"] = sorted(quality.written)
            if (key and not found["stopped"] and (key, stamp) != precheck_cache.inputs(root, cfg, base, quality)):
                found["stopped"] = "Build tools or policy changed during the checks. Run the checks again."
            if not found["stopped"] and source_identity(root, cfg) != base:
                found["stopped"] = "Source changed during the checks. Run the checks again."
            if (key and not found["stopped"] and not quality.changed and not quality.written
                    and quality.inventories and len(found["checks"]) == len(checks)
                    and checkpoints.reusable({"records": records}, "green")
                    and all(skips.consistent(r) for r in records)
                    and all(skips.passing_group(g) for r in records for g in r.get("reports", {}).values())):
                baseline_cache.store(local / "cache/baseline", key, evidence, quality.inventories)
                proof = precheck_cache.proof(stamp, options["checks"], quality.inventories)
        finally:
            # One folder of logs, replaced by every run: the output of each command and the reports that were read.
            shutil.rmtree(kept, ignore_errors=True)
            shutil.move(evidence, kept)
        found["logs"] = kept.relative_to(root).as_posix()
        found["seconds"] = round(time.monotonic() - started, 1)
        found["passed"] = bool(found["checks"]) and all(item["passed"] for item in found["checks"]) and not (
            found["stopped"] or found["changed_source_files"] or found["written_outside_build_directories"])
        reported = any(verification_coverage.clean_group(group)
                       for item in found["checks"] for group in item.get("groups", ()))
        status = "MANUAL CONFIGURATION" if setup_problem else "VERIFIED" if found["passed"] and reported else "UNVERIFIED"
        if integration_status and integration_status != "VERIFIED":
            status = integration_status
        found["verification_coverage"] = coverage.describe(status, found["stopped"] if integration else
                                                           setup_problem or evidence_problem)
        if base["commit"] and (found["checks"] or found["stopped"]):
            written = readiness.write(local, cfg, base, found, began, readiness.moment(),
                                      precheck=proof if status == "VERIFIED" else None)
            found["readiness"] = written.relative_to(root).as_posix()
    return found


def listed(names):
    return ", ".join(names[:SHOWN]) + (f" and {len(names) - SHOWN} more" if len(names) > SHOWN else "")


def header(root, cfg):
    checks = ", ".join(item["name"] for item in cfg["quality"]["checks"])
    modules = cfg["quality"].get("modules", [])
    count = f" · {len(modules)} modules" if modules else ""
    return "\n" + ui.header("check", root, f"Workspace build · {checks}{count} · working tree copy · no model call") + "\n"


def check_lines(item, *, badges=False):
    if not item["ran"]:
        return [f"  {item['name']}  not run · {item['reason']}"
                + (" (not required: require_all_java_versions is false)" if item["passed"] else "")]
    state = "passed" if item["passed"] else "FAILED"
    if badges:
        state = ui.badge("ok" if item["passed"] else "error", state)
    lines = [f"  {item['name']}  {state} · exit {item['exit_code']} · "
             f"{item['seconds']}s" + (f" · {item['jdk']}" if item["jdk"] else "")]
    if item.get("integration_status") == "ENVIRONMENT_FAILURE":
        lines.append("    ENVIRONMENT_FAILURE · Docker or Testcontainers is unavailable")
    elif item["could_not_fetch"]:
        lines.append(f"    {fetcher(item)} could not fetch an artifact: a task would stop here for you, not for a writer")
    if item["printed_expected_output"] is False:
        lines.append("    the command did not print the text its output setting requires")
    if not item["groups"]:
        lines.append("    no test report asked for: the exit code decides")
    width = max((len(group["label"]) for group in item["groups"]), default=0)
    for failed in item["failures"][:SHOWN]:
        lines.append(f"    failed: {failed.get('suite') or ''} · {failed['test']} ({failed.get('type') or failed['kind']})"
                     + (f": {failed['message']}" if failed.get("message") else ""))
    for found in item["groups"]:
        counted = (f"{found['tests']} test{'' if found['tests'] == 1 else 's'} · "
                   f"{found['failures'] + found['errors']} failed · {found['skipped']} skipped"
                   f" · {len(found['files'])} report file{'' if len(found['files']) == 1 else 's'}")
        label = found["label"] + ":"
        lines.append(f"    {label:<{width+1}} {found['problem'] or counted}"
                     + (f" ({counted})" if found["problem"] and found["files"] else ""))
        if found["suites"]:
            lines.append(ui.muted(ui.wrap(f"suites: {listed(found['suites'])}", indent=" " * (width + 6))))
    return lines


def text(found):
    lines = [""]
    coverage = found.get("verification_coverage")
    test_failed = any(item.get("failures") for item in found["checks"])
    test_skipped = any(group["skipped"] for item in found["checks"] for group in item.get("groups", ()))
    failure_first = coverage and coverage["status"] == "MISSING_EVIDENCE" and (test_failed or test_skipped)
    if coverage and not failure_first:
        lines += [verification_coverage.text(coverage), ""]
    lines += [ui.heading("Source"), "  Workspace only · no model call, no task, no RED or GREEN evidence",
             f"  {found['source_files']} files copied" if not found["source_problem"] else
             "  NOT USABLE · " + found["source_problem"]]
    if found["source_problem"]:
        return "\n".join([*lines, "", "Move the file or change build_directories, then run",
                          ui.command(f"{cli()} check"), ui.footer("error", "Check failed", "no check was run", rule=True)])
    lines += ["", ui.heading("Checks"), *(line for item in found["checks"] for line in check_lines(item, badges=True))]
    if failure_first:
        lines += ["", verification_coverage.text({**coverage, "problem": None})]
    if found["stopped"]:
        lines.append(f"  stopped: {found['stopped']}")
    lines += ["", ui.heading("Files"),
              "  Written outside build_directories: " + (listed([ui.path(p) for p in found["written_outside_build_directories"]]) or "none"),
              "  Source files changed by a check: " + (listed([ui.path(p) for p in found["changed_source_files"]]) or "none"),
              "", ui.heading("RED"), "  not tried (runs per task with [quality.red] and the task's test file)",
              "", f"Logs  {ui.path(found['logs'])} (replaced by the next run)", ""]
    total = sum(group["tests"] for item in found["checks"] for group in item.get("groups", ()))
    summary = f"{total} test{'s' if total != 1 else ''} · {found['seconds']}s"
    if found["passed"]:
        if test_skipped:
            skipped = sum(group["skipped"] for item in found["checks"] for group in item.get("groups", ()))
            summary = f"{total - skipped} executed · {skipped} skipped (allowed) · {found['seconds']}s"
        lines += [ui.footer("ok", "Check passed", summary), "", ui.heading("Next")]
        if found["readiness"]:
            lines.append(ui.cmd_block([(f"{cli()} suggest", "propose up to 3 small tasks"),
                                       (f'{cli()} new "Describe a small change"', "start a task")]))
        else:
            lines += ["  Make the first commit, then run this check again to save the baseline.",
                      ui.command(f"{cli()} check")]
        return "\n".join(lines)
    if not test_failed and any((group.get("problem") or "").startswith(EMPTY_GROUP)
                               for item in found["checks"] for group in item.get("groups", ())):
        lines += ["The checks may differ from today's proposal.", ui.command(f"{cli()} init --review-checks")]
    lines.append(ui.footer("error", "Check failed", summary, rule=True))
    return "\n".join(lines)
