"""--auto stops at the scope of a task that changes production code and names no test file.

The real CLI runs here with fake agents and fake build checks, and with nobody at the terminal unless a test
says so. What is proved: that such a run stops before any writer with the reason and `verrun approve ID`,
that the person's approval lets `resume --auto` go on to a commit, and that documentation, a named test file
or an owner who answers at the terminal still run through.
"""
import unittest

import test_verrun as legacy
import test_auto_run as auto
from verrun import main as app

NEW = auto.NEW
REASON = "the task changes production code and names no test file, so no test would show the change"
MARKER = "[F061 regression]"
NO_TESTS = {"test_files": [], "verification": "green", "red_suite": None, "paths": [legacy.PROD_PATH],
            "implementation_files": [legacy.PROD_PATH]}


class WithoutTests(auto.AutoRun):
    def without_tests(self, **detail):
        self.providers.detail.update(NO_TESTS, **detail)

    def stopped(self, *argv, stage="REFINED", approvals=()):
        code, output = self.auto(*argv)
        data = self.flow().data
        self.assertEqual((code, data["stage"], sorted(data["approvals"])),
                         (app.STOPPED, stage, sorted(approvals)), f"{MARKER}\n{output}")
        self.assertFalse(self.committed(), MARKER)
        self.assertEqual(self.questions, [], "it stops; it does not ask")
        return output


class StopsWithoutATestFileTest(WithoutTests):
    def test_production_code_without_a_test_file_stops_before_the_first_writer(self):
        self.without_tests()
        output = self.stopped(*NEW)
        self.assertEqual(self.stages(), ["refine"], f"{MARKER} no writer was called")
        self.assertIn(f"stopped before this approval: {REASON}", output, MARKER)
        self.assertIn("./verrun approve F001", output, MARKER)
        self.assertEqual(self.actors(), {}, MARKER)

    def test_after_the_persons_approval_resume_auto_completes_and_commits(self):
        self.without_tests()
        self.stopped(*NEW)
        self.ok("approve", "F001")
        code, output = self.auto("resume", "F001", "--auto")
        self.assertEqual((code, self.state()["stage"], self.committed()), (0, "COMPLETED", True),
                         f"{MARKER}\n{output}")
        self.assertNotIn(REASON, output, "the approved scope is not asked about again")
        actors = self.actors()
        self.assertFalse(actors["baseline"].startswith("automatic"), "the scope approval is the person's")
        self.assertEqual(actors["final"], "automatic · ./verrun resume F001 --auto")

    def test_resume_auto_stops_at_an_unapproved_scope(self):
        self.without_tests()
        self.registered()
        calls = len(self.providers.seen)
        output = self.stopped("resume", "F001", "--auto")
        self.assertEqual(len(self.providers.seen), calls, f"{MARKER} no model call was started")
        self.assertIn(f"stopped before this approval: {REASON}", output, MARKER)
        self.assertIn("./verrun approve F001", output, MARKER)

    def test_the_refusal_is_skipped_only_because_the_person_answers(self):
        self.without_tests()
        self.registered()
        flow, run = self.flow(), app.Auto("./verrun run F001 --auto")
        self.assertIsNone(run.refusal(flow, "baseline", None, None, asked=True), "the owner answers this one")
        self.assertEqual(run.refusal(flow, "baseline", None, None, asked=False), REASON, MARKER)


class StillRunsThroughTest(WithoutTests):
    def test_documentation_only_runs_through(self):
        (self.root / "README.md").write_text("Old description\n")
        self.git("add", "README.md")
        self.git("commit", "-qm", "the owner's readme")
        self.without_tests(implementation_files=["README.md"], paths=["README.md"])
        code, output = self.auto(*NEW)
        self.assertEqual((code, self.state()["stage"], self.committed()), (0, "COMPLETED", True), output)
        self.assertNotIn(REASON, output)
        self.assertEqual(self.git("show", "verrun/F001:README.md"), "implemented",
                         "the documentation change reached the branch")

    def test_production_with_a_test_file_and_green_verification_runs_through(self):
        self.providers.detail.update(verification="green", red_suite=None)
        code, output = self.auto(*NEW)
        self.assertEqual((code, self.state()["stage"], self.committed()), (0, "COMPLETED", True), output)
        self.assertNotIn(REASON, output)

    def test_production_with_a_test_file_and_red_verification_runs_through(self):
        code, output = self.auto(*NEW)
        self.assertEqual((code, self.state()["stage"], self.committed()), (0, "COMPLETED", True), output)
        self.assertNotIn(REASON, output)
        self.assertEqual(self.actors()["baseline"], f"automatic · {auto.TYPED}")

    def test_the_owner_at_the_terminal_is_asked_and_not_stopped(self):
        self.terminal, self.answer = True, "commit"
        self.without_tests(risk="deep", pipeline="standard")
        code, output = self.auto(*NEW)
        self.assertEqual((code, self.state()["stage"], self.committed()), (0, "COMPLETED", True), output)
        self.assertEqual([kind for kind, _, _ in self.asked], ["baseline", "plan", "final"])
        self.assertNotIn("names no test file", output)
        self.assertNotIn("stopped before this approval", output)


if __name__ == "__main__":
    unittest.main()
