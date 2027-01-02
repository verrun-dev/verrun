"""verrun close --delivered-by-hand, and the autonomous share and the suggest calls in report --stats.

The real CLI runs with fake agents and fake build checks in the synthetic Git repository of the other suites.
Every state.json and result.json written here is synthetic. No model, network or provider CLI is used.
"""
import json
import subprocess
import unittest
from unittest.mock import patch

import test_verrun as legacy
import test_build_failures as failures
import test_fast_flow as fast
import test_report_stats as stats_tests
from verrun.workflow import Workflow
from verrun import commit, metrics, suggest, views
from verrun.core import Blocked, State

MARK = "F045 delivered-by-hand:"
AT = stats_tests.AT
KINDS = ("raised_call_limit", "takeover", "person_correction")
NEW = ("new", "bug", "Keep path encoding stable", "--auto")
UNKNOWN = "0" * 12  # hexadecimal, and no commit of the fixture repository
SENTENCE = "Pass --delivered-by-hand to record a task you finished yourself, or use "
OLD_KEYS = {"tasks", "calls", "tokens", "time", "completed", "per_completed", "unreadable", "note"}


def clean():
    return {kind: [] for kind in KINDS}


def recorded(stage, *, engine=True, by_hand=None, **interventions):
    """A synthetic state saved after this change: the autonomy record, and the engine's commit if it made one."""
    data = stats_tests.saved(stage)
    data["autonomy"] = {**clean(), **{kind: [{"at": AT, "note": "synthetic"}] for kind in interventions}}
    if engine:
        data["engine_commit"] = {"sha": "abc1234", "at": AT}
    if by_hand is not None:
        data["delivered_by_hand"] = by_hand
    return data


def by_hand_only(stage="CANCELLED", value=None):
    """A task closed by hand, with no autonomy record of its own."""
    data = stats_tests.saved(stage)
    data["delivered_by_hand"] = {"at": AT, "commit": None} if value is None else value
    return data


def call_record(**extra):
    return {"stage": "suggest", "role": "refiner", "provider": "codex", "seconds": 1.0, "started_at": AT,
            "finished_at": AT, **extra}


class Closing(fast.FastFlow):
    def state_file(self):
        return self.root / ".verrun/local/F001/state.json"

    def blocked(self):
        """A refined Fast task that Codex, its developer, stopped on with its quota."""
        self.registered()
        self.providers.failures.append(("implement", "codex", "quota"))
        code, output = self.cli("run", "F001")
        self.assertEqual((code, self.state()["stage"]), (1, "BLOCKED"),
                         f"{MARK} the fixture task is blocked: {output}{self.err.getvalue()}")

    def close(self, *argv):
        """close F001 through the real CLI: exit code, stdout and stderr. A refusal raised as Blocked is what the
        installed command prints with exit code 1."""
        try:
            code, output = self.cli("close", "F001", *argv)
        except Blocked as error:
            return 1, "", self.err.getvalue() + str(error)
        return code, output, self.err.getvalue()

    def closed(self, *argv):
        code, output, errors = self.close("--delivered-by-hand", *argv)
        self.assertEqual((code, self.state()["stage"]), (0, "CANCELLED"), f"{MARK} the task is closed: {output}{errors}")
        return output

    def head(self):
        return self.git("rev-parse", "HEAD")

    def status(self):
        return json.loads(self.ok("status", "F001", "--json"))["tasks"][0]

    def autonomy(self):
        return self.state().get("autonomy")

    def assertRefused(self, why):
        before = self.state_file().read_bytes()
        code, output, errors = self.close("--delivered-by-hand")
        self.assertEqual(code, 1, f"{MARK} {why} is refused: {output}{errors}")
        self.assertEqual(self.state_file().read_bytes(), before, f"{MARK} {why}: the state is unchanged")
        return errors


class CloseTest(Closing):
    def test_a_blocked_task_closed_by_hand_ends_cancelled_with_its_time_commit_and_evidence(self):
        self.blocked()
        head, before = self.head(), set(self.task_files())
        self.closed("--commit", head)
        state = self.state()
        record = state.get("delivered_by_hand") or {}
        self.assertEqual(record.get("commit"), head, f"{MARK} the state holds the commit")
        self.assertIsInstance(record.get("at"), str, f"{MARK} the state holds the time")
        last = state["events"][-1]
        self.assertEqual((last["from"], last["to"], last["note"]), ("BLOCKED", "CANCELLED", f"Delivered by hand, commit {head}"),
                         f"{MARK} the task ends as cancelled does, with its own note")
        self.assertEqual(before - set(self.task_files()), set(), f"{MARK} every file of the task is kept")

    def test_status_report_list_and_stats_say_delivered_by_hand(self):
        self.blocked()
        head = self.head()
        self.closed("--commit", head)
        info = self.status()
        self.assertEqual(info["status"][:17], "Delivered by hand", f"{MARK} status JSON: {info['status']}")
        self.assertIn(head[:7], info["status"], f"{MARK} status JSON names the commit")
        self.assertIn("delivered_by_hand", info, f"{MARK} status JSON has its own key")
        self.assertIn("Delivered by hand", self.ok("status", "F001"), f"{MARK} status text")
        self.assertIn("Delivered by hand", self.ok("report", "F001"), f"{MARK} report text")
        document = json.loads(self.ok("report", "F001", "--json"))
        self.assertEqual(document["status"][:17], "Delivered by hand", f"{MARK} report JSON")
        self.assertIn("Delivered by hand", self.ok("list"), f"{MARK} the task list")
        result = json.loads(self.ok("report", "--stats", "--json"))
        self.assertEqual(result["autonomy"]["delivered_by_hand"], 1, f"{MARK} stats JSON counts it")
        self.assertEqual(result["tasks"]["cancelled"], 1, f"{MARK} and it still counts as cancelled")
        self.assertIn("Delivered by hand: 1", self.ok("report", "--stats"), f"{MARK} stats text has its line")

    def test_without_a_commit_the_headline_is_exactly_delivered_by_hand(self):
        self.blocked()
        self.closed()
        state = self.state()
        self.assertEqual(state["delivered_by_hand"]["commit"], None, f"{MARK} no commit is recorded as null")
        self.assertEqual(state["events"][-1]["note"], "Delivered by hand", f"{MARK} the note names no commit")
        self.assertEqual(self.status()["status"], "Delivered by hand", f"{MARK} no trailing comma")

    def test_an_uppercase_commit_is_taken_in_lower_case(self):
        self.blocked()
        head = self.head()
        self.closed("--commit", head.upper())
        self.assertEqual(self.state()["delivered_by_hand"]["commit"], head, f"{MARK} the SHA is stored in lower case")

    def test_a_plain_cancelled_task_still_says_cancelled(self):
        self.blocked()
        self.ok("cancel", "F001")
        self.assertEqual(self.status()["status"][:9], "Cancelled", f"{MARK} cancel is unchanged")
        self.assertNotIn("Delivered by hand", self.ok("status", "F001"), f"{MARK} a cancel is not a delivery")
        self.assertNotIn("delivered_by_hand", self.state(), f"{MARK} and records none")


class StageTest(Closing):
    def test_a_paused_task_is_closed(self):
        self.registered()
        self.ok("pause", "F001")
        self.closed()

    def test_a_refined_task_waiting_for_its_scope_approval_is_closed(self):
        self.registered()
        self.assertNotIn("baseline", self.state()["approvals"], f"{MARK} the scope is not approved yet")
        self.closed()

    def test_a_task_waiting_for_its_plan_approval_is_closed(self):
        self.providers.detail.update(risk="normal", pipeline="standard")
        self.registered()
        self.ok("approve", "F001")
        self.ok("run", "F001", "--non-interactive")
        self.assertEqual(self.state()["stage"], "PLAN_APPROVAL_REQUIRED", f"{MARK} the fixture waits for a person")
        self.closed()

    def test_a_task_waiting_for_its_final_approval_is_closed(self):
        self.registered()
        self.ok("approve", "F001")
        self.ok("run", "F001", "--non-interactive")
        self.assertEqual(self.state()["stage"], "FINAL_APPROVAL_REQUIRED", f"{MARK} the fixture waits for a person")
        self.closed()

    def test_a_working_or_failed_task_is_refused_and_unchanged(self):
        self.registered()
        refined = json.loads(self.state_file().read_text())
        for stage, extra in (("IMPLEMENTATION", {}), ("FAILED", {"resume_stage": "IMPLEMENTATION"})):
            with self.subTest(stage=stage):
                self.state_file().write_text(json.dumps({**refined, **extra, "stage": stage}, indent=2))
                self.assertRefused(f"a task at {stage}")

    def test_a_cancelled_task_is_refused(self):
        self.blocked()
        self.ok("cancel", "F001")
        self.assertRefused("a cancelled task")

    def test_a_refined_task_with_its_scope_approved_is_refused(self):
        self.registered()
        self.ok("approve", "F001")
        self.assertEqual(self.state()["stage"], "REFINED", f"{MARK} the fixture is refined and approved")
        self.assertRefused("a refined task with its scope approved")

    def test_a_completed_task_is_refused(self):
        self.completed()
        errors = self.assertRefused("a completed task")
        self.assertIn("Task already completed", errors, f"{MARK} the reason is the one cancel gives")
        self.assertEqual(self.state()["stage"], "COMPLETED", f"{MARK} it stays completed")

    def test_a_running_task_is_refused(self):
        self.blocked()
        before = self.state_file().read_bytes()
        with State(self.root / ".verrun/local/F001", self.flow().task).lock():
            code, output, errors = self.close("--delivered-by-hand")
        self.assertEqual(code, 1, f"{MARK} a running task is refused: {output}{errors}")
        self.assertIn("Another controller owns this task", errors, f"{MARK} the lock says why")
        self.assertEqual(self.state_file().read_bytes(), before, f"{MARK} the state is unchanged")


class CommitCheckTest(Closing):
    def test_an_unknown_commit_is_refused_and_nothing_is_closed(self):
        self.blocked()
        code, output, errors = self.close("--delivered-by-hand", "--commit", UNKNOWN)
        self.assertEqual(code, 1, f"{MARK} an unknown commit is refused: {output}{errors}")
        self.assertIn("is not in this repository", errors, f"{MARK} the refusal says why")
        self.assertEqual(self.state()["stage"], "BLOCKED", f"{MARK} the task stays blocked")
        self.assertNotIn("delivered_by_hand", self.state(), f"{MARK} nothing is recorded")

    def test_a_value_that_is_not_hexadecimal_never_reaches_git(self):
        self.blocked()
        guard = AssertionError(f"{MARK} Git was asked about a value that is not hexadecimal")
        with patch("verrun.commit.exists", side_effect=guard):
            code, output, errors = self.close("--delivered-by-hand", "--commit", "zz;rm")
        self.assertEqual(code, 1, f"{MARK} a value that is not hexadecimal is refused: {output}{errors}")
        self.assertEqual(self.state()["stage"], "BLOCKED", f"{MARK} the task stays blocked")
        self.assertNotIn("delivered_by_hand", self.state(), f"{MARK} nothing is recorded")

    def test_exists_reads_the_repository_and_says_no_when_git_cannot_answer(self):
        head = self.head()
        self.assertEqual(commit.exists(self.root, head), True, f"{MARK} HEAD exists")
        self.assertEqual(commit.exists(self.root, UNKNOWN), False, f"{MARK} an unknown commit does not")
        for failure in (subprocess.TimeoutExpired(["git"], 60), OSError("no git")):
            with self.subTest(failure=type(failure).__name__), patch("verrun.commit.git", side_effect=failure):
                self.assertEqual(commit.exists(self.root, head), False, f"{MARK} a Git that cannot answer is a no")


class RefusalTest(Closing):
    def test_close_without_the_option_names_it_and_cancel_and_changes_nothing(self):
        self.blocked()
        before = self.state_file().read_bytes()
        code, output, errors = self.close()
        self.assertEqual(code, 1, f"{MARK} close alone is refused: {output}{errors}")
        self.assertIn(SENTENCE, errors, f"{MARK} the message of the specification")
        self.assertRegex(errors, r"or use \S*verrun cancel\.", f"{MARK} the message names cancel")
        self.assertEqual(self.state_file().read_bytes(), before, f"{MARK} the state is unchanged")
        lock = self.root / ".verrun/local/F001/lock"
        self.assertEqual(lock.read_bytes() if lock.exists() else b"", b"", f"{MARK} no lock record is left")


class RecordingTest(Closing):
    builds = failures.SourceFailsTest.builds

    def test_a_fresh_task_gets_an_empty_autonomy_record(self):
        self.registered()
        self.assertEqual(self.autonomy(), clean(), f"{MARK} a task made after this change records autonomy")

    def test_looking_at_status_never_writes_the_state(self):
        self.registered()
        before = self.state_file().read_bytes()
        self.ok("status", "F001")
        self.ok("status", "F001", "--json")
        self.assertEqual(self.state_file().read_bytes(), before, f"{MARK} status only reads")

    def test_an_old_state_without_the_new_fields_stays_readable_and_is_never_given_them(self):
        self.registered()
        data = self.state()
        data.pop("autonomy", None)
        self.state_file().write_text(json.dumps(data, indent=2))
        self.assertIn("F001", self.ok("status", "F001"), f"{MARK} an old state is readable")
        self.ok("pause", "F001")
        self.flow().note_intervention("takeover", "synthetic")
        self.assertNotIn("autonomy", self.state(), f"{MARK} an older task never gets the record")

    def test_an_intervention_keeps_its_time_and_a_short_note(self):
        self.registered()
        self.flow().note_intervention("takeover", "x" * 300)
        noted = self.autonomy()["takeover"]
        self.assertEqual([item["note"] for item in noted], ["x" * 200], f"{MARK} the note is cut at 200")
        self.assertIsInstance(noted[0]["at"], str, f"{MARK} the time is kept")

    def test_the_engines_commit_is_recorded_also_when_the_candidate_was_already_committed(self):
        self.completed()
        self.look = "y\n"
        self.ok("commit", "F001")
        made = self.git("rev-parse", "verrun/F001")
        self.assertEqual(self.state()["engine_commit"]["sha"], made, f"{MARK} the commit is recorded")
        data = self.state()
        del data["engine_commit"]
        self.state_file().write_text(json.dumps(data, indent=2))
        self.ok("commit", "F001")
        self.assertEqual(self.state()["engine_commit"]["sha"], made, f"{MARK} and again when it was already made")

    def test_an_automatic_run_that_needs_no_person_is_autonomous(self):
        code, output = self.cli(*NEW)
        self.assertEqual((code, self.state()["stage"]), (0, "COMPLETED"), f"{MARK} {output}{self.err.getvalue()}")
        self.assertEqual(self.autonomy(), clean(), f"{MARK} nothing was raised, taken over or corrected")
        self.assertEqual(self.state()["engine_commit"]["sha"], self.git("rev-parse", "verrun/F001"),
                         f"{MARK} the engine's commit is recorded")
        share = json.loads(self.ok("report", "--stats", "--json"))["autonomy"]
        self.assertEqual({key: share[key] for key in ("autonomous", "closed", "percent", "not_recorded")},
                         {"autonomous": 1, "closed": 1, "percent": 100, "not_recorded": 0}, f"{MARK} 1 of 1")

    def test_an_explicit_resume_of_a_blocked_task_is_a_takeover(self):
        self.blocked()
        self.cli("resume", "F001")
        self.assertEqual(len(self.autonomy()["takeover"]), 1, f"{MARK} the owner took the task over")

    def test_a_resume_the_owner_types_with_auto_is_not_counted_as_a_takeover(self):
        # No engine path resumes an interrupted task: only a resume --auto typed by the owner is exempt here.
        self.blocked()
        self.cli("resume", "F001", "--auto")
        self.assertEqual(self.autonomy()["takeover"], [], f"{MARK} an automatic resume is not a takeover")

    def test_a_call_limit_raised_with_the_owners_yes_is_recorded(self):
        self.registered()
        self.fail_the_first_build()
        self.ok("run", "F001")
        autonomy = self.autonomy()
        self.assertGreaterEqual(len(autonomy["raised_call_limit"]), 1, f"{MARK} the extra call was granted")
        self.assertEqual((autonomy["takeover"], autonomy["person_correction"]), ([], []), f"{MARK} and nothing else")

    def test_the_round_an_automatic_run_allows_itself_is_the_engines_own(self):
        # It stays within the limit the command was given, and no person did anything.
        self.fail_the_first_build()
        code, output = self.cli(*NEW)
        self.assertEqual((code, self.state()["stage"]), (0, "COMPLETED"), f"{MARK} {output}{self.err.getvalue()}")
        self.assertEqual(self.autonomy()["raised_call_limit"], [], f"{MARK} no person raised a limit")
        share = json.loads(self.ok("report", "--stats", "--json"))["autonomy"]
        self.assertEqual((share["autonomous"], share["closed"]), (1, 1), f"{MARK} so it is autonomous")

    def test_a_recheck_the_owner_types_is_a_correction_by_a_person(self):
        self.registered()
        self.builds(failures.failed_build(source_passes=True))
        self.models["extra"] = False
        code, _ = self.cli("run", "F001")
        self.assertEqual((code, self.state()["stage"]), (1, "PAUSED"), f"{MARK} the fixture waits for a correction")
        self.ok("resume", "F001", "--recheck")
        self.assertEqual(len(self.autonomy()["person_correction"]), 1, f"{MARK} the owner's recheck is recorded")

    def test_the_engines_own_recheck_is_not_a_correction_by_a_person(self):
        original, corrected = self.providers.invoke, []

        def invoke(role, model, prompt, cwd, schema):
            result = original(role, model, prompt, cwd, schema)
            if result.data["stage"] == "correct":
                corrected.append(role)
                if len(corrected) == 1:
                    result.data["changes"] = []
            return result

        self.providers.invoke = invoke
        self.registered()
        self.builds(failures.failed_build(source_passes=True))
        code, output = self.cli("run", "F001", "--auto")
        self.assertEqual((code, self.state()["stage"]), (0, "COMPLETED"), f"{MARK} {output}{self.err.getvalue()}")
        self.assertEqual((self.state().get("auto_recheck") or {}).get("outcome"), "passed", f"{MARK} the engine rechecked")
        self.assertEqual(self.autonomy()["person_correction"], [], f"{MARK} that is not a person's correction")

    def test_a_new_baseline_for_a_changed_source_is_a_correction_by_a_person(self):
        self.registered()
        self.ok("approve", "F001")
        self.assertEqual(self.autonomy()["person_correction"], [], f"{MARK} a plain approval is no correction")
        (self.root / "README.md").write_text("the owner's later work\n")  # a file the refinement did not read
        self.ok("approve", "F001", "--baseline")
        self.assertEqual(len(self.autonomy()["person_correction"]), 1, f"{MARK} the new baseline is recorded")


class LimitTest(unittest.TestCase):
    """Which --max-calls of an automatic run is a person raising the limit."""

    def raised(self, *limits, approvals=None):
        flow = Workflow.__new__(Workflow)
        flow.data = {"autonomy": {kind: [] for kind in KINDS}, "approvals": approvals or {}}
        for limit in limits:
            flow.call_limit = limit
            flow.note_limit()
        return len(flow.data["autonomy"]["raised_call_limit"])

    def test_lowering_the_default_at_a_resume_prompt_is_not_a_budget_increase(self):
        flow = Workflow.__new__(Workflow)
        flow.data = {"autonomy": {kind: [] for kind in KINDS}, "approvals": {"baseline": {}}}
        flow.call_limit = 7
        flow.note_limit(lowered=True)
        self.assertEqual(flow.data["autonomy"]["limit"], 7)
        self.assertEqual(flow.data["autonomy"]["raised_call_limit"], [])
        flow.call_limit = 10
        flow.note_limit()
        self.assertEqual(len(flow.data["autonomy"]["raised_call_limit"]), 1)

    def test_only_a_higher_limit_than_before_counts(self):
        self.assertEqual(self.raised(13), 0, "the first limit, typed with new")
        self.assertEqual(self.raised(13, 13, None, 7), 0, "the same, the default or a lower one")
        self.assertEqual(self.raised(13, 18), 1, "a higher one")
        self.assertEqual(self.raised(18, approvals={"baseline": {}}), 1, "a first one after a run with the default")


class HeadlineTest(unittest.TestCase):
    def cancelled(self, **extra):
        return {"stage": "CANCELLED", "resume_stage": "IMPLEMENTATION", "approvals": {}, **extra}

    def test_the_headline_says_delivered_by_hand_with_the_commit_if_there_is_one(self):
        self.assertEqual(views.DELIVERED, "Delivered by hand", f"{MARK} the label")
        self.assertEqual(views.headline(self.cancelled(delivered_by_hand={"at": AT, "commit": None})),
                         "Delivered by hand", f"{MARK} no commit, no comma")
        self.assertEqual(views.headline(self.cancelled(delivered_by_hand={"at": AT, "commit": "abc1234"})),
                         "Delivered by hand, commit abc1234", f"{MARK} the commit is named")

    def test_a_plain_or_malformed_cancelled_state_still_says_cancelled(self):
        for data in (self.cancelled(), self.cancelled(delivered_by_hand="yes")):
            with self.subTest(data=data):
                self.assertEqual(views.headline(data)[:9], "Cancelled", f"{MARK} {data}")


class ShareTest(stats_tests.StatsFixture):
    def lines(self):
        return metrics.stats_lines(metrics.stats(self.local))

    def test_the_example_of_the_specification(self):
        self.fresh()
        self.write("A001", recorded("COMPLETED"))
        self.write("A002", recorded("COMPLETED", takeover=True))
        self.write("A003", by_hand_only())
        self.write("A004", stats_tests.saved("COMPLETED"))
        result = self.stats()
        self.assertPart(result["autonomy"], {"autonomous": 1, "closed": 3, "percent": 33, "not_recorded": 1,
                                             "delivered_by_hand": 1})
        line = "Autonomous: 1 of 3 closed tasks (33%) · not recorded 1"
        self.assertIn(line, self.stats_text(), f"{MARK} the line of the specification")
        lines = self.lines()
        active = next(index for index, text in enumerate(lines) if text.startswith("Active time:"))
        self.assertEqual(lines[active + 1], line, f"{MARK} right after the active time")
        self.assertEqual(lines[active + 2][:20], "Delivered by hand: 1", f"{MARK} then the tasks closed by hand")
        self.assertEqual(lines[active + 3][:14], "Suggest calls:", f"{MARK} then the suggest calls")
        self.assertEqual(lines[:2], ["Tasks: 4 · completed 3 (3 without a stop) · blocked 0 · paused 0 · cancelled 1 "
                                     "· other 0", "Model calls: 0, 0 failed"], f"{MARK} the existing lines stay")
        self.assertEqual(set(result) - {"autonomy", "suggest"}, OLD_KEYS, f"{MARK} the JSON only gains keys")
        self.assertIn("by hand", result["note"].lower(), f"{MARK} the note still speaks of tasks done by hand")

    def test_every_closed_task_is_in_the_denominator_and_only_a_clean_engine_delivery_in_the_numerator(self):
        self.fresh()
        self.write("A001", recorded("COMPLETED"))
        self.write("A002", recorded("COMPLETED", takeover=True))
        self.write("A003", by_hand_only())
        self.write("A004", stats_tests.saved("COMPLETED"))
        self.write("A005", recorded("CANCELLED", engine=False))
        self.write("A006", recorded("COMPLETED", engine=False))
        self.write("A007", recorded("COMPLETED", raised_call_limit=True))
        self.write("A008", recorded("COMPLETED", person_correction=True))
        self.write("A009", recorded("BLOCKED", engine=False))
        self.write("A010", stats_tests.saved("CANCELLED"))
        self.write("A011", stats_tests.saved("BLOCKED"))
        self.assertPart(self.stats()["autonomy"], {"autonomous": 1, "closed": 7, "percent": 14, "not_recorded": 2,
                                                   "delivered_by_hand": 1})
        self.assertIn("Autonomous: 1 of 7 closed tasks (14%) · not recorded 2", self.stats_text(), f"{MARK} the line")

    def test_a_malformed_record_is_not_a_task_closed_by_hand(self):
        self.fresh()
        self.write("B001", by_hand_only(value="yes"))
        result = self.stats()
        self.assertPart(result["autonomy"], {"autonomous": 0, "closed": 0, "percent": None, "not_recorded": 1,
                                             "delivered_by_hand": 0})
        self.assertEqual(result["tasks"]["cancelled"], 1, f"{MARK} it is a cancelled task")

    def test_without_closed_tasks_the_share_has_no_percentage(self):
        self.fresh()
        self.assertPart(self.stats()["autonomy"], {"autonomous": 0, "closed": 0, "percent": None, "not_recorded": 0,
                                                   "delivered_by_hand": 0})
        self.assertIn("Autonomous: 0 of 0 closed tasks (-) · not recorded 0", self.stats_text(), f"{MARK} no percent")


class SuggestCallsTest(stats_tests.StatsFixture):
    def result(self, name, record, base=None):
        folder = (base or self.local / suggest.FOLDER) / name
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "result.json").write_text(json.dumps(record))
        return folder

    def test_saved_calls_counts_each_result_once_and_names_a_corrupt_one(self):
        self.fresh()
        first = self.result("R001", call_record())
        self.result("R002", call_record(failure="the call ran out of time"))
        linked = self.local / suggest.FOLDER / "R003"
        linked.mkdir()
        (linked / "result.json").symlink_to(first / "result.json")
        outside = self.result("R004", call_record(), base=self.root / "elsewhere")
        (self.local / suggest.FOLDER / "R004").symlink_to(outside, target_is_directory=True)
        corrupt = self.local / suggest.FOLDER / "R005"
        corrupt.mkdir()
        (corrupt / "result.json").write_text("{not json")
        found = suggest.saved_calls(self.local)
        self.assertEqual((found["calls"], found["failed"]), (2, 1), f"{MARK} links are skipped: {found}")
        self.assertEqual(sum("R005" in str(item) for item in found["unreadable"]), 1, f"{MARK} the corrupt file is named")

    def test_a_missing_or_linked_suggest_folder_gives_no_calls(self):
        self.fresh()
        found = suggest.saved_calls(self.local)
        self.assertEqual((found["calls"], found["failed"], found["unreadable"]), (0, 0, []), f"{MARK} no folder")
        self.result("R001", call_record(), base=self.root / "outside")
        (self.local / suggest.FOLDER).symlink_to(self.root / "outside", target_is_directory=True)
        self.assertEqual(suggest.saved_calls(self.local)["calls"], 0, f"{MARK} a linked folder is skipped")

    def test_suggest_calls_have_their_own_line_and_never_mix_with_task_calls(self):
        self.fresh()
        self.write("S001", stats_tests.saved("COMPLETED", runs=[stats_tests.run("developer", "codex"),
                                                                  stats_tests.run("reviewer", "claude", failed=True)]))
        before = self.stats()
        self.result("R001", call_record())
        self.result("R002", call_record(failure="the call ran out of time"))
        after = self.stats()
        self.assertEqual(before["suggest"]["calls"], 0, f"{MARK} none before")
        self.assertPart(after["suggest"], {"calls": 2, "failed": 1})
        self.assertEqual((after["calls"]["total"], after["tokens"]["total"]["calls"]), (2, 2), f"{MARK} task calls only")
        self.assertEqual(after["calls"], before["calls"], f"{MARK} the task calls are unchanged")
        text = self.stats_text()
        self.assertIn("Suggest calls: 2, 1 failed", text, f"{MARK} their own line")
        self.assertIn("Model calls: 2, 1 failed", text, f"{MARK} the task line is unchanged")

    def test_report_stats_works_without_a_suggest_folder(self):
        self.fresh()
        self.write("S001", stats_tests.saved("COMPLETED", runs=[stats_tests.run("developer", "codex")]))
        result = self.stats()
        self.assertEqual((result["calls"]["total"], result["suggest"]["calls"]), (1, 0), f"{MARK} nothing missing")
        self.assertIn("Suggest calls: 0, 0 failed", self.stats_text(), f"{MARK} the line is there with zero")


if __name__ == "__main__":
    unittest.main()
