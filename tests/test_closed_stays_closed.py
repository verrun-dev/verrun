"""F066: a task delivered by hand stays final, and the Next after a changed source says what will happen.

The real CLI runs with fake agents and fake build checks in the synthetic Git repository of the other suites.
Every state.json written here is synthetic. No model, network or provider CLI is used.
"""
import json
import sys
import unittest
from unittest.mock import patch

import test_verrun as legacy
import test_delivered_by_hand as by_hand
from verrun.cli import cli
from verrun.core import Blocked, State
from verrun.rules import Rules
from verrun.workflow import Workflow

MARK = "[F066 regression]"
TITLE = "Fix path encoding"
REQUEST = "Keep path encoding stable"
DRIFTED = "See what changed and approve the new baseline. No model is called."
KOTLIN = 'source_extensions = [".kt", ".java"]'
REFUSED = (("approve", "F001"), ("approve", "F001", "--baseline"), ("refine", "F001"), ("plan", "F001"),
           ("review-plan", "F001"), ("run", "F001"), ("run", "F001", "--retry-agent"), ("resume", "F001"),
           ("resume", "F001", "--auto"), ("pause", "F001"), ("cancel", "F001"), ("commit", "F001"),
           ("close", "F001", "--delivered-by-hand"))


class Final(by_hand.Closing):
    def attempt(self, *argv):
        """The real CLI: exit code, stdout and stderr. Before the change a command on a delivered task may stop
        anywhere, so whatever it raises is reported as a refusal and the assertions below say what is wrong."""
        try:
            code, output = self.cli(*argv)
        except Exception as error:  # noqa: BLE001 - a stop of any kind must end in an assertion, not an error
            return 1, "", self.err.getvalue() + f"{type(error).__name__}: {error}"
        return code, output, self.err.getvalue()

    def delivered(self):
        """A task Codex stopped on with its quota, then closed by hand with a commit. Returns that commit."""
        self.blocked()
        head = self.head()
        self.closed("--commit", head)
        return head

    def lock_record(self):
        lock = self.root / ".verrun/local/F001/lock"
        return lock.read_bytes() if lock.exists() else b""

    def assertRefusedAsDelivered(self, argv, head):
        state = self.state()
        record, events = state["delivered_by_hand"], len(state["events"])
        before, seen = self.state_file().read_bytes(), len(self.providers.seen)
        code, output, errors = self.attempt(*argv)
        said = f"{output}{errors}"
        self.assertEqual(code, 1, f"{MARK} {argv} exits as a refused command does: {said}")
        self.assertIn("delivered by hand", errors.lower(), f"{MARK} {argv} names the delivery: {said}")
        self.assertIn(record["at"][:10], errors, f"{MARK} {argv} names when it was delivered: {said}")
        self.assertIn(head[:7], errors, f"{MARK} {argv} names the commit that was noted: {said}")
        self.assertIn("nothing was reopened", errors.lower(), f"{MARK} {argv} says nothing was reopened: {said}")
        self.assertIn("report F001", errors, f"{MARK} {argv} gives report as the next step: {said}")
        self.assertEqual(self.state_file().read_bytes(), before, f"{MARK} {argv}: the state file is unchanged")
        after = self.state()
        self.assertEqual(len(after["events"]), events, f"{MARK} {argv}: no event is added")
        self.assertEqual(after["stage"], "CANCELLED", f"{MARK} {argv}: the task stays cancelled")
        self.assertEqual(after.get("delivered_by_hand"), record, f"{MARK} {argv}: the delivery record is kept")
        self.assertEqual(len(self.providers.seen), seen, f"{MARK} {argv}: no model is called")
        self.assertEqual(self.lock_record(), b"", f"{MARK} {argv}: the lock leaves no record")

    def approved(self):
        """A refined Fast task whose scope the owner approved."""
        self.registered()
        self.ok("approve", "F001")
        self.assertEqual(self.state()["stage"], "REFINED", "the fixture task is refined and approved")
        self.assertIn("baseline", self.state()["approvals"], "the fixture scope is approved")

    def change_scope_file(self):
        path = self.root / legacy.PROD_PATH
        path.write_text(path.read_text() + "changed by the owner\n")

    def change_policy(self):
        path = self.root / ".verrun/policies/architecture.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text((path.read_text() if path.is_file() else "") + "\nSynthetic policy change.\n")

    def close_planned_files(self):
        """A rule change that closes the planned .kt files while every file stays as it was."""
        path = self.root / ".verrun/verrun.toml"
        text = path.read_text()
        self.assertIn(KOTLIN, text, "the fixture configuration takes .kt files as source")
        path.write_text(text.replace(KOTLIN, 'source_extensions = [".java"]'))

    def listed_title(self):
        return next((line for line in self.ok("list").splitlines() if line.startswith("F001")), "")

    def assertRefineNext(self, following, why):
        self.assertNotEqual(following["text"], DRIFTED, f"{MARK} {why}: not the baseline text: {following}")
        self.assertIn("one model call", following["text"], f"{MARK} {why}: the cost is named: {following}")
        self.assertEqual(following["commands"][-1:], [f"{cli()} refine F001"], f"{MARK} {why}: refine: {following}")
        self.assertNotIn(f"{cli()} approve F001 --baseline", following["commands"],
                         f"{MARK} {why}: no approval that will fail: {following}")


class RefusalTest(Final):
    def test_the_f064_sequence_changes_nothing_and_names_the_delivery(self):
        self.blocked()
        self.change_scope_file()
        head = self.head()
        self.closed("--commit", head)
        title = self.status()["title"]
        self.assertEqual(title, TITLE, "the fixture task has its refined title")
        self.assertRefusedAsDelivered(("approve", "F001", "--baseline"), head)
        self.assertEqual(self.status()["title"], title, f"{MARK} the title is unchanged")

    def test_every_command_that_changes_a_task_refuses_a_delivered_one(self):
        head = self.delivered()
        fresh = self.state_file().read_bytes()
        for argv in REFUSED:
            with self.subTest(argv=argv):
                self.state_file().write_bytes(fresh)
                self.providers.failures.clear()
                self.assertRefusedAsDelivered(argv, head)


class KeptTest(Final):
    def test_an_ordinary_cancelled_task_still_resumes(self):
        self.blocked()
        self.ok("cancel", "F001")
        self.assertNotIn("delivered_by_hand", self.state(), "the fixture task is an ordinary cancel")
        seen = len(self.providers.seen)
        code, output, errors = self.attempt("resume", "F001")
        self.assertNotIn("nothing was reopened", errors.lower(), f"an ordinary cancel is no delivery: {output}{errors}")
        self.assertNotEqual(self.state()["stage"], "CANCELLED", f"the task continues: {output}{errors}")
        self.assertIn("Explicit resume", [event["note"] for event in self.state()["events"]], "resumed as today")
        self.assertGreater(len(self.providers.seen), seen, "the resumed task goes on with its next model call")

    def test_read_only_commands_and_a_dry_run_still_work_on_a_delivered_task(self):
        self.delivered()
        before = self.state_file().read_bytes()
        for argv in (("status", "F001"), ("status", "F001", "--json"), ("show", "F001"), ("list",),
                     ("diff", "F001", "--json"), ("run", "F001", "--dry-run")):
            with self.subTest(argv=argv):
                self.ok(*argv)
                self.assertEqual(self.state_file().read_bytes(), before, f"{argv} changes nothing")
        self.assertIn("Delivered by hand", self.ok("report", "F001"), "report still shows the delivery")
        self.assertEqual(self.state()["stage"], "CANCELLED", "the task stays delivered")

    def test_close_without_the_option_on_a_delivered_task_names_the_delivery(self):
        head = self.delivered()
        self.assertRefusedAsDelivered(("close", "F001"), head)
        self.assertNotIn(by_hand.SENTENCE, self.err.getvalue(), f"{MARK} a delivered task is not sent to cancel")

    def test_policy_only_drift_keeps_todays_next(self):
        self.approved()
        self.change_policy()
        self.assertEqual(self.status()["next"], {"text": DRIFTED, "commands": [f"{cli()} approve F001 --baseline"]},
                         "the saved refinement can be kept, so Next is today's")

    def test_a_declined_baseline_approval_on_a_backlog_task_says_nothing_new(self):
        self.ok("new", "bug", REQUEST)  # registered only: the state file is first written by refine
        self.answer = False
        code, output, errors = self.attempt("approve", "F001", "--baseline")
        self.assertNotIn("A new refinement is required.", output, f"nothing was sent back: {output}{errors}")


class DriftNextTest(Final):
    def test_a_changed_scope_file_seen_by_status_gives_refine_and_one_refine_works(self):
        self.approved()
        self.change_scope_file()
        before = self.state_file().read_bytes()
        info = self.status()
        self.assertEqual(self.state_file().read_bytes(), before, "status writes nothing")
        self.assertNotIn("stale", [key for key, value in self.state().items() if value is True], "no drift recorded")
        self.assertRefineNext(info["next"], "a scope file changed")
        self.assertIn(f"{cli()} refine F001", self.ok("status", "F001"), f"{MARK} the status text names refine")
        events, seen = len(self.state()["events"]), len(self.providers.seen)
        code, output, errors = self.attempt("refine", "F001")
        self.assertEqual(code, 0, f"{MARK} the shown Next succeeds: {output}{errors}")
        state = self.state()
        self.assertEqual(state["stage"], "REFINED", f"{MARK} the task is refined again: {output}{errors}")
        self.assertIn("refinement", state, f"{MARK} a refinement is saved")
        self.assertNotIn("BLOCKED", [event["to"] for event in state["events"][events:]], f"{MARK} nothing blocked")
        self.assertEqual(len(self.providers.seen) - seen, 1, f"{MARK} it costs one model call")

    def test_the_same_drift_already_recorded_gives_refine_and_one_refine_works(self):
        self.approved()
        self.change_scope_file()
        self.attempt("run", "F001", "--non-interactive")
        self.assertIs(self.state().get("stale"), True, "the fixture drift is recorded")
        self.assertRefineNext(self.status()["next"], "a recorded drift of a scope file")
        code, output, errors = self.attempt("refine", "F001")
        self.assertEqual(code, 0, f"{MARK} the shown Next succeeds: {output}{errors}")
        self.assertEqual(self.state()["stage"], "REFINED", f"{MARK} the task is refined again")

    def test_a_rule_that_closes_a_planned_file_gives_refine(self):
        self.approved()
        self.close_planned_files()
        self.assertRefineNext(self.status()["next"], "a rule closed a planned file")

    def test_policy_only_drift_seen_by_status_then_one_refine_restarts_the_refinement(self):
        self.approved()
        self.change_policy()
        self.status()
        events = len(self.state()["events"])
        code, output, errors = self.attempt("refine", "F001")
        self.assertEqual(code, 0, f"{MARK} the first refine works: {output}{errors}")
        state = self.state()
        self.assertEqual(state["stage"], "REFINED", f"{MARK} the refinement restarted: {output}{errors}")
        self.assertIn("refinement", state, f"{MARK} a refinement is saved")
        self.assertNotIn("BLOCKED", [event["to"] for event in state["events"][events:]], f"{MARK} nothing blocked")
        self.assertEqual(self.status()["title"], TITLE, f"{MARK} the title is kept")


class BacklogTest(Final):
    def assertTitleKept(self, why):
        self.assertEqual(self.status()["title"], TITLE, f"{MARK} {why}: status keeps the earlier title")
        self.assertNotIn("Registered, not refined yet", self.status()["title"], f"{MARK} {why}: not the headline")
        line = self.listed_title()
        self.assertIn(TITLE, line, f"{MARK} {why}: the list keeps the earlier title: {line}")
        self.assertNotIn(REQUEST, line, f"{MARK} {why}: not the request text: {line}")
        self.assertIn(TITLE, self.ok("report", "F001"), f"{MARK} {why}: the report header keeps it")

    def test_a_changed_scope_file_sends_the_task_back_with_refine_and_its_title(self):
        self.approved()
        self.change_scope_file()
        code, output, errors = self.attempt("approve", "F001", "--baseline")
        self.assertEqual(code, 1, f"{MARK} the approval is not given: {output}{errors}")
        self.assertEqual(self.state()["stage"], "BACKLOG", f"the fixture ends in BACKLOG: {output}{errors}")
        self.assertEqual(output.count(f"{cli()} refine F001"), 1, f"{MARK} refine is printed once: {output}")
        self.assertIn("A new refinement is required.", output, f"{MARK} it says why: {output}")
        self.assertTitleKept("refinement_current route")

    def test_a_rule_that_closes_a_planned_file_sends_the_task_back_with_one_refine_and_its_title(self):
        self.approved()
        self.close_planned_files()
        code, output, errors = self.attempt("approve", "F001", "--baseline")
        self.assertEqual(code, 1, f"{MARK} the approval is not given: {output}{errors}")
        self.assertEqual(self.state()["stage"], "BACKLOG", f"the fixture ends in BACKLOG: {output}{errors}")
        self.assertEqual(output.count(f"{cli()} refine F001"), 1, f"{MARK} refine is printed once: {output}")
        self.assertTitleKept("scope_problem route")

    def test_a_failed_refine_keeps_the_title_and_the_next_refine_replaces_it(self):
        self.approved()
        self.change_scope_file()
        self.providers.failures.append(("refine", "codex", "quota"))
        code, output, errors = self.attempt("refine", "F001")
        self.assertNotEqual(code, 0, f"the fixture refine fails: {output}{errors}")
        self.assertEqual(self.state().get("kept_title"), TITLE, f"{MARK} the state keeps the earlier title")
        self.assertEqual(self.status()["title"], TITLE, f"{MARK} status still shows it")
        self.providers.failures.clear()
        self.providers.detail["title"] = "Fix path encoding everywhere"
        code, output, errors = self.attempt("refine", "F001")
        self.assertEqual(code, 0, f"{MARK} the second refine works: {output}{errors}")
        self.assertEqual(self.status()["title"], "Fix path encoding everywhere", f"{MARK} the new title replaces it")

    def raced_baseline_approval(self, change):
        """approve --baseline where Rules.approve reads a scope file that was edited after an earlier read."""
        self.approved()
        change()
        inside, real = Rules.approve.__code__, Rules.refinement_current

        def raced(flow, replacement, task_hash):
            if sys._getframe(1).f_code is inside:
                return False  # the approval's own read sees a scope file changed since the earlier read
            return real(flow, replacement, task_hash)

        with patch.object(Rules, "refinement_current", raced):
            code, output, errors = self.attempt("approve", "F001", "--baseline")
        self.assertEqual(self.state()["stage"], "BACKLOG", f"the fixture ends in BACKLOG: {output}{errors}")
        self.assertEqual(code, 1, f"{MARK} the approval is not given: {output}{errors}")
        self.assertEqual(output.count(f"{cli()} refine F001"), 1,
                         f"{MARK} the Next follows the actual return to BACKLOG: {output}")
        self.assertTitleKept("a return to BACKLOG found only by the approval")

    def test_a_policy_change_where_approve_finds_a_changed_scope_file_still_prints_refine_once(self):
        self.raced_baseline_approval(self.change_policy)

    def test_a_closed_planned_file_where_approve_finds_a_changed_scope_file_still_prints_refine_once(self):
        self.raced_baseline_approval(self.close_planned_files)


class ReviewTest(Final):
    def test_a_completed_task_with_a_damaged_archived_diff_stays_completed(self):
        """Behaviour that stays: only confirmed drift sends a task back, never a completed one."""
        self.completed()
        saved = self.state_file().read_bytes()
        record = self.state()["exported_diff"]
        archived = self.state_file().parent / record["path"]
        diff = archived.read_bytes()
        for argv in (("refine", "F001"), ("approve", "F001", "--baseline")):
            for damage in ("missing", "altered"):
                with self.subTest(argv=argv, damage=damage):
                    self.state_file().write_bytes(saved)
                    archived.write_bytes(diff)
                    if damage == "missing":
                        archived.unlink()
                    else:
                        archived.write_bytes(diff + b"synthetic change of the archived diff\n")
                    events, seen = len(self.state()["events"]), len(self.providers.seen)
                    code, output, errors = self.attempt(*argv)
                    state = self.state()
                    said = f"{output}{errors}"
                    self.assertEqual(state["stage"], "COMPLETED", f"{argv} keeps the task completed: {said}")
                    self.assertIn("final", state["approvals"], f"{argv} keeps the final approval: {said}")
                    self.assertIn("refinement", state, f"{argv} keeps the refinement: {said}")
                    self.assertEqual(state.get("exported_diff"), record, f"{argv} keeps the archived diff record")
                    self.assertNotIn("BACKLOG", [event["to"] for event in state["events"][events:]],
                                     f"{argv} sends nothing back: {said}")
                    self.assertEqual(len(self.providers.seen), seen, f"{argv} calls no model")

    def test_a_drifted_refinement_checkpoint_is_dropped_and_one_refine_works(self):
        self.ok("new", "bug", REQUEST)
        with patch.object(Workflow, "finish_refinement", side_effect=Blocked("synthetic stop after the checkpoint")):
            self.attempt("refine", "F001")
        self.assertIn("pending_refinement", self.state(), "the fixture refinement stopped at its checkpoint")
        self.change_scope_file()
        seen = len(self.providers.seen)
        code, output, errors = self.attempt("refine", "F001")
        self.assertEqual(code, 0, f"{MARK} refine after the drift works: {output}{errors}")
        state = self.state()
        self.assertEqual(state["stage"], "REFINED", f"{MARK} the task is refined: {output}{errors}")
        self.assertNotIn("pending_refinement", state, f"{MARK} the obsolete checkpoint is cleared")
        self.assertEqual(len(self.providers.seen) - seen, 1, f"{MARK} a new refinement, not the drifted checkpoint")

    def test_an_altered_saved_plan_is_no_drift_and_never_restarts_the_refinement(self):
        self.approved()
        self.damaged_plan()
        events, seen = len(self.state()["events"]), len(self.providers.seen)
        code, output, errors = self.attempt("refine", "F001")
        state, said = self.state(), f"{output}{errors}"
        self.assertNotEqual(code, 0, f"{MARK} a damaged plan stops refine: {said}")
        self.assertIn("refinement", state, f"{MARK} the refinement is kept: {said}")
        self.assertNotIn("BACKLOG", [event["to"] for event in state["events"][events:]], f"{MARK} not sent back: {said}")
        self.assertEqual(len(self.providers.seen), seen, f"{MARK} no model is called")

    def test_a_baseline_approval_that_drops_a_checkpoint_prints_a_refine_that_works_at_once(self):
        self.ok("new", "bug", REQUEST)
        with patch.object(Workflow, "finish_refinement", side_effect=Blocked("synthetic stop after the checkpoint")):
            self.attempt("refine", "F001")
        self.assertIn("pending_refinement", self.state(), "the fixture refinement stopped at its checkpoint")
        self.change_scope_file()
        code, output, errors = self.attempt("approve", "F001", "--baseline")
        self.assertEqual(self.state()["stage"], "BACKLOG", f"the fixture ends in BACKLOG: {output}{errors}")
        self.assertIn(f"{cli()} refine F001", output, f"{MARK} refine is the next step: {output}{errors}")
        seen = len(self.providers.seen)
        code, output, errors = self.attempt("refine", "F001")
        self.assertEqual(code, 0, f"{MARK} the printed refine works the first time: {output}{errors}")
        state = self.state()
        self.assertEqual(state["stage"], "REFINED", f"{MARK} the task is refined: {output}{errors}")
        self.assertNotIn("pending_refinement", state, f"{MARK} the obsolete checkpoint is cleared")
        self.assertEqual(len(self.providers.seen) - seen, 1, f"{MARK} one model call")

    def test_the_title_is_saved_in_the_same_write_that_sends_the_task_back(self):
        self.approved()
        self.change_scope_file()
        saved, real = [], State.save

        def save(state):
            real(state)
            saved.append((state.data["stage"], state.data.get("kept_title")))

        with patch.object(State, "save", save):
            self.attempt("approve", "F001", "--baseline")
        self.assertIn("BACKLOG", [stage for stage, _ in saved], "the fixture sends the task back")
        self.assertEqual([title for stage, title in saved if stage == "BACKLOG" and title != TITLE], [],
                         f"{MARK} no saved BACKLOG state is without the title: {saved}")

    def damaged_plan(self):
        """A saved plan whose bytes no longer match its record, while source, specification and policy are unchanged."""
        data = self.state()
        data["plan"] = {"path": "synthetic-plan/report.md", "sha256": "0" * 64}
        path = self.state_file().parent / "synthetic-plan/report.md"
        path.parent.mkdir()
        path.write_text("synthetic plan, altered\n")
        self.state_file().write_text(json.dumps(data))


if __name__ == "__main__":
    unittest.main()
