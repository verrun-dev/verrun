"""Local deterministic process and environment isolation regressions."""

from pathlib import Path
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.core import Blocked
from verrun.providers import ProcessResult, run_process
from verrun.quality import Quality


class CheckIsolationTest(unittest.TestCase):
    def test_unattended_candidate_check_is_refused_before_starting_a_process(self):
        quality = Quality({"quality": {}, "verrun": {}})
        quality.attended = False
        with patch("verrun.quality.run_process") as run:
            with self.assertRaisesRegex(Blocked, "Unattended candidate checks"):
                quality.process(["python3", "-V"], Path("."), Path("."), "CHECK")
            run.assert_not_called()

    def test_each_check_gets_new_home_and_tmp_and_no_python_user_site(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            quality = Quality({"quality": {}, "verrun": {"timeout_seconds": 10, "heartbeat_seconds": 1}})
            environments = []

            def run(argv, cwd, **kwargs):
                env = kwargs["env"]
                home, tmp = Path(env["HOME"]), Path(env["TMPDIR"])
                self.assertTrue(home.is_dir() and tmp.is_dir())
                self.assertNotEqual(home, tmp)
                self.assertFalse(home.is_relative_to(workspace))
                self.assertFalse(tmp.is_relative_to(workspace))
                self.assertEqual(env["PYTHONNOUSERSITE"], "1")
                self.assertTrue(kwargs["quiescent"])
                environments.append((home, tmp))
                return ProcessResult(argv, 0, 0.0, "", "")

            with patch("verrun.quality.run_process", side_effect=run):
                for name in ("RED", "GREEN"):
                    quality.process(["python3", "-V"], workspace, workspace / "logs", name)
            self.assertEqual(len(set(path for group in environments for path in group)), 4)
            self.assertTrue(all(not path.exists() for group in environments for path in group))

    def test_python_usercustomize_in_original_home_does_not_reach_a_check(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            home, work = root / "original-home", root / "work"
            home.mkdir()
            work.mkdir()
            env = {**os.environ, "HOME": str(home)}
            env.pop("PYTHONNOUSERSITE", None)
            env.pop("PYTHONUSERBASE", None)
            site = subprocess.check_output([sys.executable, "-c", "import site; print(site.getusersitepackages())"],
                                           cwd=work, env=env, text=True).strip()
            site = Path(site)
            self.assertTrue(site.is_relative_to(home))
            site.mkdir(parents=True)
            (site / "usercustomize.py").write_text("print('fixture-usercustomize')\n")
            quality = Quality({"quality": {}, "verrun": {"timeout_seconds": 10, "heartbeat_seconds": 1}})
            with patch.dict(os.environ, {"HOME": str(home)}):
                result, _ = quality.process([sys.executable, "-c", "print('test output')"], work,
                                            root / "logs", "CHECK")
            self.assertEqual(result.stdout, "test output\n")
            self.assertEqual(result.code, 0)

    def test_successful_leader_with_running_descendant_is_blocked(self):
        # The descendant waits for a signal, not a particular scheduling delay.
        spawn = ("import subprocess,sys; subprocess.Popen([sys.executable,'-c','import signal; signal.pause()'],"
                 "stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)")
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(Blocked, "background processes remained"):
                run_process([sys.executable, "-c", spawn], Path(directory), label="fixture", timeout=10,
                            progress=False, quiescent=True)


if __name__ == "__main__":
    unittest.main()
