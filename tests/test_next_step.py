"""The next step after setup and doctor follows the repository: commit first, then check, then start a task.

next_steps is given a found built by hand; repository_state reads a temporary repository made with git init.
No model, network, build or provider CLI is involved. Git runs with fixed arguments and synthetic identity only.
"""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))  # verrun, as init_support puts it

from verrun import onboarding  # noqa: E402
from verrun.cli import cli  # noqa: E402

MARK = "F047"


def new_step():
    return f'{cli()} feature "Describe your change"'


def found_with(repository=None, *, consent=True):
    """A healthy machine where every earlier step passes: git, one provider, no build program, consent given."""
    found = {"python": "3.12.0", "required": {"git": "/usr/bin/git"},
             "providers": {"codex": {"ok": True, "version": "1.0.0", "path": "/bin/codex"}},
             "build": {"java": {}}, "source_problem": None, "used": [],
             "subscription_confirmed": consent, "claude_authorized": False}
    if repository is not None:
        found["repository"] = repository
    return found


def git(root, *args):
    """The test's own Git: no inherited GIT_* variables, no signing, no hooks, a synthetic identity."""
    environment = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    environment.update(GIT_TERMINAL_PROMPT="0", GIT_CONFIG_NOSYSTEM="1")
    subprocess.run(["git", "-c", "user.name=Synthetic Tester", "-c", "user.email=tester@example.invalid",
                    "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null",
                    "-c", "init.defaultBranch=main", *args],
                   cwd=root, env=environment, check=True, capture_output=True, timeout=30)


class NextStepTest(unittest.TestCase):
    def test_no_commit_commits_first_then_check(self):
        steps = onboarding.next_steps(found_with({"commit": False, "tasks": False}))
        self.assertEqual(steps, ["git status --short", "git add --interactive",
                                 "git diff --cached --name-only", 'git commit -m "Initial commit"', f"{cli()} check"],
                         f"{MARK}: with no commit the files are committed first, then checked")
        self.assertEqual([step for step in steps if " new " in step or " feature " in step], [],
                         f"{MARK}: no task can start before the first commit")

    def test_commit_without_task_checks_then_new(self):
        steps = onboarding.next_steps(found_with({"commit": True, "tasks": False}))
        self.assertEqual(steps, [f"{cli()} check", new_step()],
                         f"{MARK}: with a commit and no task, check comes before the first task")

    def test_registered_task_only_new(self):
        steps = onboarding.next_steps(found_with({"commit": True, "tasks": True}))
        self.assertEqual(steps, [new_step()], f"{MARK}: with a registered task the next step is a new task")

    def test_missing_consent_comes_first(self):
        steps = onboarding.next_steps(found_with({"commit": False, "tasks": False}, consent=False))
        self.assertEqual(steps, [f"{cli()} setup"], f"{MARK}: a missing consent still comes before committing")

    def test_unknown_commit_keeps_todays_step(self):
        steps = onboarding.next_steps(found_with({"commit": None, "tasks": False}))
        self.assertEqual(steps, [new_step()], f"{MARK}: when Git could not say, today's step is kept")

    def test_absent_repository_keeps_todays_step(self):
        found = found_with()
        self.assertNotIn("repository", found, f"{MARK}: the fixture has no repository state")
        self.assertEqual(onboarding.next_steps(found), [new_step()],
                         f"{MARK}: a found without repository state keeps today's step")


@unittest.skipUnless(shutil.which("git"), "git is not installed")
class RepositoryStateTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name) / "repo"
        self.root.mkdir()
        git(self.root, "init", "-q")

    def task(self, name):
        directory = self.root / ".verrun" / "local" / "tasks" / name
        directory.mkdir(parents=True)
        return directory

    def test_empty_repository_has_no_commit_and_no_task(self):
        state = onboarding.repository_state(self.root)
        self.assertIs(state["commit"], False, f"{MARK}: HEAD does not resolve in an empty repository")
        self.assertIs(state["tasks"], False, f"{MARK}: a missing tasks directory means no task, without raising")

    def test_commit_is_seen(self):
        (self.root / "README.md").write_text("Synthetic project\n")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", "Initial commit")
        self.assertIs(onboarding.repository_state(self.root)["commit"], True,
                      f"{MARK}: HEAD resolves after the first commit")

    def test_folder_without_git_is_unknown(self):
        other = self.root.parent / "plain"
        other.mkdir()
        self.assertIsNone(onboarding.repository_state(other)["commit"],
                          f"{MARK}: without .git the commit state is unknown, and no parent repository is read")

    def test_registered_task_is_seen(self):
        (self.task("F001") / "intake.json").write_text('{"id": "F001"}\n')
        self.assertIs(onboarding.repository_state(self.root)["tasks"], True,
                      f"{MARK}: a task folder with intake.json is a registered task")

    def test_task_folder_without_intake_is_not_a_task(self):
        self.task("F001")
        self.assertIs(onboarding.repository_state(self.root)["tasks"], False,
                      f"{MARK}: a task folder without intake.json is not registered")

    def test_intake_that_is_a_directory_is_not_a_task(self):
        (self.task("F001") / "intake.json").mkdir()
        self.assertIs(onboarding.repository_state(self.root)["tasks"], False,
                      f"{MARK}: intake.json must be a regular file, as load_tasks reads it")

    def test_folder_with_other_name_is_not_a_task(self):
        (self.task("Fabc") / "intake.json").write_text('{"id": "Fabc"}\n')
        self.assertIs(onboarding.repository_state(self.root)["tasks"], False,
                      f"{MARK}: only folders named like F001 are tasks")

    def test_symlinked_task_folder_is_not_a_task(self):
        elsewhere = self.root.parent / "elsewhere"
        elsewhere.mkdir()
        (elsewhere / "intake.json").write_text('{"id": "F002"}\n')
        tasks = self.root / ".verrun" / "local" / "tasks"
        tasks.mkdir(parents=True)
        (tasks / "F002").symlink_to(elsewhere, target_is_directory=True)
        self.assertIs(onboarding.repository_state(self.root)["tasks"], False,
                      f"{MARK}: a symlinked task folder is not read as a task")


if __name__ == "__main__":
    unittest.main()
