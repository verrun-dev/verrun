"""The environment of the engine's Git calls: one rule for the four callers, usable inside a sandbox."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import commit, core, initialize, worktree

MARKER = "[git environment]"


class GitEnvironmentTest(unittest.TestCase):
    def environment(self, **caller):
        # Each case declares its own caller, even when the suite itself runs in an isolated build.
        with patch.dict(os.environ, caller, clear=True):
            return core.git_environment()

    def test_no_variable_of_the_caller_chooses_the_repository_index_or_configuration(self):
        found = self.environment(GIT_DIR="/elsewhere/.git", GIT_WORK_TREE="/elsewhere", GIT_INDEX_FILE="/tmp/index",
                                 GIT_CONFIG_GLOBAL="/tmp/config", GIT_CONFIG_COUNT="1",
                                 GIT_CONFIG_KEY_0="core.sshCommand", GIT_CONFIG_VALUE_0="false", GIT_SSH_COMMAND="false")
        self.assertEqual(sorted(name for name in found if name.startswith("GIT_")),
                         ["GIT_OPTIONAL_LOCKS", "GIT_TERMINAL_PROMPT"], f"{MARKER} only the engine's own two remain")
        self.assertEqual((found["GIT_OPTIONAL_LOCKS"], found["GIT_TERMINAL_PROMPT"]), ("0", "0"))

    def test_the_variables_that_only_switch_the_system_files_off_are_kept(self):
        # A sandbox that denies /etc/gitconfig sets these. Without them Git stops with "unable to access".
        found = self.environment(GIT_CONFIG_NOSYSTEM="1", GIT_ATTR_NOSYSTEM="1", GIT_DIR="/elsewhere/.git")
        self.assertEqual((found.get("GIT_CONFIG_NOSYSTEM"), found.get("GIT_ATTR_NOSYSTEM")), ("1", "1"),
                         f"{MARKER} kept for the Git call")
        self.assertNotIn("GIT_DIR", found, f"{MARKER} the rest is still dropped")

    def test_a_caller_that_set_neither_gets_neither(self):
        with patch.dict(os.environ):
            for name in core.GIT_SYSTEM_OFF:
                os.environ.pop(name, None)
            found = core.git_environment()
        self.assertFalse(set(core.GIT_SYSTEM_OFF) & set(found), f"{MARKER} the engine adds none of its own")

    def test_every_git_helper_of_the_engine_passes_the_same_environment(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            subprocess.run(["git", "-c", "core.fsmonitor=false", "init", "-q"], cwd=root, check=True,
                           env=core.git_environment())
            callers = {"core.git_read": lambda: core.git_read(root, "rev-parse", "--git-dir"),
                       "commit.git": lambda: commit.git(root, "rev-parse", "--git-dir"),
                       "initialize.git": lambda: initialize.git(root, "rev-parse", "--git-dir"),
                       "worktree.git": lambda: worktree.git(root, "rev-parse", "--git-dir")}
            caller = {"GIT_CONFIG_NOSYSTEM": "1", "GIT_ATTR_NOSYSTEM": "1", "GIT_DIR": str(root / "missing")}
            for name, call in callers.items():
                seen = {}
                real = subprocess.run

                def run(argv, *args, _seen=seen, **options):
                    _seen.update(options.get("env") or {})
                    return real(argv, *args, **options)

                with self.subTest(caller=name), patch.dict(os.environ, caller), \
                        patch.object(subprocess, "run", side_effect=run):
                    call()
                    self.assertEqual((seen.get("GIT_CONFIG_NOSYSTEM"), seen.get("GIT_ATTR_NOSYSTEM")), ("1", "1"),
                                     f"{MARKER} {name} keeps the system files off")
                    self.assertNotIn("GIT_DIR", seen, f"{MARKER} {name} reads the repository it was given")


if __name__ == "__main__":
    unittest.main()
