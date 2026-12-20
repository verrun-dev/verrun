"""An explicitly trusted installed entry point may propose settings only in the worker."""
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

SOURCE = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SOURCE))

from verrun import proposal_runtime
from verrun.core import Blocked
from verrun.technologies import python


class ExternalProposalsTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        scratch = Path(temporary.name).resolve()
        self.project = scratch / "project"
        self.project.mkdir()
        self.install = scratch / "installed"
        shutil.copytree(SOURCE / "verrun", self.install / "verrun", ignore=shutil.ignore_patterns("__pycache__"))
        self.enterContext(patch.object(proposal_runtime, "__file__", str(self.install / "verrun/proposal_runtime.py")))
        self.enterContext(patch.dict(os.environ, {"VERRUN_TECHNOLOGIES": "test-distribution:widget",
                                                  "PYTHONPATH": str(self.project)}))
        self.module = self.install / "widget_adapter.py"
        meta = self.install / "test_distribution-1.0.dist-info"
        meta.mkdir()
        (meta / "METADATA").write_text("Metadata-Version: 2.1\nName: test-distribution\nVersion: 1.0\n")
        self.entries = meta / "entry_points.txt"
        self.entries.write_text("[verrun.technologies]\nwidget = widget_adapter:recognise\n"
                                "other = never_import_me:recognise\n")
        (self.install / "never_import_me.py").write_text("raise AssertionError('not on the allowlist')\n")
        self.marker = self.project / "executed"
        (self.project / "widget_adapter.py").write_text(
            f'from pathlib import Path\nPath({str(self.marker)!r}).touch()\n')
        self.valid = python.recognise(self.project, ["src/app.py", "tests/test_app.py"],
                                      lambda name: "import unittest", "project", [])
        self.valid["shape"] = "an external test build"
        self.plugin(self.valid)
        (self.project / "example.build").write_text("example\n")

    def plugin(self, response):
        self.module.write_text(
            "import os,sys\n"
            "assert sys.flags.isolated and 'VERRUN_TECHNOLOGIES' not in os.environ\n"
            "def recognise(root, names, read, project, tracked):\n"
            "    assert project == 'project' and 'example.build' in names\n"
            "    assert read('example.build') == 'example\\n' and read('.env') is None\n"
            "    assert 'example.build' in tracked\n"
            f"    return {response!r}\n")

    def proposals(self, *extra):
        names = ["example.build", *extra]
        return proposal_runtime.run_proposals(self.project, names, names)

    def test_allowlisted_entry_is_isolated_and_never_imported_in_the_controller(self):
        self.assertEqual(self.proposals(), [self.valid])
        self.assertNotIn("widget_adapter", sys.modules)
        self.assertFalse(self.marker.exists())
        self.plugin(None)
        self.assertIsInstance(self.proposals(), str)

    def test_no_implicit_plugins_and_no_project_control_of_the_allowlist(self):
        os.environ.pop("VERRUN_TECHNOLOGIES")
        (self.project / ".verrun").mkdir()
        (self.project / ".verrun/verrun.toml").write_text('technologies = ["test-distribution:widget"]')
        self.assertIsInstance(self.proposals(), str)
        self.assertFalse(self.marker.exists())

    def test_wrong_distribution_duplicate_missing_and_path_entries_fail_closed(self):
        for value in ("someone-else:widget", "test-distribution:absent", "../adapter.py",
                      "test-distribution:widget,test-distribution:widget"):
            with self.subTest(value=value), patch.dict(os.environ, {"VERRUN_TECHNOLOGIES": value}):
                with self.assertRaises(Blocked):
                    self.proposals()

    def test_duplicate_installed_entry_is_rejected(self):
        self.entries.write_text(self.entries.read_text() + "widget = never_import_me:recognise\n")
        with self.assertRaises(Blocked):
            self.proposals()

    def test_package_parent_is_checked_before_importing_a_dotted_entry(self):
        self.entries.write_text("[verrun.technologies]\nwidget = acme.widget_adapter:recognise\n")
        package = self.install / "acme"
        package.mkdir()
        (package / "__init__.py").write_text("")
        self.module.rename(package / self.module.name)
        self.assertEqual(self.proposals(), [self.valid])
        (package / "__init__.py").unlink()
        (package / "__init__.py").symlink_to(self.project / self.module.name)
        with self.assertRaises(Blocked):
            self.proposals()
        self.assertFalse(self.marker.exists())

    def test_a_symlink_into_the_project_is_rejected_before_import(self):
        self.module.unlink()
        self.module.symlink_to(self.project / self.module.name)
        with self.assertRaises(Blocked):
            self.proposals()
        self.assertFalse(self.marker.exists())

    def test_an_external_match_needs_the_same_choice_and_passes_the_same_validation(self):
        for name, body in (("tests/test_app.py", "import unittest\n"), ("src/app.py", "")):
            path = self.project / name
            path.parent.mkdir()
            path.write_text(body)
        first, second = self.proposals("tests/test_app.py", "src/app.py")
        self.assertIn("unittest", first["shape"])
        self.assertEqual(second, self.valid)
        for invalid in ({**self.valid, "passed": True}, {**self.valid, "commands": ["echo success"]},
                        {**self.valid, "text": self.valid["text"] + "\n[verrun]\nrequired = false\n"}, []):
            self.plugin(invalid)
            with self.subTest(invalid=type(invalid)), self.assertRaises(Blocked):
                self.proposals("tests/test_app.py", "src/app.py")


if __name__ == "__main__":
    unittest.main()
