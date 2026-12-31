"""F035: a plan review may mark a finding as a note, which the writers get instead of another plan round.

The engine, not the model, decides the verdict from the findings, as in the final reviews. The workflow runs with the
scripted fake providers of test_review_notes: no model, network or CLI is used.
"""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_review_notes
from verrun import views
from verrun.core import Blocked

MARK = "[F035 regression]"
TESTER, ARCHITECT, SECURITY = ("review", "tester"), ("review", "architect"), ("review", "security_reviewer")
REPORT = "Plan report PLAN-SENTINEL.\n"
NOTE = {"text": "Add a case for an empty cart", "severity": "note"}
OTHER = {"text": "Call the helper total and not sum", "severity": "note"}
BLOCKING = {"text": "Criterion 2 has no change in the plan", "severity": "blocking"}
DEFECT = {"text": "The token is printed in the log", "severity": "note", "security": True}
NOTES = "Notes from the plan reviews"


class PlanNotesFixture(test_review_notes.NotesFixture):
    def plan_run(self, script, risk="normal", parallel=True):
        self.flow.cfg["verrun"]["parallel_reviews"] = parallel
        self.providers.risk, self.providers.script = risk, script
        return self.plan_review()

    def whole_run(self, script, risk="normal"):
        """From the specification to the final approval, with the plan approved on the way."""
        self.providers.risk, self.providers.script = risk, script
        output, error = self.final_review()
        self.assertIsNone(error, f"{MARK} the task is not stopped: {error}")
        self.assertEqual(self.flow.data["stage"], "FINAL_APPROVAL_REQUIRED", f"{MARK} the task reaches final approval")
        return output

    def stages(self):
        return [stage for stage, _ in self.calls()]

    def prompts(self, *stages):
        return [prompt for stage, _, prompt in self.providers.prompts if stage in stages]

    def ready(self, error):
        self.assertIsNone(error, f"{MARK} the plan review is not stopped: {error}")
        self.assertEqual(self.flow.data["stage"], "PLAN_APPROVAL_REQUIRED", f"{MARK} the plan is ready for approval")

    def sent_back(self, error):
        self.ready(error)
        self.assertEqual(self.stages().count("consolidate"), 1, f"{MARK} the plan is revised once")
        self.assertIn("rereview", self.stages(), f"{MARK} the revised plan is reviewed again")

    def not_sent_back(self, error):
        self.ready(error)
        self.assertNotIn("consolidate", self.stages(), f"{MARK} no plan round is spent on notes")
        self.assertNotIn("rereview", self.stages(), f"{MARK} no plan is reviewed again because of notes")


class PlanVerdictTest(PlanNotesFixture):
    def test_a_rejection_with_only_notes_approves_the_plan_without_another_round(self):
        for parallel in (True, False):
            with self.subTest(parallel_reviews=parallel):
                self.setUp()
                output, error = self.plan_run({TESTER: [("CHANGES_REQUIRED", REPORT, [NOTE, OTHER])]}, parallel=parallel)
                self.not_sent_back(error)
                _, block, _ = self.below(output, "[TESTER] APPROVED")
                for item in (NOTE, OTHER):
                    self.assertEqual(len(self.printed(block, item["text"])), 1, f"{MARK} each note is printed once")
                self.assertNotIn("PLAN-SENTINEL", output, f"{MARK} the report of an effective approval is not printed")
                self.assertIn("[VERRUN] review · every finding is a note: counted as APPROVED", output,
                              f"{MARK} the engine names the stage and the reason")
                stored = self.load().data["reviews"]["review"]["tester"]
                self.assertEqual((stored["verdict"], stored.get("returned_verdict"), stored.get("findings")),
                                 ("APPROVED", "CHANGES_REQUIRED", [NOTE, OTHER]), f"{MARK} both verdicts are kept")

    def test_a_rejection_of_the_revised_plan_with_only_notes_needs_no_third_plan(self):
        _, error = self.plan_run({TESTER: [("CHANGES_REQUIRED", REPORT, [BLOCKING])],
                                  ("rereview", "tester"): [("CHANGES_REQUIRED", REPORT, [NOTE])]})
        self.sent_back(error)

    def test_an_approval_with_a_blocking_finding_sends_the_plan_back(self):
        output, error = self.plan_run({ARCHITECT: [("APPROVED", REPORT, [BLOCKING])]})
        self.sent_back(error)
        self.assertIn("[VERRUN] review · a blocking finding: counted as CHANGES_REQUIRED", output,
                      f"{MARK} the engine says why the plan goes back")
        prompt = self.prompts("consolidate")[0]
        self.assertIn(BLOCKING["text"], prompt, f"{MARK} an approving report may not name it: the finding is given too")

    def test_a_blocking_finding_among_notes_sends_the_plan_back_with_both(self):
        _, error = self.plan_run({TESTER: [("CHANGES_REQUIRED", REPORT, [NOTE, BLOCKING])],
                                  ARCHITECT: [("APPROVED", REPORT, [OTHER])]})
        self.sent_back(error)
        prompt = self.prompts("consolidate")[0]
        for item in (NOTE, BLOCKING, OTHER):
            self.assertIn(item["text"], prompt, f"{MARK} the revision sees every finding")

    def test_notes_of_one_reviewer_do_not_outvote_the_rejection_of_another(self):
        _, error = self.plan_run({TESTER: [("CHANGES_REQUIRED", REPORT, [NOTE])],
                                  ARCHITECT: [("CHANGES_REQUIRED", REPORT, None)]})
        self.sent_back(error)

    def test_a_rejection_without_findings_sends_the_plan_back_as_before(self):
        for findings in (None, []):
            with self.subTest(findings=findings):
                self.setUp()
                _, error = self.plan_run({TESTER: [("CHANGES_REQUIRED", REPORT, findings)]})
                self.sent_back(error)

    def test_a_review_that_could_not_judge_stops_whatever_its_findings(self):
        for verdict in ("BLOCKED", "UNVERIFIED"):
            for findings in ([NOTE], [BLOCKING]):
                with self.subTest(verdict=verdict, findings=findings):
                    self.setUp()
                    _, error = self.plan_run({TESTER: [(verdict, REPORT, findings)]})
                    self.assertIn("requires more evidence", str(error), f"{MARK} {verdict} is never changed")
                    self.assertNotIn("consolidate", self.stages(), f"{MARK} and starts no plan round")

    def test_a_security_defect_is_never_a_note(self):
        _, error = self.plan_run({SECURITY: [("APPROVED", REPORT, [DEFECT])]}, "security")
        self.sent_back(error)
        self.assertIn(DEFECT["text"], self.prompts("consolidate")[0], f"{MARK} the defect reaches the revision")

    def test_only_the_security_reviewer_can_send_the_security_flag(self):
        for key in (TESTER, ARCHITECT):
            with self.subTest(role=key[1]):
                self.setUp()
                _, error = self.plan_run({key: [("APPROVED", REPORT, [DEFECT])]})
                self.assertIsInstance(error, Blocked, f"{MARK} the flag is refused from the {key[1]}")
                self.assertIn("Invalid review finding", str(error), f"{MARK} and for that reason")

    def test_a_resume_reads_the_same_verdict_from_the_saved_answer(self):
        for parallel in (True, False):
            with self.subTest(parallel_reviews=parallel):
                self.setUp()
                _, error = self.plan_run({TESTER: [("CHANGES_REQUIRED", REPORT, [NOTE])]}, parallel=parallel)
                self.not_sent_back(error)
                calls = len(self.providers.calls)
                # Stopped after the answer was saved and before the task noted the review, as by a crash.
                self.flow.data["reviews"].pop("review")
                with redirect_stdout(StringIO()):
                    review = self.flow.reviews("review")["tester"]
                self.assertEqual((review["verdict"], review.get("returned_verdict")), ("APPROVED", "CHANGES_REQUIRED"),
                                 f"{MARK} the saved answer is judged in the same way")
                self.assertEqual(len(self.providers.calls), calls, f"{MARK} without a new call")


class NotesReachTheWritersTest(PlanNotesFixture):
    def test_the_writers_and_the_final_reviewer_get_the_notes_of_every_reviewer(self):
        self.quality.green_queue = [False, True]  # one correction round
        self.whole_run({TESTER: [("CHANGES_REQUIRED", REPORT, [NOTE])], ARCHITECT: [("APPROVED", REPORT, [OTHER])]})
        for stage in ("tests", "implement", "correct", "final-review"):
            prompts = self.prompts(stage)
            self.assertTrue(prompts, f"fixture: {stage} ran")
            for prompt in prompts:
                self.assertIn(NOTES, prompt, f"{MARK} {stage}: the notes have a heading")
                self.assertIn(f"tester: {NOTE['text']}", prompt, f"{MARK} {stage}: the note names its reviewer")
                self.assertIn(f"architect: {OTHER['text']}", prompt, f"{MARK} {stage}: also from the other reviewer")

    def test_notes_on_a_plan_that_was_replaced_do_not_reach_the_writers(self):
        self.whole_run({TESTER: [("CHANGES_REQUIRED", REPORT, [BLOCKING, NOTE])],
                        ("rereview", "architect"): [("APPROVED", REPORT, [OTHER])]})
        for prompt in self.prompts("tests", "implement"):
            self.assertNotIn(NOTE["text"], prompt, f"{MARK} the revision has dealt with it")
            self.assertIn(OTHER["text"], prompt, f"{MARK} the notes on the approved plan do")

    def test_without_notes_the_writers_are_told_nothing_new(self):
        self.whole_run({TESTER: [("APPROVED", REPORT, [])]})
        for prompt in self.prompts("tests", "implement", "final-review"):
            self.assertNotIn(NOTES, prompt, f"{MARK} no empty heading")


class PlanApprovalTest(PlanNotesFixture):
    def test_plan_describes_the_bound_proof_before_final_review(self):
        _, error = self.plan_run({})
        self.ready(error)
        binding = self.flow.approval_value("plan")
        for proof, tests, expected in (("red", True, "RED check"),
                                      ("green", True, "Tests, implementation"),
                                      ("green", False, "Implementation"),
                                      ("preserve", True, "Characterisation tests"),
                                      ("preserve", False, "test inventory")):
            with self.subTest(proof=proof, tests=tests):
                scope = dict(binding["scope"], verification=proof, test_files=["test.py"] if tests else [])
                summary = views.approval_summary(self.flow, "plan", dict(binding, scope=scope))
                then = summary.split("Then", 1)[1]
                self.assertIn(expected, then)
                self.assertIn("GREEN", then)
                self.assertIn("final review", then)
                self.assertEqual("RED check" in then, proof == "red")
                if not tests:
                    self.assertNotIn("Tests,", then)
                    self.assertNotIn("Characterisation tests", then)

    def with_notes(self):
        _, error = self.plan_run({TESTER: [("CHANGES_REQUIRED", REPORT, [NOTE])], ARCHITECT: [("APPROVED", REPORT, [OTHER])]})
        self.not_sent_back(error)

    def approve(self):
        with redirect_stdout(StringIO()):
            return self.flow.approve("plan", self.confirm)

    def test_the_approval_commits_to_the_notes(self):
        self.with_notes()
        bound = self.flow.approval_value("plan")
        self.assertEqual(set(bound.get("plan_findings", {})), {"tester", "architect"}, f"{MARK} the notes are bound")
        self.approve()
        self.assertTrue(self.flow.has_approval("plan"), f"{MARK} the approval holds")
        self.flow.data["reviews"]["review"]["tester"]["findings"][0]["text"] = "Another note"
        self.assertFalse(self.flow.has_approval("plan"), f"{MARK} a changed note ends it")

    def test_a_plan_without_findings_keeps_its_approval_value(self):
        _, error = self.plan_run({})
        self.ready(error)
        self.assertNotIn("plan_findings", self.flow.approval_value("plan"), f"{MARK} no new key without findings")

    def test_a_stored_blocking_finding_cannot_be_approved(self):
        self.with_notes()
        self.flow.data["reviews"]["review"]["tester"]["findings"] = [BLOCKING]
        with self.assertRaises(Blocked, msg=f"{MARK} the plan gate refuses a blocking finding") as stop:
            self.approve()
        self.assertIn("blocking finding", str(stop.exception), f"{MARK} and says so")
        self.assertNotIn("plan", self.flow.data["approvals"], f"{MARK} no approval is stored")

    def test_the_owner_sees_the_notes_and_the_returned_verdict(self):
        self.with_notes()
        text = views.approval_summary(self.flow, "plan", self.flow.approval_value("plan"))
        for item in (NOTE, OTHER):
            self.assertIn(item["text"], text, f"{MARK} the owner reads each note before approving")
        self.assertIn("tester APPROVED (reviewer returned CHANGES_REQUIRED; every finding is a note)", text,
                      f"{MARK} and what the reviewer returned")
        report = self.flow.data["reviews"]["review"]["tester"]["artifact"]["path"]
        self.assertIn(report, text, f"{MARK} and where the report is, which may say more than the notes")

    def test_the_summary_is_unchanged_without_findings(self):
        _, error = self.plan_run({})
        self.ready(error)
        text = views.approval_summary(self.flow, "plan", self.flow.approval_value("plan"))
        self.assertNotIn("Notes from", text, f"{MARK} nothing about notes")
        self.assertNotIn("returned", text, f"{MARK} nor about a returned verdict")


class PlanWordingTest(PlanNotesFixture):
    def test_every_plan_reviewer_is_told_the_difference_and_no_one_else(self):
        self.whole_run({TESTER: [("CHANGES_REQUIRED", REPORT, [BLOCKING])]}, "security")
        told = "The test writer and the implementation writer get every note"
        for stage, role, prompt in self.providers.prompts:
            check = self.assertIn if stage in {"review", "rereview"} else self.assertNotIn
            check(told, prompt, f"{MARK} {stage} by {role}")
        self.assertEqual({role for stage, role, _ in self.providers.prompts if stage == "rereview"},
                         {"architect", "tester", "security_reviewer"}, "fixture: each reviewer ran")

    def test_blocking_requires_evidence_in_every_plan_and_final_review_round(self):
        self.whole_run({TESTER: [("CHANGES_REQUIRED", REPORT, [BLOCKING])],
                        test_review_notes.CODE: [("CHANGES_REQUIRED", REPORT, [test_review_notes.BLOCKING])]}, "security")
        for stage, roles in (("review", ("architect", "tester", "security_reviewer")),
                             ("rereview", ("architect", "tester", "security_reviewer")),
                             ("final-review", ("code_reviewer", "security_reviewer"))):
            for role in roles:
                with self.subTest(stage=stage, role=role):
                    sent = [text for step, who, text in self.providers.prompts if (step, who) == (stage, role)]
                    self.assertEqual(len(sent), 2 if stage == "final-review" else 1)
                    for prompt in sent:
                        self.assertIn("reserve CHANGES_REQUIRED for a concrete defect", prompt)
                        self.assertIn("a violated requirement", prompt)
                        self.assertIn("Always block security defects", prompt)
                        self.assertIn("missing test evidence for required behavior", prompt)
                        self.assertIn("cite the evidence", prompt)
                        self.assertIn("Treat preferences", prompt)
                        self.assertIn("as a note", prompt)
                        self.assertIn("Apply the same standard to new findings", prompt)

    def test_the_findings_list_is_asked_for_in_plan_reviews(self):
        for stage in ("review", "rereview"):
            for role in ("architect", "tester", "security_reviewer"):
                schema = self.flow.schema_for(stage, (), role=role)
                self.assertIn("findings", schema["required"], f"{MARK} {stage} by {role}")
                fields = schema["properties"]["findings"]["items"]["properties"]
                self.assertEqual("security" in fields, role == "security_reviewer", f"{MARK} the flag is security's")


if __name__ == "__main__":
    unittest.main()
