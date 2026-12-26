"""Read aggregate statistics through the CLI with synthetic saved states only."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import main as app, metrics
from verrun.rules import candidate_digest


def scope(size):
    paths = [f"src/file_{n}.py" for n in range(size - 1)]
    return {"test_files": ["tests/test_calc.py"], "implementation_files": paths, "paths": ["docs/context.md"]}


def delivery():
    data = {"stage": "COMPLETED", "baseline": {"commit": "a" * 40, "fingerprint": "b" * 64},
            "edits": {"src/calc.py": "example\n"}, "autonomy": {}, "engine_commit": {"sha": "c" * 40}}
    candidate = candidate_digest(data)
    binding = {"baseline_commit": "a" * 40, "source_fingerprint": "b" * 64, "diff_hash": candidate}
    data.update(verified_candidate=candidate,
                gates=[{"evidence": "green-evidence-1", "passed": True, "candidate": candidate, "tests": 4}],
                final_review={"verdict": "APPROVED", "binding": binding},
                approvals={"final": {"binding": {**binding, "tested": candidate}}})
    return data


class RecentStatsTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        (self.root / ".verrun").mkdir()
        shutil.copyfile(Path(__file__).parent / "fixtures/python-project/.verrun/verrun.toml",
                        self.root / ".verrun/verrun.toml")
        self.local = self.root / ".verrun/local"

    def save(self, name, **data):
        folder = self.local / name
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "state.json"
        path.write_text(json.dumps(data))
        return path

    def cli(self, *flags):
        out, err = StringIO(), StringIO()
        with patch("subprocess.run", side_effect=AssertionError("unexpected child process")), \
                patch.object(app, "flow_for", side_effect=AssertionError("unexpected workflow")), \
                redirect_stdout(out), redirect_stderr(err):
            code = app.main(["report", *flags], self.root)
        self.assertEqual(code, 0, err.getvalue())
        return out.getvalue()

    def test_last_counts_recent_readable_tasks_by_saved_activity_before_aggregating(self):
        self.save("F001", stage="COMPLETED", events=[{"at": "2025-01-01T15:00:00Z", "to": "COMPLETED"}],
                  refinement=scope(3), runs=[{"stage": "implement", "usage": {"output_tokens": 9}}])
        self.save("F002", stage="PAUSED", runs=[{"stage": "tests", "finished_at": "2025-01-01T16:15:00+01:00"}])
        self.save("F003", stage="CANCELLED", events=[{"at": "2025-01-01T16:30:00+02:00", "to": "BLOCKED"}],
                  refinement=scope(7), runs=[{"stage": "excluded", "usage": {"output_tokens": 1000}}])
        self.save("F004", stage="COMPLETED", engine_commit={"at": "2025-01-02T00:00:00Z"})
        self.save("F005", stage="BLOCKED", events=[{"at": "bad timestamp"}])
        self.save("F006").write_text("not a state")
        before = {p: p.read_bytes() for p in self.local.rglob("*") if p.is_file()}
        result = json.loads(self.cli("--stats", "--last", "3", "--json"))
        self.assertEqual(result["tasks"]["selected"], ["F004", "F002", "F001"])
        self.assertEqual(result["tasks"]["total"], 3)
        self.assertEqual(result["tasks"]["stop_reasons"], {})
        self.assertEqual(result["calls"]["by_stage"], {"implement": 1, "tests": 1})
        self.assertEqual(result["tokens"]["total"]["output"], 9)
        self.assertEqual(result["per_completed"]["calls"], 1)
        self.assertEqual(len(result["unreadable"]), 1)
        self.assertIn("Last 3 tasks by recorded activity: F004, F002, F001", self.cli("--stats", "--last", "3"))
        self.assertEqual(before, {p: p.read_bytes() for p in self.local.rglob("*") if p.is_file()})

    def test_stats_counts_only_recorded_correction_codes_for_the_selected_tasks(self):
        old = self.save("F001", stage="COMPLETED", corrections=1, correction_history=[{"reason": "review"}])
        original = old.read_bytes()
        self.save("F002", stage="PAUSED", corrections=4, correction_history=[
            {"reason_code": "syntax", "earlier_reason_counts": {"review_finding": 1}},
            {"reason_code": "review_finding"}, {"reason_code": "green_failure"}])
        self.save("F003", stage="COMPLETED", events=[{"at": "2026-01-01T15:00:00Z"}],
                  corrections=2, correction_history=[{"reason_code": "green_failure"}, {"reason_code": "unknown"}])
        calls = json.loads(self.cli("--stats", "--json"))["calls"]
        self.assertEqual(calls["corrections"], 7)
        self.assertEqual(calls["by_reason_code"], {"green_failure": 2, "review_finding": 2, "syntax": 1})
        self.assertIn("reason_code (recorded rounds): green_failure 2 · review_finding 2 · syntax 1",
                      self.cli("--stats"))
        recent = json.loads(self.cli("--stats", "--last", "1", "--json"))
        self.assertEqual(recent["calls"]["by_reason_code"], {"green_failure": 1})
        self.assertEqual(old.read_bytes(), original)

    def test_interventions_distinguish_event_counts_task_counts_and_missing_history(self):
        self.save("F001", stage="COMPLETED", autonomy={"takeover": [{"at": "a"}, {"at": "b"}]})
        self.save("F002", stage="PAUSED", autonomy={"takeover": [], "person_correction": ["one"]})
        self.save("F003", stage="CANCELLED")
        result = json.loads(self.cli("--stats", "--json"))["autonomy"]["interventions"]
        self.assertEqual(result["takeover"], {"events": 2, "affected_tasks": 1, "observed_tasks": 2})
        self.assertEqual(result["raised_call_limit"]["observed_tasks"], 0)
        self.assertIn("Takeover: events 2 · tasks affected 1 · tasks with records 2", self.cli("--stats"))

    def test_last_must_be_positive_and_used_with_stats_only(self):
        for flags in (("--stats", "--last", "0"), ("--stats", "--last", "-2"),
                      ("--stats", "--last", "1.5"), ("F001", "--last", "1")):
            with self.subTest(flags=flags), self.assertRaises(SystemExit) as caught:
                self.cli(*flags)
            self.assertEqual(caught.exception.code, 2)

    def test_unknown_time_is_last_and_id_breaks_ties_beyond_three_digits(self):
        for key in ("F999", "F1000"):
            self.save(key, stage="COMPLETED", approvals={"final": {"at": "2026-01-01T00:00:00Z"}})
        self.save("F1001", stage="BACKLOG")
        self.assertEqual(metrics.stats(self.local, last=20)["tasks"]["selected"], ["F1000", "F999", "F1001"])

    def test_completion_rates_use_unique_scope_paths_including_tests_excluding_read_context(self):
        for size in (1, 3, 4, 6, 7):
            detail = scope(size)
            detail["test_files"] *= 2
            self.save(f"F00{size}", stage="COMPLETED" if size in (3, 7) else "PAUSED", refinement=detail)
        self.save("F008", stage="COMPLETED")
        tasks = json.loads(self.cli("--stats", "--json"))["tasks"]
        self.assertEqual(tasks["by_scope"], {"1-3": {"total": 2, "completed": 1, "percent": 50},
                                             "4-6": {"total": 2, "completed": 0, "percent": 0},
                                             "7+": {"total": 1, "completed": 1, "percent": 100}})
        self.assertEqual(tasks["scope_not_recorded"], 1)
        self.assertIn("| 1-3 | 1 | 2 | 50% |", self.cli("--stats"))
        self.assertIsNone(metrics.stats(self.local, last=1)["tasks"]["by_scope"]["1-3"]["percent"])

    def test_stops_are_grouped_across_resumes_without_printing_events_and_each_call_counts_once(self):
        events = [{"to": "BLOCKED", "note": "developer: quota"},
                  {"from": "BLOCKED", "to": "BLOCKED", "note": "developer: quota"},
                  {"to": "PAUSED", "note": "Model call limit reached: 2 of 2 used"},
                  {"to": "BLOCKED", "note": "Correction limit reached; inspect the evidence"},
                  {"to": "FAILED", "note": "refiner: timeout"}, {"to": "BLOCKED", "note": "private text"},
                  {"to": "COMPLETED"}]
        self.save("F001", stage="COMPLETED", events=events,
                  runs=[{"stage": "review"}, {"stage": "review", "failure": "timeout"}, {}])
        self.save("F002", stage="BLOCKED", events=[{"to": "BLOCKED", "note": "tester: quota"}])
        result = self.cli("--stats", "--json")
        self.assertNotIn("private text", result)
        self.assertEqual(json.loads(result)["tasks"]["stop_reasons"],
                         {"quota": 2, "model_call_limit": 1, "correction_limit": 1, "timeout": 1, "other": 1})
        self.assertEqual(json.loads(result)["calls"]["by_stage"], {"review": 2, "unknown": 1})
        text = self.cli("--stats")
        self.assertIn("Model calls by stage: review 2", text)
        self.assertIn("correction limit 1", text)
        self.assertNotIn("private text", text)

    def test_deliveries_and_reverify_attempts_are_separate_even_when_an_adoption_is_also_verified(self):
        manual = {"commit": "d" * 40, "candidate": "e" * 64, "archive": "attempts/1"}
        self.save("F001", **delivery())
        self.save("F002", **delivery(), adoption=manual)
        self.save("F003", stage="COMPLETED", adoption=manual)
        self.save("F004", stage="FINAL_APPROVAL_REQUIRED", adoption=manual)
        self.save("F002/attempts/1", **delivery())  # archived before adoption
        for number, status_key in enumerate(("status", "attempt_status"), start=2):
            self.save(f"F002/attempts/{number}", attempt=number, **{status_key: "VERIFIED"},
                      verified_candidate="e" * 64, approval="NOT_APPROVED", runs=[{"stage": "final-review"}])
        self.save("F002/attempts/4", attempt=4, status="PARKED_HUMAN")
        result = json.loads(self.cli("--stats", "--json"))
        self.assertEqual(result["tasks"]["deliveries"], {"verified": 2, "adopted": 2, "adopted_verified": 1})
        self.assertEqual(result["autonomy"]["autonomous"], 1)
        self.assertEqual(result["tasks"]["verified_attempts"], 2)
        self.assertEqual(result["tasks"]["total"], 4)
        self.assertEqual(result["calls"]["total"], 0)
        self.assertIn("adopted 2 · verified 2 · both 1", self.cli("--stats"))
        self.assertEqual(metrics.stats(self.local, last=1)["tasks"]["verified_attempts"], 0)

    def test_missing_or_stale_evidence_and_symbolic_links_are_never_counted_as_verification(self):
        for index, part in enumerate(("gates", "approvals", "final_review", "verified_candidate", "edits"), 1):
            data = delivery()
            data[part] = None if part != "edits" else {"src/calc.py": "stale"}
            self.save(f"F00{index}", **data)
        outside = self.save("../outside/1", attempt=1, status="VERIFIED", verified_candidate="a" * 64)
        (self.local / "F001/attempts").symlink_to(outside.parent.parent, target_is_directory=True)
        result = metrics.stats(self.local)
        self.assertEqual(result["tasks"]["deliveries"]["verified"], 0)
        self.assertEqual(result["tasks"]["verified_attempts"], 0)
        self.assertEqual(result["tasks"]["completed"], 5)


if __name__ == "__main__":
    unittest.main()
