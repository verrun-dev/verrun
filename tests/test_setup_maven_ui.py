"""Interactive setup shows the configured frontend checks without starting a build."""
from io import StringIO
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import onboarding
from verrun.core import load_config
from verrun.providers import SIGNED_IN


PROJECT = """schema_version = 2
project = "shop"
[quality]
diff = ["git", "diff", "--check"]
runtime_programs = ["node", "npm"]
build_directories = ["target"]
[quality.red]
argv = ["mvn", "test", "-Dtest={class}"]
reports = "target/surefire-reports/TEST-*.xml"
selector_kind = "jvm_class"
[[quality.checks]]
name = "MAVEN"
argv = ["mvn", "-B", "clean", "verify"]
uses = ["maven"]
reports.api = "api/target/surefire-reports/TEST-*.xml"
reports.portal-vitest = "portal/target/vitest-reports/TEST-frontend.xml"
[workspace]
files = ["pom.xml"]
prefixes = ["api/", "portal/"]
[classification]
source_extensions = [".java", ".tsx"]
production_directories = ["api/src/main", "portal/src"]
test_directories = ["api/src/test"]
documentation_extensions = [".md"]
documentation_files = ["README.md"]
documentation_directories = []
"""


class SetupFrontendTest(unittest.TestCase):
    def setup_output(self, project=PROJECT, missing=()):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            shared = root / ".verrun/verrun.toml"
            shared.parent.mkdir()
            shared.write_text(project)
            (root / onboarding.LOCAL_FILE).write_text(
                '[verrun]\nsubscription_confirmed = true\nclaude_authorized = true\n'
                '[display]\ndiff_viewer = "terminal"\n')
            questions, lines = [], []

            def keep(question):
                questions.append(" ".join(question.split()))
                return "keep"

            with patch.object(sys, "stdout", StringIO()), \
                    patch.object(onboarding, "capabilities", return_value=("/bin/fake", "1.0.0")), \
                    patch.object(onboarding, "sign_in_status", return_value=(SIGNED_IN, "synthetic")):
                code = onboarding.setup(root, load_config(shared), ask=keep, out=lines.append, run=self.fail,
                                        which=lambda name: None if name in missing else "/bin/" + name)
            self.assertEqual(len(questions), 1, questions)
            self.assertIn("Keep or take back a permission?", questions[0])
            return code, " ".join(" ".join(lines).split())

    def test_multiple_frontends_are_reported_separately_from_jvm_tests(self):
        report = 'reports.web-shop-vitest = "web/shop/target/vitest-reports/TEST-frontend.xml"'
        project = PROJECT.replace("[workspace]", report + "\n[workspace]")
        code, text = self.setup_output(project)
        self.assertEqual(code, 0, text)
        self.assertIn("Frontend", text)
        self.assertIn("Node.js ✓ available", text)
        self.assertIn("npm ✓ available", text)
        self.assertIn("Maven verify runs Vitest in portal, web/shop. JVM tests are reported separately.", text)
        self.assertNotIn("Install Node.js", text)

    def test_missing_tools_are_named_once_with_a_remedy(self):
        for missing in ({"node"}, {"npm"}, {"node", "npm"}):
            with self.subTest(missing=missing):
                code, text = self.setup_output(missing=missing)
                self.assertEqual(code, 1, text)
                for tool, label in (("node", "Node.js"), ("npm", "npm")):
                    state = "✗ MISSING" if tool in missing else "✓ available"
                    self.assertIn(f"{label} {state}", text)
                self.assertEqual(text.count("✗ MISSING"), len(missing))
                self.assertIn("Install Node.js with npm or add both programs to PATH", text)

    def test_build_only_does_not_claim_test_coverage(self):
        no_frontend_reports = "\n".join(line for line in PROJECT.splitlines() if not line.startswith("reports.portal"))
        for project in (no_frontend_reports, PROJECT.replace("portal-vitest", "other"),
                        PROJECT.replace("TEST-frontend.xml", "other.xml")):
            code, text = self.setup_output(project)
            self.assertEqual(code, 0, text)
            self.assertIn("Maven builds the frontend. No separate frontend test report is configured.", text)
            self.assertNotIn("Vitest", text)

    def test_other_projects_keep_their_usual_environment_display(self):
        for project in (PROJECT.replace('["node", "npm"]', '["node"]'),
                        PROJECT.replace('"mvn"', '"other"').replace('uses = ["maven"]', "")):
            code, text = self.setup_output(project, missing={"node"})
            self.assertEqual(code, 1, text)
            self.assertIn("node ✗ MISSING", text)
            self.assertNotIn("Frontend", text)
            self.assertNotIn("Install Node.js", text)


if __name__ == "__main__":
    unittest.main()
