"""The report shows the delivery stops and the suggestion reuse a task state recorded, and nothing for older states."""
import json
from pathlib import Path
import sys
import unittest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS / "src"))

from verrun import metrics
from verrun.suggest import REUSE_REASONS

AT = "2026-01-01T00:00:00+00:00"
RECORD = ".verrun/local/suggest/suggest-refiner-1/result.json"
OLD_TEXT = """\
- Task base: c0ffee · pipeline fast
- Engine: not measured
- Policy: not measured
- Active time: not measured · model time 0.0 s (sum across calls)
- Waiting for approval now: not measured · extra-call questions in total: not measured · scope, plan and final \
approvals in total: not measured
- Model calls: 0, 0 failed · 0 saved results and 0 build checks reused, not counted · corrections 0, test corrections 0

- Changed files: not measured, no candidate yet"""


def stop(state, files=0):
    return {"at": AT, "phase": "startup", "state": state, "files": files}


def measure(**extra):
    data = {"task_id": "T1", "pipeline": "fast", "stage": "BACKLOG", "baseline": {"commit": "c0ffee"}, "runs": [],
            "corrections": 0, "events": [], "approvals": {}, **extra}
    # No candidate, so the file rules are never asked.
    return metrics.benchmark(data, {"active_seconds": None, "approval_wait_seconds": None}, None, None)


class ReportInterventionsTest(unittest.TestCase):
    def new_lines(self, **extra):
        """The lines the recorded keys add. Every line of an older state is still there, in the same order."""
        lines, old = metrics.benchmark_lines(measure(**extra)), OLD_TEXT.split("\n")
        added = [line for line in lines if line not in old]
        self.assertEqual([line for line in lines if line in old], old)
        return added

    def test_a_state_of_an_older_engine_renders_as_before(self):
        result = measure()
        self.assertEqual("\n".join(metrics.benchmark_lines(result)), OLD_TEXT)
        self.assertIsNone(result["delivery_stops"])
        self.assertIsNone(result["suggest_reuse"])

    def test_one_blocked_stop_is_shown(self):
        self.assertEqual(self.new_lines(delivery_stops=[stop("blocked", 3)]),
                         ["- Stopped before a model call, no verified local commit possible: 1 (1 blocked, 0 unknown)"])

    def test_blocked_and_unknown_stops_are_counted_apart(self):
        self.assertEqual(self.new_lines(delivery_stops=[stop("blocked", 3), stop("unknown"), stop("blocked", 1)]),
                         ["- Stopped before a model call, no verified local commit possible: 3 (2 blocked, 1 unknown)"])

    def test_a_reused_suggestion_names_its_record(self):
        self.assertEqual(self.new_lines(suggest_reuse={"reused": True, "record": RECORD}),
                         [f"- Recorded suggestion: reused for the refinement, no model call · `{RECORD}`"])

    def test_every_refused_reuse_says_why(self):
        for reason, text in REUSE_REASONS.items():
            with self.subTest(reason=reason):
                self.assertEqual(self.new_lines(suggest_reuse={"reused": False, "reason": reason}),
                                 [f"- Recorded suggestion: not reused, {text}"])

    def test_a_reason_of_another_engine_version_does_not_stop_the_report(self):
        self.assertEqual(self.new_lines(suggest_reuse={"reused": False, "reason": "later"}),
                         ["- Recorded suggestion: not reused, the reason is not known to this version"])

    def test_the_json_holds_counts_and_the_reason_code(self):
        refused = measure(delivery_stops=[stop("blocked", 3), stop("unknown")],
                          suggest_reuse={"reused": False, "reason": "source"})
        shown = json.loads(json.dumps(refused))
        self.assertEqual(shown["delivery_stops"], {"total": 2, "blocked": 1, "unknown": 1})
        self.assertEqual(shown["suggest_reuse"], {"reused": False, "record": None, "reason": "source"})
        reused = measure(suggest_reuse={"reused": True, "record": RECORD})
        self.assertEqual(reused["suggest_reuse"], {"reused": True, "record": RECORD, "reason": None})


if __name__ == "__main__":
    unittest.main()
