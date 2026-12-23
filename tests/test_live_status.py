"""Stage summaries are read-only, use task calls and adapt to the actual route."""
import io
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_auto_run as automatic
from verrun import live_status, progress, ui, views
from verrun.workflow import Workflow


class StageSummaryTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.directory = Path(folder.name)
        self.flow = SimpleNamespace(root=self.directory, state=SimpleNamespace(directory=self.directory),
                                    data={"stage": "IMPLEMENTATION", "approvals": {"baseline": {}}},
                                    task={"id": "F001", "title": "Keep order totals", "test_files": ["a.py"]},
                                    planned=lambda: False, call_limit=8)
        for name in ("calls_made", "preserve_route"):
            setattr(self.flow, name, getattr(Workflow, name).__get__(self.flow))

    def test_steps_skip_inapplicable_work_and_never_claim_earlier_steps_passed(self):
        flow = self.flow
        self.assertEqual(live_status.route(flow), ("5/8 · Implementation", "GREEN check → Final review → Final approval"))
        flow.task["verification"] = "preserve"
        flow.data["stage"] = "TEST_IMPLEMENTATION"
        self.assertEqual(live_status.route(flow)[0], "3/7 · Characterisation tests")
        flow.task["test_files"] = []
        self.assertIsNone(live_status.route(flow))
        flow.data["stage"] = "IMPLEMENTATION"
        self.assertEqual(live_status.route(flow)[0], "3/6 · Implementation")
        flow.planned = lambda: True
        flow.data["stage"] = "CHANGES_REQUIRED"
        self.assertEqual(live_status.route(flow)[0], "4/9 · Plan revision")
        flow.data["stage"] = "BLOCKED"
        flow.data["resume_stage"] = "IMPLEMENTATION"
        self.assertIsNone(live_status.route(flow))

    def test_call_count_includes_interrupted_and_excludes_reuse(self):
        self.flow.data.update(reused=["refine"], corrections=1, timing={"active_seconds": 41})
        for folder, record in (("a", {"provider": "fake", "usage": {"input_tokens": 1234, "output_tokens": 0}}),
                               ("b", {"provider": "fake", "unfinished": True})):
            (self.directory / folder).mkdir()
            (self.directory / folder / "result.json").write_text(json.dumps(record))
        result = live_status.usage(self.flow)
        for part in ("2/8 started", "41s active", "corrections 1", "1,234 input / 0 output", "usage unreported"):
            self.assertIn(part, result)
        self.flow.call_limit = None
        self.assertIn("2 started", live_status.usage(self.flow))

    def test_status_and_final_report_drop_skipped_checks_too(self):
        data = {"stage": "REFINED", "approvals": {"baseline": {}},
                "refinement": {"test_files": [], "verification": "green"}}
        done, current, left = views.progress(data, planned=False)
        self.assertEqual(current, "Implementation")
        self.assertEqual(done, ["Refine", "Scope approval"])
        data["stage"] = "COMPLETED"
        self.assertEqual(views.progress(data, planned=False), (done + [current] + left, None, []))
        data["refinement"]["test_files"] = ["one.py"]
        steps = views.progress(data, planned=False)[0]
        self.assertIn("Tests", steps)
        self.assertNotIn("RED check", steps)

    def test_narrow_terminal_no_colour_safe_title_and_no_duplicate_block(self):
        self.flow.task["title"] = "Safe\n\x1b[31m sk-1234567890123456 " + "more " * 25
        show = live_status.reporter(self.flow)
        with patch.object(ui, "terminal", return_value=True), patch.object(ui, "in_ci", return_value=False), \
                patch.object(ui, "width", return_value=48), patch.dict(os.environ, NO_COLOR="1"), \
                patch.object(progress, "say") as say:
            show()
            show()
            say.assert_called_once()
            text = say.call_args.args[0]
            self.assertIn("[F001] Safe", text)
            self.assertIn("…", text)
            self.assertNotIn("sk-", text)
            self.assertNotIn("\x1b", text)
            self.assertTrue(all(len(line) <= 48 for line in text.splitlines()))
            self.flow.data["stage"] = "GREEN_VERIFICATION"
            show()
            self.assertEqual(say.call_count, 2)

    def test_no_work_on_pipes_json_ci_or_dumb_terminal(self):
        with patch.object(sys, "stdout", io.StringIO()), patch.object(live_status, "usage") as usage:
            live_status.reporter(self.flow)()
            with patch.object(sys.stdout, "isatty", return_value=True):
                with patch.dict(os.environ, TERM="dumb"):
                    live_status.reporter(self.flow)()
                with patch.dict(os.environ, CI="true", TERM="xterm"):
                    live_status.reporter(self.flow)()
                with patch.object(ui, "in_ci", return_value=False):
                    live_status.reporter(self.flow, quiet=True)()
            usage.assert_not_called()


class LiveRunTest(automatic.AutoRun):
    def test_stage_hook_reports_real_task_calls_and_preserves_delivery(self):
        with patch.object(ui, "terminal", return_value=True), patch.object(ui, "in_ci", return_value=False):
            code, output = self.auto(*automatic.NEW)
        self.assertEqual(code, 0, output)
        self.assertIn("Now    Refine", output)
        self.assertIn("Now    5/8 · Implementation", output)
        self.assertIn("Now    8/8 · Final approval", output)
        self.assertIn("Task calls 4/", output)
        self.assertTrue(self.committed())
        self.assertEqual(self.stages(), ["refine", "tests", "implement", "final-review"])
