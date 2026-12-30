"""Independent planned GREEN writers, using synthetic snapshots, calls and build records only."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import sys
from threading import Barrier

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_tests_before_implementation as prior
from test_verrun import AgentResult, OLD_TEST, PROD_PATH, ProcessResult, TEST_PATH, expected_test, sample_result
from verrun.build_execution import BuildPermit, setup_digest
from verrun.workflow import LimitReached


PLAN = "Preserve encoded separators in the accepted path."


class Writers(prior.RouteProviders):
    def __init__(self):
        super().__init__("green")
        self.pair = None
        self.snapshots = {}

    def invoke(self, role, model, prompt, cwd, schema):
        stage = prompt.split(" · ", 2)[1]
        if stage in ("tests", "implement"):
            self.snapshots[stage] = (cwd, (cwd / TEST_PATH).read_text(), (cwd / PROD_PATH).read_text())
            if self.pair:
                # Neither writer can finish before the other enters its provider.
                # The timeout only breaks a deadlock if dispatch regresses to sequential.
                self.pair.wait(timeout=30)
        if stage == "implement":
            # FakeProviders normally requires the test writer's additions in the snapshot.
            # Return a production-only edit and let the assertions inspect both original snapshots.
            self.calls.append((stage, role, cwd))
            self.prompts.append((stage, role, prompt))
            change = {"path": PROD_PATH, "before": "dirty original\n", "after": "implemented\n"}
            answer = sample_result({"task_id": "F001", "stage": stage}, "DELIVERED", [change])
            return AgentResult(ProcessResult(["fake"], 0, 0.01, "", ""), answer, model["model"], {}, "fake")
        answer = super().invoke(role, model, prompt, cwd, schema)
        if stage == "plan":
            answer.data["report"] = PLAN
        return answer


class IndependentGreen(prior.Fixture):
    def begin(self, *, auto=True, parallel=True):
        self.enterContext(redirect_stdout(StringIO()))
        self.cfg["verrun"]["parallel_reviews"] = parallel
        self.providers = Writers()
        self.quality = prior.Runner(self.cfg, self.providers)
        self.quality.root, self.quality.task_id = self.root.resolve(), "F001"
        self.quality.permit = BuildPermit(self.quality.root, "F001", setup_digest(self.cfg), "synthetic")
        flow = self.flow
        flow.auto = auto
        flow.build_terminal = lambda: True
        flow.refine()
        flow.approve("baseline", self.confirm)
        flow.grant(flow.planned_calls())
        flow.advance()
        self.assertEqual(flow.data["stage"], "PLAN_APPROVAL_REQUIRED")
        self.assertEqual(self.providers.snapshots, {})
        flow.approve("plan", self.confirm)
        self.assertTrue(flow.has_approval("plan"))
        return flow

    def assert_no_preview(self, flow):
        self.assertEqual(self.quality.calls, [])
        self.assertEqual(self.gates(flow), [])
        self.assertEqual(self.kept(flow), [])
        self.assertIsNone(flow.tests_first_fact())
        self.assertEqual(list(flow.state.directory.glob("preview-evidence-*")), [])
        self.assertNotIn(prior.CONTEXT, self.prompt("implement"))

    def assert_combined(self, flow):
        self.assert_no_preview(flow)
        self.assertEqual(flow.data["stage"], "FINAL_APPROVAL_REQUIRED")
        self.assertEqual(flow.data["verified_candidate"], flow.candidate_hash())
        self.assertEqual(flow.data["edits"], {TEST_PATH: expected_test(), PROD_PATH: "implemented\n"})
        self.assertEqual(flow.data["corrections"], 0)
        self.assertNotEqual(self.providers.snapshots["tests"][0], self.providers.snapshots["implement"][0])
        for stage in ("tests", "implement"):
            self.assertEqual(self.providers.snapshots[stage][1:], (OLD_TEST, "dirty original\n"))
            self.assertIn(PLAN, self.prompt(stage))
            self.assertEqual(self.stages().count(stage), 1)
            self.assertEqual(flow.data["model_calls"]["started"][stage], 1)
        self.assertNotIn("fun redaction()", self.prompt("implement"))
        self.assertNotIn("[F001 regression]", self.prompt("implement"))
        self.assertIn("fun redaction()", self.prompt("final-review"))
        self.assertIn("implemented", self.prompt("final-review"))
        self.assertEqual((self.root / TEST_PATH).read_text(), OLD_TEST)
        self.assertEqual((self.root / PROD_PATH).read_text(), "dirty original\n")

    def test_auto_writer_pair_overlaps_on_separate_baselines_then_builds_the_combination(self):
        flow = self.begin()
        self.assertEqual(flow.data["prompt_context"], 4)
        self.assertEqual(flow.data["approvals"]["plan"]["binding"]["prompt_context"], 4)
        self.providers.pair = Barrier(2)
        used = flow.calls_made()
        flow.call_limit = used + 2
        flow.advance(stop="FINAL_REVIEW")
        self.assertEqual(flow.calls_made(), used + 2)
        self.assertEqual(flow.data["stage"], "FINAL_REVIEW")
        flow.call_limit += flow.final_reviews()
        flow.advance()
        self.assert_combined(flow)

    def test_one_call_left_starts_neither_writer(self):
        flow = self.begin()
        used = flow.calls_made()
        flow.call_limit = used + 1
        with self.assertRaises(LimitReached):
            flow.advance()
        self.assertEqual(self.providers.snapshots, {})
        self.assertEqual(flow.calls_made(), used)
        self.assertEqual(flow.data["stage"], "TEST_IMPLEMENTATION")
        self.assertEqual(flow.data["edits"], {})
        for stage in ("tests", "implement"):
            self.assertEqual(flow.data["model_calls"]["started"].get(stage, 0), 0)
        self.assert_no_preview(flow)

    def test_explicit_stop_before_implementation_is_a_real_boundary_even_on_resume(self):
        flow = self.begin()
        flow.advance(stop="IMPLEMENTATION")
        self.assertEqual(flow.data["stage"], "IMPLEMENTATION")
        self.assertEqual(set(self.providers.snapshots), {"tests"})
        self.assertEqual(flow.data["edits"], {TEST_PATH: expected_test()})
        self.assert_no_preview(flow)
        resumed = self.load()
        resumed.auto = True
        resumed.build_terminal = lambda: True
        resumed.advance()
        self.assert_combined(resumed)

    def test_auto_sequential_still_uses_only_the_approved_source_and_plan(self):
        flow = self.begin(parallel=False)
        flow.advance()
        self.assertEqual(list(self.providers.snapshots), ["tests", "implement"])
        self.assert_combined(flow)

    def test_manual_still_uses_only_the_approved_source_and_plan(self):
        flow = self.begin(auto=False)
        flow.advance()
        self.assertEqual(list(self.providers.snapshots), ["tests", "implement"])
        self.assert_combined(flow)
