"""F084: a review finding may name in edits the files that must change. A blocking finding whose edits are all
outside the approved scope stops the task before any correction, plan revision or model call; the files that are in
scope decide which writer corrects it; a finding without edits is routed as today.

The workflow runs with the fake agents and gates of test_mixed_findings (test_resilience, test_intake): no model,
network or provider CLI is used. Every path and text here is synthetic, and no value is credential-shaped.
"""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_verrun as legacy
from test_mixed_findings import REPORT, MixedFixture
from verrun import views
from verrun.core import Blocked
from verrun.rules import findings_digest, findings_schema, shown_finding, validate_findings
from verrun.workflow import PENDING_IMPLEMENTATION, implementation_findings, outside_scope, test_writer_first

MARK = "[F084 regression]"
TEST = legacy.TEST_PATH
PROD = legacy.PROD_PATH
OUTSIDE = "shop-dsl/src/main/kotlin/Other.kt"
TASK = {"test_files": [TEST], "implementation_files": [PROD]}
PROD_UNTESTED = f"{PROD}:3 is untested"
TEST_ONLY = f"{TEST}:12 asserts nothing"
PRODUCTION = f"{PROD} misses the empty case"
OTHER = "Other.kt must handle the empty case too"
LIMIT_PHRASES = ("Correction limit reached", "Plan revision limit reached", "Model call limit reached")
PROMPTS = Path(__file__).resolve().parents[1] / "src/verrun/prompts"
ABSENT = object()


def finding(text, edits=ABSENT, severity="blocking", **extra):
    item = {"text": text, "severity": severity, **extra}
    if edits is not ABSENT:
        item["edits"] = edits
    return item


class EditsFixture(MixedFixture):
    """Review findings are given whole, edits included: per role, one findings list per review call."""

    def setUp(self):
        super().setUp()
        self.reviewed, self.planned = {}, {}
        inner = self.providers.invoke

        def invoke(role, model, prompt, cwd, schema):
            result = inner(role, model, prompt, cwd, schema)
            data, stage = result.data, result.data["stage"]
            queue = (self.reviewed if stage == "final-review"
                     else self.planned if stage in {"review", "rereview"} else {})
            if queue.get(role):
                data["findings"] = queue[role].pop(0)
                if stage != "final-review":
                    data["verdict"], data["report"] = "CHANGES_REQUIRED", REPORT
            return result

        self.providers.invoke = invoke

    def final_round(self, findings, required=False, role="code_reviewer", risk=None):
        """A final review that asks for changes with these findings, then one that approves."""
        script = [("CHANGES_REQUIRED", required, None), ("APPROVED", False, None)]
        self.reviewed = {role: [list(findings)]}
        if role == "code_reviewer":
            return self.start(code=script, risk=risk)
        return self.start(security=script, risk=risk)

    def at_final_review(self, flow):
        _, error = self.drive(flow, "FINAL_REVIEW")
        self.assertIsNone(error, f"{MARK} fixture: the first final review is reached: {error}")
        self.assertEqual(flow.data["stage"], "FINAL_REVIEW", f"{MARK} fixture: the final review is next")
        return flow

    def scope_stop(self, error, *texts):
        self.assertIsInstance(error, Blocked, f"{MARK} a finding outside the scope stops the task: {error}")
        message = str(error)
        for text in (*texts, OUTSIDE):
            self.assertIn(text, message, f"{MARK} the stop names {text!r}: {message}")
        self.assertIn("approve F001 --baseline", message, f"{MARK} the next step widens the scope: {message}")
        self.assertIn("cancel F001", message, f"{MARK} or cancels the task: {message}")
        for phrase in LIMIT_PHRASES:
            self.assertNotIn(phrase, message, f"{MARK} the stop is no limit stop: {message}")
        return message

    def routed(self, findings, required=False):
        """Run a final review with these findings to final approval: the stages after it."""
        flow = self.final_round(findings, required)
        _, error = self.drive(flow)
        self.finished(flow, error)
        return flow, self.after_first_review()

    def planning(self, **findings):
        """A refined task with an approved baseline whose first plan review gives these findings per role."""
        self.planned = {role: [list(found)] for role, found in findings.items()}
        with redirect_stdout(StringIO()):
            flow = self.base.flow(self.base.register())
            flow.refine()
            self.assertTrue(flow.approve("baseline", self.base.fixture.confirm), f"{MARK} fixture: baseline approved")
        return flow


class FinalReviewScopeStopTest(EditsFixture):
    def stopped(self, flow, text):
        before = (self.counters(flow), len(self.providers.seen), flow.data.get("review_corrections", 0))
        _, error = self.drive(flow)
        message = self.scope_stop(error, text)
        self.assertEqual(self.counters(flow), before[0], f"{MARK} no correction is counted")
        self.assertEqual(flow.data.get("review_corrections", 0), before[2], f"{MARK} review_corrections is unchanged")
        self.assertEqual([stage for stage, _, _ in self.providers.seen[before[1]:]], ["final-review"],
                         f"{MARK} no model call after the final review itself")
        self.assertEqual(flow.data["stage"], "FINAL_REVIEW", f"{MARK} the stage is not moved")
        self.assertEqual(self.saved()["stage"], "FINAL_REVIEW", f"{MARK} the saved stage is not moved")
        self.assertNotIn(PENDING_IMPLEMENTATION, flow.data, f"{MARK} no writer step waits")
        return message

    def test_a_final_review_finding_outside_the_scope_stops_before_the_correction(self):
        flow = self.at_final_review(self.final_round([finding(OTHER, [OUTSIDE])]))
        message = self.stopped(flow, OTHER)
        self.assertIn("final review", message, f"{MARK} the stop names the review: {message}")
        self.assertNotIn("final security review", message, f"{MARK} the code review is not the security one")

    def test_the_scope_stop_wins_when_the_correction_budget_is_spent(self):
        flow = self.at_final_review(self.final_round([finding(OTHER, [OUTSIDE])]))
        budget = flow.cfg["verrun"]["max_correction_iterations"]
        flow.data["corrections"] = flow.data["review_corrections"] = budget
        flow.state.save()
        self.stopped(flow, OTHER)

    def test_a_security_finding_outside_the_scope_stops_the_security_review(self):
        flow = self.at_final_review(self.final_round(
            [finding(OTHER, [OUTSIDE], security=True)], role="security_reviewer", risk="security"))
        message = self.stopped(flow, OTHER)
        self.assertIn("final security review", message, f"{MARK} the stop names the security review: {message}")
        required = findings_schema(True)["items"]["required"]
        self.assertEqual(required[-1], "security", f"{MARK} security stays last in the required keys")
        self.assertIn("edits", required, f"{MARK} edits is required in the security schema too")

    def test_one_edit_in_scope_is_corrected_as_today(self):
        flow, after = self.routed([finding(OTHER, [PROD, OUTSIDE])])
        self.assertEqual(after, ["correct", "final-review"], f"{MARK} no stop: the implementation writer corrects it")
        self.assertEqual(self.counters(flow), (1, 1), f"{MARK} one correction")


class EditsRouteTest(EditsFixture):
    def to_the_test_writer(self, required):
        flow, after = self.routed([finding(PROD_UNTESTED, [TEST])], required)
        self.assertEqual(after, ["tests", "final-review"], f"{MARK} test-only edits go to the test writer")
        self.assertEqual(self.providers.count("correct"), 0, f"{MARK} no implementation writer is called")
        self.assertEqual(self.prompts("correct"), [], f"{MARK} no correct prompt is built")
        self.assertIn(("FINAL_REVIEW", "TEST_IMPLEMENTATION"), self.moves(flow), f"{MARK} the tests go back")
        self.assertEqual(self.key_before_test_writer, [False], f"{MARK} nothing waits for the implementation writer")
        self.assertNotIn(PENDING_IMPLEMENTATION, flow.data, f"{MARK} no implementation step is left")

    def test_test_only_edits_go_to_the_test_writer_although_the_text_names_production(self):
        self.to_the_test_writer(required=False)

    def test_test_only_edits_go_to_the_test_writer_when_test_changes_are_flagged(self):
        self.to_the_test_writer(required=True)

    def test_an_implementation_file_in_edits_goes_to_the_implementation_writer(self):
        flow, after = self.routed([finding(TEST_ONLY, [TEST, PROD])])
        self.assertEqual(after, ["tests", "correct", "final-review"], "[F089 regression] both writers correct it")
        correct = self.prompts("correct")
        self.assertEqual(len(correct), 1, f"{MARK} the implementation writer is called once")
        self.assertIn(TEST_ONLY, correct[0], f"{MARK} it is told the finding")
        self.assertIn(TEST_ONLY, self.prompts("tests")[-1], "[F089 regression] the test writer is told the finding")
        self.assertIn(("FINAL_REVIEW", "TEST_IMPLEMENTATION"), self.moves(flow), "[F089 regression] the tests go back")

    def test_a_finding_without_edits_about_tests_takes_todays_route(self):
        for edits in (ABSENT, None):
            with self.subTest(edits=edits):
                self.assertEqual(implementation_findings(TASK, validate_findings([finding(TEST_ONLY, edits)])), [],
                                 f"{MARK} a finding about tests alone stays with the test writer")
        _, after = self.routed([finding(TEST_ONLY, None)], required=True)
        self.assertEqual(after, ["tests", "final-review"], f"{MARK} only the test writer runs, as today")

    def test_a_mixed_review_without_edits_takes_todays_route(self):
        _, after = self.routed([finding(TEST_ONLY), finding(PRODUCTION)], required=True)
        self.assertEqual(after, ["tests", "correct", "final-review"], f"{MARK} both writers, as today")

    def test_a_finding_without_edits_and_no_test_changes_goes_to_the_implementation_writer(self):
        _, after = self.routed([finding(TEST_ONLY)], required=False)
        self.assertEqual(after, ["correct", "final-review"], f"{MARK} the implementation writer corrects it, as today")


class RoutingHelpersTest(unittest.TestCase):
    def test_edits_decide_the_writer_and_findings_without_edits_keep_the_text_guess(self):
        tests_only, both = finding(PROD_UNTESTED, [TEST]), finding(TEST_ONLY, [TEST, PROD])
        self.assertEqual(implementation_findings(TASK, [tests_only]), [], f"{MARK} test-only edits override the text")
        self.assertEqual(implementation_findings(TASK, [both]), [both], f"{MARK} an implementation file decides")
        self.assertEqual(implementation_findings(TASK, [finding(TEST_ONLY)]), [], f"{MARK} today's guess, about tests")
        self.assertEqual(implementation_findings(TASK, [finding(PRODUCTION)]), [finding(PRODUCTION)],
                         f"{MARK} today's guess, about production")
        self.assertEqual(implementation_findings(TASK, [finding(TEST_ONLY)], guess=False), [finding(TEST_ONLY)],
                         f"{MARK} without the guess a finding without edits is the implementation writer's")

    def test_the_test_writer_goes_first_when_a_finding_routes_to_tests(self):
        self.assertTrue(test_writer_first(TASK, [finding(PROD_UNTESTED, [TEST])], False),
                        f"{MARK} test-only edits send the tests back even without the flag")
        self.assertFalse(test_writer_first(TASK, [finding(PRODUCTION, [PROD])], True),
                         f"{MARK} implementation-only edits do not")
        self.assertTrue(test_writer_first(TASK, [finding(TEST_ONLY)], True), f"{MARK} without edits the flag decides")
        self.assertFalse(test_writer_first(TASK, [finding(TEST_ONLY)], False), f"{MARK} without edits the flag decides")

    def test_only_blocking_findings_with_every_edit_outside_the_scope_stop(self):
        outside = finding(OTHER, [OUTSIDE])
        self.assertEqual(outside_scope(TASK, [outside]), [outside], f"{MARK} all edits outside: it stops")
        for item in (finding(OTHER, [PROD, OUTSIDE]), finding(OTHER, [TEST]), finding(OTHER),
                     finding(OTHER, [OUTSIDE], severity="note")):
            with self.subTest(item=item):
                self.assertEqual(outside_scope(TASK, [item]), [], f"{MARK} {item} does not stop the task")

    def test_an_approved_test_line_file_is_not_routed_to_a_writer(self):
        updated = frozenset({TEST})
        self.assertEqual(outside_scope(TASK, [finding(TEST_ONLY, [TEST])]), [], f"{MARK} the updated file is in scope")
        self.assertEqual(implementation_findings(TASK, [finding(TEST_ONLY, [TEST])], updated=updated), [],
                         f"{MARK} only the updated file: the text guess applies, about tests")
        self.assertEqual(implementation_findings(TASK, [finding(PRODUCTION, [TEST])], updated=updated),
                         [finding(PRODUCTION, [TEST])], f"{MARK} only the updated file: the text guess applies")
        self.assertFalse(test_writer_first(TASK, [finding(PROD_UNTESTED, [TEST])], False, updated=updated),
                         f"{MARK} the updated file sends no tests back")
        both = finding(TEST_ONLY, [TEST, PROD])
        self.assertEqual(implementation_findings(TASK, [both], updated=updated), [both],
                         f"{MARK} the updated file plus production goes to the implementation writer")


class EditsValidationTest(unittest.TestCase):
    def test_invalid_edits_are_refused(self):
        bad = {"absolute": ["/abs/x.py"], "parent": ["src/../x.py"], "dot": ["."],
               "nine entries": [f"src/f{number}.py" for number in range(9)], "empty": [""], "tab": ["a\tb.py"],
               "no-break space": ["src/a.py "], "newline": ["src/a.py\n"], "not a list": "src/a.py",
               "not text": [3]}
        for name, edits in bad.items():
            with self.subTest(name), self.assertRaisesRegex(Blocked, r"^Invalid review finding",
                                                              msg=f"{MARK} {name} edits are refused"):
                validate_findings([finding(OTHER, edits)])

    def test_valid_edits_are_kept(self):
        kept = validate_findings([finding(OTHER, ["src/a b.py"])])
        self.assertEqual(kept[0]["edits"], ["src/a b.py"], f"{MARK} an ordinary space is accepted")
        eight = [f"src/f{number}.py" for number in range(8)]
        self.assertEqual(validate_findings([finding(OTHER, eight)])[0]["edits"], eight, f"{MARK} eight are accepted")
        kept = validate_findings([finding(OTHER, ["b.py", "a.py", "b.py"])])
        self.assertEqual(kept[0]["edits"], ["b.py", "a.py"], f"{MARK} duplicates are dropped in order")

    def test_null_empty_and_absent_edits_keep_the_finding_and_its_digest(self):
        forms = [validate_findings([finding(OTHER, edits)]) for edits in (ABSENT, None, [])]
        self.assertEqual(forms[0], [{"text": OTHER, "severity": "blocking"}], f"{MARK} no edits key is stored")
        for form in forms[1:]:
            self.assertEqual(form, forms[0], f"{MARK} null and [] are stored like no edits")
            self.assertEqual(findings_digest({"findings": form, "returned_verdict": "CHANGES_REQUIRED"}),
                             findings_digest({"findings": forms[0], "returned_verdict": "CHANGES_REQUIRED"}),
                             f"{MARK} the digest is unchanged")

    def test_the_kept_form_is_stable(self):
        kept = validate_findings([finding(OTHER, [PROD])])
        self.assertEqual(validate_findings(kept), kept, f"{MARK} a kept finding with edits is accepted again")
        secure = validate_findings([finding(OTHER, [PROD], security=True)], True)
        self.assertEqual(validate_findings(secure, True), secure, f"{MARK} and with the security flag")
        self.assertTrue(secure[0]["security"], f"{MARK} the flag is kept")

    def test_the_schema_requires_a_nullable_edits_array(self):
        for security in (False, True):
            items = findings_schema(security)["items"]
            self.assertEqual(items["properties"]["edits"],
                             {"type": ["array", "null"], "maxItems": 8, "items": {"type": "string"}},
                             f"{MARK} edits is a nullable array of at most eight paths")
            self.assertIn("edits", items["required"], f"{MARK} the strict schema lists edits as required")
        self.assertEqual(findings_schema(True)["items"]["required"][-1], "security", f"{MARK} security stays last")


class PlanReviewScopeStopTest(EditsFixture):
    def test_a_plan_review_finding_outside_the_scope_stops_before_the_consolidation(self):
        # Only one of the two reviewers names a file outside the scope: the check covers all of them.
        flow = self.planning(architect=[finding(OTHER, [OUTSIDE])], tester=[finding(TEST_ONLY, [TEST])])
        _, error = self.drive(flow)
        message = self.scope_stop(error, OTHER)
        self.assertIn("plan review", message, f"{MARK} the stop names the plan review: {message}")
        self.assertEqual(flow.data["stage"], "PLAN_REVIEW", f"{MARK} the stage is not moved")
        self.assertIsNone(flow.data.get("consolidation_from"), f"{MARK} no consolidation is prepared")
        self.assertEqual(flow.data["plan_revisions"], 0, f"{MARK} no plan revision is counted")
        self.assertEqual(self.providers.count("consolidate"), 0, f"{MARK} no consolidation call is made")

    def at_changes_required(self):
        flow = self.planning(architect=[finding(TEST_ONLY, [TEST])])
        _, error = self.drive(flow, "CHANGES_REQUIRED")
        self.assertIsNone(error, f"{MARK} fixture: an in-scope finding reaches the consolidation: {error}")
        self.assertEqual(flow.data["stage"], "CHANGES_REQUIRED", f"{MARK} fixture: the consolidation is next")
        flow.data["reviews"]["review"]["architect"]["findings"] = [finding(OTHER, [OUTSIDE])]
        return flow

    def consolidation_stopped(self, flow):
        revisions = flow.data["plan_revisions"]
        flow.state.save()
        _, error = self.drive(flow)
        message = self.scope_stop(error, OTHER)
        self.assertEqual(flow.data["stage"], "CHANGES_REQUIRED", f"{MARK} the stage is not moved")
        self.assertEqual(flow.data["plan_revisions"], revisions, f"{MARK} plan_revisions is unchanged")
        self.assertEqual(self.providers.count("consolidate"), 0, f"{MARK} no consolidation call is made")
        return message

    def test_the_changes_required_step_stops_before_the_consolidation(self):
        self.consolidation_stopped(self.at_changes_required())

    def test_the_scope_stop_wins_over_the_plan_revision_limit(self):
        flow = self.at_changes_required()
        flow.data["plan_revisions"] = 1 + flow.cfg["verrun"]["max_correction_iterations"]
        message = self.consolidation_stopped(flow)
        self.assertNotIn("Plan revision limit reached", message, f"{MARK} the scope stop comes first")


class CallEstimateTest(EditsFixture):
    def estimate(self, findings, test_changes):
        flow = self.at_final_review(self.start())
        flow.data["final_review"] = {"verdict": "CHANGES_REQUIRED", "findings": findings,
                                     **({"test_changes": True} if test_changes else {})}
        return views.calls_needed(flow)

    def test_test_only_edits_and_an_implementation_finding_count_both_writers(self):
        found = [finding(PROD_UNTESTED, [TEST]), finding(PRODUCTION, [PROD])]
        self.assertEqual(self.estimate(found, False), 3,
                         f"{MARK} the test writer, the implementation writer and the final review")

    def test_implementation_only_edits_count_no_test_writer(self):
        self.assertEqual(self.estimate([finding(PRODUCTION, [PROD])], True), 1,
                         f"{MARK} implementation-only edits make no mixed round")


class PromptsAndDisplayTest(unittest.TestCase):
    def test_the_review_prompts_ask_for_edits(self):
        for name in ("review.txt", "plan-review-notes.txt", "final-review-notes.txt"):
            with self.subTest(name):
                self.assertIn("edits", (PROMPTS / name).read_text(), f"{MARK} {name} asks for edits")
        self.assertNotIn("without edits", (PROMPTS / "review.txt").read_text(), f"{MARK} the old wording is gone")

    def test_the_display_shows_edits_after_the_text(self):
        item = {"text": OTHER, "severity": "blocking", "edits": [PROD, TEST]}
        shown = shown_finding(item)
        self.assertTrue(shown.startswith(OTHER), f"{MARK} the text comes first: {shown}")
        self.assertTrue(shown.endswith(f" · edits: {PROD}, {TEST}"), f"{MARK} the edits follow: {shown}")
        self.assertEqual(shown_finding({"text": OTHER, "severity": "blocking"}), OTHER,
                         f"{MARK} a finding without edits is shown as today")


if __name__ == "__main__":
    unittest.main()
