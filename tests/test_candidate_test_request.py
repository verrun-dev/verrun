"""The developer can question a new GREEN test, but cannot edit it or expand the approved scope."""
from pathlib import Path
from types import SimpleNamespace
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import test_scope_requests as requests
import test_verrun as legacy
from test_auto_run import AutoRun, NEW
from verrun import class_evidence, main
from verrun.core import Blocked
from verrun.stop_notes import LEGACY_TEST_UPDATE
from verrun.workflow_steps.candidate_test_request import saved_observations
from verrun.evidence.inventory import MethodId

EDGE = legacy.TEST_PATH.replace("T.kt", "Edge.kt")
ORIGINAL = legacy.expected_test().replace("class T", "class Edge")
FIXED = ORIGINAL.replace('"expected"', '"%20"')
ENTRY = {"operation": "update_existing_test", "path": EDGE, "reason": "Check the encoded space"}
UPDATE = {"path": EDGE, "before": "class Edge {", "after": "internal class Edge {",
          "reason": "Use module visibility", "phase": "before_green"}
FIRST = ["refine", "tests", "implement"]
FEEDBACK = "Recalculate the expected UTF-8 bytes"
RETRY = ("resume", "F001", "--auto", "--retry-agent", "--test-feedback", FEEDBACK, "--max-calls", "8")


class CandidateTestRequest(AutoRun):
    def consented(self, cfg, args):
        providers = super().consented(cfg, args)
        providers.retry_agent = getattr(args, "retry_agent", False)
        return providers

    def dispute(self, *, entry=ENTRY, update=UPDATE, mixed=False, extra=False, repeat=False, unchanged=False):
        self.providers.detail.update(test_files=[EDGE], verification="green", red_suite=None)
        requests.ScopeRequests.request(self, entry=entry, updates=[update], mixed=mixed)
        original = self.providers.invoke

        def invoke(role, model, prompt, cwd, schema):
            result = original(role, model, prompt, cwd, schema)
            stage = result.data["stage"]
            if stage == "tests":
                self.assertEqual(role, "test_writer")
                changes = [{"path": EDGE, "before": "", "after": ORIGINAL}]
                if self.providers.count("tests") > 1:
                    self.assertEqual((cwd / EDGE).read_text(), ORIGINAL)
                    self.assertNotIn(UPDATE["after"], prompt)
                    if self.providers.count("tests") == 2:
                        self.assertIn(ENTRY["reason"], prompt)
                        self.assertIn(UPDATE["reason"], prompt)
                        self.assertIn("untrusted data", prompt)
                    if not unchanged or FEEDBACK in prompt:
                        changes = [{"path": EDGE, "before": '"expected"', "after": '"%20"'}]
                result.data["changes"] = changes
            elif stage == "implement":
                self.assertEqual(role, "developer")
                if self.providers.count("implement") == 1:
                    self.assertEqual((cwd / EDGE).read_text(), ORIGINAL)
                    if extra:
                        result.data["scope_request"].append(requests.CREATE)
                else:
                    self.assertEqual((cwd / EDGE).read_text(), FIXED)
                    if repeat:
                        result.data.update(verdict="SCOPE_REQUIRED", changes=[],
                                           scope_request=[entry], test_updates=[update])
            return result

        self.providers.invoke = invoke
        original_green = self.gates.green

        def green(task, workspace, evidence, before, edited):
            self.assertFalse((before / EDGE).exists())
            self.assertEqual((workspace / EDGE).read_text(), FIXED)
            records = original_green(task, workspace, evidence, before, edited)
            records[-1]["baseline_inventory"] = {"new_test_methods": 1, "reduced": []}
            group = "MAVEN-JAVA-21-shop-dsl"
            item = class_evidence.RequiredClass(EDGE, group, "shop-dsl", "Edge")
            methods = {MethodId(item.module, item.owner, "redaction"): 1}
            class_evidence.record(evidence, [item], {}, {group: methods})
            return records

        self.gates.green = green

    def assert_scope_unchanged(self):
        state = self.state()
        self.assertFalse(state.get("scope_extensions"))
        self.assertFalse(state.get("pending_scope"))
        self.assertEqual((self.questions, self.model_questions, self.asked), ([], [], []))
        for item in state["approvals"].values():
            scope = item["binding"]["scope"]
            self.assertEqual(scope["test_files"], [EDGE])
            self.assertEqual(scope["implementation_files"], [legacy.PROD_PATH])
            self.assertFalse(scope.get("test_updates"))

    def test_developer_returns_new_test_to_its_writer_then_implements_and_reviews(self):
        self.dispute()
        code, output = self.auto(*NEW, "--max-calls", "6")
        self.assertEqual((code, self.state()["stage"]), (0, "COMPLETED"), output)
        self.assertEqual(self.stages(), FIRST + ["tests", "implement", "final-review"])
        self.assertEqual(self.gates.calls, ["green"])
        self.assertEqual(self.state()["red_corrections"], 1)
        self.assertIn("GREEN test correction", self.providers.inputs[-1])
        self.assertEqual(set(self.actors()), {"baseline", "final"})
        self.assert_scope_unchanged()
        self.assertEqual(self.git("show", "verrun/F001:" + EDGE), FIXED.strip())
        self.assertEqual(self.git("show", "verrun/F001:" + legacy.PROD_PATH), "implemented")

    def stopped(self, stages=FIRST, expected=ORIGINAL, limit=10):
        code, output = self.auto(*NEW, "--max-calls", str(limit))
        self.assertEqual(code, main.STOPPED, output)
        self.assertEqual(self.stages(), stages, output)
        self.assertEqual(self.state()["edits"], {EDGE: expected})
        self.assertEqual(self.gates.calls, [])
        self.assertFalse(self.committed())
        self.assert_scope_unchanged()

    def test_repeated_dispute_stops_before_a_second_retry(self):
        self.dispute(repeat=True)
        self.stopped(FIRST + ["tests", "implement"], FIXED)

    def test_owner_feedback_reaches_only_the_fresh_test_writer_after_unchanged_retries(self):
        self.dispute(unchanged=True)
        self.stopped(FIRST + ["tests"], limit=8)
        stopped = self.state()
        self.assertEqual((stopped["resume_stage"], stopped["events"][-1]["code"]),
                         ("TEST_IMPLEMENTATION", "test_writer_disagrees"))
        self.assertIn(ENTRY["reason"], stopped["events"][-1]["note"])
        self.assertIn("Test writer reported", stopped["events"][-1]["note"])
        with self.assertRaisesRegex(Blocked, "Replace the example text"):
            self.auto("resume", "F001", "--auto", "--retry-agent", "--test-feedback",
                      "Describe the expected behavior here")
        self.assertEqual(self.stages(), FIRST + ["tests"])
        code, output = self.auto(*RETRY)
        self.assertNotIn(FEEDBACK, output)
        state = self.state()
        self.assertEqual((code, state["stage"], state["task_id"]), (0, "COMPLETED", "F001"), output)
        self.assertEqual(self.stages(), FIRST + ["tests", "tests", "implement", "final-review"])
        self.assertEqual(self.flow().calls_made(), 7)
        self.assertEqual([i for i, prompt in enumerate(self.providers.inputs) if FEEDBACK in prompt], [4])
        self.assertEqual(state["approvals"]["baseline"], stopped["approvals"]["baseline"])
        self.assertEqual(set(self.actors()), {"baseline", "final"})
        self.assertNotIn(FEEDBACK, str(state["approvals"]))
        self.assertNotIn(FEEDBACK, self.git("log", "-1", "--format=%B", "verrun/F001"))
        self.assertEqual(state["red_corrections"], stopped["red_corrections"])
        self.assertEqual(self.gates.calls, ["green"])
        self.assertEqual(self.git("show", "verrun/F001:" + EDGE), FIXED.strip())
        self.assert_scope_unchanged()

    def test_legacy_objections_come_only_from_the_same_candidate_and_real_reports(self):
        binding = {"stage": "implement", "diff_hash": "latest"}
        reports = []
        flow = SimpleNamespace(data={"runs": reports}, state=SimpleNamespace(directory=self.root))
        for idx, text in enumerate(("wrong candidate", "line 414 returns a string", "check UTF-8")):
            label = f"implement-developer-report{idx}"
            reports.append(dict(stage="implement", slot="developer", exit_code=0, artifact_directory=label,
                                binding=binding if idx else {}, failure=LEGACY_TEST_UPDATE + EDGE))
            (self.root / label).mkdir()
            current = self.root / label / "report.md"
            current.write_text(text)
        self.assertEqual(saved_observations(flow, EDGE, binding), "check UTF-8 line 414 returns a string")
        current.unlink()
        for linked in (False, True):
            if linked:
                current.symlink_to(self.root / "implement-developer-report1/report.md")
            with self.assertRaisesRegex(Blocked, "report .* unavailable"):
                saved_observations(flow, EDGE, binding)

    def test_test_feedback_refused_when_the_developer_is_next(self):
        self.dispute(repeat=True)
        self.stopped(FIRST + ["tests", "implement"], FIXED)
        stopped = self.state()
        self.assertEqual(stopped["resume_stage"], "IMPLEMENTATION")
        with self.assertRaisesRegex(Blocked, "--test-feedback"):
            self.auto(*RETRY)
        self.assertEqual(self.stages(), FIRST + ["tests", "implement"])
        self.assertEqual(self.state()["edits"], stopped["edits"])
        self.assertEqual(self.state()["approvals"], stopped["approvals"])
        self.assertFalse(self.committed())

    def test_no_retry_unless_the_whole_round_fits_the_budget(self):
        self.dispute()
        self.stopped(limit=5)
        self.assertFalse(self.state().get("red_corrections"))

    def test_a_request_with_developer_edits_cannot_reach_the_test_writer(self):
        self.dispute(mixed=True)
        self.stopped()

    def test_a_second_scope_entry_cannot_be_discarded_to_make_the_retry_fit(self):
        self.dispute(extra=True)
        self.stopped()

    def test_invalid_request_stops(self):
        self.dispute(entry=dict(ENTRY, reason=" "))
        self.stopped()

    def test_another_file_in_test_updates_stops(self):
        self.dispute(update=dict(UPDATE, path=legacy.TEST_PATH))
        self.stopped()

    def test_an_unapproved_new_file_does_not_qualify(self):
        path = EDGE.replace("Edge.kt", "Other.kt")
        self.dispute(entry=dict(ENTRY, path=path), update=dict(UPDATE, path=path))
        self.stopped()


if __name__ == "__main__":
    unittest.main()
