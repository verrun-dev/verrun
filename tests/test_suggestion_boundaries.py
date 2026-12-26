"""A saved suggestion can be counted and explained without loading a new search."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC))


class SuggestionRecordsTest(unittest.TestCase):
    def test_reports_read_real_records_without_loading_the_command_or_workflow(self):
        # A fresh interpreter also catches imports hidden inside stats() or start_lines().
        probe = """
import json, sys
sys.path.insert(0, sys.argv[1])
from verrun import metrics
calls = metrics.stats(sys.argv[2])["suggest"]
lines = metrics.start_lines({"delivery_stops": None, "suggest_reuse": {"reused": False, "reason": "source"}})
print(json.dumps([calls, lines, sorted(name for name in sys.modules if name.startswith("verrun."))]))
"""
        with tempfile.TemporaryDirectory() as local:
            folder = Path(local) / "suggest" / "run"
            folder.mkdir(parents=True)
            (folder / "result.json").write_text('{"failure": "timeout"}', encoding="utf-8")
            output = subprocess.check_output([sys.executable, "-IB", "-c", probe, str(SRC), local], text=True)
        calls, lines, loaded = json.loads(output)
        self.assertEqual(calls, {"calls": 1, "failed": 1, "unreadable": []})
        self.assertIn("the commit or the source files changed", lines[0])
        self.assertFalse({"verrun.main", "verrun.workflow", "verrun.suggest", "verrun.views"}.intersection(loaded))


if __name__ == "__main__":
    unittest.main()
