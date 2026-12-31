"""Writer and verification stages for an approved task.

Each handler runs one stage. Workflow owns the dispatch and prepares the approved
test updates before handing over to a writer or a check.
"""
import json
import re

from . import integration_failure, progress, verification_coverage as coverage
from .workflow_steps import green_writers
from .workflow_steps import build_recheck, candidate_test_request, green_test_request, red_in_green
from .call_budget import PENDING_IMPLEMENTATION
from .class_evidence import MissingTestMethod
from .cli import cli
from .commit import differing
from .core import Blocked, require, sha, writer_edits
from .policy.candidate import deleted_files
from .task_views import stop_decisions as sd
from .task_views.stop_decisions import Stop
from .workflow_steps.red_feedback import asked_again, feedback, lost_feedback, lost_tests
from .workflow_verification import printable


class Rejected(Blocked):
    """The edit contract refused a writer's proposal. Nothing was applied, so the writer can be told why."""
    proposal = None  # the refused edits, to see whether the writer sends the same again


def require_planned_tests(flow):
    """A plan can use a subset of the approved scope. Hold it to each promised new test file."""
    declared = flow.declared_files() if flow.planned() else None
    if not declared:
        return
    edits = writer_edits(flow.data)
    missing = [entry["path"] for entry in declared if entry["change"] == "create"
               and flow.new_test(entry["path"]) and entry["path"] not in edits]
    require(not missing, f"Create the missing test files promised in the approved plan: {', '.join(missing)}.",
            code="missing_evidence")


def _test_diagnostic(flow, text):
    """Keep the owner's GREEN log location out of writer feedback, including saved feedback on resume.

    _inventory_check appends the directory outside the snapshot. A saved correction can also have a
    diff after the diagnostic. Keep that diff and the original failure description intact.
    """
    if not text or "MISSING_EVIDENCE:" not in text or ". Evidence: " not in text:
        return text
    prefix = ". Evidence: " + flow.shown("green-evidence-")
    return re.sub(re.escape(prefix) + r"[a-zA-Z0-9_-]+\.?(?=\r?\n|\Z)", "", text)


def write_tests(flow):
    if not flow.task["test_files"]:
        flow.state.move("IMPLEMENTATION", "Approved scope needs GREEN only")
        return
    context = {}
    if flow.planned():
        strategy = flow.current_reviews(flow.data.get("plan_review_round", "rereview"))["tester"]
        context["Independent test strategy"] = flow.read_artifact(strategy["artifact"])
        context.update(flow.plan_notes())
    correcting = _test_diagnostic(flow, flow.data.get("correction_reason"))
    if correcting:
        context["What is wrong in your earlier test proposal must be replaced. The specification's acceptance criteria "
                "decide what the tests must show: correct the defect, and never weaken or drop a check "
                "of an approved criterion to make the build pass. Correct exactly this"] = correcting
    if feedback := _test_diagnostic(flow, flow.data.get("red_feedback")):
        context["Your previous test proposal was rejected. Correct exactly this"] = feedback
    if observation := getattr(flow, "test_feedback", None):
        flow.keep_round(2 + flow.final_reviews())
        context["Owner observation about this new test. Verify independently against the approved specification. "
                "Correct only demonstrated mistakes. Keep every required case. No change to scope or approvals"] = observation
    if dropped := flow.data.get("dropped_tests"):
        context["Your earlier additions to these existing test files are no longer in the snapshot. Send them "
                "again, corrected where that is needed"] = "\n".join(dropped.values())
    if kept := [path for path in flow.task["test_files"] if path in flow.data["edits"] and flow.new_test(path)]:
        context["Your earlier version of these new test files is in the snapshot. Correct it with small edits "
                "that name the text to replace, and leave the rest; one edit with an empty before text "
                "replaces the whole file"] = ", ".join(kept)
    if flow.data.get(PENDING_IMPLEMENTATION):
        # Counts only the calls not yet made: this also runs on a retry of the test writer, when the
        # implementation writer and the reviews are still to come. Nothing starts when they do not all fit.
        binding = {**flow.binding(diff=bool(correcting or flow.data["edits"])), "stage": "tests"}
        saved = flow.saved_call("tests", "test_writer", flow.model_for("test_writer"), binding,
                                flow.task["test_files"], context)[3]
        flow.keep_limit((0 if saved else 1) + 1 + (2 if flow.security_review() else 1))
    elif flow.data.get("round_check") in ("red", "green_test") and flow.call_limit is not None:
        # A refused RED or a disputed GREEN compile returns here. A saved test writer answer costs
        # no call. A refusal saves the marker, so a resume with a higher limit checks again.
        binding = {**flow.binding(diff=bool(correcting or flow.data["edits"])), "stage": "tests"}
        saved = flow.saved_call("tests", "test_writer", flow.model_for("test_writer"), binding,
                                flow.task["test_files"], context)[3]
        flow.keep_round((0 if saved else 1) + (1 if flow.implementation_to_come() else 0)
                        + flow.final_reviews())
    flow.data.pop("round_check", None)  # checked once; a later rejected-proposal retry is not a new round
    try:
        result = green_writers.tests(flow, context, edited=bool(correcting or flow.data["edits"]))
    except Rejected as error:
        flow.retry_tests(f"The controller rejected the proposal before the tests ran: {error}",
                         proposal=error.proposal)
        return
    except Blocked as error:
        if (flow.auto and error.code == "writer_no_changes" and not flow.progress_tests()
                and flow.data.get("red_corrections", 0) < flow.cfg["verrun"]["max_correction_iterations"]):
            key = f"writer_no_changes:tests:{flow.candidate_hash()}"
            needed = 1 + int(bool(flow.implementation_to_come())) + flow.final_reviews()
            stop = Stop("BLOCKED", resume_stage="TEST_IMPLEMENTATION", reason=str(error),
                        task_id=flow.task["id"], event_code="writer_no_changes")
            if flow.allow_auto_continuation(stop, key=key, calls_needed=needed):
                # An empty proposal consumes one ordinary test correction, including on resume.
                flow.retry_tests(asked_again(feedback), proposal=[])
                return
        raise
    if previous := flow.progress_tests():
        proposed = {change["path"]: change["content"] for change in result["changes"]}
        require(all(path in proposed and sha(proposed[path].encode()) != digest
                    for path, digest in previous.items()),
                "Extra review round requires changed regression tests for the new findings")
    try:
        if result["changes"] or not flow.updates_may_suffice():
            flow.apply(result, tests=True)
            flow.remember_provider("test_writer")
        require_planned_tests(flow)
        flow.require_green_test_syntax()
        if flow.preserve_route():
            flow.characterisation_edits()  # an explicitly named suite must be among the edited tests
    except Blocked as error:
        if str(error).startswith("Proposed file has no changes: "):
            candidate_test_request.check_disagreement(flow, flow.read_artifact(result["artifact"]))
        flow.retry_tests(f"The controller rejected the proposal before the tests ran: {error}",
                         proposal=result["changes"])
        return
    if flow.preserve_route() and flow.needs_characterisation():
        progress.say("[CHECK] Characterisation tests on the original production code must pass")
        try:
            before = flow.quality_run("green", characterisation=True)
        except MissingTestMethod as error:
            flow.retry_tests(_test_diagnostic(flow, str(error)), proposal=result["changes"])
            return
        require(not any(r.get("missing") or r.get("environment_failure") for r in before),
                "Characterisation checks need every configured build runtime",
                code="environment_failure")
        if not all(r["passed"] for r in before):
            flow.stop_when_the_source_fails(before)
            flow.retry_tests("Characterisation tests must pass on unchanged production code. "
                             + flow.green_evidence(before), failed=before)
            return
        if not flow.preserved_inventory(before):
            flow.retry_tests("Add a characterisation test that runs in the configured GREEN checks.",
                             proposal=result["changes"])
            return
        flow.data.pop("red_feedback", None)
        flow.data.pop("dropped_tests", None)
    flow.remember_writer("tests", result)
    if correcting and flow.red_route():
        flow.state.move("RED_VERIFICATION", "Tests corrected by the test writer; they must fail again "
                                            "without the production changes")
        return
    if correcting:
        flow.data.pop("correction_reason", None)
        flow.data["tests_first_stale"] = True
        if pending := flow.data.get(PENDING_IMPLEMENTATION):
            flow.data["correction_reason"] = pending["reason"]
            flow.state.move("IMPLEMENTATION", "Tests corrected by the test writer; the implementation "
                                              "writer corrects the other findings")
            return
        flow.state.move("GREEN_VERIFICATION", "Tests corrected by the test writer; production changes kept")
        return
    red = flow.task.get("verification", "red") == "red"
    if not red and not flow.preserve_route() and not green_writers.current(flow):
        flow.tests_before_implementation()
    flow.state.move("RED_VERIFICATION" if red else "IMPLEMENTATION", "Test-only change prepared")


def verify_red(flow):
    records = flow.quality_run("red")
    require(records, "RED assertion was not demonstrated")
    require(not any(r.get("integration_status") == "ENVIRONMENT_FAILURE" for r in records),
            "ENVIRONMENT_FAILURE: Docker or Testcontainers is unavailable; inspect local evidence",
            code="environment_failure")
    for record in records:
        if record.get("red_setup_problem"):
            raise Blocked(record["red_setup_problem"], code="environment_failure")
    require(not any(r.get("environment_failure") for r in records),
            "RED could not run: build environment or dependency resolution is blocked; inspect local evidence",
            code="environment_failure")
    if not all(r["passed"] for r in records):
        record = next(r for r in records if not r["passed"])
        reason, limit = feedback(record, flow.task, flow.data["baseline"]["manifest"])
        flow.retry_tests(reason, limit=limit, failed=records)
        return
    tests = [item for record in records for item in record.get("red_tests") or []]
    # After a correction of the tests the earlier list is still here: what was proved once is never lost unseen.
    if lost := lost_tests(flow.data.get("red_tests") or (), tests):
        flow.retry_tests(lost_feedback(lost))
        return
    flow.data.pop("red_feedback", None)
    flow.data.pop("dropped_tests", None)
    flow.lock_red_tests()  # the proof belongs to this exact test text, and GREEN is held to it
    if tests:  # what GREEN must show again: each test that failed in the accepted RED
        flow.data["red_tests"] = tests
    else:
        flow.data.pop("red_tests", None)
    if "set_aside" in flow.data:
        # Tests corrected after a final review: the implementation is not written again.
        flow.data["edits"].update(flow.data.pop("set_aside"))
        flow.data.pop("correction_reason", None)
        if pending := flow.data.get(PENDING_IMPLEMENTATION):
            flow.data["correction_reason"] = pending["reason"]
            flow.state.move("IMPLEMENTATION", "Corrected tests failed before the fix as expected; "
                                              "the implementation writer corrects the other findings")
            return
        flow.state.move("GREEN_VERIFICATION", "Corrected tests failed before the fix as expected; "
                                              "production changes returned unchanged")
        return
    flow.state.move("IMPLEMENTATION", "Expected regression failure verified")


def second_answer(flow, stage, role, context, stop, key, what, used=0):
    """Whether an implementation writer that changed nothing has or gets one more answer, with this context.

    A run can be interrupted after the answer to that question was saved. It is then read, in any run and without a
    call. Without a saved answer to exactly this question only an automatic run may ask, once, within its limit."""
    if flow.answered(stage, role, flow.task["implementation_files"], context):
        return True
    if not flow.auto or not flow.allow_auto_continuation(stop, key=key, calls_needed=1 + flow.final_reviews(),
                                                         stage_retries_used=used):
        return False
    progress.say(f"[VERRUN] {stage} · writer {what}; asking once more")
    return True


def _implementation_context(flow, role, correcting):
    if not correcting and role == "developer" and green_writers.separate(flow):
        return green_writers.implementation_context(flow)
    context = {"Approved test diff and candidate": flow.diff_text(model=True),
               "Gate or review evidence summary": correcting or json.dumps(flow.data["gates"][-1:]),
               **flow.plan_notes()}
    if fact := flow.tests_first_fact():
        context["New tests on the approved source before implementation (engine fact)"] = fact
    if correcting and flow.data.get(PENDING_IMPLEMENTATION):
        context["The test writer has already corrected the tests in this candidate"] = (
            "The diff above holds the corrected tests: change production or documentation files only. "
            "If nothing needs to change, return no changes and say why in the report: the checks and the "
            "final review then decide.")
    if role == "developer" and (correcting or flow.task.get("verification") == "green"):
        created = [p for p in flow.task["test_files"] if p in flow.data["edits"] and flow.new_test(p)]
        if created:
            if correcting:
                context["Tests created by this task"] = (
                    "Only the test writer may edit these files. Do not request update_existing_test for them. "
                    "Check production changes against the specification, including failures in older tests.\n"
                    + json.dumps(created))
            else:
                context["New tests in the candidate before implementation"] = (
                    "These tests did not exist in the source. Only the test writer may edit them. "
                    "Do not request update_existing_test. Implement the approved behavior, never adjust it to "
                    "fit a wrong assertion. Report any suspected test defect for independent verification.\n"
                    + json.dumps(created))
    return context


def write_implementation(flow):
    correcting = flow.data.get("correction_reason")
    role = flow.implementation_role()
    if role == "developer" and not correcting and (request := candidate_test_request.prior_request(flow)):
        candidate_test_request.return_to_writer(flow, request)
        return
    context = _implementation_context(flow, role, correcting)
    failing = flow.data.get("test_failures") if correcting else None
    if failing:
        context["A failing test may itself be wrong"] = (
            "Never change production to satisfy an incorrect test: behavior the specification does not "
            "change stays as it is. If a failure above is a defect in the test, return no changes and "
            "name that test and its failure message in the report. "
            + ("These tests existed before the task and the owner approved their changed lines, so the task "
               "then stops for the owner." if flow.in_updated_tests(failing) else
               "The test then returns to the test writer, your production changes are kept, and the checks "
               "and the final review run again."))
    # A refused proposal was never applied, so it goes back with the reason instead of blocking the task.
    # The attempts are not stored: a resume replays the saved proposals and buys no new ones.
    attempts = 1 if flow.progress_tests() else 1 + flow.cfg["verrun"]["max_correction_iterations"]
    because, refused, retry = None, [], None
    stage_name = "correct" if correcting else "implement"
    retried_empty = False
    for attempt in range(1, attempts + 1):
        try:
            with flow.continuation(retry):
                result = green_writers.implementation(flow, stage_name, role, context, because)
            break
        except candidate_test_request.CandidateTestRequest as request:
            candidate_test_request.return_to_writer(flow, request)
            return
        except green_test_request.GreenTestRequest as request:
            green_test_request.return_to_writer(flow, request)
            return
        except Rejected as error:
            because = f"the controller refused the previous proposal: {str(error)[:160]}"
            require(attempt < attempts, f"The controller refused {attempts} implementation proposals. "
                                        f"The last reason: {error}")
            require((error.proposal, str(error)) not in refused,
                    flow.no_progress("the implementation writer sent the same refused edits again. "
                                     f"{error}.", True))
            refused.append((error.proposal, str(error)))
            progress.say(f"[VERRUN] IMPLEMENTATION · proposal {attempt}/{attempts} refused, returned to the "
                         f"writer: {str(error)[:200]}")
            context = {**context,
                       "The controller refused your previous proposal and applied none of it. Send the "
                       "whole proposal again and correct exactly this":
                           f"Refused proposal {attempt} of {attempts}. {error}"}
        except Blocked as error:
            if error.code == "writer_no_changes" and not retried_empty and attempt < attempts:
                recheck_used = 1 if ("auto_recheck" in flow.data and sd.RECHECK in str(error)) else 0
                key = f"writer_no_changes:{stage_name}:{flow.candidate_hash()}"
                stop = Stop("BLOCKED", resume_stage="IMPLEMENTATION", reason=str(error),
                            task_id=flow.task["id"], event_code="writer_no_changes")
                again = {
                    **context,
                    "Your previous response made no file changes": (
                        f"{error} Make the required file changes in the approved implementation files "
                        "(or, if a failing task test is wrong, name that exact failing test in your report)."
                    ),
                }
                if second_answer(flow, stage_name, role, again, stop, key, "proposed no file changes", recheck_used):
                    retried_empty, retry, context = True, key, again
                    because = "the implementation writer proposed no file changes"
                    continue
            raise
    if not result["changes"] and flow.auto_recheck_due():
        flow.auto_recheck(result["artifact"]["path"])
        return
    if failing and not result["changes"]:
        report, names = flow.read_artifact(result["artifact"]), ", ".join(printable(test["test"]) for test in failing)
        # An internal Kotlin method may be reported with its JVM module suffix, such as $shop_dsl.
        reported_names = (test["test"].split("(", 1)[0] for test in failing)
        if not any(re.sub(r"\$[A-Za-z_][A-Za-z0-9_]*$", "", name) in report for name in reported_names):
            message = (f"The implementation writer changed nothing and its report names none of the failing tests "
                       f"({names}). Read {result['artifact']['path']}. A resume replays this saved answer: "
                       "add --retry-agent to ask again.")
            if not retried_empty and attempt < attempts:
                key = f"writer_no_changes:{stage_name}:{flow.candidate_hash()}"
                stop = Stop("BLOCKED", resume_stage="IMPLEMENTATION", reason=message,
                            task_id=flow.task["id"], event_code="writer_no_changes")
                retry_context = {
                    **context,
                    "Your previous response made no file changes": (
                        f"{message} Make the required file changes or name the exact failing test."
                    ),
                }
                if second_answer(flow, stage_name, role, retry_context, stop, key,
                                 "changed nothing and named no failing test"):
                    with flow.continuation(key):
                        result = flow.invoke(stage_name, role, flow.task["implementation_files"], retry_context,
                                             edited=True,
                                             because="the writer changed nothing and named no failing test")
                    if not result["changes"]:
                        report = flow.read_artifact(result["artifact"])
                        reported_names = (test["test"].split("(", 1)[0] for test in failing)
                        require(any(re.sub(r"\$[A-Za-z_][A-Za-z0-9_]*$", "", name) in report
                                    for name in reported_names),
                                message, code="writer_no_changes")
                else:
                    raise Blocked(message, code="writer_no_changes")
            else:
                raise Blocked(message, code="writer_no_changes")
        if not result["changes"]:
            require(not flow.in_updated_tests(failing),
                    f"The implementation writer says that a change of existing test lines approved with the scope is "
                    f"wrong ({names}). Read {flow.shown(result['artifact']['path'])}. Nobody changes those lines but "
                    f"you: correct them in {flow.spec_path.relative_to(flow.root).as_posix()} and run {cli()} approve {flow.task['id']} "
                    f"--baseline, or {cli()} resume {flow.task['id']} --retry-agent to ask the writer again.",
                    code="owner")
            flow.tests_back("The checks failed on these tests, and the implementation writer attributes the failure "
                            f"to the tests.\n\n{correcting}\n\nThe implementation writer's finding:\n{report}",
                            f"Correction {flow.data['corrections'] - flow.review_corrections()}/"
                            f"{flow.cfg['verrun']['max_correction_iterations']}: "
                            f"the implementation writer points at a test defect ({names}); "
                            "the tests return to the test writer")
            return
    if not result["changes"] and flow.data.get(PENDING_IMPLEMENTATION):
        # Nothing to apply, and apply would refuse it. The keys are the ones Rules.apply pops: the candidate
        # is no longer the one that was checked and reviewed. The reviewer decides after one GREEN.
        for key in ("verified_candidate", "final_review", "security_final_review"):
            flow.data.pop(key, None)
        flow.data["approvals"].pop("final", None)
        progress.say("[VERRUN] correct · proposed no file changes for the other findings; its reasons are in "
                     f"{flow.shown(result['artifact']['path'])}. The checks and the final review decide")
    else:
        flow.apply(result, tests=False)
        flow.remember_provider(role)
    flow.remember_writer("implementation", result)
    for key in ("correction_reason", "test_failures", "green_correction", PENDING_IMPLEMENTATION):
        flow.data.pop(key, None)
    flow.state.move("GREEN_VERIFICATION", "Candidate prepared; regression tests are fixed in place")


def missing_production_change(flow):
    """An approved write scope permits alternatives. Only the current plan commits to changing code."""
    declared = flow.declared_files() if flow.planned() else None
    production = flow.cfg["file_rules"].writable_production
    planned = {item["path"] for item in declared or ()
               if item["path"] in flow.task["implementation_files"] and production(item["path"])}
    if not planned:
        return []
    data = flow.data
    changed = differing(writer_edits(data), data["baseline"]["manifest"], deleted_files(data))
    return sorted(planned) if planned.isdisjoint(changed) else []


def verify_green(flow):
    flow.require_approved_test_lines()
    flow.require_red_tests()
    if missing := missing_production_change(flow):
        flow.correction(f"The planned production files ({', '.join(missing)}) still match the baseline. "
                        "Implement the specified change within the approved scope.")
        return
    before = None
    if flow.preserve_route() and flow.test_route() and flow.needs_characterisation():
        # The test-only checkpoint survives production corrections. A replacement test proposal,
        # adopted patch or changed runtime must earn its own proof on unchanged production code.
        before = flow.quality_run("green", characterisation=True)
        require(flow.preserved_inventory(before), "No additional characterisation tests ran on the baseline")
    try:
        records = flow.quality_run("green")
    except Blocked as error:
        used_green = flow.data["corrections"] - flow.review_corrections()
        if (flow.auto and flow.test_route() and flow.call_limit is not None and flow.data.get("model_calls")
                and used_green < flow.cfg["verrun"]["max_correction_iterations"]
                and sd.is_new_test_missing_evidence(str(error))):
            edits = writer_edits(flow.data)
            has_integration = bool(flow.integration_coverage(edits, migration=flow.migration_gate(edits)))
            if not has_integration:
                stop = Stop("BLOCKED", resume_stage="GREEN_VERIFICATION", reason=str(error),
                            task_id=flow.task["id"], event_code="missing_evidence")
                if flow.allow_auto_continuation(stop, key="green_new_test_missing_evidence",
                                                calls_needed=1 + flow.final_reviews()):
                    flow.correction(_test_diagnostic(flow, str(error)), tests=True,
                                    source="GREEN could not confirm that the new tests ran.")
                    return
        raise
    if integration := next((record for record in records
                            if record["gate"] == coverage.INTEGRATION_GATE and not record["passed"]
                            and record["integration_status"] not in integration_failure.CORRECTABLE), None):
        status_code = {
            "CONFIGURATION_REQUIRED": "configuration_required",
            "MISSING_EVIDENCE": "missing_evidence",
            "ENVIRONMENT_FAILURE": "environment_failure",
        }.get(integration["integration_status"])
        raise Blocked(f"{integration['integration_status']}: {integration['reason']}. "
                      f"Evidence: {flow.shown(integration['evidence'])}", code=status_code)
    require(not any(r.get("missing") and not r["passed"] for r in records),
            "A required Java runtime is unavailable", code="environment_failure")
    if failure := next((r for r in records if not r["passed"] and r.get("targeted_evidence")), None):
        flow.handle_focused_failure(records, failure)
        return
    require(not any(r.get("environment_failure") for r in records),
            "Build environment or dependency resolution is blocked; inspect local evidence",
            code="environment_failure")
    if lacking := next((r for r in records if r["gate"] == "RED-IN-GREEN" and not r["passed"]), None):
        ran, name = getattr(flow.quality, "ran", None), flow.task["id"]
        seen = None if ran is None else [test for record in records for test in ran.get(record["gate"], ())]
        names = [printable(item) for item in
                 red_in_green.missing(lacking["absent"], flow.data.get("red_tests") or (), seen)]
        more = f" and {len(names) - 10} more" if len(names) > 10 else ""
        raise Blocked(
            f"GREEN did not run and pass every test that failed in RED. Missing: {'; '.join(names[:10])}{more}. "
            "Each must pass in a build check under the same module, suite, class and name. No writer was asked "
            "for a correction: the owner decides. If the build left the test out, such as for a missing JDK, "
            f"fix that and run {cli()} resume {name}: the checks run again without a model call. If the test or the "
            f"code is the reason, {cli()} worktree {name} shows the candidate and how to hand in a commit that corrects "
            f"the approved files. If the build never runs a test file of that name, {cli()} cancel {name} and approve "
            f"another file in a new task. Evidence: {flow.shown(lacking['evidence'])}", code="missing_evidence")
    if records and all(r["passed"] for r in records):
        if flow.preserve_route():
            flow.require_preserved_tests(records, before)
        flow.data["verified_candidate"] = flow.candidate_hash()
        flow.data["exported_diff"] = flow.artifact("candidate.diff", flow.diff_text())
        flow.rebuild_passed()
        flow.state.move("FINAL_REVIEW", "Whitespace and every required check passed")
    else:
        flow.stop_when_the_source_fails(records)
        # Kept so that the same candidate can be built again without a model call, by the owner or, once
        # in an automatic run, by the engine. The failed check and its first failing test go with it. The
        # correction saves the marker, and a failed automatic rebuild, in the same write as its move.
        marker = {"candidate": flow.candidate_hash(), **flow.first_build_failure(records)}
        rebuild_failed = build_recheck.is_pending_for(flow.data.get("auto_recheck"), marker["candidate"])
        flow.correction(flow.green_evidence(records), failing=flow.failed_tests(records), failed=records,
                        recheck_marker=marker)
        if flow.data["stage"] == "TEST_IMPLEMENTATION":
            return  # tests_back kept the new tests, and only implementation corrections use --recheck
        if rebuild_failed:
            # The automatic rebuild failed too: stop as an empty correction does, with the same message.
            flow.stop_empty_correction(flow.data["auto_recheck"]["artifact"])
