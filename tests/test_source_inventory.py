"""One tagged Git inventory must preserve both sets, even for unusual names."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from verrun import core, rules


class InventoryTest(unittest.TestCase):
    cfg = {"workspace": {"files": [], "prefixes": ["src/"]}}

    def test_one_read_matches_two_independent_lists(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            git = lambda *args: core.git_read(root, *args)
            git("init", "--quiet", "--template=")
            src = root / "src"
            src.mkdir()
            for name in ("gone", "skip", "with\nline", "? odd", "føø", "kept.tmp", " conflict"):
                (src / name).write_text("a")
            git("add", "src")
            git("update-index", "--skip-worktree", "src/skip")
            (src / "gone").unlink()
            (root / ".gitignore").write_text("*.tmp\n")
            for name in ("ignore.tmp", "? extra", "H extra", "nested\nline"):
                (src / name).write_text("b")
            # A conflicted path has multiple index stages but only one working file.
            blob = git("hash-object", "-w", "src/skip").strip()
            records = [b"0 " + b"0"*len(blob)] + [b"100644 " + blob + b" " + s for s in (b"2", b"3")]
            subprocess.run(["git", "update-index", "--index-info"], cwd=root, check=True,
                           input=b"".join(record + b"\tsrc/ conflict\n" for record in records),
                           env=core.git_environment())
            def names(*args):
                return {p for p in git("ls-files", "-z", *args).split(b"\0") if p.startswith(b"src/")}
            tracked, extras = names("--cached"), names("--others", "--exclude-standard")
            with patch.object(core, "git_read", wraps=core.git_read) as read:
                actual = core.enumerate_source(root, self.cfg)
            self.assertEqual(actual, ([os.fsdecode(p) for p in sorted(tracked | extras)],
                                      [os.fsdecode(p) for p in sorted(extras)]))
            self.assertEqual(read.call_count, 1)
            (src / "new").write_text("new")
            self.assertIn("src/new", core.enumerate_source(root, self.cfg)[1])

    def test_rejects_truncated_or_unknown_git_records(self):
        for value in (b"X src/file\0", b"H src/file", b"?\0", b"H \0", b"\0"):
            with self.subTest(value=value), patch.object(core, "git_read", return_value=value):
                with self.assertRaises(core.Blocked):
                    core.enumerate_source(Path("."), self.cfg)

    def test_each_policy_walk_discovers_new_imports_and_reads_changes(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(rules, "GUARDED", ("root.py",)):
            root = Path(folder)
            (root / "__init__.py").write_text("")
            (root / "root.py").write_text("from . import child\nfrom . import child\n")
            before = rules.guarded_sources(root)
            (root / "child.py").write_text("v = 1")
            after = rules.guarded_sources(root)
            self.assertNotIn("child.py", before)
            self.assertIn("child.py", after)
            (root / "child.py").write_text("v = 2")
            self.assertNotEqual(after, rules.guarded_sources(root))
