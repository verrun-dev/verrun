"""Plan accounting uses existing report selection and never infers that a revision saved a call."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from verrun import main as app, metrics


def task(revisions=0, stage="COMPLETED", **fields):
    scope = {"implementation_files": ["src/a.py"], "test_files": ["tests/test_a.py"]}
    binding = {"scope": scope, "pipeline": "standard"}
    return {"pipeline": "standard", "plan_revisions": revisions, "stage": stage,
            "approvals": {"baseline": {"binding": binding}, "plan": {"binding": binding}}, **fields}


class PlanMetricsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        (self.root / ".verrun").mkdir()
        shutil.copyfile(ROOT / "tests/fixtures/python-project/.verrun/verrun.toml",
                        self.root / ".verrun/verrun.toml")
        self.local = self.root / ".verrun/local"
        self.local.mkdir(parents=True)

    def save(self, task_id, data):
        folder = self.local / task_id
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "state.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def cli(self, *flags):
        out, err = StringIO(), StringIO()
        with patch("subprocess.run", side_effect=AssertionError("unexpected subprocess")), \
                patch.object(app, "flow_for", side_effect=AssertionError("unexpected workflow")), \
                redirect_stdout(out), redirect_stderr(err):
            code = app.main(["report", *flags], self.root)
        self.assertEqual(code, 0, err.getvalue())
        return out.getvalue()

    def rounds(self):
        return metrics.stats(self.local)["tasks"]["plan_rounds"]

    def test_unrecorded_is_not_zero(self):
        self.assertEqual(self.rounds()["tasks_total"], 0)
        self.save("F001", task(revisions=None))
        self.save("F002", task())
        self.save("F003", task(2, stage="PLAN_REVIEW", approvals={}))
        self.save("F004", task(1, stage="CANCELLED", approvals={}))
        result = self.rounds()
        self.assertEqual(result["outcomes"]["unknown"], 1)
        self.assertEqual(result["outcomes"]["zero_revisions"], 1)
        self.assertEqual(result["outcomes"]["revised"], 2)
        self.assertEqual(result["revisions"]["rounds"], 3)
        self.assertEqual(result["lifecycle"]["cancelled"], 1)
        self.assertEqual(result["budgets"]["missing"], 4)

    def test_reviewers_count_as_calls_but_do_not_multiply_revisions(self):
        started = {"plan": 1, "review": 3, "consolidate": 1, "rereview": 3}
        budget = {"planned": {"plan": 1, "review": 3}, "started": started, "extra": 6}
        old = {"baseline_commit": "old", "source_fingerprint": "a"}
        runs = [{"stage": "consolidate", "binding": old}, {"stage": "consolidate"}]
        runs.extend({"stage": "rereview", "role": role} for role in ("architect", "tester", "security"))
        self.save("F001", task(1, model_calls=budget, runs=runs,
                                 baseline={"commit": "new", "fingerprint": "b"}))
        self.save("F001/attempts/1", task(4))
        rounds = self.rounds()
        self.assertEqual(rounds["revisions"], {"tasks_revised": 1, "rounds": 1, "multi_reviewer_tasks": 1})
        self.assertEqual(rounds["budgets"]["approved_extra_slots"], 6)
        self.assertEqual(rounds["budgets"]["started"]["initial_total"], 4)
        self.assertEqual(rounds["budgets"]["started"]["revision_total"], 4)
        self.assertEqual(rounds["historical_runs"]["revision_total"], 5)
        self.assertEqual(rounds["historical_runs"]["prior_baseline_plan_runs"], 1)

    def test_reset_resume_and_no_plan_do_not_inflate_first_pass(self):
        self.save("F001", task(stage="PAUSED", approvals={}, events=[
            {"to": "PLANNING"}, {"to": "PLAN_APPROVAL_REQUIRED"}, {"to": "REFINED"},
            {"to": "PLANNING"}, {"from": "PAUSED", "to": "PLAN_REVIEW"}, {"to": "CHANGES_REQUIRED"}]))
        self.save("F002", task(stage="CANCELLED", approvals={}, events=[{"from": "BLOCKED", "to": "CANCELLED"}]))
        self.save("F003", task(approvals={}, pipeline="fast"))
        self.save("F004", task(approvals={}, pipeline="local", model_calls={
            "planned": {"implement": 1}, "started": {"implement": 1}, "extra": 0}))
        self.save("F005", task(approvals={}, pipeline="custom"))
        self.save("F006", task(approvals={}, pipeline="fast", events=[{"to": "PLAN_APPROVAL_REQUIRED"}]))
        result = self.rounds()
        self.assertEqual(result["lifecycle"]["new_baseline"], 1)
        self.assertEqual(result["lifecycle"]["resumed"], 1)
        self.assertEqual(result["outcomes"]["no_plan"], 2)
        self.assertEqual(result["outcomes"]["zero_revisions"], 1)
        self.assertEqual(result["outcomes"]["changes_required"], 1)
        self.assertEqual(result["outcomes"]["cancelled_before_plan"], 1)
        self.assertEqual(result["outcomes"]["unknown"], 1)

    def test_malformed_optional_fields_keep_the_rest_of_the_report_and_no_paths_escape(self):
        data = task(revisions=True, events=[{"from": [], "to": "BLOCKED"}], runs=[{"stage": []}],
                    model_calls={"started": []}, scope_extensions=[{"previous": []}])
        self.save("F001", data)
        path = self.save("F002", task(1, model_calls={"planned": {}, "started": {"review": False}, "extra": 4}))
        link = self.local / "F003"
        link.mkdir()
        (link / "state.json").symlink_to(path)
        raw = self.cli("--stats", "--json")
        result = json.loads(raw)
        self.assertEqual(result["tasks"]["total"], 2)
        self.assertEqual(len(result["unreadable"]), 1)
        rounds = result["tasks"]["plan_rounds"]
        self.assertEqual(rounds["budgets"]["malformed"], 2)
        self.assertEqual(rounds["budgets"]["count"], 0)
        self.assertEqual(rounds["outcomes"]["unknown"], 1)
        self.assertNotIn("src/a.py", raw)
        self.assertNotIn("src/a.py", self.cli("--stats"))

    def test_first_approved_files_only_and_no_prediction(self):
        data = task(1)
        old = task()["approvals"]
        data["scope_extensions"] = [{"previous": old}]
        data["approvals"]["baseline"]["binding"]["scope"].update(
            extensions="sha", implementation_files=["a", "b", "c", "d"])
        self.save("F001", data)
        self.save("F002", task())
        self.save("F003", task(1, scope_extensions=[{}]))
        rounds = self.rounds()
        self.assertEqual(rounds["by_initial_scope"]["1-3"], {"revised": 1, "zero_revisions": 1})
        self.assertEqual(rounds["by_initial_scope"]["4-6"]["revised"], 0)
        self.assertEqual(rounds["scope_not_recorded"], 1)
        self.assertNotIn("prior_history", rounds)

    def test_unfinished_runs_and_old_bindings_cannot_claim_a_first_pass_or_current_scope(self):
        self.save("F001", task(runs=[{"stage": "consolidate", "unfinished": True}],
                               model_calls={"planned": {"plan": 1}, "started": {"consolidate": 1}, "extra": 1}))
        self.save("F002", task(1, baseline={"commit": "new", "fingerprint": "new"}))
        result = self.rounds()
        self.assertEqual(result["historical_runs"]["unfinished_plan_runs"], 1)
        self.assertEqual(result["outcomes"]["unknown"], 1)
        self.assertEqual(result["outcomes"]["zero_revisions"], 0)
        self.assertEqual(result["scope_not_recorded"], 1)

    def test_last_limits_json_and_text_without_writing(self):
        for name, day, rev in (("F010", 3, 1), ("F002", 1, 0), ("F009", 2, 1)):
            self.save(name, task(rev, events=[{"at": f"2026-01-0{day}T10:00:00Z"}]))
        before = {p: p.read_bytes() for p in self.local.rglob("*") if p.is_file()}
        result = json.loads(self.cli("--stats", "--last", "2", "--json"))
        self.assertEqual(result["tasks"]["selected"], ["F010", "F009"])
        self.assertEqual(result["tasks"]["plan_rounds"]["tasks_total"], 2)
        self.assertIn("Plan rounds: revised 2 (2 rounds)", self.cli("--stats", "--last", "2"))
        self.assertEqual(before, {p: p.read_bytes() for p in self.local.rglob("*") if p.is_file()})
