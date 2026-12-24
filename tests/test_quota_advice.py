"""After a quota stop, the next step names only providers that a call would not be refused on.

views.following must agree with workflow.require_quota: a provider that another task or verrun suggest saw
refuse calls is not offered until the refusal lifts. Everything is synthetic: result.json files in a temporary
local directory, a flow built by hand and a patched clock. No model, provider or process is started.
"""
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import views, workflow
from verrun.providers import ProcessFailure

NOW = 1_800_000_000
EARLIER, LATER = "2027-01-15T07:00:00Z", "2027-01-15T07:30:00Z"
STOPPED = "2027-01-15T07:45:00Z"


class QuotaAdvice(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.local = Path(folder.name)
        spent = {"provider": "claude", "failure_kind": "quota", "finished_at": STOPPED}
        self.flow = SimpleNamespace(
            state=SimpleNamespace(directory=self.local / "F001"),
            pipeline="standard",
            cfg={"providers": {"claude": {}, "codex": {}},
                 "pipelines": {"standard": {"independence": "session"}}},
            task={"id": "F001"},
            data={"stage": "BLOCKED", "runs": [spent],
                  "events": [{"from": "RUN", "to": "BLOCKED", "note": "The writer's call failed: quota"}]})
        self.save("F001/red-1", spent)

    def save(self, folder, record):
        path = self.local / folder / "result.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(record if isinstance(record, str) else json.dumps(record))

    def report(self, folder, status, resets_at, finished_at=EARLIER, provider="codex"):
        self.save(folder, {"provider": provider, "finished_at": finished_at,
                           "quota": {"status": status, "resets_at": resets_at, "windows": {}, "overage": None}})

    def refused(self, provider):
        with patch("time.time", return_value=NOW):
            try:
                workflow.require_quota(self.local, {"provider": provider})
            except ProcessFailure as failure:
                self.assertEqual(failure.kind, "quota")
                return True
        return False

    def step(self):
        with patch("time.time", return_value=NOW):
            step = views.following(self.flow, None)
        offered = [name for name in self.flow.cfg["providers"]
                   if any(f"--provider {name}" in line for line in step["commands"])]
        for name in offered:  # the oracle: nothing is offered that the engine would stop before calling
            self.assertFalse(self.refused(name), name)
        self.assertNotIn("claude", offered)
        return step, offered

    def assert_waits(self, step):
        self.assertIn("wait", step["text"].lower())
        self.assertTrue(step["commands"])
        self.assertTrue(any(" status F001" in line for line in step["commands"]), step["commands"])
        self.assertFalse([line for line in step["commands"] if "--provider" in line])

    def test_no_alternative_and_no_known_reset(self):
        del self.flow.cfg["providers"]["codex"]
        self.assert_waits(self.step()[0])

    def test_waits_for_earliest_known_reset_among_configured_providers(self):
        self.report("F002/green-1", "rejected", NOW + 3600)
        self.report("F001/red-2", "rejected", NOW + 1800, STOPPED, "claude")
        self.report("F003/red-3", "rejected", NOW + 60, STOPPED, "gemini")
        step, _ = self.step()
        self.assert_waits(step)
        self.assertIn(views.epoch(NOW + 1800), step["text"])

    def test_original_provider_reopens_at_its_reset_or_after_a_later_allowance(self):
        del self.flow.cfg["providers"]["codex"]
        for status, reset, date in [("rejected", NOW, STOPPED), ("allowed", None, "2027-01-15T08:00:00Z")]:
            with self.subTest(status=status), patch("time.time", return_value=NOW):
                self.report("F002/later", status, reset, date, "claude")
                step = views.following(self.flow, None)
                self.assertIn("--provider claude", step["commands"][0])
                self.assertFalse(self.refused("claude"))

    def test_free_provider_is_offered(self):
        step, offered = self.step()
        self.assertEqual(offered, ["codex"])
        self.assertTrue(any(" resume F001 --provider codex" in line for line in step["commands"]), step["commands"])
        self.assertNotIn("wait", step["text"].lower())

    def test_refusal_in_another_task_is_not_offered(self):
        self.report("F002/green-1", "rejected", NOW + 3600)
        self.assertTrue(self.refused("codex"))
        step, offered = self.step()
        self.assertEqual(offered, [])
        self.assert_waits(step)

    def test_refusal_in_suggest_is_not_offered(self):
        self.report("suggest/20270115-070000", "rejected", NOW + 3600)
        self.assertTrue(self.refused("codex"))
        step, offered = self.step()
        self.assertEqual(offered, [])
        self.assert_waits(step)

    def test_other_free_provider_keeps_its_command(self):
        self.flow.cfg["providers"]["gemini"] = {}
        self.report("F002/green-1", "rejected", NOW + 3600)
        step, offered = self.step()
        self.assertEqual(offered, ["gemini"])
        self.assertTrue(any(" resume F001 --provider gemini" in line for line in step["commands"]), step["commands"])

    def test_passed_reset_reopens(self):
        self.report("F002/green-1", "rejected", NOW - 1)
        self.assertFalse(self.refused("codex"))
        _, offered = self.step()
        self.assertEqual(offered, ["codex"])

    def test_newer_allowed_report_reopens(self):
        self.report("F002/green-1", "rejected", NOW + 3600, EARLIER)
        self.report("suggest/20270115-073000", "allowed", None, LATER)
        self.assertFalse(self.refused("codex"))
        _, offered = self.step()
        self.assertEqual(offered, ["codex"])

    def test_newer_refusal_closes_again(self):
        self.report("F002/green-1", "allowed", None, EARLIER)
        self.report("suggest/20270115-073000", "rejected", NOW + 3600, LATER)
        self.assertTrue(self.refused("codex"))
        step, offered = self.step()
        self.assertEqual(offered, [])
        self.assert_waits(step)

    def test_invalid_files_are_ignored(self):
        self.save("F002/green-1", "{not json")
        self.save("F003/green-1", json.dumps(["codex", "rejected", NOW + 3600]))
        self.save("suggest/empty", "")
        self.assertFalse(self.refused("codex"))
        _, offered = self.step()
        self.assertEqual(offered, ["codex"])

    def test_invalid_files_do_not_hide_a_refusal(self):
        self.save("F002/green-1", "{not json")
        self.report("F003/green-1", "rejected", NOW + 3600)
        self.assertTrue(self.refused("codex"))
        step, offered = self.step()
        self.assertEqual(offered, [])
        self.assert_waits(step)


if __name__ == "__main__":
    unittest.main()
