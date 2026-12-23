"""A source dependency is stronger than a scheduling dependency. Real temporary Git, fake agents and builds."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import test_fast_flow
from verrun.core import Blocked


class RequiredSourceTest(unittest.TestCase):
    def setUp(self):
        self.case = base = test_fast_flow.FastFlow()
        self.addCleanup(base.doCleanups)
        base.setUp()
        green = base.gates.green
        base.gates.green = lambda *args: [dict(record, tests=2) for record in green(*args)]
        base.terminal, base.answer = True, "commit"
        base.ok("new", "bug", "Keep path encoding stable")
        self.prior = base.flow()
        self.assertEqual(self.prior.data["stage"], "COMPLETED")
        base.terminal = False
        base.providers.seen.clear()

    def register(self, *options):
        self.case.ok("new", "feature", "List orders using encoded paths", *options)
        return self.case.flow("F002")

    def test_unmerged_source_blocks_before_a_call_then_retry_after_squash(self):
        case = self.case
        flow = self.register("--requires-source", "F001", "--requires-source", "F001")
        self.assertEqual(flow.task["dependencies"], ["F001"])
        self.assertEqual(flow.task["requires_source"], ["F001"])
        self.assertIn("requires source from F001", case.ok("run-all", "--dry-run"))
        code, message = case.cli("refine", "F002")
        message += case.err.getvalue()
        self.assertNotEqual(code, 0)
        self.assertIn("F001", message)
        self.assertIn(next(iter(self.prior.data["edits"])), message)
        self.assertFalse(case.providers.seen)
        self.assertNotIn("baseline", case.flow("F002").data)
        self.assertEqual(case.flow("F002").data["stage"], "BACKLOG")
        case.git("merge", "--squash", "verrun/F001")
        case.git("commit", "-qm", "Bring in the completed change without its trailer")
        case.git("branch", "-D", "verrun/F001")
        (case.root / "unrelated.txt").write_text("independent change")
        case.git("add", "unrelated.txt")
        case.git("commit", "-qm", "Unrelated change")
        case.ok("refine", "F002")
        self.assertEqual(case.stages(), ["refine"])

    def test_interactive_registration_waits_before_consent_and_resumes_without_stale_baseline(self):
        case = self.case
        case.terminal = True
        case.model_questions.clear()
        code, _ = case.cli("new", "feature", "Create an order", "--requires-source", "F001")
        self.assertNotEqual(code, 0)
        self.assertIn("F001", case.err.getvalue())
        self.assertEqual(case.model_questions, [])
        self.assertFalse(case.providers.seen)
        self.assertNotIn("baseline", case.flow("F002").data)
        case.git("merge", "--ff-only", "verrun/F001")
        case.ok("refine", "F002")
        self.assertEqual(case.stages(), ["refine"])

    def test_intake_requires_every_source_and_checks_approval_and_green_before_freezing(self):
        case = self.case
        case.ok("new", "bug", "Another independent task")
        request = case.root / "order.md"
        request.write_text("Export orders")
        case.ok("intake", str(request), "--requires-source", "F001", "--requires-source", "F002")
        with self.assertRaisesRegex(Blocked, "F003 has different source requirements"):
            case.cli("intake", str(request), "--requires-source", "F001")
        case.git("merge", "--ff-only", "verrun/F001")
        flow = case.flow("F003")
        self.assertEqual(flow.task["dependencies"], ["F001", "F002"])
        with self.assertRaisesRegex(Blocked, "F002"):
            flow.prepare()
        self.assertNotIn("baseline", flow.data)
        prior = self.prior
        prior.data["gates"] = []
        prior.data["quality_checkpoints"] = {}
        prior.state.save()
        with self.assertRaisesRegex(Blocked, "F001"):
            flow.prepare()
        self.assertFalse(case.providers.seen)

    def test_order_only_remains_available_but_a_duplicate_cannot_request_less(self):
        case = self.case
        self.register("--depends-on", "F001")
        code, message = case.cli("new", "feature", "List orders using encoded paths",
                                 "--requires-source", "F001", "--auto")
        self.assertNotEqual(code, 0)
        self.assertIn("dependencies differ", message)
        self.assertFalse(case.providers.seen)
        case.ok("refine", "F002")
        self.assertEqual(case.stages(), ["refine"])

    def test_revert_and_partial_or_wrong_mode_patch_do_not_supply_source(self):
        case = self.case
        flow = self.register("--requires-source", "F001")
        case.git("merge", "--ff-only", "verrun/F001")
        flow.prepare(write=False)
        case.git("revert", "--no-edit", "HEAD")
        with self.assertRaisesRegex(Blocked, "F001"):
            case.flow("F002").prepare(write=False)
        for name, text in self.prior.data["edits"].items():
            file = case.root / name
            file.parent.mkdir(exist_ok=True, parents=True)
            file.write_text(text)
        case.flow("F002").prepare(write=False)
        file.chmod(file.stat().st_mode ^ 0o100)
        with self.assertRaisesRegex(Blocked, "F001"):
            case.flow("F002").prepare(write=False)
        file.unlink()
        with self.assertRaisesRegex(Blocked, "F001"):
            case.flow("F002").prepare(write=False)
        self.assertFalse(case.providers.seen)

    def test_stale_review_cannot_supply_source_even_with_all_the_files(self):
        case = self.case
        self.register("--requires-source", "F001")
        case.git("merge", "--ff-only", "verrun/F001")
        case.ok("refine", "F002")
        flow = case.flow("F002")
        self.assertTrue(flow.approve("baseline", lambda *args: True))
        case.providers.seen.clear()
        review = self.prior.data["final_review"]["artifact"]
        path = self.prior.state.directory / review["path"]
        original = path.read_bytes()
        path.write_text("damaged")
        self.assertNotEqual(case.cli("resume", "F002")[0], 0)
        self.assertIn("F001", case.err.getvalue())
        path.write_bytes(original)
        restored = case.flow("F002")
        restored.prepare()
        self.assertTrue(restored.has_approval("baseline"))
        self.assertFalse(case.providers.seen)

    def test_baseline_renewal_cannot_approve_a_reverted_prerequisite(self):
        case = self.case
        flow = self.register("--requires-source", "F001")
        case.git("merge", "--ff-only", "verrun/F001")
        flow.prepare()
        case.git("revert", "--no-edit", "HEAD")
        with self.assertRaisesRegex(Blocked, "F001"):
            flow.prepare()
        self.assertTrue(flow.data["stale"])
        with self.assertRaisesRegex(Blocked, "F001"):
            flow.approve("baseline", lambda *args: self.fail("Approval offered for missing source"))
        self.assertFalse(flow.data["approvals"])
