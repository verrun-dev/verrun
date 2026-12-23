"""Only the presentation of suggestions changes. The evidence stays in the original answer order."""
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import test_suggest as fixtures
from verrun import main, progress, suggest
from verrun.core import identity, load_config


class SuggestMenuTest(fixtures.Suggest):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(os.environ, {key: "" for key in progress.CI_VARIABLES}))

    def test_visible_second_choice_registers_the_fourth_answer_even_with_identical_titles(self):
        first = fixtures.suggestion(analysis=None)
        other = fixtures.suggestion(title=first["title"], request="Check another module",
                                    files=["src/tax.py"], analysis=None)
        last = fixtures.suggestion(title="Document the numeric range", kind="docs",
                                   request="Document the numeric range", analysis=None)
        provider = fixtures.Provider(self.answered(first, first, first, other, last))
        provider.subscription = provider.claude = True
        with patch.object(main, "at_terminal", return_value=True), patch("builtins.input", side_effect=["2", "y"]), \
                patch.object(main, "start", return_value=0) as start:
            code, output = self.suggest(provider)
        self.assertEqual(code, 0, output)
        self.assertIn("3. Document the numeric range", output)
        self.assertIn("2 repeated suggestions", output)
        self.assertNotIn("more held", output)
        start.assert_called_once()
        self.assertIn(other["request"], (self.root / ".verrun/local/tasks/F001/SPEC.md").read_text())
        self.assertIn("Selected task 2", output)
        self.assertEqual(len(provider.calls), 1)
        self.assertEqual(self.record()["verified_suggestions"], [0, 1, 2, 3])
        saved = json.loads(self.records()[0].with_name("answer.json").read_text())
        self.assertEqual(saved["suggestions"], [first, first, first, other, last])

    def test_limit_five_allows_the_last_choice_and_never_reads_a_sixth(self):
        items = [fixtures.suggestion(title=f"Task {i}", request=f"Request {i}") for i in range(1, 7)]
        provider = fixtures.Provider(self.answered(*items))
        provider.subscription = provider.claude = True
        with patch.object(main, "at_terminal", return_value=True), patch("builtins.input", side_effect=["6", "5", ""]), \
                patch.object(main, "model_confirm", return_value=False):
            code, output = self.suggest(provider, "--limit", "5")
        self.assertEqual(code, 0, output)
        self.assertIn("5. Task 5", output)
        self.assertNotIn("6. Task 6", output)
        self.assertIn("Request 5", (self.root / ".verrun/local/tasks/F001/SPEC.md").read_text())
        self.assertEqual(len(provider.calls), 1)

    def test_json_keeps_all_verified_rows_unless_given_an_explicit_limit(self):
        a = fixtures.suggestion()
        b = fixtures.suggestion(verification="Use a different check.")
        c = fixtures.suggestion(request="An unrelated change")
        for args, expected in [((), [a, a, b, c]), (("--limit", "2"), [a, b])]:
            with self.subTest(args=args):
                code, output = self.suggest(self.answered(a, a, b, c), "--json", *args)
                self.assertEqual(code, 0, output)
                self.assertEqual([x["verification"] for x in json.loads(output)["suggestions"]],
                                 [x["verification"] for x in expected])
                self.assertEqual(len(self.provider.calls), 1)

    def test_invalid_limit_never_calls_a_model(self):
        for value in ("0", "6", "many"):
            with self.subTest(value=value), self.assertRaises(SystemExit):
                self.suggest(self.answered(fixtures.suggestion()), "--limit", value)
            self.assertFalse(self.provider.calls)

    def test_grouping_preserves_conflicting_analyses_and_their_raw_indices(self):
        analysis = {"risk": "low", "pipeline": "fast", "red_suite": "test_calc"}
        a = fixtures.suggestion(analysis=analysis)
        b = fixtures.suggestion(analysis={**analysis, "pipeline": "standard"})
        code, output = self.suggest(self.answered(a, b))
        self.assertEqual(code, 0, output)
        self.assertIn("1 repeated suggestion", output)
        self.assertEqual(self.record()["verified_suggestions"], [0, 1])
        cfg = load_config(self.root / ".verrun/verrun.toml")
        seen = {}
        self.assertIsNone(suggest.matching_suggestion(self.root, cfg, self.root / ".verrun/local",
                                                     identity(self.root, cfg), a["kind"], a["request"], seen))
        self.assertEqual(seen["reason"], "conflict")
        self.assertEqual(len(self.provider.calls), 1)
