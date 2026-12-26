"""Start the public command in fresh interpreters and check imports after the command has run."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from verrun import __version__
from verrun.core import State


# run_module runs the same package entry point as -m while letting us inspect
# sys.modules even when argparse or the entry point exits via SystemExit.
PROBE = """
import runpy, sys
sys.path.insert(0, sys.argv.pop(1))
entry = sys.argv.pop(1)
try:
    if entry == 'module':
        runpy.run_module('verrun', run_name='__main__', alter_sys=True)
    else:
        from verrun.main import run
        run()
finally:
    loaded = {'verrun.workflow', 'verrun.suggest', 'verrun.views'}.intersection(sys.modules)
    if loaded:
        raise AssertionError(f'Unexpected imports: {sorted(loaded)}')
"""


class LightweightReportsTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        shutil.copytree(ROOT / "tests/fixtures/python-project", self.root, dirs_exist_ok=True)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "VERRUN_"))}
        self.env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
        subprocess.run(["git", "init", "-q"], check=True, cwd=self.root, env=self.env)
        local = self.root / ".verrun/local"
        task = local / "tasks/F001"
        task.mkdir(parents=True)
        record = {"id": "F001", "kind": "feature", "priority": "P2", "dependencies": []}
        (task / "intake.json").write_text(json.dumps(record))
        State(local / "F001", record).save()
        suggestion = local / "suggest/run"
        suggestion.mkdir(parents=True)
        (suggestion / "result.json").write_text('{"failure":"timeout"}')

    def command(self, entry, *args, expected=0, request=""):
        done = subprocess.run([sys.executable, "-IB", "-c", PROBE, str(ROOT / "src"), entry, *args],
                              cwd=self.root, env=self.env, input=request, capture_output=True, text=True)
        self.assertEqual(done.returncode, expected, done.stderr)
        return done

    def test_stats_read_saved_tasks_and_suggestions_through_both_entry_points(self):
        for entry in ("console", "module"):
            with self.subTest(entry=entry):
                done = self.command(entry, "report", "--stats", "--json")
                stats = json.loads(done.stdout)
                self.assertEqual(stats["tasks"]["total"], 1)
                self.assertEqual(stats["suggest"], {"calls": 1, "failed": 1, "unreadable": []})

    def test_text_stats_and_invalid_options_use_the_regular_parser(self):
        text = self.command("console", "report", "--stats").stdout
        self.assertIn("Suggest calls: 1, 1 failed", text)
        error = self.command("module", "report", "--stats", "--last", "0", expected=2)
        self.assertIn("--last N requires report --stats and a positive integer", error.stderr)
        self.assertEqual(error.stdout, "")

    def test_queue_preview_reads_registered_tasks_without_running_them(self):
        done = self.command("module", "run-all", "--dry-run", "--json")
        preview = json.loads(done.stdout)
        self.assertTrue(preview["dry_run"])
        self.assertEqual(preview["first_eligible_id"], "F001")
        self.assertEqual(preview["tasks"][0]["stage"], "BACKLOG")

    def test_monitor_can_read_saved_records_without_creating_a_workflow(self):
        state = self.root / ".verrun/local/F001/state.json"
        before = state.read_bytes(), state.stat().st_mtime_ns
        requests = [{"jsonrpc": "2.0", "id": index, "method": name,
                     "params": {} if name == "list" else {"task": "F001"}}
                    for index, name in enumerate(("list", "events", "report"), 1)]
        wire = "".join(json.dumps(request) + "\n" for request in requests)
        done = self.command("module", "serve", "--stdio", "--read-only", request=wire)
        replies = [json.loads(line) for line in done.stdout.splitlines()]
        self.assertEqual([reply["id"] for reply in replies], [1, 2, 3])
        listing, events, report = (reply["result"] for reply in replies)
        self.assertEqual(listing["tasks"][0]["id"], "F001")
        self.assertEqual(events["events"], [])
        self.assertEqual(report["gates"], [])
        self.assertEqual(before, (state.read_bytes(), state.stat().st_mtime_ns))

    def test_version_does_not_load_task_execution(self):
        self.assertEqual(self.command("console", "--version").stdout.strip(), f"verrun {__version__}")


if __name__ == "__main__":
    unittest.main()
