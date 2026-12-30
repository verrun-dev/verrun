"""A ready specification refused only for an empty implementation scope is asked for once more."""
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import workflow
from verrun.core import Blocked
from verrun.workflow import LimitReached, Workflow

MARK = "[empty scope retry]"
EMPTY = "A ready specification requires concrete implementation scope"
MISSING = "Refined specification is missing required sections (Examples)"
TITLE = "Invalid refinement title: at most 60 characters on one line"
OUTSIDE = "Invalid context input: ../outside.py"
REFUSED = "Previous specification refused"
DETAIL = {"outcome": "ready", "implementation_files": ["src/a.py"]}


class EmptyScopeRetryTest(unittest.TestCase):
    """Workflow._refine on a synthetic task: every collaborator is a fake, the judgement a queue of answers."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.contexts = []
        self.deliverables = []
        self.limit = None
        self.flow = SimpleNamespace(
            data={"approvals": [], "stage": "REFINING", "baseline": {}},
            task={"id": "T-1", "kind": "bug"}, root=self.folder, cfg={},
            providers=SimpleNamespace(retry_agent=False),
            spec_path=SimpleNamespace(read_text=lambda: "# T-1 · request\n"),
            state=SimpleNamespace(directory=self.folder, save=mock.Mock(), move=mock.Mock()),
            last_deliverable=None, prepare=lambda: None, chosen=lambda detail: detail,
            read_artifact=lambda artifact: "# T-1 · specification\n",
            external_requirements=mock.Mock(return_value={}),
            required_test_classes=mock.Mock(), finish_refinement=mock.Mock(), invoke=self.invoke)

    def invoke(self, stage, role, context=None, provider=None):
        if self.limit is not None and len(self.contexts) >= self.limit:
            raise LimitReached(len(self.contexts), self.limit)
        self.contexts.append(dict(context))
        saved = self.folder / f"deliverable-{len(self.contexts)}.json"
        saved.write_text("{}")
        self.deliverables.append(saved)
        self.flow.last_deliverable = saved
        return {"verdict": "DELIVERED", "artifact": "history/spec.md",
                "refinement": {"implementation_files": []}}

    def refine(self, *answers):
        """Runs _refine with the judgements in order (a text is a refusal) and returns the stop, if any."""
        judged = [Blocked(answer) if isinstance(answer, str) else answer for answer in answers]
        with mock.patch.object(workflow, "validate_refinement", side_effect=judged), \
                mock.patch.object(workflow, "discovery", return_value=([], "evidence")), \
                mock.patch.object(workflow.cochange, "hints", return_value=""), \
                mock.patch.object(workflow, "refused_title_length", return_value=None), \
                mock.patch.object(workflow, "refused_specification", return_value=None), \
                mock.patch.object(workflow.progress, "say"):
            try:
                Workflow._refine(self.flow, None, None)
            except Blocked as error:
                return error
        return None

    def test_ready_without_files_triggers_the_exact_refusal_from_intake(self):
        cfg = {"pipelines": {"standard": {}}, "quality": {}, "file_rules": None}
        detail = dict(outcome="ready", title="A change", risk="low", pipeline="standard", verification="green",
                      paths=[], test_files=[], implementation_files=[], findings=[], red_suite=None)
        with self.assertRaises(Blocked) as stopped:
            workflow.validate_refinement(self.folder, cfg, self.flow.task, detail, "T-1")
        self.assertEqual(str(stopped.exception), EMPTY)

    def test_an_empty_implementation_scope_is_asked_for_once_more(self):
        error = self.refine(EMPTY, DETAIL)
        self.assertIsNone(error, f"{MARK} the second answer, with scope, is accepted: {error}")
        self.assertEqual(len(self.contexts), 2, f"{MARK} the refiner is asked exactly once more")
        first, retry = self.contexts
        self.assertNotIn("Absent from this snapshot", first, "No manifest means absence is unknown")
        self.assertNotIn(REFUSED, first, f"{MARK} the first call carries no refusal")
        note = retry.get(REFUSED, "")
        self.assertIn(EMPTY, note, f"{MARK} the retry states the refusal reason")
        self.assertIn("implementation_files", note, f"{MARK} the retry names implementation_files")
        self.assertIn("needs_clarification", note, f"{MARK} the retry names needs_clarification")
        self.assertFalse(self.deliverables[0].exists(), f"{MARK} the refused answer is not kept for reuse")
        self.assertTrue(self.deliverables[1].exists(), "the accepted answer is kept")
        self.assertEqual(self.flow.data["pending_refinement"]["detail"], DETAIL)
        self.assertNotIn("refine_refusals", self.flow.data, f"{MARK} a recovered task records no stop")
        self.flow.external_requirements.assert_called_once_with("# T-1 · request\n", "# T-1 · specification\n")
        self.flow.finish_refinement.assert_called_once()

    def test_two_empty_scopes_stop_after_two_calls_and_record_both(self):
        error = self.refine(EMPTY, EMPTY, DETAIL)
        self.assertIsInstance(error, Blocked, f"{MARK} the task stops after the second refusal")
        self.assertEqual(len(self.contexts), 2, f"{MARK} exactly two refine calls")
        self.assertRegex(str(error), r"(?i)\btwice\b", f"{MARK} the stop says the refiner was asked twice")
        self.assertEqual(self.flow.data.get("refine_refusals"), [EMPTY, EMPTY], f"{MARK} both reasons are recorded")
        self.assertFalse(any(path.exists() for path in self.deliverables), f"{MARK} no refused answer is kept")
        self.flow.finish_refinement.assert_not_called()

    def test_the_one_retry_is_shared_with_missing_sections_and_a_refused_title(self):
        for pair in ((EMPTY, MISSING), (MISSING, EMPTY), (EMPTY, TITLE), (TITLE, EMPTY)):
            with self.subTest(refusals=pair):
                self.setUp()
                error = self.refine(*pair, DETAIL)
                self.assertIsInstance(error, Blocked, f"{MARK} the second refusal stops the task")
                self.assertEqual(len(self.contexts), 2, f"{MARK} one retry in all, whatever the two reasons")
                self.assertEqual(self.flow.data.get("refine_refusals"), list(pair),
                                 f"{MARK} both reasons are recorded in order")
                self.assertIn(pair[0], str(error))
                self.assertIn(pair[1], str(error))

    def test_the_retry_respects_the_call_limit(self):
        self.limit = 1
        error = self.refine(EMPTY, DETAIL)
        self.assertIsInstance(error, LimitReached, f"{MARK} the retry is counted against the call limit: {error}")
        self.assertEqual(len(self.contexts), 1, "no call starts past the limit")
        self.assertFalse(self.deliverables[0].exists(), f"{MARK} the refused answer is not kept for reuse")
        self.assertNotIn("refine_refusals", self.flow.data)
        self.assertNotIn("pending_refinement", self.flow.data)

    def test_an_invalid_path_still_stops_without_a_second_call(self):
        # Guards behavior that stays: this test passes before and after the change.
        error = self.refine(OUTSIDE, DETAIL)
        self.assertIsInstance(error, Blocked)
        self.assertEqual(str(error), OUTSIDE)
        self.assertEqual(len(self.contexts), 1, "no second call for a refusal of another kind")
        self.assertTrue(self.deliverables[0].exists(), "the saved answer is kept as today")
        self.assertNotIn("refine_refusals", self.flow.data)

    def test_an_invalid_path_in_the_retry_stops_without_a_third_call(self):
        error = self.refine(EMPTY, OUTSIDE, DETAIL)
        self.assertIsInstance(error, Blocked)
        self.assertEqual(str(error), OUTSIDE, f"{MARK} the retry's own refusal of another kind is the stop")
        self.assertEqual(len(self.contexts), 2, f"{MARK} the empty scope gave one retry, the invalid path none")
        self.assertNotIn("refine_refusals", self.flow.data)


if __name__ == "__main__":
    unittest.main()
