"""The subscription limits a provider reports with a call: kept with the call, shown in status, and obeyed.

Claude's stream-json output carries a rate_limit_event with every call. Verrun reads it from the output it
already has: no extra model call, no credential, no other program. Fake agents and gates throughout.
"""
import json
import time
import unittest

import test_resilience as resilience
from verrun import views
from verrun.metrics import exhausted, latest_quota, reported_quota

HOUR = 3600


def event(status="allowed", five=0.27, seven=0.43, lifts=None, overage="rejected"):
    lifts = lifts or int(time.time()) + HOUR
    return json.dumps({"type": "rate_limit_event", "rate_limit_info": {
        "status": status, "resetsAt": lifts, "rateLimitType": "five_hour", "overageStatus": overage,
        "isUsingOverage": False,
        "unifiedWindows": {"five_hour": {"utilization": five, "resetsAt": lifts, "status": status},
                           "seven_day": {"utilization": seven, "resetsAt": lifts + 72 * HOUR, "status": "allowed"}}}})


class ReadingTest(unittest.TestCase):
    def test_the_last_event_of_a_call_is_kept_with_its_windows(self):
        output = "\n".join(['{"type": "system"}', event(five=0.1), "not json", event(five=0.27), '{"type": "result"}'])
        quota = reported_quota(output)
        self.assertEqual(quota["status"], "allowed")
        self.assertEqual(quota["windows"]["five_hour"]["used"], 0.27)
        self.assertEqual(quota["windows"]["seven_day"]["used"], 0.43)
        self.assertEqual(quota["overage"], "rejected")

    def test_a_call_without_an_event_reports_nothing(self):
        for output in ("", '{"type": "result"}', "plain text", '{"type": "rate_limit_event"}'):
            self.assertIsNone(reported_quota(output), output)

    def test_a_figure_that_is_not_a_number_is_unknown_and_never_zero(self):
        broken = json.loads(event())
        broken["rate_limit_info"]["unifiedWindows"]["five_hour"]["utilization"] = True
        del broken["rate_limit_info"]["unifiedWindows"]["seven_day"]["utilization"]
        windows = reported_quota(json.dumps(broken))["windows"]
        self.assertIsNone(windows["five_hour"]["used"])
        self.assertIsNone(windows["seven_day"]["used"])

    def test_only_a_refusal_with_a_reset_still_ahead_counts_as_exhausted(self):
        now = int(time.time())
        refused = reported_quota(event(status="rejected", lifts=now + HOUR))
        self.assertEqual(exhausted(refused, now), now + HOUR)
        self.assertIsNone(exhausted(reported_quota(event(status="rejected", lifts=now - 1)), now), "already lifted")
        self.assertIsNone(exhausted(reported_quota(event()), now), "allowed")
        self.assertIsNone(exhausted(None, now), "nothing known")

    def test_only_explicit_rejection_with_a_future_reset_blocks_calls(self):
        for status in ("allowed_warning", "unknown"):
            with self.subTest(status=status):
                self.assertIsNone(exhausted({"status": status, "resets_at": 101}, 100))
        self.assertIsNone(exhausted({"status": "rejected"}, 100))
        self.assertIsNone(exhausted({"status": "rejected", "resets_at": 100}, 100))

    def test_the_latest_report_per_provider_wins(self):
        runs = [{"provider": "claude", "finished_at": "2026-12-12T10:00:00+00:00", "quota": {"status": "allowed"}},
                {"provider": "claude", "finished_at": "2026-12-12T11:00:00+00:00", "quota": {"status": "rejected"}},
                {"provider": "codex", "finished_at": "2026-12-12T12:00:00+00:00"}]
        latest = latest_quota(runs)
        self.assertEqual(set(latest), {"claude"}, "a provider that reported nothing is not listed as free")
        self.assertEqual(latest["claude"]["status"], "rejected")


class ReportingStages(resilience.SwitchableStages):
    """Fake agents whose output carries a rate_limit_event, as Claude's does."""

    def __init__(self):
        super().__init__()
        self.reports = {}  # stage: the event line its output carries

    def invoke(self, role, model, prompt, cwd, schema):
        result = super().invoke(role, model, prompt, cwd, schema)
        stage = json.loads(result.process.stdout).get("stage")
        if stage in self.reports:
            result.process.stdout = self.reports[stage] + "\n" + result.process.stdout
        return result


class TaskTest(resilience.Fixture):
    def setUp(self):
        super().setUp()
        self.providers = self.base.providers = ReportingStages()

    def test_status_shows_the_limits_the_last_call_reported_and_when(self):
        self.providers.reports["refine"] = event(five=0.27, seven=0.43)
        self.assertEqual(self.cli("new", "bug", "Keep path encoding stable")[0], 0)
        self.assertEqual(self.cli("refine", "F001")[0], 0)
        runs = [json.loads(path.read_text()) for path in (self.root / ".verrun/local/F001").glob("*/result.json")]
        (refine,) = [run for run in runs if run["stage"] == "refine"]
        self.assertEqual(refine["quota"]["windows"]["five_hour"]["used"], 0.27)
        code, output = self.cli("status", "F001")
        self.assertEqual(code, 0, output)
        line = next(line for line in output.splitlines() if "5 h 27% used" in line)
        self.assertIn(f"{refine['provider']}:", line)
        self.assertIn("7 days 43% used", line)
        self.assertIn("extra usage off", line)
        self.assertIn("from its call at 20", line, "an old figure says how old it is")

    def test_a_provider_that_said_it_refuses_calls_is_not_called_again_before_its_reset(self):
        lifts = int(time.time()) + 2 * HOUR
        self.providers.reports["refine"] = event(status="rejected", five=1.0, lifts=lifts)
        self.assertEqual(self.cli("new", "bug", "Keep path encoding stable")[0], 0)
        self.assertEqual(self.cli("refine", "F001")[0], 0)
        refiner = self.providers.seen[-1][1]
        made = len(list((self.root / ".verrun/local/F001").glob("*/result.json")))

        # The plan comes next and runs on the refiner's provider (codex), which said it refuses calls.
        code, output = self.cli("run", "F001")
        self.assertEqual(self.state()["stage"], "BLOCKED", output)
        self.assertIn(f"is out of quota until {views.epoch(lifts)}, as it reported", output)
        self.assertIn("nothing switches to paid usage", output)
        self.assertNotIn(f"--provider {refiner}", output, "the provider that refuses calls is not offered")
        self.assertIn("./verrun resume F001 --provider claude", output)
        stopped_on = [stage for stage, provider, _ in self.providers.seen[1:] if provider == refiner]
        self.assertEqual(stopped_on, [], "no call was started on the provider that refuses calls")
        later = len(list((self.root / ".verrun/local/F001").glob("*/result.json")))
        self.assertEqual(later - made, len(self.providers.seen) - 1, "only calls that started are recorded")

    def test_a_reset_that_has_passed_lets_the_task_go_on(self):
        self.providers.reports["refine"] = event(status="rejected", lifts=int(time.time()) - 60)
        self.assertEqual(self.cli("new", "bug", "Keep path encoding stable")[0], 0)
        self.assertEqual(self.cli("refine", "F001")[0], 0)
        code, output = self.cli("run", "F001")
        self.assertNotIn("out of quota", output)


if __name__ == "__main__":
    unittest.main()
