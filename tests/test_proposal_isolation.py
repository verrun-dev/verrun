"""A proposal extension cannot mutate the interpreter that calls it."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class ProposalIsolationTest(unittest.TestCase):
    def test_extensions_run_only_in_disposable_interpreter(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            shutil.copytree(ROOT / "src/verrun", root / "verrun", ignore=shutil.ignore_patterns("__pycache__"))
            extension = root / "verrun/technologies/example.py"
            extension.write_text(
                'import sys\n'
                'sys.modules["verrun_extension_marker"] = sys\n'
                '__all__ = ["recognise"]\nORDER = 99\n'
                'BUILD_SCRIPT_LANGUAGES = ((".example", "Example build"),)\n'
                'def recognise(root, names, read, project, tracked):\n    return None\n')
            script = (
                'import sys,json; sys.path.insert(0,sys.argv[1]); '
                'from verrun import main,proposal_runtime; '
                'print(json.dumps([proposal_runtime.script_language("build.example"), '
                '"verrun_extension_marker" in sys.modules, '
                '[name for name in sys.modules if name.startswith("verrun.technologies.")]]))')
            done = subprocess.run([sys.executable, "-IB", "-c", script, str(root)],
                                  capture_output=True, text=True, timeout=30)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual(json.loads(done.stdout), ["Example build", False, []])


if __name__ == "__main__":
    unittest.main()
