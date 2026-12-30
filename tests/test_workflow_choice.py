"""One lawful decision per task: which pipeline, what minimum proof and whose approvals."""
import ast
from dataclasses import FrozenInstanceError
from itertools import product
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import intake
from verrun.kernel.errors import Blocked
from verrun.policy import approval_points, workflow_choice
from verrun.policy.verification_choice import VerificationConflict
from verrun.policy.workflow_choice import resolve

STANDARD = {"workflow": "tdd", "independence": "provider"}
FAST = {**STANDARD, "plan": False}


def settings(default="fast", pipelines=None, *, ask_at=(), reports=True, **strictness):
    return {"default_pipeline": default,
            "pipelines": {"standard": STANDARD, "fast": FAST} if pipelines is None else pipelines,
            "verrun": {"ask_at": list(ask_at)},
            "quality": {"checks": [{"name": "TEST", **({"reports": {"t": "build/t.xml"}} if reports else {})}]},
            **({"strictness": strictness} if strictness else {})}


class ResolveTest(unittest.TestCase):
    def choice(self, *args, **kwargs):
        found = resolve(*args, **kwargs)
        return found.pipeline, found.verification, found.approvals, found.planned

    def test_the_project_default_is_kept_when_it_is_lawful(self):
        self.assertEqual(self.choice(settings(), "feature"), ("fast", "green", (), False))
        self.assertEqual(self.choice(settings("standard"), "feature", risk="low"), ("standard", "green", (), True))
        self.assertEqual(self.choice(settings(profile="standard"), "bug"), ("fast", "green", ("final",), False))

    def test_fast_and_red_are_independent_choices(self):
        cfg = settings(profile="standard", verification="red")
        for pipeline in (None, "fast"):
            with self.subTest(pipeline=pipeline):
                self.assertEqual(self.choice(cfg, "feature", pipeline=pipeline, risk="low"),
                                 ("fast", "red", ("final",), False))

    def test_risk_changed_tests_and_deletion_move_the_default_to_a_plan(self):
        for kind, facts in (("feature", {"risk": "normal"}), ("feature", {"risk": "security"}),
                            ("feature", {"risk": "deep"}), ("feature", {"risk": "low", "test_updates": True}),
                            ("refactor", {"risk": "low", "deletes": True}), ("security", {}),
                            ("security", {"risk": "low"}), ("feature", {"ask_at": ("plan",)})):
            with self.subTest(kind=kind, facts=facts):
                found = resolve(settings(), kind, **facts)
                self.assertEqual((found.pipeline, found.planned), ("standard", True))
                with self.assertRaisesRegex(Blocked, "fast.*no plan stage.*--pipeline standard"):
                    resolve(settings(), kind, pipeline="fast", **facts)

    def test_custom_names_are_chosen_by_their_properties(self):
        pipelines = {"quick": FAST, "own-session": {**STANDARD, "independence": "session"}, "careful": STANDARD}
        cfg = settings("quick", pipelines, profile="strict", verification="preserve")
        self.assertEqual(self.choice(cfg, "refactor"), ("careful", "preserve", ("scope", "plan", "final"), True))
        with self.assertRaisesRegex(Blocked, "own-session.*another provider.*--pipeline careful"):
            resolve(cfg, "refactor", pipeline="own-session")
        # Another unplanned pipeline can replace a default that only lacks the required reviewer.
        cfg = settings("own", {"own": {**FAST, "independence": "session"}, "cross": FAST}, profile="standard")
        self.assertEqual(self.choice(cfg, "feature", risk="low"), ("cross", "green", ("final",), False))

    def test_a_local_fast_preserve_wish_never_lowers_a_team_that_requires_red_and_a_plan(self):
        cfg = settings(profile="strict")
        with self.assertRaisesRegex(VerificationConflict, "RED"):
            resolve(cfg, "refactor", pipeline="fast")
        with self.assertRaisesRegex(Blocked, "Project policy requires a plan.*--pipeline standard"):
            resolve(cfg, "feature", pipeline="fast")
        self.assertEqual(self.choice(cfg, "feature"), ("standard", "red", ("scope", "plan", "final"), True))

    def test_approvals_are_ordered_and_a_manual_plan_is_the_owners(self):
        self.assertEqual(resolve(settings(), "feature", ask_at=("final", "scope")).approvals, ("scope", "final"))
        self.assertEqual(resolve(settings(ask_at=["scope"], profile="standard"), "feature").approvals,
                         ("scope", "final"))
        manual = settings(profile="flow", approvals="manual")
        self.assertEqual(resolve(manual, "feature").approvals, ("scope", "final"))
        self.assertEqual(resolve(manual, "feature", risk="normal").approvals, ("scope", "plan", "final"))
        self.assertTrue(resolve(settings(ask_at=["plan"]), "feature").planned)
        with self.assertRaisesRegex(Blocked, "ask_at.*plan"):
            resolve(settings(ask_at=["plan"]), "feature", pipeline="fast")

    def test_changed_tests_exclude_preserve_and_deletion_requires_it(self):
        cfg = settings(profile="standard", verification="preserve")
        self.assertEqual(resolve(cfg, "refactor").verification, "preserve")
        self.assertEqual(resolve(cfg, "refactor", test_updates=True).verification, "red")
        for each in (settings(), cfg):
            with self.assertRaisesRegex(VerificationConflict, "separate"):
                resolve(each, "refactor", deletes=True, test_updates=True)
        with self.assertRaises(VerificationConflict):
            resolve(settings(), "feature", deletes=True)
        with self.assertRaisesRegex(VerificationConflict, "reports"):
            resolve(settings(reports=False), "refactor", deletes=True)

    def test_impossible_setups_and_unknown_values_stop(self):
        with self.assertRaisesRegex(Blocked, r"No pipeline.*plan stage.*\[pipelines\]"):
            resolve(settings("fast", {"fast": FAST}), "feature", risk="normal")
        for kwargs, said in (({"pipeline": "fats"}, "fats.*standard, fast"), ({"pipeline": ""}, "Unknown pipeline"),
                             ({"risk": "huge"}, "risk"), ({"ask_at": ("deploy",)}, "scope, plan, final")):
            with self.subTest(kwargs=kwargs), self.assertRaisesRegex(Blocked, said):
                resolve(settings(), "feature", **kwargs)
        with self.assertRaisesRegex(Blocked, "kind"):
            resolve(settings(), "refactoring")

    def test_the_result_is_frozen_and_the_settings_are_untouched(self):
        cfg = settings(profile="strict")
        before = repr(cfg)
        found = resolve(cfg, "feature")
        with self.assertRaises(FrozenInstanceError):
            found.pipeline = "fast"
        self.assertEqual(repr(cfg), before)

    def test_agrees_with_the_refinement_rules_for_every_combination(self):
        policies = ({}, *({"profile": p, "verification": v} for p, v in
                          product(("flow", "standard", "strict"), ("green", "preserve", "red"))))
        compared = 0
        for policy, kind, risk, default, deletes, updates in product(
                policies, sorted(intake.KINDS), intake.RISKS, ("fast", "standard"), (False, True), (False, True)):
            cfg = settings(default, **policy)
            detail = {"pipeline": default, "risk": risk, "test_updates": [{}] if updates else [],
                      "delete_files": ["src/a.py"] if deletes else []}
            try:
                found = resolve(cfg, kind, risk=risk, deletes=deletes, test_updates=updates)
            except VerificationConflict:
                continue
            compared += 1
            with self.subTest(policy=policy, detail=detail, kind=kind):
                self.assertEqual(found.pipeline, intake.planned_instead(cfg, {"kind": kind}, detail) or default)
                # Final policy check still accepts the minimum this returns.
                approval_points.check(cfg, cfg["pipelines"][found.pipeline], {
                    "verification": found.verification, "implementation_files": ["CHANGELOG.md"]})
        self.assertGreater(compared, 500)

    def test_vocabulary_and_imports_stay_in_the_policy_layer(self):
        self.assertEqual(set(workflow_choice.KINDS), intake.KINDS)
        self.assertEqual(workflow_choice.RISKS, intake.RISKS)
        tree = ast.parse(Path(workflow_choice.__file__).read_text())
        found = {(node.level, node.module) for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
        self.assertEqual(found, {(0, "dataclasses"), (1, None), (2, "kernel.errors"), (1, "verification_choice")})
        self.assertFalse([node for node in ast.walk(tree) if isinstance(node, ast.Import)])


if __name__ == "__main__":
    unittest.main()
