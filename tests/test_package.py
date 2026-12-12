"""Verrun as an installed package: its version, its command name, the folder it runs from and old settings.

The engine must not care where its files lie: the same files in another folder are the same engine, with the
same identity and the same guarded hashes, which is what makes an installed wheel equal to the source checkout.
"""
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

from init_support import ROOT, VERRUN  # init_support puts src on the path

PACKAGE = ROOT / "src/verrun"
# The one place the version is set (docs/RELEASING.md); every check below compares with it.
VERSION = re.search(r'^__version__ = "([^"]+)"$', (PACKAGE / "__init__.py").read_text(), re.M).group(1)
PROBE = ("import json, verrun; from verrun import metrics, rules, prompts; "
         "print(json.dumps([verrun.__version__, metrics.engine_identity(), rules.guarded_sources()]))")


class PackageTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name).resolve()
        self.env = {"PATH": os.environ["PATH"], "HOME": str(self.folder), "LANG": "en_US.UTF-8"}

    def python(self, *args, path, cwd=None):
        return subprocess.run([sys.executable, "-B", "-P", *args], cwd=cwd or self.folder, capture_output=True,
                              text=True, env={**self.env, "PYTHONPATH": str(path)}, timeout=60)

    def repository(self, name):
        repo = self.folder / name
        repo.mkdir()
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        return repo

    def test_the_version_is_the_packages_and_the_installed_command_is_named_verrun(self):
        done = self.python("-m", "verrun", "--version", path=ROOT / "src")
        self.assertEqual((done.returncode, done.stdout), (0, f"verrun {VERSION}\n"), done.stderr)
        usage = self.python("-m", "verrun", "--help", path=ROOT / "src").stdout
        self.assertIn("usage: verrun COMMAND", usage)
        self.assertNotIn("./verrun", usage, "an installed command is not started from a checkout")
        self.assertIn("usage: ./verrun COMMAND", subprocess.run([str(VERRUN), "--help"], cwd=ROOT, capture_output=True,
                                                             text=True, env=self.env).stdout)

    def test_the_same_files_in_another_folder_are_the_same_engine(self):
        copy = self.folder / "elsewhere/lib"
        shutil.copytree(PACKAGE, copy / "verrun", ignore=shutil.ignore_patterns("__pycache__"))
        here, there = (self.python("-c", PROBE, path=path) for path in (ROOT / "src", copy))
        self.assertEqual(there.returncode, 0, there.stderr)
        self.assertEqual(here.stdout, there.stdout, "identity and guarded hashes follow content, not location")

    def test_a_package_named_verrun_in_the_folder_you_stand_in_is_never_run(self):
        # Regression: python3 -m searched the current folder first, so a repository holding a folder named
        # verrun ran that folder's code instead of the engine.
        repo = self.repository("project")
        (repo / "verrun").mkdir()
        (repo / "verrun/__init__.py").write_text("raise SystemExit('the repository ran as the engine')\n")
        (repo / "verrun/__main__.py").write_text("")
        done = subprocess.run([str(VERRUN), "--version"], cwd=repo, capture_output=True, text=True, env=self.env)
        self.assertEqual((done.returncode, done.stdout), (0, f"verrun {VERSION}\n"), done.stderr)

    def test_settings_under_the_earlier_name_are_refused_and_left_alone(self):
        repo = self.repository("old")
        (repo / ".ai-factory").mkdir()
        (repo / ".ai-factory/factory.toml").write_text('schema_version = 2\nproject = "old"\n')
        (repo / "README.md").write_text("# old\n")
        before = sorted((path.relative_to(repo).as_posix(), path.read_bytes() if path.is_file() else None)
                        for path in repo.rglob("*") if ".git" not in path.relative_to(repo).parts)
        for command in (["init"], ["setup"], ["doctor"], ["status"], ["new", "Add a thing"]):
            with self.subTest(command=command[0]):
                done = subprocess.run([str(VERRUN), *command], cwd=repo, capture_output=True, text=True,
                                      env=self.env, stdin=subprocess.DEVNULL, timeout=60)
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn("settings from Factory, the earlier name of Verrun, in .ai-factory/", done.stderr)
                self.assertIn("Approvals and open tasks do not carry over", done.stderr)
                self.assertIn("git mv .ai-factory .verrun", done.stderr)
        after = sorted((path.relative_to(repo).as_posix(), path.read_bytes() if path.is_file() else None)
                       for path in repo.rglob("*") if ".git" not in path.relative_to(repo).parts)
        self.assertEqual(after, before, "nothing was written, moved or reinterpreted")

    def test_a_moved_repository_is_an_ordinary_verrun_repository(self):
        repo = self.repository("moved")
        (repo / ".verrun").mkdir()
        (repo / ".verrun/verrun.toml").write_text('schema_version = 2\nproject = "moved"\nbuild_verification = "unsupported"\n')
        done = subprocess.run([str(VERRUN), "status"], cwd=repo, capture_output=True, text=True, env=self.env,
                              stdin=subprocess.DEVNULL, timeout=60)
        self.assertNotIn("earlier name", done.stdout + done.stderr)


class DefaultModelsTest(unittest.TestCase):
    def test_the_shared_defaults_review_on_opus_and_leave_fable_to_a_project_that_names_it(self):
        # Fable has a tighter allowance of its own on Claude plans. Three review roles on it by default used up
        # that allowance on ordinary tasks, while Opus counts against the plan's general usage.
        import tomllib
        for source in (ROOT / "src/verrun/defaults/verrun.toml", ROOT / "profiles/verrun-engine/verrun.toml"):
            roles = tomllib.loads(source.read_text())["roles"]
            for role in ("architect", "security_reviewer", "code_reviewer"):
                self.assertEqual((roles[role]["provider"], roles[role]["model"], roles[role]["effort"]),
                                 ("claude", "claude-opus-5-5", "high"), f"{source.name}: {role}")
            self.assertNotIn("claude-fable-5-2", {role.get("model") for role in roles.values()}, source.name)


class SelfHostingProfileTest(unittest.TestCase):
    def test_the_profile_for_verrun_working_on_itself_loads_and_names_this_layout(self):
        from verrun.core import load_config
        cfg = load_config(ROOT / "profiles/verrun-engine/verrun.toml", include_local=False)
        rules = cfg["classification"]
        self.assertEqual((rules["production_directories"], rules["test_directories"]), (["engine/src"], ["engine/tests"]))
        for folder in ("src/verrun", "tests", "docs"):
            self.assertTrue((ROOT / folder).is_dir(), "engine/ in the candidate is a copy of this repository")

    def test_the_profile_lets_a_task_be_approved_to_change_prompt_wording_and_no_other_text_file(self):
        from verrun.core import load_config
        files = load_config(ROOT / "profiles/verrun-engine/verrun.toml", include_local=False)["file_rules"]
        approvable = lambda path: files.writable_production(path) or files.writable_documentation(path)
        for name in sorted(path.name for path in (ROOT / "src/verrun/prompts").glob("*.txt")) + ["new-wording.txt"]:
            self.assertTrue(approvable(f"engine/src/verrun/prompts/{name}"), name)
        self.assertTrue(approvable("engine/src/verrun/workflow.py"))
        for closed in ("engine/src/verrun/notes.txt", "engine/src/verrun/defaults/notes.txt",
                       "engine/tests/golden/prompts/plan.txt", "engine/notes.txt", "notes.txt",
                       "engine/src/verrun/defaults/PROJECT.md"):
            self.assertFalse(approvable(closed), closed)
            self.assertFalse(files.writable_test(closed), closed)


if __name__ == "__main__":
    unittest.main()
