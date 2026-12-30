"""Only the controller's own POM permission question can be retried by an automatic refinement."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_auto_run as auto
from verrun import main as app


POMS = ("shop-dsl/pom.xml", "shop-functions/pom.xml")
REQUEST = "Add the encoding dependency to shop-dsl and shop-functions and use it for path encoding."
QUESTION = (f"Can the controller authorize `{POMS[0]}` and `{POMS[1]}` as implementation writes "
            "for F001 under the same scope approval?")


class BuildScopeRetryTest(auto.AutoRun):
    def setUp(self):
        super().setUp()
        for name in POMS:
            pom = self.root / name
            pom.parent.mkdir(exist_ok=True)
            pom.write_text("<project/>\n")
        self.git("add", "--", *POMS)
        self.git("commit", "-qm", "Add both module descriptors")

    def questions_then_ready(self, *questions):
        """Run the real CLI and workflow. Only the refiner's replies vary across attempts."""
        invoke = self.providers.invoke
        pending = iter(questions)

        def answer(role, model, prompt, cwd, schema):
            result = invoke(role, model, prompt, cwd, schema)
            item = result.data
            if item["stage"] == "refine":
                detail = item["refinement"]
                if question := next(pending, None):
                    detail["outcome"] = "needs_clarification"
                    prefix, heading, _ = item["report"].partition("## Uncertainties")
                    self.assertTrue(heading)
                    item["report"] = f"{prefix}{heading}\n\n{question}\n"
                else:
                    detail["implementation_files"] = [*detail["implementation_files"], *POMS]
            return result

        self.providers.invoke = answer

    def test_retries_once_then_leaves_the_ready_build_scope_for_a_person(self):
        self.questions_then_ready(QUESTION)
        code, output = self.auto("new", "feature", REQUEST, "--auto", "--max-calls", "5")
        self.assertEqual(self.stages(), ["refine", "refine"], output)
        state = self.state()
        self.assertEqual((code, state["stage"], state["refinement"]["outcome"]),
                         (app.STOPPED, "REFINED", "ready"), output)
        first, retry = self.providers.inputs[:2]
        self.assertNotEqual(first, retry)
        for text in ("Existing build files", "controller", *POMS):
            self.assertIn(text, retry)
        self.assertTrue(set(POMS) <= set(state["refinement"]["implementation_files"]))
        self.assertEqual(state["approvals"], {})
        self.assertIn("approve F001", output)
        self.assertEqual(self.questions, [])

    def check_pending(self, *questions, limit=5, request=REQUEST):
        self.questions_then_ready(*questions)
        code, output = self.auto("new", "feature", request, "--auto", "--max-calls", str(limit))
        self.assertEqual(self.stages(), ["refine"] * len(questions), output)
        state = self.state()
        self.assertEqual((code, state["stage"], state["refinement"]["outcome"]),
                         (app.STOPPED, "REFINED", "needs_clarification"), output)
        self.assertEqual(state["approvals"], {})
        self.assertIn(questions[-1], self.flow().spec_path.read_text())
        self.assertIn("refine F001 --answer", output)

    def test_two_questions_stop_without_a_third_call(self):
        self.check_pending(QUESTION, QUESTION)

    def test_a_similar_module_name_does_not_count_as_a_request(self):
        self.check_pending(QUESTION, request=REQUEST.replace("shop-dsl", "shop-dsl-old"))

    def test_explicit_exclusion_of_build_edits_cannot_trigger_a_retry(self):
        self.check_pending(QUESTION, request=f"Do not change {POMS[0]} or {POMS[1]}.")

    def test_a_real_decision_is_left_to_the_owner(self):
        self.check_pending(QUESTION + "\nWhich version of the dependency should we support?")

    def test_a_question_for_another_task_is_never_answered(self):
        self.check_pending(QUESTION.replace("F001", "F002"))

    def test_an_unknown_descriptor_stops_even_when_the_other_one_is_known(self):
        self.check_pending(QUESTION.replace(POMS[1], "shop-extra/pom.xml"))

    def test_no_remaining_budget_keeps_the_question_available(self):
        self.check_pending(QUESTION, limit=1)


if __name__ == "__main__":
    unittest.main()
