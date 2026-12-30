"""A pinned part may save a refinement call, never an approval or a verification requirement."""
from copy import deepcopy
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import intake
from verrun.core import Blocked, State, load_config, sha
from verrun.features.pinned_specification import examine
from verrun.workflow import Workflow
from verrun.workflow_steps.refinement import check_pin


class PinnedSpecificationTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve() / "calc"
        shutil.copytree(Path(__file__).parent / "fixtures/python-project", self.root,
                        ignore=shutil.ignore_patterns("local", "build", "__pycache__"))
        for args in (["init", "-q"], ["add", "."], ["-c", "user.name=T", "-c", "user.email=t@example.invalid",
                                                    "commit", "-qm", "Local fixture"]):
            subprocess.run(["git", *args], cwd=self.root, check=True, capture_output=True)
        self.cfg = load_config(self.root / ".verrun/verrun.toml")
        key, _ = intake.register(self.root, self.cfg, "Keep arithmetic correct\nCheck addition.", "feature", "P1", [])
        intake.load_tasks(self.root, self.cfg)
        self.task, self.local = self.cfg["tasks"][key], self.root / ".verrun/local" / key
        self.agent = SimpleNamespace(retry_agent=False)
        self.flow = self.load()
        self.original = self.flow.spec_path.read_text()
        self.report = f"# {key} · Check addition\n\n" + "\n".join(
            f"## {heading}\n\nCheck that add(2, 2) is 4.\n" for heading in intake.HEADINGS)
        self.detail = {"outcome": "ready", "risk": "low", "title": "Check addition",
                       "pipeline": "fast", "verification": "red", "red_suite": "test_calc",
                       "test_files": ["tests/test_calc.py"], "implementation_files": ["src/calc.py"],
                       "paths": ["src/calc.py", "tests/test_calc.py"], "findings": ["add subtracts"]}
        self.part = {"id": key, "spec": sha(self.original.encode()), "test_files": ["tests/test_calc.py"],
                     "implementation_files": ["src/calc.py"],
                     "specification": {"report": self.report, "refinement": deepcopy(self.detail)}}
        self.flow.pinned_part = self.part

    def load(self):
        return Workflow(self.root, self.cfg, self.task, State(self.local, self.task), self.agent, None)

    def test_ready_specification_costs_no_model_call_and_scope_still_requires_owner(self):
        self.cfg["verrun"]["ask_at"] = ["scope"]
        with patch.object(self.flow, "invoke", side_effect=AssertionError("unexpected call")):
            self.flow.refine()
        self.assertEqual((self.flow.calls_made(), self.flow.data["stage"]), (0, "REFINED"))
        self.assertEqual(self.flow.data["refinement"], self.detail)
        self.assertEqual(self.flow.data["reused"], ["pinned:refine"])
        self.assertEqual(self.flow.spec_path.read_text(), self.report)
        original = self.local / "history" / f"spec-{self.part['spec']}.md"
        self.assertEqual(original.read_text(), self.original)
        with self.assertRaisesRegex(Blocked, "requires owner approval"):
            self.flow.approve("baseline", lambda *_: True, actor="automatic")
        self.assertEqual(self.flow.data["approvals"], {})
        self.assertNotIn("pending_refinement", self.flow.data)

    def test_mandatory_plan_still_overrides_fast(self):
        self.cfg["verrun"]["ask_at"] = ["plan"]
        self.flow.refine()
        self.assertTrue(self.flow.planned())
        self.assertEqual(self.flow.data["approvals"], {})

    def test_policy_and_test_class_validation_can_refuse_the_proposal(self):
        self.flow.prepare()
        with patch.object(self.flow, "required_test_classes", side_effect=Blocked("missing suite")) as required:
            self.assertIsNone(examine(self.flow, self.part, self.original, check_pin))
        required.assert_called_once()
        self.cfg["verrun"]["ask_at"] = ["plan"]
        self.flow.owner_pipeline = "fast"
        self.assertIsNone(examine(self.flow, self.part, self.original, check_pin))

    def test_untrusted_or_incomplete_input_cannot_substitute_for_the_refiner(self):
        self.flow.prepare()
        base = self.part["specification"]
        for name, spec in {
            "metadata missing": {"report": self.report},
            "wrong heading ID": dict(base, report=self.report.replace("F001", "F0012")),
            "no heading body": dict(base, report=self.report.split("## Uncertainties")[0] + "## Uncertainties\n"),
            "secret": dict(base, report=self.report + "\nBearer\t" + "Q" * 32),
            "control": dict(base, refinement=dict(self.detail, findings=["bad\x1b"])),
            "ready only": dict(base, refinement=dict(self.detail, outcome="needs_clarification")),
            "wrong files": dict(base, refinement=dict(self.detail, implementation_files=["src/other.py"])),
            "deletion": dict(base, refinement=dict(self.detail, delete_files=["src/calc.py"])),
            "wrong selector": dict(base, refinement=dict(self.detail, red_suite="test_other")),
            "unreadable": dict(base, refinement=dict(self.detail, paths=["src/absent.py"])),
            "bad type": dict(base, refinement=dict(self.detail, pipeline=[])),
            "unsupported field": dict(base, approvals={"baseline": True}),
        }.items():
            with self.subTest(name=name):
                self.assertIsNone(examine(self.flow, dict(self.part, specification=spec), self.original, check_pin))
        self.assertIsNone(examine(self.flow, self.part, self.original + "Changed", check_pin))
        self.assertIsNone(examine(self.flow, dict(self.part, id="F002"), self.original, check_pin))
        self.assertEqual((self.flow.data["stage"], self.flow.data["approvals"]), ("BACKLOG", {}))

    def fallback(self, **options):
        def invoke(stage, role, **kwargs):
            self.assertEqual((stage, role), ("refine", "refiner"))
            return {"verdict": "DELIVERED", "refinement": self.detail,
                    "artifact": self.flow.artifact("history/from-refiner.md", self.report)}
        with patch.object(self.flow, "invoke", side_effect=invoke) as call:
            self.flow.refine(**options)
        call.assert_called_once()
        self.assertNotIn("pinned:refine", self.flow.data.get("reused", []))
        self.assertEqual(self.flow.data["refinement"], self.detail)

    def test_partial_specification_goes_to_ordinary_refinement(self):
        del self.part["specification"]["report"]
        self.fallback()

    def test_scope_conflict_goes_to_ordinary_refinement(self):
        self.part["specification"]["refinement"]["test_files"] = ["tests/test_extra.py"]
        self.fallback()

    def test_unavailable_evidence_goes_to_ordinary_refinement(self):
        self.part["specification"]["report"] = self.report.replace(
            "## Acceptance criteria", "## Acceptance criteria\n\nAC1 requires [check: NONEXISTENT]")
        self.fallback()

    def test_explicit_retry_agent_requests_a_new_refinement(self):
        self.agent.retry_agent = True
        self.fallback()

    def test_explicit_provider_requests_a_new_refinement(self):
        self.fallback(provider="codex")

    def interrupted(self):
        with patch.object(self.flow, "finish_refinement", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.flow.refine()
        resumed = self.load()
        resumed.pinned_part = self.part
        return resumed

    def test_interrupted_checkpoint_requires_no_new_call_or_approval(self):
        resumed = self.interrupted()
        resumed.refine()
        self.assertEqual((resumed.calls_made(), resumed.data["stage"]), (0, "REFINED"))
        self.assertEqual(resumed.data["approvals"], {})
        self.assertEqual(resumed.data["refinement"], self.detail)

    def test_scope_changed_before_checkpoint_resume_is_refused(self):
        resumed = self.interrupted()
        resumed.pinned_part["test_files"] = ["tests/test_other.py"]
        with self.assertRaisesRegex(Blocked, "pinned file lists"):
            resumed.refine()
        self.assertEqual((resumed.calls_made(), resumed.data["approvals"]), (0, {}))
        self.assertEqual(resumed.spec_path.read_text(), self.original)

    def test_source_drift_before_checkpoint_commit_is_refused(self):
        def change(_):
            (self.root / "src/calc.py").write_text("# different source\n")
        with patch.object(self.flow, "required_test_classes", side_effect=change):
            with self.assertRaisesRegex(Blocked, "drifted"):
                self.flow.refine()
        self.assertEqual(self.flow.spec_path.read_text(), self.original)
        self.assertEqual((self.flow.calls_made(), self.flow.data["approvals"]), (0, {}))
