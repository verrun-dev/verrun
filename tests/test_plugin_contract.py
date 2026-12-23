"""The engine validates extension output before offering it to the owner."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from verrun import plugin_contract, proposal_runtime
from verrun.core import Blocked
from verrun.technologies import python


class PluginContractTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.valid = python.recognise(self.root, ["src/app.py", "tests/test_app.py"],
                                      lambda name: "import unittest", "example", [])

    def test_proposal_worker_and_validator_use_private_temp_directory(self):
        with tempfile.TemporaryDirectory() as scratch:
            private = Path(scratch).resolve()
            make = tempfile.TemporaryDirectory
            created = []

            def restricted(*args, **kwargs):
                if kwargs.get("dir") == "/tmp":
                    raise PermissionError("shared temp denied")
                folder = make(*args, **kwargs)
                created.append(Path(folder.name).resolve())
                return folder

            with patch.dict(os.environ, TMPDIR=str(private)), patch.object(tempfile, "tempdir", None), \
                    patch.object(tempfile, "TemporaryDirectory", restricted):
                self.assertEqual(plugin_contract.proposal(self.valid), self.valid)
                self.assertIn("languages", proposal_runtime.request("metadata"))
            self.assertGreaterEqual(len(created), 2)
            self.assertTrue(all(p.parent == private and not p.exists() for p in created))

    def test_unavailable_temporary_storage_is_not_reported_as_invalid_configuration(self):
        with patch.object(tempfile, "TemporaryDirectory", side_effect=PermissionError(13, "private path")):
            for operation in (lambda: plugin_contract.proposal(self.valid),
                              lambda: proposal_runtime.request("metadata")):
                with self.subTest(operation=operation), self.assertRaisesRegex(
                        Blocked, "PermissionError.*13.*TMPDIR") as error:
                    operation()
                self.assertNotIn("private path", str(error.exception))
                self.assertIsInstance(error.exception.__cause__, PermissionError)

    def test_all_four_installed_proposals_pass_the_process_boundary(self):
        cases = [
            ("Maven", {"pom.xml": "<project/>", "src/test/java/ExampleTest.java": "class ExampleTest {}"}),
            ("Gradle", {"build.gradle": "plugins { id 'java' }", "gradlew": "#!/bin/sh\n",
                        "gradle/wrapper/gradle-wrapper.jar": "", "gradle/wrapper/gradle-wrapper.properties": "",
                        "src/test/java/ExampleTest.java": "class ExampleTest {}"}),
            ("unittest", {"src/app.py": "", "tests/test_app.py": "import unittest"}),
            ("pytest", {"src/app.py": "", "tests/test_app.py": "import pytest"}),
        ]
        for label, files in cases:
            with self.subTest(label=label):
                root = self.root / label
                for name, data in files.items():
                    path = root / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(data)
                    if name == "gradlew":
                        path.chmod(0o755)
                names = [name for name in files if not name.endswith(".jar")]
                found = proposal_runtime.run_proposal(root, names, files)
                self.assertIsInstance(found, dict, found)
                self.assertIn(label, found["shape"])

    def test_unexpected_fields_cannot_report_a_gate_outcome(self):
        with self.assertRaises(Blocked):
            plugin_contract.proposal({**self.valid, "passed": True})

    def test_invalid_configuration_cannot_be_offered(self):
        for text in (self.valid["text"] + "\n[verrun]\nrequire_human_approval = false\n",
                     self.valid["text"].replace('reports = { tests = "build/tests.xml" }', ""),
                     self.valid["text"].replace("build/tests.xml", "build/tests.json"),
                     self.valid["text"].replace("schema_version = 2", "schema_version = 9"),
                     self.valid["text"].replace('prefixes = ', 'unknown = '),
                     "not TOML"):
            with self.subTest(text=text):
                with self.assertRaises(Blocked):
                    plugin_contract.proposal({**self.valid, "text": text})

    def test_a_proposal_can_name_the_layers_of_the_project_and_nothing_else_new(self):
        named = {**self.valid, "text": self.valid["text"] + '\n[discovery.roles]\nService = ["UseCase"]\n'}
        self.assertEqual(plugin_contract.proposal(named), named)
        for table in ('[discovery.roles]\nHandler = ["Handler"]', '[discovery.roles]\nService = ["Use Case"]',
                      '[discovery]\npaths = ["src/"]', '[providers]\nname = "x"', '[approvals]\nauto = true'):
            with self.subTest(table=table), self.assertRaises(Blocked):
                plugin_contract.proposal({**self.valid, "text": self.valid["text"] + "\n" + table + "\n"})

    def test_displayed_commands_cannot_differ_from_real_commands(self):
        with self.assertRaises(Blocked):
            plugin_contract.proposal({**self.valid, "commands": ["true"]})

    def test_invalid_metadata_is_rejected(self):
        base = {"languages": [[".example", "Example"]], "starters": []}
        self.assertEqual(plugin_contract.metadata(base), base)
        for entries in ([[".x", "X"], [".x", "Y"]], [["x", "X"]], [[".x", "X\nY"]], [True]):
            with self.subTest(entries=entries), self.assertRaises(Blocked):
                plugin_contract.metadata({**base, "languages": entries})

    def test_starters_validate_ownership_and_paths(self):
        for item in ([["../outside"], {"../outside": "x"}],
                     [[".git/config"], {".git/config": "x"}],
                     [[".verrun/verrun.toml"], {".verrun/verrun.toml": "x"}],
                     [["src"], {"src": "x", "src/app.py": "x"}],
                     [["missing"], {"src/app.py": "x"}],
                     [["src/app.py"], {"src/app.py": False}]):
            with self.subTest(item=item), self.assertRaises(Blocked):
                plugin_contract.starter(item)
        for adapter in proposal_runtime.starters():
            own, files = adapter.starter("example", "")
            self.assertTrue(own)
            self.assertLessEqual(set(own), set(files))

    def test_duplicate_wire_keys_are_rejected(self):
        with self.assertRaises(Blocked):
            json.loads('{"shape":"good","shape":"other"}',
                       object_pairs_hook=plugin_contract.object_from_pairs)

    def test_new_adapter_needs_no_gate_or_registration_change(self):
        package = self.root / "engine"
        shutil.copytree(ROOT / "src/verrun", package / "verrun", ignore=shutil.ignore_patterns("__pycache__"))
        extension = package / "verrun/technologies/example.py"
        # The adapter emits a genuine supported settings proposal without importing the engine.
        for result, expected in ((self.valid, "accepted"), ({**self.valid, "passed": True}, "blocked")):
            extension.write_text('__all__ = ["recognise"]\nORDER = 99\n'
                                 'def recognise(root, names, read, project, tracked):\n'
                                 '    if "example.build" in names:\n        return ' + repr(result) + '\n')
            script = (
                'import sys; sys.path.insert(0,sys.argv[1]); '
                'from verrun import proposal_runtime; from verrun.core import Blocked\n'
                'try:\n'
                '    result = proposal_runtime.run_proposal(sys.argv[2], ["example.build"], ["example.build"])\n'
                '    print("accepted" if isinstance(result, dict) else "no match")\n'
                'except Blocked:\n    print("blocked")\n'
                'assert "verrun.technologies.example" not in sys.modules\n')
            done = subprocess.run([sys.executable, "-IB", "-c", script, str(package), str(self.root)],
                                  capture_output=True, text=True, timeout=30)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual(done.stdout.strip(), expected)


if __name__ == "__main__":
    unittest.main()
