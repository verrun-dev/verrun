"""verrun check --together: are the listed finished tasks one complete delivery on the checked-out commit?

Real Git and a real acceptance file run through the same execution verrun check uses. Which commit proves a task is
answered by the test, because delivery.py has its own tests for that. The unit tests fake the project's build; the
command tests at the end run the real verrun check on the python-project fixture. No model and no provider.
"""
from argparse import Namespace
from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from isolated_git import isolated_git
from verrun import main as app
from verrun import together
from verrun.build_execution import LocalExecution
from verrun.core import VerrunError

ACCEPT = 'import sys, pathlib\nsys.exit(0 if "two" in (pathlib.Path(sys.argv[1]) / "src/b.py").read_text() else 3)\n'
CFG = {"workspace": {"files": [], "prefixes": ["src/"]}, "verrun": {"timeout_seconds": 60, "heartbeat_seconds": 15},
       "tasks": {"F001": {"id": "F001"}, "F002": {"id": "F002"}}}
FIXTURE = Path(__file__).resolve().parent / "fixtures/python-project"


def entry(text, kind="F"):
    return {"kind": kind, "sha256": sha256(text.encode()).hexdigest()}


class Repository(unittest.TestCase):
    def git(self, *words):
        return subprocess.run(["git", *words], cwd=self.root, check=True, capture_output=True, text=True).stdout.strip()

    def save(self, files, remove=()):
        for name, text in files.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        for name in remove:
            self.git("rm", "-q", name)
        self.git("add", "-A")
        self.git("commit", "-qm", "change")
        return self.git("rev-parse", "HEAD")

    def part(self, key, files, prefix="src/"):
        """A finished task whose approved files are committed on top of the current commit."""
        names = [name for name in self.git("ls-files").splitlines() if name.startswith(prefix)]
        base = {"commit": self.git("rev-parse", "HEAD"),
                "manifest": {name: entry((self.root / name).read_text()) for name in names}}
        self.data[key] = {"baseline": base, "edits": files}
        self.tips[key] = self.save(files)


class TogetherTest(Repository):
    @classmethod
    def setUpClass(cls):
        """One finished repository with two parts. Each test works on its own copy of it."""
        cls.enterClassContext(patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}))
        scratch = tempfile.TemporaryDirectory()
        cls.addClassCleanup(scratch.cleanup)
        cls.template = made = cls()
        made.root, made.tips, made.data = Path(scratch.name).resolve() / "project", {}, {}
        made.root.mkdir()
        made.git("init", "-q", "-b", "main", ".")
        with (made.root / ".git/config").open("a") as config:
            config.write("[user]\n\tname = Test\n\temail = test@example.invalid\n")
        made.save({"src/a.py": "a = 0\n", "src/b.py": "b = 0\n", "acceptance/whole.py": ACCEPT, ".gitignore": ".local/\n"})
        made.part("F001", {"src/a.py": "a = 'one'\n"})
        made.part("F002", {"src/b.py": "b = 'two'\n"})

    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve() / "project"
        shutil.copytree(self.template.root, self.root)
        self.tips, self.data = dict(self.template.tips), dict(self.template.data)
        self.builds, self.coverage, self.runs = [], "VERIFIED", []

    def ask(self, keys=("F001", "F002"), path="acceptance/whole.py", cfg=CFG, during=None, *, managed=False):
        def flow(task):
            return Namespace(task=task, data=self.data[task["id"]])

        def build(root, *_, **__):
            self.builds.append(self.git("rev-parse", "HEAD"))
            if during:
                during()
            return {"passed": self.coverage == "VERIFIED", "verification_coverage": {"status": self.coverage}}

        def execute(argv, cwd, *, runner, **options):
            self.runs.append(options["env"])
            return runner(argv, cwd, **options)
        execution = SimpleNamespace(run=execute, scratch=LocalExecution().scratch)
        with patch.object(together.delivery, "verified_delivery", side_effect=lambda flow: self.tips[flow.task["id"]]), \
                patch.object(together.check, "run", side_effect=build), \
                patch.object(together, "Quality", return_value=SimpleNamespace(execution=execution)):
            return together.run(self.root, cfg, self.root / ".local", None, list(keys), path, flow, managed=managed)

    def no(self, found, *wrong):
        self.assertFalse(found["complete"])
        self.assertEqual(sorted(wrong), sorted(name for name, ok in found["answers"].items() if ok is False))
        self.assertIn("NOT COMPLETE", together.text(found))

    def not_run(self, found):
        self.assertEqual((None, None, [], []), (found["answers"]["built"], found["answers"]["accepted"], self.builds,
                                                self.runs))

    def test_only_a_managed_order_can_omit_acceptance_and_still_requires_verified_build(self):
        with self.assertRaises(together.Usage):
            self.ask(path=None)
        with self.assertRaises(together.Usage):
            self.ask(path="", managed=True)
        result = self.ask(path=None, managed=True)
        self.assertTrue(result["complete"])
        self.assertIsNone(result["answers"]["accepted"])
        self.assertIsNone(result["answers"]["locked"])
        self.assertIn("No separate acceptance", together.text(result))
        self.assertEqual(self.builds, [self.tips["F002"]])
        self.coverage = "PARTIAL"
        self.no(self.ask(path=None, managed=True), "built")
        self.assertEqual(self.runs, [])

    def test_managed_order_with_explicit_acceptance_still_requires_owner_check(self):
        self.save({"acceptance/whole.py": "raise SystemExit(1)"})
        self.no(self.ask(managed=True), "locked")
        self.assertEqual(self.builds, [])

    def test_a_whole_delivery_is_complete_after_its_own_build_and_a_clean_environment(self):
        before = self.git("for-each-ref"), self.git("status", "--porcelain")
        with patch.dict(os.environ, {"VERRUN_TOGETHER_SECRET_TOKEN": "s3cret"}):
            found = self.ask()
        self.assertTrue(found["complete"], found)
        self.assertEqual([self.tips["F002"]], self.builds)  # an identical task commit alone is not enough
        self.assertEqual(1, len(self.runs))
        self.assertNotIn("VERRUN_TOGETHER_SECRET_TOKEN", self.runs[0])
        self.assertEqual("1", self.runs[0]["PYTHONNOUSERSITE"])
        self.assertEqual(before, (self.git("for-each-ref"), self.git("status", "--porcelain")))
        self.assertEqual((1, "exit code 0"), (found["version"], found["acceptance_result"]))
        shown = together.text(found)
        self.assertIn("COMPLETE · the 2 listed parts are one delivery", shown)
        self.assertIn("Only the listed tasks and the one acceptance file are checked", shown)

    def test_a_profile_belongs_to_one_part_and_never_grades_the_whole_delivery(self):
        self.data["F002"] = dict(self.data["F002"], strictness={"profile": "strict"})
        found = self.ask()
        self.assertTrue(found["complete"])
        self.assertEqual(found["parts"], self.tips)
        self.assertEqual(list(found["strictness"]), ["F002"])
        self.assertEqual(found["strictness"]["F002"]["claim"], "unverified")
        self.assertIn("F002 strictness: unverified (chosen strict)", together.text(found))

    def test_a_build_without_full_coverage_is_not_built_and_the_acceptance_never_runs(self):
        self.coverage = "UNVERIFIED"
        found = self.ask()
        self.no(found, "built")
        self.assertEqual([], self.runs)
        self.assertIn("UNVERIFIED", together.text(found))

    def test_a_failing_acceptance_is_not_complete_and_its_output_is_not_kept(self):
        self.save({"src/b.py": "b = 'zwei'\n"})
        found = self.ask()
        self.no(found, "accepted")
        self.assertEqual("exit code 3", found["acceptance_result"])

    def test_a_reverted_part_is_named_and_nothing_runs(self):
        self.git("revert", "--no-edit", self.tips["F001"])
        found = self.ask()
        self.no(found, "present")
        self.assertEqual({"F001": ["src/a.py"]}, found["gone"])
        self.not_run(found)

    def test_an_older_part_put_back_over_a_newer_one_is_gone_too(self):
        self.part("F003", {"src/a.py": "a = 'three'\n"})
        self.save({"src/a.py": "a = 'one'\n"})
        with patch.dict(CFG["tasks"], {"F003": {"id": "F003"}}):
            self.assertEqual({"F003": ["src/a.py"]}, self.ask(("F001", "F002", "F003"))["gone"])

    def test_a_later_approved_part_on_the_same_file_is_checked_from_the_earlier_result(self):
        self.part("F003", {"src/a.py": "a = 'three'\n"})
        with patch.dict(CFG["tasks"], {"F003": {"id": "F003"}}):
            self.assertTrue(self.ask(("F001", "F002", "F003"))["complete"])
            found = self.ask(("F003", "F002", "F001"))  # the wrong order: F001 did not start from F003's result
        self.no(found, "present")
        self.assertEqual({"F001": ["src/a.py"]}, found["ambiguous"])

    def test_a_part_that_overwrote_another_without_building_on_it_is_ambiguous(self):
        self.git("checkout", "-q", "-b", "side", self.data["F001"]["baseline"]["commit"])
        self.part("F003", {"src/a.py": "a = 'three'\n"})
        self.git("checkout", "-q", "main")
        self.git("merge", "-q", "-X", "theirs", "--no-edit", "side")
        with patch.dict(CFG["tasks"], {"F003": {"id": "F003"}}):
            found = self.ask(("F001", "F002", "F003"))
        self.no(found, "present")
        self.assertEqual({"F003": ["src/a.py"]}, found["ambiguous"])

    def test_a_deleted_or_mode_changed_approved_file_is_refused(self):
        self.save({}, remove=["src/a.py"])
        self.assertEqual({"F001": ["src/a.py"]}, self.ask()["deleted"])
        self.save({"src/a.py": "a = 'one'\n"})
        os.chmod(self.root / "src/a.py", 0o755)
        self.save({})
        found = self.ask()
        self.no(found, "present")
        self.assertEqual({"F001": ["src/a.py"]}, found["mode"])

    def test_an_emptied_part_is_missing_even_if_the_owners_check_only_reads_another_file(self):
        self.save({"src/a.py": "  \n"})
        found = self.ask()
        self.no(found, "present")
        self.not_run(found)
        self.assertEqual({"F001": ["src/a.py"]}, found["emptied"])

    def test_a_build_that_moves_the_branch_stops_before_acceptance(self):
        with self.assertRaisesRegex(VerrunError, "changed during the check"):
            self.ask(during=lambda: self.tips.update(F001=None))
        self.assertEqual([], self.runs)

    def test_a_slow_acceptance_cannot_emit_heartbeats_into_json(self):
        with patch.object(together, "run_process", wraps=together.run_process) as run:
            found = self.ask()
        self.assertTrue(found["complete"])
        self.assertFalse(run.call_args.kwargs.get("progress", True))
        self.assertEqual("verrun check", found["built_by"])

    def test_checkout_conversion_cannot_replace_the_locked_bytes(self):
        self.save({".gitattributes": "acceptance/whole.py text eol=crlf\n"})
        found = self.ask()
        self.no(found, "accepted")
        self.assertEqual([], self.runs)

    def test_a_later_change_is_built_named_and_does_not_stop_it(self):
        self.save({"src/a.py": "a = 'better'\n"})
        found = self.ask()
        self.assertTrue(found["complete"], found)
        self.assertEqual({"F001": ["src/a.py"]}, found["changed_since"])

    def test_a_moved_branch_or_an_unknown_part_is_not_delivered_and_nothing_runs(self):
        self.tips["F001"] = None  # verified_delivery says no when the branch no longer heads the approved commit
        found = self.ask()
        self.no(found, "delivered")
        self.not_run(found)
        self.tips["F001"] = self.template.tips["F001"]
        found = self.ask(("F001", "F002", "F009"))
        self.no(found, "delivered")
        self.assertEqual(["F009"], found["unregistered"])
        self.assertIn("not registered: F009", together.text(found))

    def test_a_delivery_outside_this_commits_history_is_not_contained(self):
        self.git("reset", "-q", "--hard", self.data["F001"]["baseline"]["commit"])
        self.save({"src/a.py": "a = 'one'\n", "src/b.py": "b = 'two'\n"})
        found = self.ask()
        self.no(found, "contained")
        self.not_run(found)

    def test_an_acceptance_file_that_differs_in_any_baseline_does_not_count(self):
        self.save({"acceptance/whole.py": "raise SystemExit(0)\n"})
        self.no(self.ask(), "locked")
        self.save({"acceptance/whole.py": ACCEPT})  # the same (mode, blob) as every baseline again
        self.assertTrue(self.ask()["answers"]["locked"])
        os.chmod(self.root / "acceptance/whole.py", 0o755)
        self.save({})
        self.builds, self.runs = [], []
        found = self.ask()
        self.no(found, "locked")
        self.not_run(found)

    def test_nested_entry_locks_all_helpers_from_every_baseline(self):
        helper, script = "acceptance/shared/OwnerCheck.java", "acceptance/checks/verify.py"
        self.save({helper: "client", script: "from pathlib import Path\nassert Path('" + helper + "').read_text() == 'client'\n"})
        self.part("F001", {"src/a.py": "a = 'a'\n"})
        self.part("F002", {"src/b.py": "b = 'b'\n"})
        found = self.ask(path=script)
        self.assertTrue(found["complete"], found)
        self.assertIn("3 files under acceptance/", found["scope"])
        self.builds, self.runs = [], []
        self.save({helper: "changed"})
        self.no(self.ask(path=script), "locked")
        self.save({helper: "client"})
        (self.root / helper).chmod(0o755)
        self.save({})
        self.no(self.ask(path=script), "locked")
        self.save({}, remove=[helper])
        self.no(self.ask(path=script), "locked")
        self.save({"acceptance/extra.py": "added"})
        self.no(self.ask(path=script), "locked")
        self.assertEqual((self.builds, self.runs), ([], []))

    def test_checkout_conversion_of_a_helper_stops_before_the_script(self):
        self.save({"acceptance/helper.py": "ok = True\n"})
        self.part("F001", {"src/a.py": "a = 'new'\n"})
        self.save({".gitattributes": "acceptance/helper.py text eol=crlf\n"})
        self.no(self.ask(("F001",)), "accepted")
        self.assertEqual([], self.runs)

    def test_changed_helper_while_building_prevents_owner_execution(self):
        def change():
            (self.root / "acceptance/helper.py").write_text("ok = False\n")
        self.save({"acceptance/helper.py": "ok = True\n"})
        self.part("F001", {"src/a.py": "a = 'new'\n"})
        with self.assertRaisesRegex(VerrunError, "changed during the check"):
            self.ask(("F001",), during=change)
        self.assertEqual([], self.runs)

    def test_even_a_successful_check_cannot_change_or_add_helpers_in_the_clone(self):
        for name in ("helper.py", "extra.py"):
            with self.subTest(name=name):
                self.save({"acceptance/helper.py": "ok = True\n",
                           "acceptance/whole.py": f"from pathlib import Path\nPath('acceptance/{name}').write_text('edit')\n"})
                self.part("F001", {"src/a.py": f"a = '{name}'\n"})
                found = self.ask(("F001",))
                self.no(found, "accepted")
                self.assertIn("changed during execution", found["acceptance_result"])
                self.assertEqual("ok = True\n", (self.root / "acceptance/helper.py").read_text())
                self.assertFalse((self.root / "acceptance/extra.py").exists())

    def test_no_helper_may_be_a_link_or_visible_to_the_writer(self):
        self.save({"acceptance/shared/helper.py": "ok = True\n"})
        cfg = {**CFG, "workspace": {"files": ["acceptance/shared/helper.py"], "prefixes": ["src/"]}}
        with self.assertRaisesRegex(together.Usage, "in the workspace"):
            self.ask(cfg=cfg)
        (self.root / "acceptance/link").symlink_to("shared", target_is_directory=True)
        self.save({})
        with self.assertRaisesRegex(together.Usage, "not an ordinary file"):
            self.ask()
        self.assertEqual([], self.builds)

    def test_root_level_entry_still_locks_just_its_own_file(self):
        self.save({"verify.py": ACCEPT})
        self.part("F001", {"src/a.py": "a = 'new'\n"})
        self.assertTrue(self.ask(("F001",), path="verify.py")["complete"])

    def test_wrong_use_is_told_apart_before_anything_is_read(self):
        for keys, path, said in ((("F001", "F001"), "acceptance/whole.py", "twice"),
                                 (("F1",), "acceptance/whole.py", "not a task ID"),
                                 (("F001",), None, "needs the task IDs"), ((), "acceptance/whole.py", "needs"),
                                 (("F001",), "../whole.py", "relative"), (("F001",), "/tmp/whole.py", "relative"),
                                 (("F001",), "src/b.py", "in the workspace"),
                                 (("F001",), "acceptance/other.py", "not an ordinary file")):
            with self.subTest(keys=keys, path=path), self.assertRaisesRegex(together.Usage, said):
                self.ask(keys, path)
        os.symlink("whole.py", self.root / "acceptance/link.py")
        self.save({})
        with self.assertRaisesRegex(together.Usage, "not an ordinary file"):
            self.ask(path="acceptance/link.py")
        self.assertEqual([], self.builds)

    def test_an_unclean_tree_or_a_running_controller_is_refused_before_anything_runs(self):
        (self.root / "src/a.py").write_text("a = 9\n")
        with self.assertRaisesRegex(VerrunError, "src/a.py"):
            self.ask()
        self.git("checkout", "--", "src/a.py")
        (self.root / "acceptance/whole.py").write_text("raise SystemExit(0)\n")
        with self.assertRaisesRegex(VerrunError, "differs from the last commit"):
            self.ask()
        self.git("checkout", "--", "acceptance/whole.py")
        lock = self.root / ".local/F002/lock"
        lock.parent.mkdir(parents=True)
        with open(lock, "w") as held:
            import fcntl
            fcntl.flock(held, fcntl.LOCK_EX)
            with self.assertRaisesRegex(VerrunError, "F002 is held by a running controller"):
                self.ask()
        self.assertEqual([], self.builds)

    def test_a_change_during_the_check_answers_nothing(self):
        def move():
            self.tips["F001"] = None
        with self.assertRaisesRegex(VerrunError, "changed during the check"):
            self.ask(during=move)
        self.tips["F001"] = self.template.tips["F001"]
        with self.assertRaisesRegex(VerrunError, "changed during the check"):
            self.ask(during=lambda: self.save({"src/c.py": "c = 1\n"}))


class CommandTest(Repository):
    """The command as a person runs it, with the real verrun check of the fixture. No provider is started."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.enterContext(isolated_git(Path(folder.name).resolve() / "home"))
        self.root = Path(folder.name).resolve() / "calc"
        shutil.copytree(FIXTURE, self.root, ignore=shutil.ignore_patterns("build", "__pycache__", "local"))
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Owner")
        self.git("config", "user.email", "owner@example.invalid")
        (self.root / "acceptance").mkdir()
        (self.root / "acceptance/whole.py").write_text(
            "import sys, pathlib\nsys.path.insert(0, str(pathlib.Path(sys.argv[1]) / 'src'))\nimport calc\n"
            "sys.exit(0 if calc.add(2, 3) == 5 else 4)\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "calc as the owner wrote it")
        self.tips, self.data = {}, {}
        self.part("F001", {"src/calc.py": "def add(a, b):\n    return a + b\n\n\ndef double(a):\n    return a * 2\n"})

    def command(self, *flags):
        out, err = StringIO(), StringIO()
        never = AssertionError("check --together called a provider or asked for an answer")

        def tasks(root, cfg):
            cfg["tasks"] = {"F001": {"id": "F001"}}
        with patch("verrun.main.load_tasks", side_effect=tasks), \
                patch("verrun.main.flow_for", side_effect=lambda root, cfg, task, state, args: Namespace(
                    task=task, data=self.data[task["id"]])), \
                patch.object(together.delivery, "verified_delivery", side_effect=lambda flow: self.tips[flow.task["id"]]), \
                patch("verrun.providers.Providers.invoke", side_effect=never), \
                patch("verrun.main.terminal_answer", side_effect=never), redirect_stdout(out), redirect_stderr(err):
            code = app.main(["check", *flags], self.root)
        return code, out.getvalue(), err.getvalue()

    def test_fix_the_checkout_before_asking_for_a_verdict(self):
        (self.root / "src/calc.py").write_text("pass\n")
        code, out, err = self.command("--together", "F001", "--acceptance", "acceptance/whole.py", "--json")
        self.assertEqual((2, ""), (code, out))
        self.assertIn("src/calc.py", err)

    def test_the_command_answers_complete_in_json_and_text_with_exit_codes_0_1_and_2(self):
        code, out, err = self.command("--together", "F001", "--acceptance", "acceptance/whole.py", "--json")
        self.assertEqual(0, code, out + err)
        found = json.loads(out)
        self.assertEqual((True, 1, "exit code 0"), (found["complete"], found["version"], found["acceptance_result"]))
        self.assertNotIn("stdout", out)
        code, out, err = self.command("--together", "F001", "F002", "--acceptance", "acceptance/whole.py")
        self.assertEqual(1, code, out + err)
        self.assertIn("NOT COMPLETE", out)
        self.assertIn("not registered: F002", out)
        code, out, err = self.command("--together", "F001", "F001", "--acceptance", "acceptance/whole.py", "--json")
        self.assertEqual((2, ""), (code, out))
        self.assertIn("listed twice", err)
        code, out, err = self.command("--together", "F001")
        self.assertEqual(2, code)
        self.assertIn("--acceptance FILE", err)

    def test_a_failing_build_is_never_accepted_and_plain_check_is_unchanged(self):
        self.save({"src/calc.py": "def add(a, b):\n    return a + b\n\n\ndef double(a):\n    return a * 3\n"})
        code, out, err = self.command("--together", "F001", "--acceptance", "acceptance/whole.py", "--json")
        found = json.loads(out)
        self.assertEqual((1, False, None), (code, found["answers"]["built"], found["answers"]["accepted"]), err)
        code, out, err = self.command("--json")
        self.assertEqual(1, code)
        self.assertNotIn("answers", json.loads(out))


if __name__ == "__main__":
    unittest.main()
