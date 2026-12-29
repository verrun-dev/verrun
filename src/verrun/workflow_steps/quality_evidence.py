"""The verification evidence the final reviewer reads: which recorded run counts, and how it is worded.

`quality_summary` is the entry. It reads in this order:

1. `RecordedRuns` picks one passed run per stage for an exact candidate, from the live gate history or from
   a reusable checkpoint of the same inputs. Never a mix of attempts.
2. `verified_green` holds that GREEN run to the checks, diff checks and logs the task requires.
3. `green_lines` and `before_fix_lines` word the result: GREEN first, then what ran before the fix
   (characterisation on the preserve route, the approved RED on the RED route).

Every function takes the workflow as `flow` and changes nothing in it. The lines of a single check go through
`flow.gate_line` and `flow.red_line`, so the workflow stays the place that decides how a check is labelled.
"""
import json

from .. import checkpoints
from .. import verification_coverage as coverage
from ..core import json_sha, require, safe_path
from ..quality import Quality, required


class RecordedRuns:
    """The quality runs of one task, one batch per run, and the choice of the run that counts."""

    def __init__(self, flow):
        self.flow = flow
        self.real = isinstance(flow.quality, Quality)
        self.batches = {}  # one quality run each, in the order they ran
        for record in flow.data["gates"]:
            self.batches.setdefault((record.get("candidate"), str(record.get("evidence") or "")), []).append(record)

    def passed(self, stage, fingerprint, checkpoint_fingerprint, suite=None):
        """The latest run of the stage where every check passed, as ((candidate, folder), records), or None.

        `fingerprint` is the candidate the live history must name, None for any. `checkpoint_fingerprint` is the
        candidate the checkpoint of the current runtime and policy was made for."""
        flow, real = self.flow, self.real
        if suite == "characterisation" and (flow.data.get("refinement") or {}).get("test_moves"):
            flow = flow.characterisation_view()

        def matches(key, records, expected):
            identity, folder = key
            return (identity and folder.startswith(f"{stage}-evidence-")
                    and (expected is None or identity == expected) and all(record["passed"] for record in records))

        if real and (flow.auto or flow.quality.require_permit or flow.quality.permit is not None):
            flow.require_build(flow.quality, "probe")
        runtime = flow.quality.runtime_identity(flow.root) if real else None
        accepted = flow.data.get("red_tests") if stage == "green" and flow.red_route() else None
        identity = checkpoints.key(stage, flow.data["baseline"]["commit"], checkpoint_fingerprint,
                                   flow.cfg["quality"], runtime, flow.data["policy_hash"], accepted=accepted, suite=suite)
        checkpoint = flow.data.get("quality_checkpoints", {}).get(identity)
        for key, records in reversed(self.batches.items()):
            if matches(key, records, fingerprint):
                if real:
                    require(checkpoint and key[0] == checkpoint_fingerprint,
                            "No current runtime and policy checkpoint")
                    checked = flow.checked_quality_records(checkpoint, stage=stage, candidate=key[0],
                                                           passing=not any(r.get("missing") for r in records))
                    require(checked == records, "Live verification records differ from the checkpoint")
                return key, records

        # A new approval clears the gate history. Only a reusable checkpoint of these exact inputs can supply it.
        if checkpoints.current(checkpoint, flow.data["policy_hash"]) and checkpoints.reusable(checkpoint, stage):
            records = flow.checked_quality_records(checkpoint, stage=stage, candidate=checkpoint_fingerprint)
            key = records[0]["candidate"], records[0]["evidence"]
            if matches(key, records, checkpoint_fingerprint):
                return key, records
        return None


def verified_green(flow, runs, candidate):
    """The GREEN run of the verified candidate as (folder, records, diff checks), or a refusal.

    It is complete when it has every required check once, a diff check per edit and the saved logs, and
    when a task that needs integration evidence has it."""
    green = runs.passed("green", candidate, candidate)
    require(green, "The final review needs the GREEN evidence of the verified candidate; inspect the local evidence")
    (_, folder), records = green
    names = [record["gate"] for record in records]
    diffs = sum(name.startswith("DIFF-") for name in names)
    directory = safe_path(flow.state.directory, folder)
    edits = flow.data["edits"]
    migration = flow.migration_gate(edits)
    if integration := flow.integration_coverage(edits, migration=migration):
        checks = [check for check in flow.cfg["quality"]["checks"] if required(check, flow.task)]
        require(not (problem := integration.setup_problem(checks)), f"CONFIGURATION_REQUIRED: {problem}")
        status, problem = coverage.task_evidence(integration, checks, records, directory)
        require(coverage.INTEGRATION_GATE in names and status == "VERIFIED",
                f"MISSING_EVIDENCE: {problem or 'integration verification gate is missing'}")
    complete = len(names) == len(set(names)) and directory.is_dir()
    if runs.real:
        options = flow.cfg["quality"]
        expected = {check["name"] for check in options["checks"] if required(check, flow.task)}
        expected.update(entry["name"] for entry in options.get("derived", []))
        complete = complete and expected <= set(names) and diffs == len(flow.data["edits"]) and all(
            (directory / f"{record['gate']}.stdout.log").is_file() for record in records if record.get("command"))
    require(complete, f"GREEN evidence {folder} is missing or inconsistent with the verified candidate; "
                      "inspect the local evidence")
    return folder, records, diffs


def green_lines(flow, candidate, folder, records, diffs, real):
    """The passed GREEN in words: each check, the totals, and what it says about RED and the baseline."""
    lines = [f"GREEN of the verified candidate {candidate[:12]}, full logs in {folder}:",
             f"Diff checks (git diff --check per changed file): {diffs} passed"]
    lines += [flow.gate_line(record, real) for record in records if not record["gate"].startswith("DIFF-")]
    counted = [record for record in records if type(record.get("tests")) is int]
    if counted:
        totals = [sum(record.get(key) if type(record.get(key)) is int else 0 for record in counted)
                  for key in ("failures", "errors", "skipped")]
        lines.append("Failed, erroring and skipped tests across these checks: "
                     f"{totals[0]}, {totals[1]}, {totals[2]}; GREEN passes only when all three are 0.")
    else:
        lines.append("No check in this GREEN reported test counts.")
    accepted = next((record["accepted_red"] for record in records if type(record.get("accepted_red")) is int), None)
    if accepted:
        lines.append(f"RED tests that passed in this GREEN: {accepted}")
    for record in records:
        if control := record.get("negative_red"):
            lines.append(f"Negative RED after GREEN: {control['accepted']} accepted regressions fail again "
                         "on original production code.")
        for reduced in record.get("baseline_inventory", {}).get("reduced", []):
            lines.append("Baseline test inventory: fewer runs (review required): " + json.dumps(reduced, sort_keys=True))
    return lines


def before_fix_lines(flow, runs, green_records):
    """What the tests showed before the change, by route: characterisation, the approved RED, or neither."""
    lines = []
    red_route = flow.red_route()
    red = None
    if red_route:
        tests = flow.tests_in_red()
        test_candidate = json_sha({"baseline": flow.data["baseline"]["fingerprint"], "edits": tests})
        # The live history records the accepted RED. If it was cleared, only these pre-fix inputs can supply it.
        red = runs.passed("red", None, test_candidate)
    if flow.preserve_route():
        before = None
        if flow.test_route() and flow.needs_characterisation():
            fingerprint = flow.characterisation_hash()
            before = runs.passed("green", fingerprint, fingerprint, suite="characterisation")
            require(before, "Missing characterisation evidence for the approved tests")
            lines.append(f"Characterisation on original production code passed. Full logs in {before[0][1]}.")
        flow.require_preserved_tests(green_records, before[1] if before else None)
        lines.append("Preserve: the complete baseline test inventory passed after refactoring.")
    elif red:
        (before, folder), records = red
        lines.append(f"RED before the fix, a separate candidate {before[:12]} with the tests only, "
                     f"full logs in {folder}:")
        lines += [flow.red_line(record) for record in records]
    elif red_route:
        lines.append("RED: no approved result from before the fix is recorded.")
    else:
        lines.append("RED: not on this route; GREEN alone verifies the tests.")
        if fact := flow.tests_first_fact():
            lines.append("New tests before implementation: " + fact)
    return lines


def quality_summary(flow):
    """The latest GREEN that passed for the exact verified candidate, and what ran before the fix.

    One run each, never a mix of attempts; the full logs stay in the evidence directories named here."""
    candidate = flow.data["verified_candidate"]
    runs = RecordedRuns(flow)
    folder, records, diffs = verified_green(flow, runs, candidate)
    lines = green_lines(flow, candidate, folder, records, diffs, runs.real)
    return "\n".join(lines + before_fix_lines(flow, runs, records))


def gate_line(checks, record, labels):
    """One check of a passed GREEN: the given version labels and its counts, held to the result they explain.

    `checks` are the configured checks the record is held to, empty when no real build ran."""
    gate = record["gate"]
    if record.get("reason"):
        return f"{gate} · not run: {record['reason']} · allowed by policy"
    facts = list(labels)
    check = next((check for check in checks if check["name"] == gate), None)
    groups = record.get("reports")
    if groups == {} and "tests" not in record:
        # A check that asks for no test report: its exit code decided, and the text it had to print.
        require(record.get("exit_code") == 0 and not any(record.get(key) for key in ("failures", "errors", "skipped"))
                and (not check or ("reports" not in check
                                   and (not check.get("output") or record.get("expected_output") is True))),
                f"{gate} passed with missing or contradicting evidence; inspect the local evidence")
        facts.append("exit code 0, no test report asked for")
    elif check or groups is not None or type(record.get("tests")) is int:
        counts = {key: record.get(key, 0) for key in ("tests", "failures", "errors", "skipped")}
        # A passed check ran tests in every group of reports the project asked for, and printed what it had to.
        require(type(counts["tests"]) is int and counts["tests"] > 0
                and not any(counts[key] for key in ("failures", "errors", "skipped"))
                and all(type(group.get("tests")) is int and group["tests"] > 0
                        and not any(group.get(key, 0) for key in ("failures", "errors", "skipped"))
                        for group in (groups or {}).values())
                and (not check or (set(groups or {}) == set(check.get("reports", {}))
                                   and (not check.get("output") or record.get("expected_output") is True))),
                f"{gate} passed with missing or contradicting evidence; inspect the local evidence")
        facts.append(f"{counts['tests']} tests, 0 failed")
        if len(groups or {}) > 1:
            facts += [f"{label} {group['tests']} tests" for label, group in groups.items()]
    if record.get("missing"):
        facts.append("runtime marked unavailable")
    return " · ".join([gate, "passed", *facts])


def red_line(task, record, labels):
    """The approved RED: how many tests failed on the marker before the fix, and which."""
    facts = list(labels)
    facts += [f"{record[key]} {key}" for key in ("tests", "failures", "errors") if type(record.get(key)) is int]
    failing = record.get("assertions") or [item.get("test") for item in record.get("failure_details") or []]
    failing = [name for name in failing if name]
    marker, suite = task.get("red_marker"), task.get("red_suite")
    if marker:
        facts.append(f"failures carry {marker}" + (f" in {suite}" if suite else ""))
    if failing:
        facts.append("failing: " + ", ".join(failing[:10])
                     + (f" and {len(failing) - 10} more" if len(failing) > 10 else ""))
    return " · ".join([record["gate"], "expected failure verified", *facts])
