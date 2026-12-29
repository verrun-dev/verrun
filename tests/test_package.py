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

    def test_init_after_deletion_ignores_legacy_local_state_and_warns_about_tracked_files(self):
        repo = self.repository("kotlin-restart")
        for name, body in {
            ".gitignore": "/.ai-factory/\n", "README.md": "# Demo", "AGENTS.md": "Demo rules",
            "pom.xml": "<project/>", "src/test/kotlin/ExampleTest.kt": "class ExampleTest",
            ".verrun/verrun.toml": "old custom checks", ".verrun/PROJECT.md": "project rules",
        }.items():
            path = repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(body)
        subprocess.run(["git", "add", "."], cwd=repo, env=self.env, check=True)

        def index():
            return subprocess.check_output(["git", "ls-files", "--stage"], cwd=repo, env=self.env)

        before = index()
        shutil.rmtree(repo / ".verrun")
        old = repo / ".ai-factory"
        (old / "local/tasks").mkdir(parents=True)
        (old / "factory.local.toml").write_text("private marker")
        (old / "local/tasks/F001").write_text("old task")

        def command(*args):
            return subprocess.run([str(VERRUN), *args], cwd=repo, capture_output=True, text=True,
                                  env=self.env, stdin=subprocess.DEVNULL, timeout=60)

        status = command("status")
        self.assertIn("init", status.stderr)
        self.assertNotIn("git mv", status.stderr)
        result = command("init", "--accept-proposal")
        self.assertNotIn("settings from Factory", result.stderr)
        flat = " ".join(result.stdout.split())
        self.assertIn("Git still tracks", flat)
        self.assertIn("custom checks", flat)
        self.assertLess(flat.index("Git still tracks"), flat.index("Accepted with"))
        self.assertIn("MAVEN", (repo / ".verrun/verrun.toml").read_text())
        self.assertNotIn("private marker", result.stdout + result.stderr + (repo / ".verrun/verrun.local.toml").read_text())
        self.assertFalse((repo / ".verrun/local/tasks/F001").exists())
        self.assertFalse((repo / ".verrun/PROJECT.md").exists())
        self.assertEqual((old / "factory.local.toml").read_text(), "private marker")
        self.assertEqual((old / "local/tasks/F001").read_text(), "old task")
        self.assertEqual(before, index())

    def test_dangling_factory_marker_does_not_silently_start_a_fresh_project(self):
        repo = self.repository("dangling")
        (repo / ".ai-factory").mkdir()
        (repo / ".ai-factory/factory.toml").symlink_to("gone")
        result = subprocess.run([str(VERRUN), "init"], cwd=repo, capture_output=True, text=True, env=self.env,
                                stdin=subprocess.DEVNULL, timeout=60)
        self.assertEqual(result.returncode, 1)
        self.assertFalse((repo / ".verrun").exists())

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
        from verrun.core import load_config
        defaults = tomllib.loads((ROOT / "src/verrun/defaults/verrun.toml").read_text())["roles"]
        # Verrun's own settings keep the default reviewers, so a task on Verrun runs on the same defaults.
        own = load_config(ROOT / ".verrun/verrun.toml", include_local=False)["roles"]
        for name, roles in (("defaults", defaults), (".verrun", own)):
            for role in ("architect", "security_reviewer", "code_reviewer"):
                self.assertEqual((roles[role]["provider"], roles[role]["model"], roles[role]["effort"]),
                                 ("claude", "claude-opus-5-5", "high"), f"{name}: {role}")
            self.assertNotIn("claude-fable-5-2", {role.get("model") for role in roles.values()}, name)


class SelfHostingSettingsTest(unittest.TestCase):
    """.verrun/ in this repository: the settings an installed Verrun uses when a task changes Verrun itself."""

    def test_docs_use_project_instructions_and_keep_the_default_model(self):
        from verrun.core import SETTINGS, load_config, profile, project_document, selected
        import tomllib
        cfg = load_config(ROOT / ".verrun/verrun.toml", include_local=False)
        default = tomllib.loads(SETTINGS.read_text())["roles"]["documentation"]
        role = profile(cfg, "documentation")
        self.assertEqual(role, {**default, "instructions": "agents/documentation.md"})
        name, path = project_document(ROOT, role["instructions"])
        self.assertEqual(name, ".verrun/agents/documentation.md")
        self.assertTrue(selected(cfg, name), "the isolated test workspace must include the writer instructions")
        self.assertTrue(path.read_text().strip())
        self.assertEqual(profile(cfg, "developer")["instructions"], "agents/developer.md")

    def test_the_settings_for_verrun_working_on_itself_load_and_name_this_layout(self):
        from verrun.core import load_config, selected
        cfg = load_config(ROOT / ".verrun/verrun.toml", include_local=False)
        rules = cfg["classification"]
        self.assertEqual((rules["production_directories"], rules["test_directories"]), (["src"], ["tests"]))
        for folder in ("src/verrun", "tests", "docs"):
            self.assertTrue((ROOT / folder).is_dir(), folder)
        for name in cfg["workspace"]["files"]:
            self.assertTrue((ROOT / name).is_file(), f"{name}: a workspace file that does not exist")
        for name in ("src/verrun/main.py", "tests/test_package.py", "docs/guide.md", ".verrun/verrun.toml"):
            self.assertTrue(selected(cfg, name), f"{name}: the tests read it, so a candidate must hold it")

    def test_personal_settings_and_task_evidence_are_never_part_of_a_candidate_and_never_shipped(self):
        from verrun.core import load_config, selected
        cfg = load_config(ROOT / ".verrun/verrun.toml", include_local=False)
        for name in (".verrun/verrun.local.toml", ".verrun/local/F001/state.json", ".verrun/local/tasks/F001/SPEC.md"):
            self.assertFalse(selected(cfg, name), name)
        self.assertEqual((ROOT / ".verrun/.gitignore").read_text().split(), ["/local/", "/verrun.local.toml"])
        manifest = (ROOT / "MANIFEST.in").read_text().splitlines()
        self.assertIn("prune .verrun/local", manifest)
        self.assertIn("exclude .verrun/verrun.local.toml", manifest)
        self.assertIn("exclude .verrun/verrun.local.toml.*", manifest)

    def test_no_task_can_be_approved_to_change_the_settings_that_govern_it(self):
        from verrun.core import load_config
        files = load_config(ROOT / ".verrun/verrun.toml", include_local=False)["file_rules"]
        for closed in (".verrun/verrun.toml", ".verrun/.gitignore", ".verrun/PROJECT.md", ".verrun/policies/security.md",
                       ".verrun/agents/developer.md", ".verrun/verrun.local.toml", ".github/workflows/ci.yml",
                       "pyproject.toml", "MANIFEST.in", "verrun"):
            self.assertFalse(files.writable_production(closed) or files.writable_documentation(closed)
                             or files.writable_test(closed), closed)

    def test_the_settings_let_a_task_be_approved_to_change_prompt_wording_and_no_other_text_file(self):
        from verrun.core import load_config
        files = load_config(ROOT / ".verrun/verrun.toml", include_local=False)["file_rules"]
        approvable = lambda path: files.writable_production(path) or files.writable_documentation(path)
        for name in sorted(path.name for path in (ROOT / "src/verrun/prompts").glob("*.txt")) + ["new-wording.txt"]:
            self.assertTrue(approvable(f"src/verrun/prompts/{name}"), name)
        self.assertTrue(approvable("src/verrun/workflow.py"))
        for closed in ("src/verrun/notes.txt", "src/verrun/defaults/notes.txt",
                       "tests/golden/prompts/plan.txt", "notes.txt",
                       "src/verrun/defaults/PROJECT.md"):
            self.assertFalse(approvable(closed), closed)
            self.assertFalse(files.writable_test(closed), closed)


if __name__ == "__main__":
    unittest.main()
