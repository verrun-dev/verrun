"""Decide a lawful proof before paid planning. Never lower a team's requirement to make a plan fit."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import features, intake
from verrun.cli_commands import feature
from verrun.core import Blocked, load_config
from verrun.features import composer, funnel
from verrun.policy import approval_points
from verrun.policy.verification_choice import VerificationConflict, choose
from verrun.providers import AgentResult, ProcessResult, Providers


def settings(floor=None, *, reports=True):
    check = {"name": "UNITTEST", **({"reports": {"tests": "build/tests.xml"}} if reports else {})}
    return {"quality": {"checks": [check]},
            **({"strictness": {"profile": "standard", "verification": floor}} if floor else {})}


def part(number, **other):
    return {"title": f"Move caller {number}", "requirements": ["R1"], "depends_on": [],
            "implementation_files": [f"src/client{number}.py"], "test_files": [f"tests/test_client{number}.py"],
            "deletes": [], "risk": "normal", "problem": "Old caller", "current": "Old", "desired": "New",
            "constraints": "Keep the API", "out_of_scope": "None",
            "criteria": [{"result": "It works", "evidence": f"tests/test_client{number}.py"}], **other}


def removal():
    return part(9, title="Remove the old calculator", implementation_files=["src/calc.py"], deletes=["src/calc.py"])


class ChooseTest(unittest.TestCase):
    def test_every_lawful_choice(self):
        for floor, kind, deletes, expected in (
                (None, "feature", False, "green"), ("green", "feature", False, "green"),
                ("preserve", "feature", False, "red"), ("red", "feature", False, "red"),
                (None, "refactor", False, "green"), ("green", "refactor", False, "green"),
                ("preserve", "refactor", False, "preserve"),
                (None, "refactor", True, "preserve"), ("preserve", "refactor", True, "preserve")):
            with self.subTest(floor=floor, kind=kind, deletes=deletes):
                self.assertEqual(choose(settings(floor), kind, deletes=deletes), expected)

    def test_red_is_never_lowered_for_a_refactoring(self):
        for cfg in (settings("red"), {**settings(), "strictness": {"profile": "strict"}}):
            for deletes in (False, True):
                with self.subTest(cfg=cfg, deletes=deletes), \
                        self.assertRaisesRegex(VerificationConflict, 'verification = "preserve"'):
                    choose(cfg, "refactor", deletes=deletes)

    def test_preserve_needs_a_report_but_green_and_red_choices_do_not(self):
        with self.assertRaisesRegex(VerificationConflict, "reports"):
            choose(settings("preserve", reports=False), "refactor")
        self.assertEqual(choose(settings(reports=False), "refactor"), "green")
        self.assertEqual(choose(settings("red", reports=False), "feature"), "red")

    def test_a_feature_cannot_borrow_preserve_to_delete(self):
        with self.assertRaisesRegex(VerificationConflict, "refactor"):
            choose(settings(), "feature", deletes=True)


class ProjectTest(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, HOME=str(home), XDG_CONFIG_HOME=str(home),
                                     GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull))
        self.root = home / "project"
        shutil.copytree(Path(__file__).parent / "fixtures/python-project", self.root,
                        ignore=shutil.ignore_patterns("local", "build", "__pycache__"))
        self.config = self.root / ".verrun/verrun.toml"
        self.original = self.config.read_text()
        self.git("init", "-qb", "main")
        self.enterContext(patch.object(Providers, "ready", return_value="fake"))
        self.invoke = self.enterContext(patch.object(Providers, "invoke", side_effect=self.respond))
        self.runner = Mock()
        self.runner.run.return_value = 2
        self.enterContext(patch.object(features, "runner", self.runner, create=True))
        self.ask = Mock(return_value="yes")
        self.parts = [part(n) for n in range(8)]

    def git(self, *args):
        subprocess.check_call(["git", "-c", "user.name=T", "-c", "user.email=t@example.invalid", *args], cwd=self.root)

    def policy(self, text):
        self.config.write_text(self.original + (f"\n[strictness]\n{text}\n" if text else ""))
        self.git("add", "-A")
        self.git("commit", "--allow-empty", "-qm", "base")
        self.cfg = load_config(self.config)

    def respond(self, role, model, prompt, work, schema):
        self.prompt = prompt
        answer = {"requirements": [{"id": "R1", "text": "Move the callers"}], "assumptions": [],
                  "scaffold": None, "parts": self.parts}
        return AgentResult(ProcessResult(["fake"], 0, 0.01, "", ""), {"report": "proposed", "composition": answer},
                           model["model"], {}, "fake")

    def run_plan(self, kind):
        args = SimpleNamespace(kind=kind, description="Move the callers across all modules", subscription_only=True)
        return funnel.try_run(self.root, self.cfg, self.root / ".verrun/local", args, "request",
                              command=None, ask=self.ask)

    def test_strict_refactoring_stops_before_consent_and_any_model_call(self):
        self.policy('profile = "strict"')
        with self.assertRaisesRegex(Blocked, "RED.*No model call was started"):
            self.run_plan("refactor")
        self.ask.assert_not_called()
        self.invoke.assert_not_called()
        self.runner.run.assert_not_called()
        self.assertFalse((self.root / ".verrun/local/tasks").exists())

    def test_small_and_explicit_milestones_respect_the_same_floor(self):
        self.policy('profile = "strict"')
        args = SimpleNamespace(kind="refactor", description="Extract the parser", subscription_only=True)
        with self.assertRaisesRegex(VerificationConflict, "RED"):
            funnel.try_run(self.root, self.cfg, self.root / ".verrun/local", args, "request",
                           command=None, ask=self.ask)
        self.invoke.assert_not_called()
        self.policy('profile = "standard"\nverification = "preserve"')
        self.parts = self.parts[:2]
        with patch.object(funnel, "milestone_order", return_value=(2, set())):
            self.run_plan("refactor")
        specs = self.runner.run.call_args.kwargs["specs"]
        self.assertEqual([row["refinement"]["verification"] for row in specs.values()], ["preserve"] * 2)

    def test_team_preserve_pins_a_refactoring_that_passes_the_refinement_rules(self):
        self.policy('profile = "standard"\nverification = "preserve"')
        self.assertEqual(self.run_plan("refactor"), 2)
        self.assertEqual(self.invoke.call_count, 1)
        self.assertIn("before and after", self.prompt)
        specs = self.runner.run.call_args.kwargs["specs"]
        self.assertEqual(len(specs), 8)
        for key, item in specs.items():
            detail = item["refinement"]
            self.assertEqual(detail["verification"], "preserve")
            self.assertIn("Verification: preserve.", item["report"])
            # As Workflow.chosen does: Fast becomes the pipeline with a plan above low risk.
            pipeline = intake.planned_instead(self.cfg, {"kind": "refactor"}, detail) or detail["pipeline"]
            detail = {**detail, "pipeline": pipeline}
            intake.validate_refinement(self.root, self.cfg, {"id": key, "kind": "refactor"}, detail, item["report"])
            with self.assertRaisesRegex(Blocked, "preserve is for refactor"):
                intake.validate_refinement(self.root, self.cfg, {"id": key, "kind": "feature"}, detail,
                                           item["report"])

    def test_a_feature_under_red_plans_normally_and_leaves_the_selector_to_the_refiner(self):
        for policy in ('profile = "standard"\nverification = "red"', 'profile = "standard"\nverification = "preserve"'):
            with self.subTest(policy=policy):
                self.policy(policy)
                self.invoke.reset_mock()
                self.assertEqual(self.run_plan("feature"), 2)
                self.assertEqual(self.invoke.call_count, 1)
                self.assertEqual(self.runner.run.call_args.kwargs["specs"], {})
                text = self.runner.run.call_args.args[4]["parts"][0]["description"]
                self.assertIn("Verification: red.", text)
                self.assertNotIn("Verification: green", text)

    def test_ordinary_features_and_fast_keep_their_pinned_green_specification(self):
        for policy in ("", 'profile = "flow"', 'profile = "standard"'):
            with self.subTest(policy=policy):
                self.policy(policy)
                self.assertEqual(self.run_plan("feature"), 2)
                specs = self.runner.run.call_args.kwargs["specs"]
                self.assertEqual({s["refinement"]["verification"] for s in specs.values()}, {"green"})
        self.policy('profile = "standard"\nverification = "red"')
        self.assertTrue(approval_points.eligible(self.cfg, self.cfg["pipelines"]["fast"]))

    def test_an_impossible_deletion_stops_at_the_first_proposal(self):
        self.parts.append(removal())
        for policy in ("", 'profile = "standard"\nverification = "red"'):
            with self.subTest(policy=policy):
                self.policy(policy)
                self.invoke.reset_mock()
                with self.assertRaises(VerificationConflict):
                    self.run_plan("feature")
                self.assertEqual(self.invoke.call_count, 1)
        self.runner.run.assert_not_called()

    def test_a_small_feature_with_a_deletion_still_goes_to_the_ordinary_flow(self):
        self.policy("")
        self.parts = [removal()]
        self.assertIsNone(self.run_plan("feature"))

    def test_a_red_feature_part_without_a_test_is_corrected_instead_of_registered(self):
        self.policy('profile = "standard"\nverification = "red"')
        self.parts.append(part(8, test_files=[], criteria=[{"result": "It works", "evidence": "UNITTEST"}]))
        with self.assertRaisesRegex(Blocked, "F009 needs a test file"):
            self.run_plan("feature")
        self.assertEqual(self.invoke.call_count, 3)
        self.runner.run.assert_not_called()

    def test_an_owner_plan_for_a_strict_refactoring_stops_before_the_clone(self):
        self.policy('profile = "strict"')
        document = {"version": 1, "requirements": ["R1"], "parts": [
            {"id": "F001", "title": "Move caller", "requirements": ["R1"], "dependencies": [], "requires_source": [],
             "carries": [], "implementation_files": ["src/client.py"], "test_files": ["tests/test_client.py"]}]}
        target = self.root.parent / "clone"
        args = SimpleNamespace(kind="refactor", file=None, prepare=target, acceptance=None)
        with patch.object(feature, "read_document", return_value=document), \
                self.assertRaisesRegex(VerificationConflict, "RED"):
            feature.run(self.root, self.cfg, args)
        self.assertFalse(target.exists())


if __name__ == "__main__":
    unittest.main()
