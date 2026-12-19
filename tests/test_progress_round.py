"""One bounded automatic review correction, with independent evidence before and after it."""
from pathlib import Path
import json
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_finding_edits import EditsFixture, PROD, TEST, finding
from test_mixed_findings import ROUND
from verrun.core import Blocked
from verrun.main import Auto
from verrun.workflow import LimitReached

FIRST = "Skip unmatched tests when filling places"
SECOND = "Handle missing files during discovery"
LAST = "Keep equal scores stable across file orders"


def issue(text, edits=(TEST, PROD), origin="introduced"):
    return finding(text, list(edits), origin=origin)


class ProgressRoundTest(EditsFixture):
    def prepared(self, *, green=True, risk=None, last=None, reject=False, resolved=True, verified=True):
        self.reviewed = {"code_reviewer": [[issue(FIRST)], [issue(SECOND)],
                                           [issue(LAST)] if last is None else last,
                                           [issue("Another defect")] if reject else []]}
        script = [("CHANGES_REQUIRED", True, None)] * 3 + [
            ("CHANGES_REQUIRED" if reject else "APPROVED", reject, None)]
        original = self.providers.invoke
        self.checks = []

        def invoke(role, model, prompt, cwd, schema):
            answer = original(role, model, prompt, cwd, schema)
            required = json.loads(schema.read_text())["required"]
            for name, value in (("previous_findings_resolved", resolved), ("regressions_verified", verified)):
                if name in required:
                    self.checks.append((role, name))
                    if value is not None:
                        answer.data[name] = value
            return answer

        self.providers.invoke = invoke
        flow = self.start(code=script, green=green, risk=risk)
        flow.grant([c for c in flow.planned_calls() if c["stage"] not in {"plan", "review"}])
        self.automatic(flow, 50)
        return flow

    def automatic(self, flow, limit):
        auto = Auto("run --auto", limit)
        flow.auto, flow.call_limit = True, limit
        flow.more_calls = auto.more(flow)
        flow.extra_allowed = lambda n: auto.allows(flow, n)

    def test_extra_round_requires_new_regression_and_all_checks_then_stops_for_approval(self):
        flow = self.prepared(green=False, last=[issue(LAST), issue("Avoid reading unranked files", [PROD], "missed")])
        _, error = self.drive(flow)
        self.finished(flow, error)
        self.assertEqual(self.after_first_review(), ROUND * 3)
        self.assertEqual(self.gates.calls, ["red", "green"] * 4)
        self.assertEqual(self.counters(flow), (3, 3))
        self.assertEqual(self.checks, [("code_reviewer", "previous_findings_resolved"),
                                       ("code_reviewer", "regressions_verified")])
        self.assertIn("previous_findings_resolved", self.prompts("final-review")[-2])
        self.assertIn("regressions_verified", self.prompts("final-review")[-1])
        self.assertIn("regression test for each", self.prompts("tests")[-1])
        self.assertTrue(any("progress" in event["note"] for event in flow.data["events"]))
        self.assertTrue(flow.approval_value("final")["regressions_verified"])
        flow.data["final_review"].pop("regressions_verified")
        with self.assertRaisesRegex(Blocked, "regression"):
            flow.approval_value("final")

    def test_full_round_must_fit_before_state_changes_and_resume_reuses_review(self):
        flow = self.prepared(risk="security")
        self.advance_to_limit(flow)
        made = flow.calls_made()
        self.automatic(flow, made + 2 + 3)
        _, error = self.drive(flow)
        self.assertIsInstance(error, LimitReached)
        self.assertEqual(flow.calls_made(), made + 2)
        self.assertEqual(self.counters(flow), (2, 2))
        self.assertNotIn("pending_implementation", flow.data)
        self.automatic(flow, made + 2 + 4)
        _, error = self.drive(flow)
        self.finished(flow, error)
        self.assertEqual(flow.calls_made(), made + 2 + 4)
        self.assertEqual(self.stages()[-4:], ["tests", "correct", "final-review", "final-review"])
        self.assertEqual(self.counters(flow), (3, 3))

    def advance_to_limit(self, flow):
        for _ in range(2):
            _, error = self.drive(flow, "FINAL_REVIEW")
            self.assertIsNone(error)
            _, error = self.drive(flow, "TEST_IMPLEMENTATION")
            self.assertIsNone(error)
        _, error = self.drive(flow, "FINAL_REVIEW")
        self.assertIsNone(error)
        self.assertEqual(self.counters(flow), (2, 2))

    def test_no_fourth_correction_even_after_new_findings(self):
        flow = self.prepared(reject=True)
        _, error = self.drive(flow)
        self.assertIsInstance(error, Blocked)
        self.assertIn("Correction limit reached", str(error))
        self.assertEqual(self.after_first_review(), ROUND * 3)
        self.assertEqual(self.counters(flow), (3, 3))

    def test_approval_without_regression_confirmation_cannot_finish(self):
        flow = self.prepared(verified=False)
        _, error = self.drive(flow)
        self.assertIsInstance(error, Blocked)
        self.assertIn("regression", str(error))
        self.assertEqual(self.counters(flow), (3, 3))
        self.assertNotIn("final", flow.data["approvals"])

    def test_missing_closure_stops_at_the_original_limit(self):
        flow = self.prepared(resolved=None)
        _, error = self.drive(flow)
        self.assertIn("Correction limit reached", str(error))
        self.assertEqual(self.counters(flow), (2, 2))
        self.assertEqual(self.after_first_review(), ROUND * 2)

    def test_eligibility_fails_closed(self):
        flow = self.prepared()
        self.advance_to_limit(flow)
        review = {"previous_findings_resolved": True, "findings": [issue(LAST)]}
        self.assertTrue(flow.can_extend_review(review))
        for findings in ([], [issue(FIRST.upper())], [issue(SECOND)], [issue(LAST, origin="unresolved")],
                         [issue(LAST, origin="decision")], [issue(LAST, origin=None)],
                         [issue(LAST, [PROD])], [issue(LAST, [])], [issue(LAST, [TEST, "other.kt"])],
                         [issue("one"), issue("two"), issue("three")]):
            with self.subTest(findings=findings):
                self.assertFalse(flow.can_extend_review(dict(review, findings=findings)))
        for value in (False, None, 1, "yes"):
            self.assertFalse(flow.can_extend_review(dict(review, previous_findings_resolved=value)))
        flow.auto = False
        self.assertFalse(flow.can_extend_review(review))
        self.automatic(flow, None)
        self.assertFalse(flow.can_extend_review(review))
        self.automatic(flow, 50)
        prior = flow.data["correction_history"][0]
        candidate = prior.pop("candidate")
        self.assertFalse(flow.can_extend_review(review))
        prior["candidate"] = flow.data["verified_candidate"]
        self.assertFalse(flow.can_extend_review(review))
        prior["candidate"] = candidate
        prior["findings"] = ["x" * 290] * 8
        self.assertFalse(flow.can_extend_review(review))
        flow.data["correction_history"].pop(0)
        self.assertFalse(flow.can_extend_review(review))

    def test_reserved_calls_are_not_started_and_reduced_limit_stops_before_test_only_round(self):
        flow = self.prepared(last=[issue("Add a regression for empty input", [TEST])])
        self.advance_to_limit(flow)
        _, error = self.drive(flow, "TEST_IMPLEMENTATION")
        self.assertIsNone(error)
        allowance = flow.data["model_calls"]
        for stage in ("tests", "final-review"):
            self.assertEqual(allowance["planned"][stage] - allowance["started"][stage], 1)
        made = flow.calls_made()
        self.automatic(flow, made + 1)
        _, error = self.drive(flow)
        self.assertIsInstance(error, LimitReached)
        self.assertEqual(flow.calls_made(), made)
        self.automatic(flow, made + 2)
        _, error = self.drive(flow)
        self.finished(flow, error)
        self.assertEqual(self.stages()[-2:], ["tests", "final-review"])
        self.assertEqual(flow.calls_made(), made + 2)

    def test_an_unchanged_test_proposal_cannot_buy_a_fix(self):
        flow = self.prepared()
        self.advance_to_limit(flow)
        original = self.providers.invoke

        def repeat(role, model, prompt, cwd, schema):
            answer = original(role, model, prompt, cwd, schema)
            if role == "test_writer":
                change = answer.data["changes"][0]
                change["after"] = change["after"].replace("alias4()", "alias3()")
            return answer

        self.providers.invoke = repeat
        _, error = self.drive(flow)
        self.assertIsInstance(error, Blocked)
        self.assertIn("changed regression tests", str(error))
        self.assertEqual(self.stages()[-1], "tests")
        self.assertEqual(self.providers.count("correct"), 2)

    def test_failed_green_after_extension_cannot_start_a_build_correction(self):
        flow = self.prepared()
        self.advance_to_limit(flow)
        self.gates.green = lambda *args: [{"gate": "GREEN", "passed": False, "exit_code": 1}]
        _, error = self.drive(flow)
        self.assertIsInstance(error, Blocked)
        self.assertIn("Correction limit reached", str(error))
        self.assertEqual(self.counters(flow), (3, 3))
        self.assertEqual(self.providers.count("correct"), 3)
        self.assertEqual(self.providers.count("final-review"), 3)

    def at_history_window(self, sequence, first=FIRST):
        """Reach the next review through real corrections, with a scripted check for each round."""
        limit = sequence.count("review")
        self.base.cfg["verrun"]["max_correction_iterations"] = limit
        flow = self.prepared()
        self.final["code_reviewer"] = ([("CHANGES_REQUIRED", True, None)] * (limit + 1)
                                       + [("APPROVED", False, None)])
        earlier = [first, SECOND, "Count each path once", "Skip stale paths"][:limit]
        self.reviewed["code_reviewer"] = [[issue(text)] for text in earlier + [LAST]] + [[]]
        steps = iter(sequence)

        def green(*args):
            self.gates.calls.append("green")
            if next(steps, None) == "build":
                return [{"gate": "GREEN", "passed": False, "exit_code": 1}]
            return [{"gate": "GREEN", "passed": True}]

        self.gates.green = green
        for step in sequence:
            stop = "TEST_IMPLEMENTATION" if step == "review" else "IMPLEMENTATION"
            # Finish the preceding writers before asking to stop at the next correction.
            _, error = self.drive(flow, "GREEN_VERIFICATION")
            self.assertIsNone(error)
            _, error = self.drive(flow, stop)
            self.assertIsNone(error)
        _, error = self.drive(flow, "FINAL_REVIEW")
        self.assertIsNone(error)
        self.assertEqual(self.counters(flow), (len(sequence), limit))
        return flow

    def verify_window(self, sequence):
        flow = self.at_history_window(sequence)
        self.assertEqual(len(self.saved()["correction_history"]), 3)
        repeated = {"previous_findings_resolved": True, "findings": [issue(FIRST)]}
        self.assertFalse(flow.can_extend_review(repeated))
        _, error = self.drive(flow)
        self.finished(flow, error)
        self.assertEqual(self.counters(flow), (len(sequence) + 1, sequence.count("review") + 1))
        self.assertEqual(self.checks, [("code_reviewer", "previous_findings_resolved"),
                                       ("code_reviewer", "regressions_verified")])
        self.assertIn("Round 1 finding: " + FIRST, self.prompts("final-review")[-2])
        self.assertEqual(self.stages()[-3:], ROUND)

    def test_window_review_build_build_review(self):
        self.verify_window(["review", "build", "build", "review"])

    def test_window_review_build_review_build(self):
        self.verify_window(["review", "build", "review", "build"])

    def test_window_four_short_reviews(self):
        self.verify_window(["review"] * 4)

    def test_window_missing_candidate_still_refuses_the_extra_round(self):
        flow = self.at_history_window(["review", "build", "build", "review"])
        self.assertIn(FIRST, flow.history_wording())
        flow.data["correction_history"][-1].pop("candidate")
        _, error = self.drive(flow)
        self.assertIn("Correction limit reached", str(error))
        self.assertEqual(self.counters(flow), (4, 2))

    def test_window_dropped_findings_still_refuse_the_extra_round(self):
        flow = self.at_history_window(["review"] * 4, first="長" * 750)
        text, complete = flow.history_summary()
        self.assertFalse(complete)
        self.assertLessEqual(len(text.encode()), 2048)
        _, error = self.drive(flow)
        self.assertIn("Correction limit reached", str(error))
        self.assertEqual(self.counters(flow), (4, 4))
