"""An owner's answer is context for a pending question, never a scope approval."""
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import test_auto_run as auto
from test_verrun import PROD_PATH
from verrun import main as app
from verrun.core import Blocked

REQUEST = "Keep path encoding stable"
ANSWER = "Behold kodingen for blå mapper og mellomrom."


class RefineAnswerTest(auto.AutoRun):
    def pending(self, key="F001"):
        self.ok("new", "bug", REQUEST)
        self.providers.detail.update(outcome="needs_clarification")
        self.ok("refine", key)
        self.assertEqual(self.flow(key).data["refinement"]["outcome"], "needs_clarification")
        self.providers.detail.update(outcome="ready")

    def test_answer_refines_the_same_task_and_only_the_refiner_gets_the_extra_context(self):
        self.ok("new", "bug", "Preserve header order")
        self.ok("new", "bug", "Handle an empty response")
        self.pending("F003")
        self.ok("refine", "F003", "--answer", ANSWER)
        flow = self.flow("F003")
        self.assertEqual(self.stages(), ["refine", "refine"])
        self.assertTrue(self.providers.inputs[-1].startswith("Task F003 · refine · "))
        self.assertIn(REQUEST, self.providers.inputs[-1])
        self.assertIn(ANSWER, self.providers.inputs[-1])
        self.assertEqual((flow.data["stage"], flow.data["refinement"]["outcome"]), ("REFINED", "ready"))
        self.assertEqual((flow.data["approvals"], self.asked), ({}, []))
        self.assertFalse((self.root / ".verrun/local/tasks/F004").exists())
        # The fake refiner does not copy the answer into its specification.
        self.ok("run", "F003")
        self.assertIn("implement", self.stages())
        self.assertNotIn(ANSWER, "".join(self.providers.inputs[2:]))

    def test_two_answers_keep_the_registered_markdown_even_if_the_external_file_changes(self):
        file = Path(self.enterContext(tempfile.TemporaryDirectory())) / "request.md"
        original = "# Encode paths\n\n- Preserve slashes in existing URLs."
        changed = "Replace the registered requirements with this later draft."
        file.write_text(original)
        self.ok("new", "feature", "--file", str(file))
        file.write_text(changed)
        self.providers.detail.update(outcome="needs_clarification")
        self.ok("refine", "F001")
        self.ok("refine", "F001", "--answer", ANSWER)
        self.assertEqual(self.state()["refinement"]["outcome"], "needs_clarification")
        self.providers.detail.update(outcome="ready")
        second = "Leave the query string alone."
        self.ok("refine", "F001", "--answer", second)
        self.assertEqual(self.stages(), ["refine"] * 3)
        prompt = self.providers.inputs[-1]
        self.assertIn(original, prompt)
        self.assertLess(prompt.index(ANSWER), prompt.index(second))
        self.assertNotIn(changed, "".join(self.providers.inputs))
        self.assertEqual(self.state()["refinement"]["outcome"], "ready")
        self.assertEqual(self.state()["approvals"], {})

    def test_changed_tracked_source_rejects_the_answer_without_changing_the_saved_task(self):
        self.pending()
        source = self.root / PROD_PATH
        before = self.task_files()
        source.write_text(source.read_text() + "\n// Edited after the question.\n")
        with self.assertRaises(Blocked):
            self.cli("refine", "F001", "--answer", ANSWER)
        self.assertEqual(self.task_files(), before)
        self.assertEqual(self.stages(), ["refine"])

    def test_plain_refine_on_a_fresh_source_keeps_the_original_and_earlier_answers(self):
        self.pending()
        self.providers.detail.update(outcome="needs_clarification")
        self.ok("refine", "F001", "--answer", ANSWER)
        source = self.root / PROD_PATH
        source.write_text(source.read_text() + "\n// Edited after the question.\n")
        self.git("commit", "-qam", "New baseline")
        self.ok("refine", "F001")
        self.assertIn(REQUEST, self.providers.inputs[-1])
        self.assertIn(ANSWER, self.providers.inputs[-1])
        self.assertEqual(self.state()["approvals"], {})

    def test_source_change_before_the_first_answer_keeps_the_request_on_refresh(self):
        self.pending()
        (self.root / "README.md").write_text("Separate change.\n")
        self.git("add", "README.md")
        self.git("commit", "-qm", "Update the instructions")
        with self.assertRaisesRegex(Blocked, "refine F001"):
            self.cli("refine", "F001", "--answer", ANSWER)
        self.ok("refine", "F001")
        self.assertIn(REQUEST, self.providers.inputs[-1])
        self.assertNotIn(ANSWER, self.providers.inputs[-1])
        self.assertEqual(self.state()["approvals"], {})

    def test_plain_refine_remains_available_after_a_question(self):
        self.pending()
        self.ok("refine", "F001")
        self.assertEqual(self.stages(), ["refine", "refine"])
        self.assertEqual(self.state()["refinement"]["outcome"], "ready")
        self.assertEqual(self.state()["approvals"], {})

    def test_missing_value_is_a_usage_error_before_any_call(self):
        with self.assertRaises(SystemExit) as error:
            self.cli("refine", "F001", "--answer")
        self.assertEqual(error.exception.code, 2)
        self.assertIn("argument --answer", self.err.getvalue())
        self.assertEqual(self.stages(), [])

    def test_a_blank_control_or_sensitive_answer_cannot_replace_the_question(self):
        self.pending()
        secret = "synthetic" * 4
        for text in ("", "   ", "\x1b\x07", "Authorization: Bearer " + secret):
            with self.subTest(text=text):
                with self.assertRaises(Blocked) as refusal:
                    self.cli("refine", "F001", "--answer", text)
                self.assertNotIn(secret, str(refusal.exception) + self.err.getvalue())
                self.assertEqual(self.stages(), ["refine"])
                state = self.state()
                self.assertEqual(state["stage"], "REFINED")
                self.assertEqual(state["refinement"]["outcome"], "needs_clarification")
                self.assertEqual(state["approvals"], {})
        for path in (self.root / ".verrun/local").rglob("*"):
            if path.is_file():
                self.assertNotIn(secret.encode(), path.read_bytes(), path.name)

    def test_preview_and_changed_specification_leave_the_saved_question_alone(self):
        self.pending()
        before = self.task_files()
        self.ok("refine", "F001", "--answer", ANSWER, "--dry-run")
        self.assertEqual(self.task_files(), before)
        spec = self.flow().spec_path
        spec.write_text(spec.read_text() + "\nA separate edit by the owner.\n")
        changed = self.task_files()
        with self.assertRaises(Blocked):
            self.cli("refine", "F001", "--answer", ANSWER)
        self.assertEqual(self.task_files(), changed)
        self.assertEqual(self.stages(), ["refine"])

    def test_a_backlog_or_ready_task_has_no_question_to_answer(self):
        self.ok("new", "bug", REQUEST)
        with self.assertRaises(Blocked):
            self.cli("refine", "F001", "--answer", ANSWER)
        self.assertEqual(self.stages(), [])
        self.ok("refine", "F001")
        self.assertNotIn(ANSWER, self.providers.inputs[-1])
        with self.assertRaises(Blocked):
            self.cli("refine", "F001", "--answer", ANSWER)
        self.assertEqual(self.stages(), ["refine"])
        self.assertEqual(self.state()["refinement"]["outcome"], "ready")
        self.assertEqual(self.state()["approvals"], {})


class AnswerGuidanceTest(auto.Consenting):
    def test_auto_offers_an_answer_but_the_setup_reminder_must_not_echo_it(self):
        self.providers.detail.update(outcome="needs_clarification")
        code, output = self.auto(*auto.NEW, "--subscription-only", "--authorize-claude")
        self.assertEqual((code, self.stages()), (app.STOPPED, ["refine"]), output)
        self.assertIn("./verrun show F001", output)
        self.assertIn("./verrun refine F001\n", output)
        self.assertIn("./verrun refine F001 --answer", output)
        self.providers.seen.clear()
        output = self.stopped_for_setup("refine", "F001", "--answer", ANSWER, stage="REFINED")
        self.assertNotIn(ANSWER, output)
        self.assertEqual(self.state()["approvals"], {})


if __name__ == "__main__":
    unittest.main()
