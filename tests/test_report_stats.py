"""report --stats: totals over the saved state of every task, and report ID that only reads.

Every state.json here is synthetic and written by the test. No model, network or provider CLI is used.
"""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import shutil
import unittest
from unittest.mock import patch

import test_resilience as resilience
import test_verrun as legacy
from verrun import main as app
from verrun import metrics, views
from verrun.core import Blocked, json_sha, sha
from verrun.workflow import Workflow

FIELDS = tuple(metrics.TOKEN_FIELDS)
COUNTS = ("total", "completed", "completed_without_stop", "blocked", "paused", "cancelled", "other")
AT = "2026-01-01T00:00:00+00:00"


def run(role, provider, usage=None, *, failed=False):
    """One synthetic model call as saved in state.json runs."""
    record = {"stage": "IMPLEMENTATION", "role": role, "provider": provider, "seconds": 1.0,
              "started_at": AT, "finished_at": AT}
    if usage is not None:
        record["usage"] = usage
    if failed:
        record["failure"] = "timeout"
    return record


def saved(stage, *, runs=(), stops=(), corrections=None, test_corrections=None, active=None):
    """A synthetic task state. A value left at None is not recorded at all, so it stays unknown."""
    targets = [*stops, stage] if stage != "BACKLOG" else list(stops)
    data = {"stage": stage, "pipeline": "default", "approvals": {}, "runs": list(runs),
            "events": [{"from": "BACKLOG", "to": to, "at": AT, "note": "synthetic"} for to in targets]}
    if corrections is not None:
        data["corrections"] = corrections
    if test_corrections is not None:
        data["red_corrections"] = test_corrections
    if active is not None:
        data["timing"] = {"active_seconds": active}
    return data


class StatsFixture(resilience.Fixture):
    def setUp(self):
        super().setUp()
        self.local = self.root / ".verrun/local"

    def fresh(self):
        """An empty local area, so only the synthetic tasks of the test are there."""
        if self.local.exists():
            shutil.rmtree(self.local)
        self.local.mkdir(parents=True)

    def write(self, name, data):
        folder = self.local / name
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "state.json").write_text(json.dumps({"task_id": name, **data}, indent=2))

    def call(self, *argv):
        """The real CLI with fake agents and gates; stdout and stderr kept apart."""
        self.providers.subscription = True
        build = lambda root, cfg, task, state, args: Workflow(root, cfg, task, state, self.providers, self.gates)
        out, err = StringIO(), StringIO()
        with patch("verrun.main.flow_for", side_effect=build), patch("verrun.main.terminal_confirm", return_value=True), \
                patch("verrun.main.model_confirm", return_value=True), \
                patch("verrun.main.terminal_answer", return_value="\n"), redirect_stdout(out), redirect_stderr(err):
            code = app.main(list(argv), self.root)
        return code, out.getvalue(), err.getvalue()

    def stats(self):
        code, out, err = self.call("report", "--stats", "--json")
        self.assertEqual(code, 0, out + err)
        return json.loads(out)

    def stats_text(self):
        code, out, err = self.call("report", "--stats")
        self.assertEqual(code, 0, out + err)
        return out

    def assertPart(self, actual, expected):
        for key, value in expected.items():
            self.assertEqual(actual[key], value, key)


class StatsTotalsTest(StatsFixture):
    def setUp(self):
        super().setUp()
        self.fresh()
        self.write("S001", saved("COMPLETED", runs=[run("developer", "codex", {"output_tokens": 100}),
                                                     run("developer", "codex", failed=True)],
                                 corrections=1, test_corrections=0, active=10.0))
        self.write("S002", saved("COMPLETED", stops=["PAUSED"], runs=[run("reviewer", "claude", {"output_tokens": 50})],
                                 corrections=0, test_corrections=1, active=20.0))
        self.write("S003", saved("BLOCKED", runs=[run("developer", "codex")], corrections=0, test_corrections=0,
                                 active=5.0))
        self.write("S004", saved("PAUSED", corrections=0, test_corrections=0, active=1.0))
        self.write("S005", saved("CANCELLED", runs=[run("developer", "codex", {"output_tokens": 30}),
                                                     run("reviewer", "claude", failed=True)],
                                 corrections=2, test_corrections=1, active=7.5))
        self.write("S006", saved("FAILED", runs=[run("developer", "codex")], corrections=0, test_corrections=0,
                                 active=2.0))
        self.write("S007", saved("BACKLOG", corrections=0, test_corrections=0, active=0.0))

    def test_counts_every_outcome_and_the_total_is_the_sum_of_the_parts(self):
        tasks = self.stats()["tasks"]
        self.assertEqual({key: tasks[key] for key in COUNTS},
                         {"total": 7, "completed": 2, "completed_without_stop": 1, "blocked": 1, "paused": 1,
                          "cancelled": 1, "other": 2})
        self.assertEqual(tasks["total"], sum(tasks[key] for key in ("completed", "blocked", "paused", "cancelled",
                                                                     "other")))

    def test_calls_corrections_and_time_include_the_cancelled_task(self):
        result = self.stats()
        self.assertPart(result["calls"], {"total": 7, "failed": 2, "corrections": 3, "corrections_missing_tasks": 0,
                                          "test_corrections": 2, "test_corrections_missing_tasks": 0})
        self.assertAlmostEqual(result["time"]["active_seconds"], 45.5)
        self.assertEqual(result["time"]["active_missing_tasks"], 0)

    def test_tokens_per_provider_role_and_total_count_every_task(self):
        tokens = self.stats()["tokens"]
        self.assertPart(tokens["by_provider"]["codex"], {"calls": 5, "calls_with_usage": 2, "missing_calls": 3,
                                                         "output": 130, "input": None})
        self.assertPart(tokens["by_provider"]["claude"], {"calls": 2, "calls_with_usage": 1, "missing_calls": 1,
                                                          "output": 50})
        self.assertPart(tokens["by_role"]["developer"], {"calls": 5, "output": 130, "missing_calls": 3})
        self.assertPart(tokens["by_role"]["reviewer"], {"calls": 2, "output": 50, "missing_calls": 1})
        self.assertPart(tokens["total"], {"calls": 7, "calls_with_usage": 3, "missing_calls": 4, "output": 180,
                                          "input": None, "thinking": None, "cache_read": None, "cache_write": None})

    def test_each_completed_task_has_its_calls_output_and_active_time(self):
        completed = {entry["task"]: entry for entry in self.stats()["completed"]}
        self.assertEqual(set(completed), {"S001", "S002"}, "a cancelled task is never counted as delivered")
        self.assertPart(completed["S001"], {"calls": 2, "output_tokens": 100, "output_missing_calls": 1,
                                            "active_seconds": 10.0})
        self.assertPart(completed["S002"], {"calls": 1, "output_tokens": 50, "output_missing_calls": 0,
                                            "active_seconds": 20.0})

    def test_the_output_says_a_task_delivered_by_hand_is_not_recorded(self):
        self.assertIn("by hand", self.stats()["note"].lower())
        self.assertIn("by hand", self.stats_text().lower())


class StatsCostTest(StatsFixture):
    def test_the_cost_per_completed_task_includes_the_tasks_that_delivered_nothing(self):
        self.fresh()
        used = {"output_tokens": 100}
        self.write("C001", saved("COMPLETED", runs=[run("developer", "codex", used)] * 2, corrections=0, active=10.0))
        self.write("C002", saved("COMPLETED", runs=[run("developer", "codex", used)], corrections=0, active=20.0))
        self.write("C003", saved("CANCELLED", runs=[run("developer", "codex", used), run("developer", "codex")],
                                 corrections=0, active=31.0))
        self.assertEqual(self.stats()["per_completed"],
                         {"calls": 2.5, "output_tokens": 200, "output_missing_calls": 1, "active_seconds": 30.5,
                          "active_missing_tasks": 0})
        self.assertIn("Per completed task, with the cost of every task counted: 2.5 calls · output tokens 200 "
                      "(not recorded for 1 call) · active time 30.5 s", self.stats_text())

    def test_without_a_completed_task_there_is_no_cost_per_completed_task(self):
        self.fresh()
        self.write("C001", saved("CANCELLED", runs=[run("developer", "codex", {"output_tokens": 1})], corrections=0,
                                 active=1.0))
        self.assertIsNone(self.stats()["per_completed"])
        self.assertNotIn("Per completed task", self.stats_text())

    def test_a_field_one_provider_never_reports_is_counted_as_missing_for_its_calls(self):
        self.fresh()
        self.write("C001", saved("COMPLETED", corrections=1, runs=[
            run("developer", "codex", {"output_tokens": 5, "cached_input_tokens": 7}),
            run("developer", "claude", {"output_tokens": 5, "cache_creation_input_tokens": 9}), run("tester", "claude")]))
        found = self.stats()["tokens"]
        self.assertPart(found["by_provider"]["codex"], {"cache_read": 7, "cache_write": None, "missing_calls": 0})
        self.assertPart(found["by_provider"]["codex"]["missing"], {"output": 0, "cache_read": 0, "cache_write": 1})
        self.assertPart(found["by_role"]["developer"]["missing"], {"output": 0, "cache_read": 1, "cache_write": 1})
        self.assertEqual(found["total"]["missing"],
                         {"input": 3, "output": 1, "thinking": 3, "cache_read": 2, "cache_write": 2})
        self.assertIn("Not recorded, so not counted: input 3 calls · output 1 call · thinking 3 calls · "
                      "cache read 2 calls · cache write 2 calls", self.stats_text())

    def test_the_corrections_say_that_a_new_baseline_starts_their_count_again(self):
        self.fresh()
        self.write("C001", saved("COMPLETED", runs=[run("developer", "codex")], corrections=1))
        self.assertIn("Since the latest baseline of each task: corrections 1 · test corrections 0", self.stats_text())
        self.assertIn("baseline", self.stats()["calls"]["corrections_note"])

    def test_each_kind_of_stop_counts_and_a_file_of_a_wrong_shape_is_named(self):
        self.fresh()
        for number, stop in enumerate(("BLOCKED", "PAUSED", "REFINED"), 1):
            self.write(f"C00{number}", saved("COMPLETED", stops=[stop], corrections=0))
        self.write("C004", saved("COMPLETED", runs=[{"role": "developer", "provider": ["codex"]}], corrections=0))
        self.write("C005", saved("COMPLETED", corrections=0, active=float("nan")))
        (self.local / "C006").mkdir()
        (self.local / "C006/state.json").write_bytes(b"\xff\xfe{")
        (self.local / "C007").mkdir()
        (self.local / "C007/state.json").symlink_to(self.local / "C001/state.json")
        result = self.stats()
        self.assertPart(result["tasks"], {"total": 4, "completed": 4, "completed_without_stop": 2})
        self.assertIsNone(result["time"]["active_seconds"])
        self.assertEqual([Path(item["path"]).parent.name for item in result["unreadable"]], ["C004", "C006", "C007"])

    def test_a_value_nobody_recorded_has_no_cost_per_completed_task(self):
        self.fresh()
        self.write("C001", saved("COMPLETED", runs=[run("developer", "codex")], corrections=0))
        self.assertEqual(self.stats()["per_completed"],
                         {"calls": 1.0, "output_tokens": None, "output_missing_calls": 1, "active_seconds": None,
                          "active_missing_tasks": 1})


class StatsUnknownTest(StatsFixture):
    def test_an_unknown_value_beside_a_known_one_is_the_known_sum_with_a_missing_count(self):
        # stats reads exactly data["runs"] of each saved state.json and no result.json. collect_runs rebuilds
        # runs from the call records (workflow.py:940), so a real saved state may differ from this synthetic one.
        self.fresh()
        self.write("U001", saved("COMPLETED", runs=[run("developer", "codex", {"output_tokens": 40, "input_tokens": 10}),
                                                     run("reviewer", "claude")],
                                 test_corrections=1, active=12.0))
        self.write("U002", saved("BLOCKED", runs=[run("reviewer", "claude", {"input_tokens": 5})], corrections=2))
        result = self.stats()
        tokens = result["tokens"]
        self.assertPart(tokens["by_provider"]["codex"], {"calls": 1, "calls_with_usage": 1, "missing_calls": 0,
                                                         "output": 40, "input": 10})
        self.assertPart(tokens["by_provider"]["claude"], {"calls": 2, "calls_with_usage": 1, "missing_calls": 1,
                                                          "output": None, "input": 5})
        self.assertPart(tokens["by_role"]["developer"], {"calls": 1, "calls_with_usage": 1, "missing_calls": 0})
        self.assertPart(tokens["by_role"]["reviewer"], {"calls": 2, "calls_with_usage": 1, "missing_calls": 1})
        self.assertPart(tokens["total"], {"calls": 3, "calls_with_usage": 2, "missing_calls": 1, "output": 40,
                                          "input": 15, "thinking": None})
        for level in (*tokens["by_provider"].values(), *tokens["by_role"].values(), tokens["total"]):
            self.assertEqual(level["missing_calls"], level["calls"] - level["calls_with_usage"])
        # U002 has no counter of test corrections: the engine saves it from the first one on, so there were none.
        self.assertPart(result["calls"], {"total": 3, "corrections": 2, "corrections_missing_tasks": 1,
                                          "test_corrections": 1, "test_corrections_missing_tasks": 0})
        self.assertEqual(result["time"], {**result["time"], "active_seconds": 12.0, "active_missing_tasks": 1})
        completed = {entry["task"]: entry for entry in result["completed"]}
        self.assertPart(completed["U001"], {"calls": 2, "output_tokens": 40, "output_missing_calls": 1,
                                            "active_seconds": 12.0})

    def test_a_value_nobody_recorded_is_null_never_zero(self):
        self.fresh()
        self.write("V001", saved("COMPLETED", runs=[run("developer", "codex")]))
        result = self.stats()
        self.assertPart(result["calls"], {"total": 1, "corrections": None, "corrections_missing_tasks": 1,
                                          "test_corrections": None, "test_corrections_missing_tasks": 1})
        self.assertPart(result["time"], {"active_seconds": None, "active_missing_tasks": 1})
        self.assertPart(result["tokens"]["total"], {"calls": 1, "calls_with_usage": 0, "missing_calls": 1,
                                                    **{name: None for name in FIELDS}})
        self.assertPart(result["completed"][0], {"task": "V001", "calls": 1, "output_tokens": None,
                                                 "output_missing_calls": 1, "active_seconds": None})
        self.assertIn("not measured", self.stats_text())


class StatsEmptyTest(StatsFixture):
    def assertNothing(self, result):
        self.assertEqual({key: result["tasks"][key] for key in COUNTS}, {key: 0 for key in COUNTS})
        self.assertPart(result["calls"], {"total": 0, "failed": 0})
        self.assertEqual(result["tokens"]["by_role"], {})
        self.assertEqual(result["tokens"]["by_provider"], {})
        self.assertPart(result["tokens"]["total"], {name: None for name in FIELDS})
        self.assertIsNone(result["time"]["active_seconds"])
        self.assertEqual(result["completed"], [])
        self.assertEqual(result["unreadable"], [])

    def test_no_local_area_at_all_gives_zero_counts_and_null_tokens(self):
        self.fresh()
        shutil.rmtree(self.local)
        self.assertNothing(self.stats())
        self.stats_text()
        self.assertNothing(json.loads(json.dumps(metrics.stats(self.local))))

    def test_an_empty_local_area_gives_zero_counts_and_null_tokens(self):
        self.fresh()
        self.assertNothing(self.stats())
        result = metrics.stats(self.local)
        lines = metrics.stats_lines(result)
        self.assertTrue(all(isinstance(line, str) for line in lines))
        self.assertIn("by hand", "\n".join(lines).lower())


class StatsUnreadableTest(StatsFixture):
    def test_an_unreadable_state_file_is_named_and_skipped(self):
        self.fresh()
        self.write("S001", saved("COMPLETED", runs=[run("developer", "codex")], corrections=0, test_corrections=0,
                                 active=3.0))
        (self.local / "S002").mkdir()
        (self.local / "S002/state.json").write_text("{not json")
        (self.local / "S003").mkdir()
        (self.local / "S003/state.json").write_text("[]")
        (self.local / "S004").mkdir()
        (self.local / "S004/notes.txt").write_text("no state here\n")
        result = self.stats()
        named = [str(entry["path"]) for entry in result["unreadable"]]
        self.assertEqual(len(named), 2, named)
        self.assertTrue(any("S002" in path for path in named), named)
        self.assertTrue(any("S003" in path for path in named), named)
        self.assertFalse(any("S004" in path for path in named), "a folder without state.json is ignored")
        self.assertEqual(result["tasks"]["total"], 1)
        self.assertEqual(result["tasks"]["completed"], 1)
        self.assertEqual(result["calls"]["total"], 1)
        text = self.stats_text()
        self.assertIn("S002", text)
        self.assertIn("S003", text)
        self.assertNotIn("S004", text)


class StatsJsonTest(StatsFixture):
    def test_the_json_is_one_document_with_every_section(self):
        self.fresh()
        self.write("S001", saved("CANCELLED", runs=[run("developer", "codex", {"output_tokens": 7})], corrections=0,
                                 test_corrections=0, active=1.0))
        code, out, err = self.call("report", "--stats", "--json")
        self.assertEqual(code, 0, out + err)
        result = json.loads(out)
        self.assertIsInstance(result, dict)
        for key in ("tasks", "calls", "tokens", "time", "completed", "unreadable", "note"):
            self.assertIn(key, result)
        for key in ("by_role", "by_provider", "total"):
            self.assertIn(key, result["tokens"])
        self.assertEqual(result["tasks"]["cancelled"], 1)
        self.assertEqual(result["completed"], [], "a cancelled task is never counted as delivered")
        self.assertEqual(result["tokens"]["total"]["output"], 7, "the cost of a cancelled task counts")


class StatsRefusalTest(StatsFixture):
    def test_report_needs_exactly_one_of_a_task_id_and_stats(self):
        for argv in (("report",), ("report", "F001", "--stats"), ("report", "--stats", "--json", "F001")):
            with self.subTest(argv=argv):
                out, err = StringIO(), StringIO()
                with redirect_stdout(out), redirect_stderr(err), self.assertRaises(SystemExit) as caught:
                    app.main(list(argv), self.root)
                self.assertEqual(caught.exception.code, 2)
                self.assertEqual(out.getvalue(), "")


class ReportReadsOnlyTest(StatsFixture):
    def cancelled_after_a_source_change(self):
        self.run_until_codex_quota()
        code, out, err = self.call("cancel", "F001")
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.state()["stage"], "CANCELLED")
        self.assertTrue(self.state()["approvals"], "the task was approved before it was cancelled")
        (self.root / legacy.PROD_PATH).write_text("changed after the task was cancelled\n")

    def history(self):
        folder = self.local / "F001/history"
        return sorted(path.name for path in folder.glob("*.json")) if folder.is_dir() else []

    def assertReadsOnly(self):
        state_file = self.local / "F001/state.json"
        before, saved_state, history = state_file.read_bytes(), self.state(), self.history()
        code, out, err = self.call("report", "F001")
        self.assertEqual(code, 0, out + err)
        self.assertNotIn("Needs a new baseline approval", out)
        self.assertIn("Cancelled at", out)
        code, out, err = self.call("report", "F001", "--json")
        self.assertEqual(code, 0, out + err)
        document = json.loads(out)
        self.assertTrue(document["status"].startswith("Cancelled"), document["status"])
        self.assertEqual(document["stage"], "CANCELLED")
        self.assertEqual(state_file.read_bytes(), before, "reporting never writes the saved state")
        after = self.state()
        self.assertEqual(after["stage"], "CANCELLED")
        self.assertEqual(after["approvals"], saved_state["approvals"])
        self.assertEqual(after.get("stale"), saved_state.get("stale"))
        self.assertEqual(after["events"], saved_state["events"])
        self.assertNotIn("BLOCKED", [event["to"] for event in after["events"][len(saved_state["events"]):]])
        self.assertEqual(self.history(), history, "no state archive is written")

    def test_report_of_a_cancelled_task_after_a_source_change_only_reads(self):
        self.cancelled_after_a_source_change()
        self.assertReadsOnly()

    def test_report_of_a_cancelled_stale_task_says_cancelled(self):
        self.cancelled_after_a_source_change()
        state_file = self.local / "F001/state.json"
        state_file.write_text(json.dumps({**self.state(), "stale": True}, indent=2))
        self.assertReadsOnly()

    def test_only_a_cancelled_stale_task_changes_its_headline(self):
        self.assertTrue(views.headline({"stage": "CANCELLED", "stale": True}).startswith("Cancelled"))
        self.assertEqual(views.headline({"stage": "PAUSED", "stale": True}), "Needs a new baseline approval")
        self.assertEqual(views.headline({"stage": "BLOCKED", "stale": True}), "Needs a new baseline approval")

    def test_a_report_that_fails_or_is_interrupted_leaves_the_task_where_it_was(self):
        self.cancelled_after_a_source_change()
        state_file = self.local / "F001/state.json"
        before = state_file.read_bytes()
        with patch("verrun.main.views.report_markdown", side_effect=Blocked("Missing local artifact: candidate.diff")):
            with self.assertRaises(Blocked):  # the installed command prints it and exits with 1
                self.call("report", "F001")
        self.assertEqual(state_file.read_bytes(), before, "an error in the report is not a stop of the task")
        with patch("verrun.main.views.report_markdown", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.call("report", "F001")
        self.assertEqual(state_file.read_bytes(), before, "and neither is a Ctrl-C")

    def test_changes_that_were_not_verified_are_not_measured_against_a_changed_source(self):
        self.run_until_codex_quota()
        state_file = self.local / "F001/state.json"
        data = self.state()
        path = self.root / legacy.PROD_PATH
        data["edits"] = {legacy.PROD_PATH: path.read_text() + "one line more\n"}
        state_file.write_text(json.dumps(data))
        row = f"| `{legacy.PROD_PATH}` | 1 | 0 |"
        self.assertIn(row, self.call("report", "F001")[1])
        self.assertIsNotNone(json.loads(self.call("report", "F001", "--json")[1])["benchmark"]["files"])
        path.write_text("another text\n")
        code, out, err = self.call("report", "F001")
        self.assertEqual(code, 0, out + err)
        self.assertNotIn(f"| `{legacy.PROD_PATH}` |", out, "the difference from today's file is not the candidate's")
        self.assertEqual(out.count("not measured, the source of these files changed after the baseline"), 2)
        self.assertIsNone(json.loads(self.call("report", "F001", "--json")[1])["benchmark"]["files"])

    def test_a_verified_candidate_is_still_measured_after_a_source_change(self):
        self.run_until_codex_quota()
        data, path = self.state(), self.root / legacy.PROD_PATH
        data["edits"] = {legacy.PROD_PATH: path.read_text() + "one line more\n"}
        patch_text = f"--- a/{legacy.PROD_PATH}\n+++ b/{legacy.PROD_PATH}\n@@ -1 +1,2 @@\n a\n+one line more\n"
        (self.local / "F001/candidate.diff").write_text(patch_text)
        data["exported_diff"] = {"path": "candidate.diff", "sha256": sha(patch_text.encode())}
        data["verified_candidate"] = json_sha({"baseline": data["baseline"]["fingerprint"],
                                               "edits": data["edits"]})
        (self.local / "F001/state.json").write_text(json.dumps(data))
        path.write_text("another text\n")
        code, out, err = self.call("report", "F001")
        self.assertEqual(code, 0, out + err)
        self.assertIn(f"| `{legacy.PROD_PATH}` | 1 | 0 |", out, "its diff was saved with the checks")
        self.assertNotIn("the source of these files changed", out)

    def test_a_paused_task_after_a_source_change_is_sent_to_a_new_baseline(self):
        self.run_until_codex_quota()
        self.assertEqual(self.call("pause", "F001")[0], 0)
        (self.root / legacy.PROD_PATH).write_text("another text\n")
        code, out, err = self.call("report", "F001")
        self.assertEqual(code, 0, out + err)
        self.assertIn("Needs a new baseline approval", out)
        self.assertIn("--baseline", out)


if __name__ == "__main__":
    unittest.main()
