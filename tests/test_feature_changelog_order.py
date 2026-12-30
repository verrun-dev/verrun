"""Catch manual changelog conflicts before starting work. Keep automatic notes shareable."""
from pathlib import Path
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.cli_commands import feature
from verrun.core import Blocked, load_config
from verrun.workflow_steps import refinement


def request(explicit):
    parts = []
    for n in (1, 2, 3):
        inputs = [] if n == 1 else ["F001"] if n == 2 else ["F001", "F002"]
        log = ["CHANGELOG.md"] if n in explicit else []
        parts.append(dict(id=f"F{n:03}", title=f"Add step {n}", requirements=["R1"],
                          dependencies=inputs, requires_source=inputs, carries=log,
                          implementation_files=[f"src/step{n}.py", *log], test_files=[f"tests/test_{n}.py"]))
    return dict(version=1, requirements=["R1"], parts=parts)


class PreviewNotes(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.root = home / "project"
        shutil.copytree(Path(__file__).parent / "fixtures/python-project", self.root,
                        ignore=shutil.ignore_patterns("local", "build", "__pycache__"))
        path = self.root / ".verrun/verrun.toml"
        path.write_text(path.read_text().replace('["README.md"', '["CHANGELOG.md", "README.md"'))
        (self.root / "CHANGELOG.md").write_text("## Unreleased\n")
        self.cfg = load_config(path)
        for args in (["init", "-qb", "main"], ["add", "-A"],
                     ["-c", "user.name=Test", "-c", "user.email=t@example.invalid", "commit", "-qm", "base"]):
            subprocess.check_call(["git", *args], cwd=self.root, env={**os.environ, "HOME": str(home),
                                  "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"})

    def test_later_changes_to_an_explicit_prerequisite_stop_in_preview(self):
        for explicit in ({1}, {1, 2}):
            with self.subTest(explicit=explicit), self.assertRaisesRegex(Blocked, "F003.*F001.*CHANGELOG"):
                feature.preview(self.root, self.cfg, request(explicit), "HEAD")

    def test_all_automatic_notes_are_still_allowed_and_visible(self):
        _, plan, _ = feature.preview(self.root, self.cfg, request(set()), "HEAD")
        for item in plan["parts"]:
            self.assertTrue(item["implicit_note"])
            self.assertIn("CHANGELOG.md", item["implementation_files"])
            self.assertNotIn("CHANGELOG.md", feature._request(item))

    def test_two_explicit_notes_in_sequence_are_fine_when_only_the_latest_is_needed(self):
        doc = request({1, 2})
        doc["parts"][2]["requires_source"] = ["F002"]
        _, plan, _ = feature.preview(self.root, self.cfg, doc, "HEAD")
        self.assertNotIn("implicit_note", plan["parts"][0])


class SchemaNotes(unittest.TestCase):
    def test_strict_pinned_lists_do_not_get_competing_instructions(self):
        cfg = {"strictness": {"profile": "strict"}}
        _, solo = refinement.schema_fields("F001", cfg, None)
        _, pinned = refinement.schema_fields("F001", cfg, {"id": "F001"})
        self.assertIn("Include CHANGELOG.md", solo["description"])
        self.assertNotIn("Include CHANGELOG.md", pinned["description"])
        self.assertIn("match the request", pinned["description"])
