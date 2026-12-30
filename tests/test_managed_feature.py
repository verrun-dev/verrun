"""Managed feature transactions use real private repositories, with no live provider or Maven invocation."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.cli_commands import feature
from verrun.core import Blocked, load_config
from verrun.features import private
from verrun.providers import Providers


def git(root, *args):
    return subprocess.check_output(["git", *args], cwd=root, text=True).strip()


def commit(root):
    git(root, "add", "-A")
    git(root, "-c", "user.name=Test", "-c", "user.email=owner@example.invalid", "commit", "-qm", "fixture")
    return git(root, "rev-parse", "HEAD")


class Fixture(unittest.TestCase):
    key = "feature-012345abcdef"

    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, HOME=str(self.home), GIT_CONFIG_NOSYSTEM="1",
                                     GIT_CONFIG_GLOBAL=os.devnull, XDG_CONFIG_HOME=str(self.home)))
        self.enterContext(patch.object(Providers, "invoke", side_effect=AssertionError("no live models")))
        self.root = self.home / "project"
        shutil.copytree(Path(__file__).parent / "fixtures/python-project", self.root,
                        ignore=shutil.ignore_patterns("local", "build", "__pycache__"))
        git(self.root, "init", "-qb", "main")
        (self.root / "acceptance.py").write_text("raise SystemExit(0)\n")
        self.start = commit(self.root)
        self.local = Path(".verrun/verrun.local.toml")
        (self.root / self.local).write_text(
            '[verrun]\nsubscription_confirmed = true\nclaude_authorized = true\nlessons = false\n'
            '[roles.developer]\neffort = "high"\n[strictness]\nprofile = "flow"\n')
        self.cfg = load_config(self.root / ".verrun/verrun.toml")


class PrivateTest(Fixture):
    def prepare(self):
        self.target = private.location(self.root, self.key, create=True)
        _, shared = feature.private_clone(self.root, self.cfg, self.target, self.start)
        self.active = private.carry_choices(self.target, self.cfg, shared)
        self.record = private.save(self.root, self.target, self.start, "a" * 64, self.cfg)
        (self.target / "src/extra.py").write_text("answer = 42\n")
        self.tip = commit(self.target)

    def test_only_non_secret_choices_cross_to_the_clone_and_only_one_ref_returns(self):
        self.prepare()
        self.assertEqual(self.target.stat().st_mode & 0o777, 0o700)
        self.assertEqual(private.location(self.root, self.key), self.target)
        self.assertNotIn("subscription", (self.target / self.local).read_text())
        self.assertNotIn("authorized", (self.target / self.local).read_text())
        self.assertEqual(self.active["roles"]["developer"]["effort"], "high")
        self.assertFalse(self.active["verrun"]["lessons"])
        self.assertEqual(self.active["strictness"]["profile"], "flow")
        self.assertEqual(git(self.target, "remote"), "")
        self.assertEqual(private.restore(self.root, self.target, self.cfg), self.record)
        private.publish(self.root, self.target, self.record, self.key, self.tip)
        self.assertEqual(git(self.root, "rev-parse", "HEAD"), self.start)
        self.assertEqual(git(self.root, "rev-parse", "verrun/" + self.key), self.tip)
        self.assertEqual(git(self.root, "branch", "--show-current"), "main")
        self.assertEqual(git(self.root, "status", "--porcelain"), "")
        self.assertFalse((self.root / "src/extra.py").exists())
        self.assertFalse((self.root / ".git/FETCH_HEAD").exists())

    def test_no_overwrite_on_branch_collision_or_source_drift(self):
        self.prepare()
        git(self.root, "branch", "verrun/" + self.key)
        with self.assertRaisesRegex(Blocked, "Cannot create"):
            private.publish(self.root, self.target, self.record, self.key, self.tip)
        self.assertEqual(git(self.root, "rev-parse", "verrun/" + self.key), self.start)
        (self.root / "src/calc.py").write_text("mine = 1\n")
        with self.assertRaisesRegex(Blocked, "source or its settings"):
            private.publish(self.root, self.target, self.record, self.key, self.tip)
        self.assertEqual((self.root / "src/calc.py").read_text(), "mine = 1\n")

    def test_reject_escape_symlink_and_shared_storage(self):
        with self.assertRaises(Blocked):
            private.location(self.root, "../escape", create=True)
        target = private.location(self.root, self.key, create=True)
        target.symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(Blocked):
            private.location(self.root, self.key)
        target.parent.chmod(0o755)
        with self.assertRaisesRegex(Blocked, "0700"):
            private.location(self.root, self.key)
