"""F071: a task registered as kind security that the refinement rates deep keeps the risk deep.

Kind security can only add duties: the plan, the independent security review of the plan and of the candidate,
and adversarial tests. It never takes the person's approval away from work the refiner rated deep. The real CLI
runs here with fake agents and fake build checks: no model, no network, no provider CLI.
"""
import shlex
import unittest

import test_auto_run as auto
from verrun import main as app
from verrun.core import Blocked
from verrun.intake import planned_instead, risk_source, task_risk, validate_refinement
from verrun.rules import OWNER

MARK = "[F071 regression]"
TEXT = "Tighten the token handling"
NEW = ("new", "security", TEXT, "--auto")
TYPED = "./verrun " + shlex.join(NEW)
DEEP = "the task's risk is deep, which a person approves"
PIPELINES = {"pipelines": {"fast": {"plan": False}, "standard": {"plan": True}}}


class RiskRuleTest(unittest.TestCase):
    """The risk a refinement is stored with, from the kind the owner registered and the refiner's rating."""

    def test_a_security_task_rated_deep_keeps_the_risk_deep(self):
        self.assertEqual(task_risk({"kind": "security"}, {"risk": "deep"}), "deep",
                         f"{MARK} kind security must never lower a deep rating to security")

    def test_kind_security_with_any_other_rating_stays_security(self):
        for rating in ("low", "normal", "security"):
            with self.subTest(rating=rating):
                self.assertEqual(task_risk({"kind": "security"}, {"risk": rating}), "security")

    def test_other_kinds_keep_the_refiners_rating(self):
        for kind in ("feature", "bug", "docs"):
            for rating in ("low", "normal", "security", "deep"):
                with self.subTest(kind=kind, rating=rating):
                    self.assertEqual(task_risk({"kind": kind}, {"risk": rating}), rating)

    def test_the_source_names_the_kind_below_deep(self):
        for rating in ("low", "normal"):
            with self.subTest(rating=rating):
                self.assertEqual(risk_source({"kind": "security"}, {"risk": rating}),
                                 "this task was registered as kind security")

    def test_the_source_of_a_deep_security_task_is_the_refinement(self):
        self.assertEqual(risk_source({"kind": "security"}, {"risk": "deep"}), "the refinement rated this task deep",
                         f"{MARK} the deep rating, not the kind, decides the risk")

    def test_a_fast_recommendation_still_takes_the_planned_pipeline(self):
        for rating in ("low", "normal", "deep"):
            with self.subTest(rating=rating):
                self.assertEqual(planned_instead(PIPELINES, {"kind": "security"}, {"risk": rating, "pipeline": "fast"}),
                                 "standard", "a security task always has a plan and its reviews")


class DeepSecurityRunTest(auto.AutoRun):
    """The CLI with a task registered as kind security whose refinement rates it deep."""

    def setUp(self):
        super().setUp()
        self.providers.detail.update(risk="deep", pipeline="standard")

    def stopped(self, *argv):
        code, output = self.auto(*argv)
        data = self.state()
        self.assertEqual((code, data["stage"], data["refinement"]["risk"], data["approvals"]),
                         (app.STOPPED, "REFINED", "deep", {}), f"{MARK} a deep task waits for a person\n{output}")
        self.assertFalse(self.committed(), f"{MARK} nothing is committed")
        self.assertEqual(self.questions, [], f"{MARK} it stops; it does not ask")
        return output

    def refined(self, kind="security", text=TEXT):
        self.ok("new", kind, text)
        self.ok("refine", "F001" if kind == "security" else "F002")

    def test_an_automatic_run_stops_before_the_scope_approval(self):
        output = self.stopped(*NEW)
        self.assertEqual(self.stages(), ["refine"], f"{MARK} no model call after the refinement")
        self.assertNotIn("automatic", " ".join(item.get("actor", "") for item in self.state()["approvals"].values()),
                         f"{MARK} nothing approved automatically")
        self.assertIn("stopped before this approval: the task's risk is deep", output, f"{MARK} the stop says why")
        self.assertIn(DEEP, output, f"{MARK} the existing sentence for risk deep")
        self.assertIn("./verrun approve F001", output, f"{MARK} and the step a person takes")
        self.assertNotIn(f"Automatically, by {TYPED}", output, f"{MARK} no approval was given in the person's place")

    def test_run_auto_on_a_refined_deep_security_task_approves_nothing(self):
        self.refined()
        self.providers.seen.clear()
        code, output = self.auto("run", "F001", "--auto", "--max-calls", "20")
        self.assertEqual((code, self.asked, self.actors(), self.stages()), (app.STOPPED, [], {}, []),
                         f"{MARK} a generous call limit does not let a deep task go by itself\n{output}")
        self.assertIn(DEEP, output, f"{MARK} the stop names the risk")
        self.assertFalse(self.committed(), f"{MARK} nothing is committed")

    def test_the_refinement_stores_risk_deep(self):
        self.refined()
        flow = self.flow()
        self.assertEqual(flow.data["refinement"]["risk"], "deep", f"{MARK} the stored risk is the deep rating")
        checked = validate_refinement(self.root, flow.cfg, flow.task, dict(self.providers.detail),
                                      flow.spec_path.read_text())
        self.assertEqual(checked["risk"], "deep", f"{MARK} validate_refinement keeps deep for kind security")

    def test_the_owner_at_the_terminal_approves_and_both_security_reviews_run(self):
        self.terminal, self.answer = True, "commit"
        code, output = self.auto(*NEW)
        state = self.state()
        self.assertEqual(state["refinement"]["risk"], "deep", f"{MARK} stored as deep\n{output}")
        self.assertEqual([kind for kind, _, _ in self.asked], ["baseline", "plan", "final"],
                         f"{MARK} every approval of the task was asked of the owner")
        self.assertEqual(set(self.actors().values()), {OWNER}, f"{MARK} --auto approved nothing itself")
        self.assertIn(f"{DEEP}. You are asked here", output, f"{MARK} the question says why it is asked")
        self.assertNotIn("Automatically, by", output, f"{MARK} no automatic approval")
        self.assertEqual((code, state["stage"], self.committed()), (0, "COMPLETED", True), f"{MARK} {output}")
        self.assertEqual(state["reviews"]["review"]["security_reviewer"]["verdict"], "APPROVED",
                         f"{MARK} the plan gets its security review")
        self.assertEqual(state["security_final_review"]["verdict"], "APPROVED",
                         f"{MARK} the candidate gets its security review")
        final = [role for stage, role, _ in self.providers.calls if stage == "final-review"]
        self.assertLess(final.index("security_reviewer"), final.index("code_reviewer"),
                        f"{MARK} the security review comes before the code review")
        self.assertEqual(self.stages().count("review"), 3, f"{MARK} architect, tester and the security reviewer")

    def test_the_tests_stage_gets_the_security_wording(self):
        self.refined()
        flow = self.flow()
        wording = flow.wording("tests-security")
        self.assertIn(wording, flow.tests_wording({"risk": "deep"}),
                      f"{MARK} a deep task of kind security is asked for adversarial security tests")
        self.assertIn(wording, flow.tests_wording({"risk": "security"}))

    def test_a_deep_task_of_another_kind_gets_no_security_test_wording(self):
        self.ok("new", "bug", "Keep query encoding stable")
        self.ok("refine", "F001")
        flow = self.flow()
        self.assertEqual(flow.task["kind"], "bug")
        self.assertEqual(flow.data["refinement"]["risk"], "deep")
        self.assertNotIn(flow.wording("tests-security"), flow.tests_wording({"risk": "deep"}))
        self.assertNotIn(flow.wording("tests-security"), flow.tests_wording({"risk": "normal"}))

    def test_a_ready_deep_security_refinement_without_tests_is_refused(self):
        self.refined()
        flow = self.flow()
        # GREEN-only, as tests/test_intake.py:1038 does: a RED refinement without test files is refused earlier by
        # validate_scope, and this check must reach the adversarial-test requirement itself.
        detail = {**self.providers.detail, "outcome": "ready", "test_files": [], "verification": "green",
                  "red_suite": None}
        with self.assertRaisesRegex(Blocked, "Security work requires independent adversarial tests"):
            validate_refinement(self.root, flow.cfg, flow.task, detail, flow.spec_path.read_text())

    def test_kind_security_rated_normal_still_runs_by_itself_with_its_security_reviews(self):
        self.providers.detail.update(risk="normal", pipeline="standard")
        code, output = self.auto(*NEW)
        state = self.state()
        self.assertEqual((code, state["stage"], self.committed()), (0, "COMPLETED", True), output)
        self.assertEqual(state["refinement"]["risk"], "security")
        self.assertEqual((self.asked, self.model_questions), ([], []), "nobody was asked")
        self.assertEqual(self.actors(), {kind: f"automatic · {TYPED}" for kind in ("baseline", "plan", "final")})
        self.assertEqual(state["reviews"]["review"]["security_reviewer"]["verdict"], "APPROVED")
        self.assertEqual(state["security_final_review"]["verdict"], "APPROVED")
        self.assertIn(f"Automatically, by {TYPED} · risk security, with the independent security review of the plan "
                      "and of the candidate", output)


if __name__ == "__main__":
    unittest.main()
