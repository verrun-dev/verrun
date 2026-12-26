"""Local Git histories, synthetic packages and temporary links for the maintainer's release gate."""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(1, str(ROOT / "packaging"))

import verrun_port as port


class PortGateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        self.old = self.tmp / "old"
        self.old.write_text("previous executable")
        self.link = self.tmp / "verrun"
        self.link.symlink_to(self.old)
        self.venv = self.tmp / "new venv"
        self.env = port.neutral_env(self.tmp / "home")

    def gate(self, *args):
        out = StringIO()
        with redirect_stdout(out):
            rc = port.main(["--repo", str(self.repo), "--base", "HEAD", "--installed", str(self.link),
                            "--venv-dir", str(self.venv), *args])
        report = json.loads(out.getvalue())
        self.assertEqual(rc, 0 if report["ok"] else 1)
        return report

    def commit(self):
        package = self.repo / "src/verrun"
        package.mkdir(parents=True)
        (package / "__init__.py").write_text('__version__ = "1.0"\n')
        (package / "metrics.py").write_text('def engine_identity(): return "sample"\n')
        (package / "core.py").write_text('from pathlib import Path\n'
                                         'DOCUMENTS = Path(__file__).parent / "defaults"\n'
                                         'SETTINGS = DOCUMENTS / "verrun.toml"\n'
                                         'POLICY_DOCUMENTS = ("PROJECT.md", "policies/quality.md")\n')
        defaults = package / "defaults"
        (defaults / "agents").mkdir(parents=True)
        (defaults / "policies").mkdir()
        (defaults / "verrun.toml").write_text('[roles.tester]\ninstructions = "agents/tester.md"\n')
        for name in ("PROJECT.md", "policies/quality.md", "agents/tester.md", "README.md"):
            (defaults / name).write_text("original\n")
        (package / "rules.py").write_text('def guarded_sources(): return {"rules.py": "v1"}\n'
                                          'def prompt_hashes(): return {}\n')
        (self.repo / "README.md").write_text("Test\n")
        (self.repo / "pyproject.toml").write_text(
            '[project]\nname = "verrun"\nreadme = "README.md"\ndescription = "Sample"\n'
            'requires-python = ">=3.11"\nlicense = "Apache-2.0"\n')
        for args in (["init", "-q", "-b", "main"], ["add", "src", "README.md", "pyproject.toml"],
                     ["-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "Test"]):
            port.git(self.repo, self.env, *args).check_returncode()

    def test_partial_checks_never_activate(self):
        for flags in (["--skip-tests"], ["--skip-full-suite"], ["--skip-package"], ["--compare-ref", "HEAD"]):
            with self.subTest(flags=flags):
                result = self.gate("--switch", *flags)
                self.assertFalse(result["ok"])
                self.assertIn("--switch", result["error"])
                self.assertFalse(result["switch"]["performed"])
                self.assertEqual(self.link.resolve(), self.old)

    def test_report_requires_real_cases_and_matching_suite_and_root_totals(self):
        path = self.tmp / "report.xml"
        totals = 'tests="1" failures="0" errors="0" skipped="0"'
        report = f'<testsuites {totals}><testsuite {totals}><testcase/></testsuite></testsuites>'
        path.write_text(report)
        self.assertTrue(port.parse_junit_xml(path)["ok"])
        for bad in (report.replace("<testcase/>", ""),
                    report.replace('tests="1"', 'tests="2"', 1),
                    report.replace(f'<testsuite {totals}', '<testsuite tests="2"'),
                    *(report.replace("<testcase/>", f"<testcase><{tag}/></testcase>")
                      for tag in ("failure", "error", "skipped"))):
            with self.subTest(xml=bad):
                path.write_text(bad)
                self.assertFalse(port.parse_junit_xml(path)["ok"])

    def test_even_an_ordinary_dry_run_must_preserve_an_existing_directory(self):
        self.venv.mkdir()
        marker = self.venv / "important"
        marker.write_text("untouched")
        self.assertIn("existing directory", self.gate()["error"])
        self.assertEqual(marker.read_text(), "untouched")

    def test_working_tree_whitespace_and_dirty_activation_fail_before_packaging(self):
        self.commit()
        (self.repo / "README.md").write_text("Trailing whitespace   \n")
        port.git(self.repo, self.env, "add", "README.md").check_returncode()
        self.assertFalse(self.gate("--skip-tests")["git_diff_check"]["ok"])
        self.assertIn("dirty checkout", self.gate("--switch")["error"])
        self.assertFalse(self.venv.exists())

    def test_compare_uses_only_the_named_history_and_no_live_install(self):
        self.commit()
        flags = ["--skip-tests", "--skip-package", "--compare-ref", "HEAD"]
        same = self.gate(*flags)
        self.assertTrue(same["ok"], same)
        self.assertFalse(same["approval_basis"]["reapproval_required"])
        rules = self.repo / "src/verrun/rules.py"
        rules.write_text(rules.read_text().replace("v1", "v2"))
        self.assertTrue(self.gate(*flags)["approval_basis"]["reapproval_required"])
        self.assertFalse(self.gate(*flags, "--target-ref", "HEAD")["approval_basis"]["reapproval_required"])

    def test_default_policy_and_role_documents_affect_projects_that_inherit_them(self):
        self.commit()
        defaults = self.repo / "src/verrun/defaults"
        flags = ["--skip-tests", "--skip-package", "--compare-ref", "HEAD"]
        (defaults / "README.md").write_text("not an input to policy_hash\n")
        self.assertFalse(self.gate(*flags)["approval_basis"]["reapproval_required"])
        names = ["PROJECT.md", "agents/tester.md", "policies/quality.md"]
        for name in names:
            (defaults / name).write_text("updated\n")
        result = self.gate(*flags)["approval_basis"]
        self.assertTrue(result["reapproval_required"])
        self.assertEqual(result["defaults_diff"]["changed"], names)
        self.assertEqual(result["reasons"], [f"default:changed:{name}" for name in names])
        self.assertIn("arver", result["summary_no"])

    def test_failed_export_keeps_case_names_and_xml_after_cleanup(self):
        self.commit()
        runner = Path("src/verrun/unittest_junit.py")
        (self.repo / runner).write_bytes((ROOT / runner).read_bytes())
        (self.repo / "tests").mkdir()
        (self.repo / "tests/test_sample.py").write_text(
            "import unittest\n"
            "class Sample(unittest.TestCase):\n"
            "    def test_fail(self): self.fail('wrong')\n"
            "    def test_error(self): raise ValueError()\n"
            "    def test_skip(self): self.skipTest('missing')\n"
            "    def test_pass(self): pass\n")
        port.git(self.repo, self.env, "add", "tests", "src").check_returncode()
        port.git(self.repo, self.env, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                 "commit", "-qm", "Failing examples").check_returncode()
        result = self.gate("--target-ref", "HEAD", "--base", "HEAD~1", "--skip-full-suite", "--skip-package")
        self.assertFalse(result["ok"])
        suite = result["affected_suite"]
        self.assertEqual({item["name"]: item["status"] for item in suite["non_passing_tests"]},
                         {"Sample.test_fail": "failure", "Sample.test_error": "error", "Sample.test_skip": "skipped"})
        report = Path(suite["report"])
        self.assertTrue(report.is_relative_to(self.repo / "build"))
        self.assertIn("Sample.test_fail", report.read_text())

    def test_failed_suite_and_unknown_approval_basis_leave_old_target_in_place(self):
        self.commit()
        with patch.object(port, "run_junit", return_value={"ok": False}) as runner:
            self.assertIn("Full suite failed", self.gate("--switch")["error"])
            self.assertEqual(runner.call_args.args[-1], ["--jobs", "0", "--discover", "tests"])
            runner.return_value = {"ok": True}
            self.assertIn("Cannot compare", self.gate("--switch")["error"])
        self.assertEqual(self.link.resolve(), self.old)
        self.assertFalse(self.venv.exists())

    def test_atomic_link_checks_previous_target_and_keeps_unrelated_paths(self):
        self.link.unlink()
        self.link.write_text("regular file")
        candidate = self.tmp / "candidate"
        candidate.write_text("new")
        candidate.chmod(0o700)
        with self.assertRaises(RuntimeError):
            port.switch_installation(self.link, self.old, candidate)
        self.assertEqual(self.link.read_text(), "regular file")
        self.link.unlink()
        self.link.symlink_to(self.old)
        with self.assertRaises(RuntimeError):
            port.switch_installation(self.link, candidate, candidate)
        self.assertEqual(self.link.resolve(), self.old)
        other = self.tmp / "verrun.next"
        other.write_text("unrelated")
        port.switch_installation(self.link, self.old, candidate)
        self.assertEqual(self.link.resolve(), candidate)
        self.assertEqual(other.read_text(), "unrelated")
        self.assertEqual(self.old.read_text(), "previous executable")


if __name__ == "__main__":
    unittest.main()
