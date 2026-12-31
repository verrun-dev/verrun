"""Owner review of a Maven proposal that adds frontend inputs and test evidence."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import initialize, review_checks
from verrun.core import ENGINE


RUNTIME = 'runtime_programs = ["node", "npm"]'
SOURCES = 'production_sources = ["frontend/src/Foo.tsx"]'
REPORT = "frontend/target/vitest-reports/TEST-frontend.xml"


class FrontendReviewTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        (self.root / "pom.xml").write_text(
            "<project><modules><module>backend</module><module>frontend</module></modules></project>")
        for module in ("backend", "frontend"):
            (self.root / module).mkdir()
            (self.root / module / "pom.xml").write_text(
                f"<project><groupId>demo</groupId><artifactId>{module}</artifactId></project>")
        tests = self.root / "backend/src/test/java"
        tests.mkdir(parents=True)
        (tests / "DemoTest.java").touch()
        subprocess.run(["git", "add", "-A"], cwd=self.root, check=True)
        self.proposal = review_checks.today_of(self.root)
        self.legacy = self.proposal["text"]
        self.upgrade = (self.legacy
                        .replace("[quality]\n", f"[quality]\n{RUNTIME}\n")
                        .replace("[classification]\n", f"[classification]\n{SOURCES}\n")
                        .replace('TEST-*.xml" }', f'TEST-*.xml", "frontend-vitest" = "{REPORT}" }}')
                        .replace("unit_reports = []", f'unit_reports = ["{REPORT}"]'))
        self.path = self.root / initialize.SHARED
        self.path.parent.mkdir()
        (self.root / "frontend/src").mkdir()
        (self.root / "frontend/src/Foo.tsx").touch()

    def review(self, proposal, ask=None, as_json=False):
        lines = []
        with patch.object(review_checks, "today_of", return_value=dict(self.proposal, text=proposal)):
            code = review_checks.run(self.root, ENGINE, ask=ask, as_json=as_json, out=lines.append)
        self.assertEqual(code, 0, lines)
        return "\n".join(lines)

    def test_only_owner_confirmation_adds_both_settings_with_reports_and_layout(self):
        def annotated(text):
            return (text.replace("[quality]", "[quality]  # build")
                    .replace("source_extensions =", "# keep this\nsource_extensions =")
                    .replace("\n", "\r\n").encode())

        original = annotated(self.legacy)
        self.path.write_bytes(original)
        preview = json.loads(self.review(self.upgrade, ask=self.fail, as_json=True))
        self.assertEqual({(item["table"], item["key"]) for item in preview["differences"] if item["writable"]},
                         {("quality", "runtime_programs"), ("classification", "production_sources"),
                          ("quality.checks[MAVEN]", "reports"), ("quality", "module_layout")})
        self.assertEqual(self.path.read_bytes(), original)
        for ask in (None, lambda _: "n", lambda _: ""):
            output = self.review(self.upgrade, ask=ask)
            self.assertIn("+ " + RUNTIME, output)
            self.assertIn("+ " + SOURCES, output)
            self.assertEqual(self.path.read_bytes(), original)
        asked = []
        self.review(self.upgrade, ask=lambda prompt: asked.append(prompt) or "y")
        self.assertEqual(len(asked), 1)
        self.assertEqual(self.path.read_bytes(), annotated(self.upgrade))
        self.assertEqual(json.loads(self.review(self.upgrade, as_json=True))["differences"], [])

    def test_other_missing_settings_and_different_runtime_programs_stay_manual(self):
        self.path.write_text(self.legacy)
        proposal = (self.legacy.replace("[quality]\n", '[quality]\nruntime_programs = ["node", "npm", "other"]\n')
                    .replace("[classification]\n", '[classification]\ntest_patterns = ["*.test.ts"]\n'))
        output = self.review(proposal, ask=self.fail)
        self.assertIn("Change by hand", output)
        self.assertEqual(self.path.read_text(), self.legacy)

    def test_owner_comments_on_module_layout_prevent_a_partial_grant(self):
        original = self.legacy.replace("unit_reports = []", "unit_reports = []  # managed by hand")
        self.path.write_text(original)
        self.assertIn("Change by hand", self.review(self.upgrade, ask=self.fail))
        self.assertEqual(self.path.read_text(), original)

    def test_accepted_test_directory_cannot_be_reclassified_by_adding_a_source(self):
        original = self.legacy.replace('test_directories = [', 'test_directories = ["frontend/src", ')
        self.path.write_text(original)
        self.assertIn("reclassify", self.review(self.upgrade, ask=self.fail))
        self.assertEqual(self.path.read_text(), original)

    def test_missing_or_redirected_vitest_group_requires_manual_review(self):
        self.path.write_text(self.upgrade)
        for proposal in (self.legacy, self.upgrade.replace(REPORT, REPORT.replace("frontend.xml", "other.xml")),
                         self.upgrade.replace("frontend-vitest", "frontend-other")):
            with self.subTest(reports=tomllib.loads(proposal)["quality"]["checks"][0]["reports"]):
                result = json.loads(self.review(proposal, ask=self.fail, as_json=True))
                self.assertIsNone(result["proposal"])
                self.assertIn("frontend report group", result["reason"])
                self.assertIn("by hand", self.review(proposal, ask=self.fail))
                self.assertEqual(self.path.read_text(), self.upgrade)


if __name__ == "__main__":
    unittest.main()
