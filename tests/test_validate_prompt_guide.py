"""Synthetic, offline checks for the bounded guide validator; no ignored local guide is needed."""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import validate_prompt_guide as validator


SOURCE = '''MAX_EDIT_HUNKS = 24
MAX_EDIT_CHARS = 16_000
MAX_NEW_FILE_CHARS = 32_768
MAX_TEST_UPDATES, MAX_TEST_UPDATE_LINES, MAX_TEST_UPDATE_CHARS = 5, 40, 2_000
MAX_PLAN_FILES = 32
PHASES = ("before_red", "before_green")
VERIFICATIONS = ("red", "green", "preserve")
def validate_refinement(detail):
    for key in ("paths", "test_files", "implementation_files", "findings"):
        values = detail[key]
        require(len(values) <= 16, "limit")
'''
CLAIMS = '''At the exported snapshot, constraints include:
- Up to 16 entries in each refinement list.
- Up to 32 declared plan files.
- Up to 24 edit hunks per writer response.
- A 16,000-character combined `before`/`after` limit for ordinary existing-file hunks.
- A 32,768-character new-file limit.
- Up to five approved existing-test updates, each old/new text bounded by 40 lines and 2,000 characters.
### RED: existing declaration
### GREEN: new declaration
### Preserve: unchanged behavior
- **`before_red`:** assertion proof.
- **`before_green`:** other changes.
'''


def guide_text():
    sections = "\n".join(f"## {number}. " + ("Testing strategies" if number == 11 else f"Section {number}")
                         for number in range(1, 16))
    return ("# Prompt Engineering Guide for Reliable Coding Workflows\n\n"
            "[Source](../../evidence.md)\n\n" + CLAIMS + "\n" + sections + "\n")


class GuideValidatorTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.source = self.root / validator.INTAKE
        self.source.parent.mkdir(parents=True)
        self.source.write_text(SOURCE, encoding="utf-8")
        self.guide = self.root / validator.DEFAULT_GUIDE
        self.guide.parent.mkdir(parents=True)
        self.guide.write_text(guide_text(), encoding="utf-8")
        (self.root / "evidence.md").write_text("Synthetic evidence.\n", encoding="utf-8")
        self.prompts = self.source.parent / "prompts"
        (self.prompts / "init").mkdir(parents=True)
        (self.prompts / "rules.txt").write_text("Task ${task}; cost $$0.\n", encoding="utf-8")
        (self.prompts / "init/documents.txt").write_text("$documents\n", encoding="utf-8")

    def checks(self):
        return {check.name: check for check in validator.validate(self.root, self.guide)}

    def cli(self, *arguments):
        output = StringIO()
        with redirect_stdout(output):
            code = validator.main(["--root", str(self.root), *arguments])
        return code, output.getvalue()

    def change_source(self, before, after):
        self.source.write_text(self.source.read_text().replace(before, after), encoding="utf-8")

    def change_guide(self, before, after):
        self.guide.write_text(self.guide.read_text().replace(before, after), encoding="utf-8")

    def test_matching_facts_pass_but_semantic_claims_stay_manual(self):
        code, output = self.cli("--json")
        result = json.loads(output)
        self.assertEqual(code, 0)
        self.assertTrue(result["automated_checks_passed"])
        self.assertEqual(result["counts"]["MANUAL"], 5)
        self.assertEqual(result["counts"]["UNVERIFIED"], 0)
        self.assertIn("Historical limits", result["scope"])
        self.assertEqual(self.checks()["limit.refinement_entries"].source, "src/verrun/intake.py:11")
        self.assertIn("guide_line", result["checks"][1])
        self.assertTrue(all(check["source"] for check in result["checks"] if check["name"].startswith("limit.")))

    def test_all_documented_limits_are_compared_to_source_not_hardcoded_expected_values(self):
        for before, after, name in (
            ("<= 16", "<= 17", "refinement_entries"),
            ("MAX_PLAN_FILES = 32", "MAX_PLAN_FILES = 33", "plan_files"),
            ("MAX_EDIT_HUNKS = 24", "MAX_EDIT_HUNKS = 25", "edit_hunks"),
            ("16_000", "16_001", "edit_chars"),
            ("32_768", "32_769", "new_file_chars"),
            ("= 5, 40, 2_000", "= 6, 40, 2_000", "test_updates"),
            ("= 5, 40, 2_000", "= 5, 41, 2_000", "test_update_lines"),
            ("= 5, 40, 2_000", "= 5, 40, 2_001", "test_update_chars"),
        ):
            with self.subTest(name=name):
                self.source.write_text(SOURCE.replace(before, after), encoding="utf-8")
                self.assertEqual(self.checks()[f"limit.{name}"].status, "DRIFT")
                self.assertEqual(self.cli("--json")[0], 1)
        self.source.write_text(SOURCE, encoding="utf-8")

    def test_documented_value_changes_are_detected(self):
        self.change_guide("Up to 24 edit hunks", "Up to 23 edit hunks")
        check = self.checks()["limit.edit_hunks"]
        self.assertEqual(check.status, "DRIFT")
        self.assertIn("23", check.message)
        self.assertIsNotNone(check.guide_line)

    def test_changed_or_duplicate_claim_wording_is_unverified_not_a_silent_pass(self):
        self.change_guide("Up to 24 edit hunks", "At most 24 edit hunks")
        self.assertEqual(self.checks()["limit.edit_hunks"].status, "UNVERIFIED")
        self.change_guide("At most 24 edit hunks", "Up to 24 edit hunks")
        with self.guide.open("a") as stream:
            stream.write("\nUp to 24 edit hunks per writer response.\n")
        self.assertEqual(self.checks()["limit.edit_hunks"].status, "UNVERIFIED")

    def test_unknown_or_ambiguous_source_shapes_are_unverified(self):
        for source in (SOURCE.replace("MAX_PLAN_FILES = 32", "MAX_PLAN_FILES = compute()"),
                       SOURCE + "\nMAX_PLAN_FILES = 32\n",
                       SOURCE.replace("<= 16", "< 17"),
                       SOURCE.replace("<= 16", "<= True")):
            with self.subTest(source=source):
                self.source.write_text(source, encoding="utf-8")
                checks = self.checks()
                self.assertTrue(any(check.status == "UNVERIFIED" for check in checks.values()))
                self.assertEqual(self.cli("--json")[0], 1)

    def test_named_refinement_bound_and_annotated_constants_are_supported(self):
        self.source.write_text("SCOPE_LIMIT = 16\n" + SOURCE.replace("<= 16", "<= SCOPE_LIMIT")
                               .replace("MAX_PLAN_FILES = 32", "MAX_PLAN_FILES: int = 32"), encoding="utf-8")
        self.assertEqual(self.cli("--json")[0], 0)

    def test_source_is_parsed_never_executed(self):
        marker = self.root / "must-not-exist"
        with self.source.open("a") as stream:
            stream.write(f"\nfrom pathlib import Path\nPath({str(marker)!r}).write_text('executed')\n")
        self.assertEqual(self.cli("--json")[0], 0)
        self.assertFalse(marker.exists())

    def test_new_route_or_phase_is_reported_as_drift(self):
        self.change_source('("red", "green", "preserve")', '("red", "green", "preserve", "other")')
        self.change_source('("before_red", "before_green")', '("before_green",)')
        checks = self.checks()
        self.assertEqual(checks["routes"].status, "DRIFT")
        self.assertEqual(checks["test_update_phases"].status, "DRIFT")

    def test_route_order_in_source_is_not_mistaken_for_precedence(self):
        self.change_source('("red", "green", "preserve")', '("preserve", "green", "red")')
        self.assertEqual(self.checks()["routes"].status, "PASS")
        self.assertEqual(self.checks()["review.routing"].status, "MANUAL")

    def test_invalid_or_missing_source_returns_json_without_traceback(self):
        for content in ("def broken(", None, b"\xff"):
            with self.subTest(content=content):
                if content is None:
                    self.source.unlink()
                elif isinstance(content, bytes):
                    self.source.write_bytes(content)
                else:
                    self.source.write_text(content, encoding="utf-8")
                code, output = self.cli("--json")
                self.assertEqual(code, 1)
                self.assertEqual(next(item for item in json.loads(output)["checks"]
                                      if item["name"] == "source.intake")["status"], "UNVERIFIED")

    def test_missing_and_invalid_utf8_guide_fail_cleanly(self):
        self.guide.unlink()
        self.assertEqual(self.cli("--json")[0], 1)
        self.guide.write_bytes(b"\xff")
        code, output = self.cli("--json")
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(output)["checks"][0]["name"], "guide")

    def test_relative_override_is_root_relative_and_absolute_override_works(self):
        copy = self.root / "alternate.md"
        copy.write_text(guide_text().replace("../../evidence.md", "evidence.md"), encoding="utf-8")
        for path in ("alternate.md", str(copy)):
            with self.subTest(path=path):
                code, output = self.cli("--guide", path, "--json")
                self.assertEqual(code, 0)
                self.assertEqual(json.loads(output)["guide"], str(copy))

    def test_links_are_checked_relative_to_guide_not_working_directory(self):
        self.assertEqual(self.checks()["link.1"].status, "PASS")
        (self.root / "evidence.md").unlink()
        self.assertEqual(self.checks()["link.1"].status, "ERROR")
        self.assertEqual(self.cli("--json")[0], 1)

    def test_remote_and_fragment_links_are_manual_and_not_fetched(self):
        self.change_guide("../../evidence.md", "https://example.invalid/source")
        self.assertEqual(self.checks()["link.1"].status, "MANUAL")
        self.change_guide("https://example.invalid/source", "#evidence")
        self.assertEqual(self.checks()["link.1"].status, "MANUAL")

    def test_rebound_constants_are_unverified_instead_of_reporting_a_false_match(self):
        for mutation in ("MAX_EDIT_HUNKS += 1", "if True:\n    MAX_EDIT_HUNKS = 25",
                         "del MAX_EDIT_HUNKS", "import other as MAX_EDIT_HUNKS",
                         "def MAX_EDIT_HUNKS():\n    pass"):
            with self.subTest(mutation=mutation):
                self.source.write_text(SOURCE + "\n" + mutation + "\n", encoding="utf-8")
                self.assertEqual(self.checks()["limit.edit_hunks"].status, "UNVERIFIED")

    def test_unenforced_or_optional_comparisons_do_not_prove_the_scope_bound(self):
        for guard in ('len(values) <= 16', 'require(True or len(values) <= 16, "limit")',
                      'print(len(values) <= 16)', 'require(not (len(values) <= 16), "limit")'):
            with self.subTest(guard=guard):
                self.source.write_text(SOURCE.replace('require(len(values) <= 16, "limit")', guard),
                                       encoding="utf-8")
                self.assertEqual(self.checks()["limit.refinement_entries"].status, "UNVERIFIED")
        self.source.write_text(SOURCE.replace("values = detail[key]", "values = unrelated[key]"), encoding="utf-8")
        self.assertEqual(self.checks()["limit.refinement_entries"].status, "UNVERIFIED")

    def test_links_with_encoded_paths_and_fragments_check_only_file_target(self):
        (self.root / "evidence file.md").write_text("Evidence.\n", encoding="utf-8")
        self.change_guide("../../evidence.md", "../../evidence%20file.md#section")
        self.assertEqual(self.checks()["link.1"].status, "PASS")

    def test_inline_link_titles_are_supported_and_unknown_syntax_is_unverified(self):
        self.change_guide("../../evidence.md)", '../../evidence.md "Evidence")')
        self.assertEqual(self.checks()["link.1"].status, "PASS")
        self.change_guide('../../evidence.md "Evidence"', "../../evidence.md unsupported title")
        self.assertEqual(self.checks()["link.1"].status, "UNVERIFIED")

    def test_symlink_loops_fail_cleanly_for_links_templates_and_guide(self):
        loop = self.root / "loop"
        loop.symlink_to(loop)
        self.change_guide("../../evidence.md", "../../loop")
        self.assertEqual(self.checks()["link.1"].status, "ERROR")
        (self.prompts / "loop.txt").symlink_to(loop)
        self.assertEqual(self.checks()["template.loop.txt"].status, "ERROR")
        code, output = self.cli("--guide", str(loop), "--json")
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(output)["automated_checks_passed"])

    def test_external_and_symlink_link_targets_are_not_accepted(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        outside = Path(folder.name) / "outside.md"
        outside.write_text("Outside.\n", encoding="utf-8")
        (self.root / "evidence.md").unlink()
        (self.root / "evidence.md").symlink_to(outside)
        self.assertEqual(self.checks()["link.1"].status, "ERROR")

    def test_missing_links_are_unverified(self):
        self.change_guide("[Source](../../evidence.md)", "Source omitted.")
        self.assertEqual(self.checks()["links"].status, "UNVERIFIED")

    def test_nested_templates_are_validated_without_executing_or_substituting_them(self):
        checks = self.checks()
        self.assertEqual(checks["template.init/documents.txt"].status, "PASS")
        (self.prompts / "init/documents.txt").write_text("${broken\n", encoding="utf-8")
        self.assertEqual(self.checks()["template.init/documents.txt"].status, "ERROR")
        self.assertEqual(self.cli("--json")[0], 1)

    def test_empty_prompt_directory_and_invalid_utf8_are_reported(self):
        (self.prompts / "rules.txt").write_bytes(b"\xff")
        self.assertEqual(self.checks()["template.rules.txt"].status, "ERROR")
        (self.prompts / "rules.txt").unlink()
        (self.prompts / "init/documents.txt").unlink()
        self.assertEqual(self.checks()["templates"].status, "UNVERIFIED")

    def test_external_template_symlink_is_not_read(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        outside = Path(folder.name) / "outside.txt"
        outside.write_text("Outside.\n", encoding="utf-8")
        (self.prompts / "external.txt").symlink_to(outside)
        self.assertEqual(self.checks()["template.external.txt"].status, "ERROR")

    def test_examples_do_not_supply_headings_claims_links_or_modes(self):
        with self.guide.open("a") as stream:
            stream.write("\n~~~~text\nUp to 24 edit hunks per writer response.\n"
                         "### RED: example\n[Not evidence](missing.md)\n## 16. Example\n~~~~\n")
        self.assertEqual(self.cli("--json")[0], 0)
        self.change_guide("## 11. Testing strategies", "## 11. Other")
        self.assertEqual(self.checks()["guide.structure"].status, "ERROR")

    def test_missing_route_heading_is_not_replaced_by_fenced_example(self):
        self.change_guide("### GREEN: new declaration", "```text\n### GREEN: example\n```")
        self.assertEqual(self.checks()["routes"].status, "DRIFT")

    def test_text_output_names_manual_work_and_does_not_modify_inputs(self):
        before = {path.relative_to(self.root): path.read_bytes()
                  for path in self.root.rglob("*") if path.is_file()}
        code, output = self.cli()
        after = {path.relative_to(self.root): path.read_bytes()
                 for path in self.root.rglob("*") if path.is_file()}
        self.assertEqual(code, 0)
        self.assertIn("manual review remains", output)
        self.assertIn("MANUAL: review.roles", output)
        self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main()
