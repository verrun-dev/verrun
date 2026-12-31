"""An explicit request for PRESERVE must survive decomposition and respect team policy."""
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.core import Blocked, load_config
from verrun.feature_plan import scope_matches
from verrun.features import composer, confirmation, funnel
from verrun.workflow_steps.refinement import check_pin
from verrun.features.feature_routing import requests_preserve
from verrun.policy.verification_choice import VerificationConflict


BRIEF = """# Hent saksoversikten uten å laste hele journalen

Refaktorer på tvers av flere moduler med PRESERVE. Behold eksisterende tester.

## Milepæl 1 – lesemodell
## Milepæl 2 – API
Bygger på milepæl 1.
"""


def part(number):
    test = f"tests/test_list{number}.py"
    return {"title": f"Extract reader {number}", "requirements": ["R1"], "depends_on": [1] if number == 2 else [],
            "implementation_files": [f"src/list{number}.py"], "test_files": [test], "deletes": [],
            "risk": "normal", "problem": "Loads everything", "current": "Slow", "desired": "Same public list",
            "constraints": "Unchanged API", "out_of_scope": "Client",
            "criteria": [{"result": "Same list order", "evidence": test}]}


class ComposedPreserveTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(__file__).parent / "fixtures/python-project"
        self.cfg = load_config(self.root / ".verrun/verrun.toml", include_local=False)
        self.answer = {"requirements": [{"id": "R1", "text": "Keep behavior"}], "assumptions": [],
                       "scaffold": None, "parts": [part(1), part(2)]}
        self.ask = Mock(return_value=self.answer)
        self.enterContext(patch.object(composer.commit, "text", return_value="base"))
        self.enterContext(patch.object(composer.commit, "tree", return_value={}))
        self.enterContext(patch.object(composer, "_prompt", return_value="Propose a plan"))

    def compose(self, request=BRIEF, kind="refactor"):
        return composer.compose(self.root, self.cfg, request, kind=kind, ask=self.ask)

    def test_requested_proof_is_pinned_for_both_parts_without_deletions(self):
        self.cfg["strictness"] = {"profile": "flow"}
        result = self.compose()
        self.assertEqual(result.kind, "plan")
        self.assertEqual(list(result.details), ["F001", "F002"])
        for item in result.document["parts"]:
            key = item["id"]
            self.assertEqual(result.details[key]["verification"], "preserve")
            self.assertIn("Verification: preserve.", result.specs[key])
            self.assertEqual(item["description"], result.specs[key])
        self.ask.assert_called_once()

    def test_explicit_english_instruction_survives_a_small_proposal(self):
        self.answer["parts"] = [part(1)]
        result = self.compose("Refactor with PRESERVE verification.")
        self.assertEqual((result.kind, result.details["F001"]["verification"]), ("plan", "preserve"))

    def test_conflicts_precede_even_the_first_planning_call(self):
        self.cfg["strictness"] = {"profile": "strict"}
        with self.assertRaisesRegex(VerificationConflict, "RED"):
            self.compose()
        self.cfg["strictness"] = {"profile": "flow"}
        self.cfg["quality"]["checks"] = [{"name": "LINT"}]
        with self.assertRaisesRegex(VerificationConflict, "reports"):
            self.compose()
        self.ask.assert_not_called()

    def test_promise_reaches_plan_confirmation_resume_and_fallback_refinement(self):
        self.assertIn("preserve verification", funnel._proof(self.cfg, "refactor", BRIEF))
        result = self.compose()
        specs = funnel._specifications(self.cfg, result)
        parts = [{**p, "specification": specs[p["id"]]} for p in result.document["parts"]]
        self.cfg["tasks"] = {p["id"]: {"kind": "refactor"} for p in parts}
        for kind in ("refactor", None):
            self.assertIn("PRESERVE for every part", " ".join(confirmation._requirements(self.cfg, kind, parts)))
        for item in parts:
            detail = item["specification"]["refinement"]
            check_pin(item, detail)
            changed = {**detail, "verification": "green"}
            with self.assertRaisesRegex(Blocked, "requires PRESERVE"):
                check_pin(item, changed)
            self.assertFalse(scope_matches(item, changed))

    def test_no_reports_no_planning_call(self):
        self.cfg["quality"]["checks"] = [{"name": "LINT"}]
        with self.assertRaisesRegex(VerificationConflict, "No model call was started"):
            funnel._proof(self.cfg, "refactor", BRIEF)

    def test_only_explicit_refactoring_instructions_select_preserve(self):
        for request in (BRIEF, "Use PRESERVE for all parts.", "Verification: preserve", "Bruk **PRESERVE**."):
            with self.subTest(request=request):
                self.assertTrue(requests_preserve("refactor", request))
                self.assertFalse(requests_preserve("feature", request))
        for request in ("Do not use PRESERVE.", "Don't use PRESERVE.", "Bruk aldri PRESERVE.",
                        "Refaktorer uten PRESERVE.", "Ikke refaktorer med PRESERVE.",
                        "Refactor with PRESERVE disabled.", "Use PRESERVE?", "Preserve output.",
                        "```text\nUse PRESERVE.\n```", "Eksempel:\n\n    Bruk PRESERVE.\n", "`Use PRESERVE.`"):
            with self.subTest(request=request):
                self.assertFalse(requests_preserve("refactor", request))

    def test_no_default_change_for_features_or_ordinary_refactorings(self):
        for kind, request in (("refactor", "Extract the query."), ("feature", BRIEF)):
            result = self.compose(request, kind)
            self.assertEqual(result.kind, "single")
            self.assertEqual({row["verification"] for row in result.details.values()}, {"green"})
