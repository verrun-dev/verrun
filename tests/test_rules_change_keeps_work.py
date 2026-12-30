"""A change of Verrun's rules alone ends no saved work before the owner says yes to a new baseline.

An engine upgrade, an edited policy document and a changed gate setting all change the policy hash. The approvals
given under the earlier rules must never count under the new ones, and a "no" must leave the task as it was, so the
earlier rules can go on with it. The real CLI runs here with fake agents and fake build checks.
"""
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import test_verrun as legacy
import test_closed_stays_closed as closed
import test_scope_requests as scopes
from test_auto_run import NEW, AutoRun
from verrun.controller import Controller
from verrun.core import Blocked
from verrun.providers import ProcessFailure
from verrun.workflow import Workflow

HELPER = legacy.PROD_PATH.replace("P.kt", "Codec.kt")
BASELINE = "approve F001 --baseline"


class While:
    """An answer to an approval question. The fixture compares it with "commit" while the question is open."""

    def __init__(self, action):
        self.action = action

    def __ne__(self, other):
        self.action()
        return True


def ctrl_c():
    raise KeyboardInterrupt


class RulesChange(AutoRun):
    request = scopes.ScopeRequests.request
    change_scope_file = closed.Final.change_scope_file

    def setUp(self):
        super().setUp()
        self.policy = self.root / ".verrun/policies/architecture.md"
        self.earlier = self.policy.read_bytes() if self.policy.is_file() else None
        self.look = "y"

    def change_rules(self):
        self.policy.parent.mkdir(parents=True, exist_ok=True)
        self.policy.write_bytes((self.policy.read_bytes() if self.policy.is_file() else b"") + b"\nA stricter rule.\n")

    def restore_rules(self):
        self.policy.unlink() if self.earlier is None else self.policy.write_bytes(self.earlier)

    def candidate(self):
        """A task whose verified candidate waits for the final approval. The owner approved its scope."""
        self.registered()
        self.ok("approve", "F001")
        self.answer = False
        self.cli("run", "F001")
        self.assertEqual(self.state()["stage"], "FINAL_APPROVAL_REQUIRED", "the fixture has a verified candidate")
        self.asked.clear()

    def waiting_request(self, **options):
        """A task paused at the developer's request for one more file."""
        self.request(**options)
        self.auto(*NEW)
        self.assertEqual(self.state()["stage"], "PAUSED", "the fixture waits for the owner")
        self.terminal = True

    def new_baseline(self, answer):
        self.answer = answer
        return self.auto("approve", "F001", "--baseline")


class CounterexampleTest(RulesChange):
    def test_a_completed_task_stays_completed_and_nobody_is_asked(self):
        self.auto(*NEW)
        self.assertEqual(self.state()["stage"], "COMPLETED")
        self.change_rules()
        before, self.terminal = self.task_files(), True
        for answer in (True, False):
            code, output = self.new_baseline(answer)
            self.assertEqual((code, self.task_files()), (1, before), output)
        self.assertEqual(self.asked, [])

    def test_a_yes_ends_the_waiting_scope_request_and_the_task_goes_on(self):
        self.waiting_request(entry=dict(scopes.CREATE, path=HELPER))
        request = self.state()["pending_scope"]
        self.change_rules()
        code, output = self.new_baseline(True)
        state = self.state()
        self.assertEqual((code, state["stage"], sorted(state["approvals"])), (0, "REFINED", ["baseline"]), output)
        self.assertNotIn("pending_scope", state)
        history = self.root / ".verrun/local/F001/history"
        self.assertIn(request, [json.loads(path.read_text()).get("pending_scope") for path in history.glob("*.json")])
        self.ok("resume", "F001", "--auto")
        self.assertTrue(self.committed())

    def test_no_and_ctrl_c_keep_the_request_and_the_earlier_rules_accept_it(self):
        self.waiting_request()
        self.change_rules()
        before = self.task_files()
        for name, answer, expected in (("no", False, 1), ("Ctrl-C", While(ctrl_c), 130)):
            with self.subTest(answer=name):
                code, output = self.new_baseline(answer)
                self.assertEqual((code, self.task_files()), (expected, before), output)
        self.assertEqual(len(self.asked), 2, "the owner was asked both times")
        self.restore_rules()
        self.ok("approve", "F001")
        self.ok("resume", "F001", "--auto")
        self.assertTrue(self.committed())
        self.assertEqual(self.stages().count("tests"), 1, "the checkpoint was used, nothing was written again")


class EarlierApprovalTest(RulesChange):
    def controller(self):
        return Controller(self.root, lambda root, cfg, task, state: Workflow(root, cfg, task, state, self.providers,
                                                                             self.gates), None, lambda *shown: True)

    def test_no_command_uses_or_ends_the_earlier_approvals(self):
        self.candidate()
        preview = self.controller().call("approval", {"task": "F001"})
        self.change_rules()
        before, calls, self.terminal, self.answer = self.task_files(), len(self.providers.seen), True, True
        for argv in (("run",), ("resume",), ("approve",), ("resume", "--auto", "--max-calls", "40")):
            with self.subTest(command=argv):
                code, output = self.auto(argv[0], "F001", *argv[1:])
                self.assertNotEqual(code, 0, output)
                self.assertIn(BASELINE, output)
                self.assertEqual(self.task_files(), before, output)
        code, output = self.auto("resume", "F001", "--from-commit", self.git("rev-parse", "HEAD"))
        self.assertEqual((code, self.task_files()), (1, before), output)
        self.assertIn("Verrun policy drifted", output)
        decision = {"task": "F001", "kind": "final", "digest": preview["digest"], "decision": "approve"}
        with self.assertRaises(Blocked):
            self.controller().call("approve", decision)
        self.assertEqual(self.task_files(), before)
        self.assertEqual((len(self.providers.seen), self.asked, self.committed()), (calls, [], False))
        self.restore_rules()
        self.ok("approve", "F001")
        self.assertEqual(self.state()["stage"], "COMPLETED", "the earlier rules find their approvals unchanged")

    def test_no_approval_counts_after_prepare_found_changed_rules(self):
        self.candidate()
        self.change_rules()
        flow = self.flow()
        with self.assertRaisesRegex(Blocked, "Verrun policy drifted"):
            flow.prepare()
        self.assertIn("baseline", flow.data["approvals"], "the earlier approval is history, not deleted")
        self.assertFalse(flow.has_approval("baseline"))
        self.restore_rules()
        flow.prepare()
        self.assertTrue(flow.has_approval("baseline"))

    def test_status_tells_an_approval_that_counts_from_one_that_is_history(self):
        history = "Earlier approvals"
        self.candidate()
        self.assertNotIn(history, self.ok("status", "F001"))
        self.change_rules()
        self.assertIn(history, self.ok("status", "F001"))
        self.restore_rules()
        self.assertNotIn(history, self.ok("status", "F001"))
        self.answer = True
        self.ok("approve", "F001")
        self.change_rules()
        self.assertEqual(self.state()["stage"], "COMPLETED")
        self.assertNotIn(history, self.ok("status", "F001"), "a finished task keeps its approvals")

    def test_a_yes_records_why_the_task_went_back_and_the_saved_tests_are_reused(self):
        self.candidate()
        self.change_rules()
        self.assertEqual(self.new_baseline(True)[0], 0)
        event = self.state()["events"][-1]
        self.assertEqual((event["from"], event["to"]), ("FINAL_APPROVAL_REQUIRED", "REFINED"))
        self.ok("run", "F001")
        self.assertEqual((self.state()["stage"], self.stages().count("tests")), ("COMPLETED", 1))

    def test_a_task_nobody_approved_yet_is_kept_too_and_refine_still_starts_again(self):
        self.registered()
        self.change_rules()
        before, self.terminal = self.task_files(), True
        for argv in (("run", "F001"), ("approve", "F001")):
            code, output = self.auto(*argv)
            self.assertEqual((code, self.task_files()), (1, before), output)
            self.assertIn(BASELINE, output)
        code, output = self.new_baseline(False)
        self.assertEqual((code, self.task_files()), (1, before), output)
        self.assertIn("Not approved. Nothing was changed.", output)
        self.ok("refine", "F001")
        self.assertEqual((self.state()["stage"], self.stages()), ("REFINED", ["refine"]))

    def test_a_refinement_that_is_not_ready_is_never_sent_round_in_a_circle(self):
        """No approval can be given for it, so the changed rules are recorded as before and refine is the way on."""
        self.providers.detail["outcome"] = "needs_clarification"
        self.ok("new", "bug", "Keep path encoding stable")
        self.cli("refine", "F001")
        self.assertEqual(self.state()["refinement"]["outcome"], "needs_clarification")
        self.change_rules()
        self.terminal = True
        self.new_baseline(True)
        self.assertNotIn(BASELINE, self.ok("status", "F001"))
        self.providers.detail["outcome"] = "ready"
        self.ok("refine", "F001")
        self.assertEqual(self.state()["refinement"]["outcome"], "ready")

    def test_an_automatic_run_of_a_failed_task_stops_for_the_owner_and_keeps_the_failure(self):
        """Exit code 2 says that a person must decide, 1 that the command failed. The old failure decides neither."""
        original = self.providers.invoke

        def invoke(role, *rest):
            if role == "developer":
                raise ProcessFailure("timeout", role)
            return original(role, *rest)

        self.providers.invoke = invoke
        self.auto(*NEW)
        self.assertEqual(self.state()["stage"], "FAILED", "the fixture has a failed writer")
        self.change_rules()
        before, calls = self.task_files(), len(self.providers.seen)
        code, output = self.auto("resume", "F001", "--auto")
        self.assertEqual((code, self.task_files()), (2, before), output)
        self.assertIn("Automatic run stopped for you: Verrun policy drifted", output)
        self.assertIn(BASELINE, output)
        self.assertEqual(len(self.providers.seen), calls)

    def test_a_cancelled_task_is_reopened_only_by_a_yes(self):
        self.registered()
        self.ok("approve", "F001")
        self.ok("cancel", "F001")
        self.change_rules()
        before, self.terminal = self.task_files(), True
        for argv in (("run", "F001"), ("resume", "F001")):
            code, output = self.auto(*argv)
            self.assertEqual((code, self.task_files()), (1, before), output)
        for answer in (False, While(ctrl_c)):
            self.new_baseline(answer)
            self.assertEqual(self.task_files(), before)
        self.assertEqual(self.new_baseline(True)[0], 0)
        self.assertEqual(self.state()["stage"], "REFINED")


class TimingTest(RulesChange):
    def test_a_change_while_the_question_is_open_approves_and_changes_nothing(self):
        self.candidate()
        self.change_rules()
        before, self.terminal = self.task_files(), True
        for change in (self.change_rules, self.change_scope_file):
            with self.subTest(change=change.__name__):
                code, output = self.new_baseline(While(change))
                self.assertEqual((code, self.task_files()), (1, before), output)
                self.assertIn("Baseline changed during confirmation", output)

    def test_rules_that_change_during_a_run_stop_it_and_keep_what_it_made(self):
        original = self.providers.invoke

        def invoke(role, model, prompt, cwd, schema):
            result = original(role, model, prompt, cwd, schema)
            if result.data["stage"] == "implement":
                self.change_rules()
            return result

        self.providers.invoke = invoke
        code, output = self.auto(*NEW)
        state = self.state()
        self.assertNotEqual(code, 0, output)
        self.assertEqual(self.stages(), ["refine", "tests", "implement"], "no call under the new rules")
        self.assertEqual(sorted(state["approvals"]), ["baseline"])
        self.assertEqual([run["stage"] for run in state["runs"]], self.stages(), "every finished call is in the state")
        self.providers.invoke = original
        self.restore_rules()
        self.ok("resume", "F001", "--auto")
        self.assertTrue(self.committed())
        self.assertEqual(self.stages(), ["refine", "tests", "implement", "final-review"])


class ChangedSourceTest(RulesChange):
    def test_a_changed_source_still_ends_the_approvals_and_a_no_says_what_happened(self):
        for rules in (False, True):
            with self.subTest(rules_changed_too=rules):
                self.doCleanups()
                self.setUp()
                self.registered()
                self.ok("approve", "F001")
                (self.root / "README.md").write_text("An unrelated change\n")
                if rules:
                    self.change_rules()
                code, output = self.new_baseline(False)
                state = self.state()
                self.assertEqual((code, state["stage"], state["approvals"]), (1, "BLOCKED", {}), output)
                self.assertIn("Not approved.", output)
                self.assertNotIn("Nothing was changed", output)
                self.assertIn(BASELINE, output)


if __name__ == "__main__":
    unittest.main()
