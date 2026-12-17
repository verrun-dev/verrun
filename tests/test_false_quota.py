"""A failed call is out of quota only when the provider said so: not because a JSON event of its output has the words.

Claude's stream-json output carries a rate_limit_event with every call, and the output also holds what the model
read. Neither makes a failed call a quota stop by itself. Fake agents, fake gates and synthetic output throughout:
no model, no network, no provider CLI.
"""
import json
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest

import test_resilience as resilience
from verrun import views
from verrun.providers import AgentResult, ProcessFailure, ProcessResult
from verrun.workflow import answer, recorded_call

HOUR = 3600
MODEL = {"provider": "claude", "model": "claude-fake"}


def event(status="allowed", five=0.1, seven=0.55, lifts=None, overage="rejected"):
    """A synthetic rate_limit_event line, as Claude writes one with every call."""
    lifts = lifts or int(time.time()) + HOUR
    return json.dumps({"type": "rate_limit_event", "rate_limit_info": {
        "status": status, "resetsAt": lifts, "rateLimitType": "five_hour", "overageStatus": overage,
        "isUsingOverage": False,
        "unifiedWindows": {"five_hour": {"utilization": five, "resetsAt": lifts, "status": "allowed"},
                           "seven_day": {"utilization": seven, "resetsAt": lifts + 72 * HOUR, "status": "allowed"}}}})


def result_event(text):
    return json.dumps({"type": "result", "subtype": "success", "is_error": True, "result": text})


def read_file_event(text):
    """A JSON event that carries a file the model read."""
    return json.dumps({"type": "user", "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "fake-tool", "content": text}]}})


class AnswerTest(unittest.TestCase):
    """workflow.answer inside recorded_call, as Workflow.invoke runs it, with a fake provider."""

    def call(self, lines, stderr="", error=None, code=1):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        run_dir, work = Path(folder.name) / "run", Path(folder.name) / "work"
        run_dir.mkdir()
        work.mkdir()  # recorded_call removes it when the call ends
        result = AgentResult(ProcessResult(["fake"], code, 1.0, "\n".join(lines), stderr), None, None, {}, None, error)
        providers = SimpleNamespace(invoke=lambda role, model, prompt, cwd, schema: result)
        record = {"stage": "implement", "provider": MODEL["provider"]}
        caught = None
        try:
            with recorded_call(run_dir, record, work, MODEL, time.monotonic(), str):
                answer(providers, "developer", MODEL, "Task F900 · implement · prompt", work, None, run_dir, record,
                       None)
        except ProcessFailure as failure:
            caught = failure
        self.assertIsNotNone(caught, "[F065 regression] a call that exits with code 1 must fail")
        return caught, record, run_dir

    def test_an_allowed_event_without_error_text_is_a_process_error(self):
        error, record, run_dir = self.call([event(status="allowed_warning"), '{"type": "system"}'])
        self.assertEqual("process_error", error.kind,
                         "[F065 regression] an allowed rate_limit_event is not a quota refusal")
        self.assertIsNone(getattr(error, "resets_at", None),
                          "[F065 regression] a call that is not out of quota has no time it lifts")
        self.assertEqual("allowed_warning", record["quota"]["status"], "[F065 regression] the quota is still saved")
        self.assertEqual(1, record["exit_code"], "[F065 regression] the exit code is still saved")
        self.assertEqual("process_error", record["failure_kind"], "[F065 regression] the record names the kind")
        self.assertTrue((run_dir / "stdout.log").exists(), "[F065 regression] stdout is still saved")
        saved = json.loads((run_dir / "result.json").read_text())
        self.assertEqual("process_error", saved["failure_kind"], "[F065 regression] result.json names the kind")

    def test_a_connection_error_beside_an_allowed_event_is_a_process_error(self):
        error, _, _ = self.call([event(status="allowed_warning"), result_event("API Error: Connection error.")],
                                error="API Error: Connection error.")
        self.assertEqual("process_error", error.kind,
                         "[F065 regression] a lost connection is not a quota refusal")

    def test_words_inside_a_json_event_the_model_read_are_not_searched(self):
        text = "# Notes\nThe quota and billing settings. Unauthorized users are refused.\n"
        error, _, _ = self.call(['{"type": "system", "subtype": "init"}', read_file_event(text)])
        self.assertEqual("process_error", error.kind,
                         "[F065 regression] words in a file the model read do not decide the kind")

    def test_a_rejected_report_without_words_is_quota_with_the_time_it_lifts(self):
        lifts = int(time.time()) + 2 * HOUR
        error, _, _ = self.call([event(status="rejected", five=1.0, lifts=lifts)])
        self.assertEqual("quota", error.kind, "[F065 regression] a rejected status is a quota refusal")
        self.assertEqual(lifts, getattr(error, "resets_at", None),
                         "[F065 regression] a rejected status shows the time it lifts")

    def test_a_rejected_report_beats_a_conflicting_unknown_model_error(self):
        lifts = int(time.time()) + 2 * HOUR
        error, _, _ = self.call([event(status="rejected", five=1.0, lifts=lifts)],
                                error="unknown model claude-fake")
        self.assertEqual("quota", error.kind,
                         "[F065 regression] a rejected status is quota whatever the words say")

    def test_a_rejected_report_whose_time_has_passed_is_quota_without_a_time(self):
        error, _, _ = self.call([event(status="rejected", five=1.0, lifts=int(time.time()) - 60)])
        self.assertEqual("quota", error.kind, "[F065 regression] a rejected status is a quota refusal")
        self.assertIsNone(getattr(error, "resets_at", None),
                          "[F065 regression] a time that has passed is not shown")

    def test_an_error_text_refusal_beside_an_allowed_event_is_quota_without_a_time(self):
        error, _, _ = self.call([event(status="allowed", lifts=int(time.time()) + 3 * HOUR),
                                 result_event("You've hit your usage limit")],
                                error="You've hit your usage limit")
        self.assertEqual("quota", error.kind, "[F065 regression] the error text still says quota")
        self.assertIsNone(getattr(error, "resets_at", None),
                          "[F065 regression] an allowed status gives no time it lifts")

    def test_a_plain_stdout_line_is_still_searched(self):
        error, _, _ = self.call(['{"type": "system", "subtype": "init"}', "Subscription quota reached"])
        self.assertEqual("quota", error.kind, "[F065 regression] a plain text line of stdout is still searched")

    def test_a_plain_stdout_refusal_counts_when_the_adapter_reports_an_error_with_exit_code_0(self):
        error, _, _ = self.call(['{"type": "system", "subtype": "init"}', "Subscription quota reached"],
                                error="Unsuccessful or missing result", code=0)
        self.assertEqual("quota", error.kind,
                         "[F065 regression] plain stdout is searched for any failed call, also with exit code 0")

    def test_a_json_line_that_is_not_an_object_is_plain_text(self):
        error, _, _ = self.call(['{"type": "system", "subtype": "init"}', json.dumps("Subscription quota reached")])
        self.assertEqual("quota", error.kind, "[F065 regression] only a JSON object counts as an event")

    def test_not_logged_in_on_stderr_beside_an_allowed_event_is_authentication(self):
        error, _, _ = self.call([event(status="allowed_warning")], stderr="Error: not logged in")
        self.assertEqual("authentication", error.kind,
                         "[F065 regression] stderr decides the kind, not the rate_limit_event")


class BreakingStages(resilience.SwitchableStages):
    """Fake agents whose call of one stage on one provider exits with code 1 and the given output, once."""

    def __init__(self):
        super().__init__()
        self.breaks = {}  # (stage, provider): (stdout lines, stderr, error)

    def invoke(self, role, model, prompt, cwd, schema):
        result = super().invoke(role, model, prompt, cwd, schema)
        broken = self.breaks.pop((self.seen[-1][0], model["provider"]), None)
        if broken:
            lines, stderr, error = broken
            result.process.code, result.process.stdout, result.process.stderr = 1, "\n".join(lines), stderr
            result.error = error
        return result


class TaskTest(resilience.Fixture):
    def setUp(self):
        super().setUp()
        self.providers = self.base.providers = BreakingStages()

    def run_until_implement_fails(self, lines, stderr="", error=None):
        """Register F001 and run it until the developer's call on codex exits with code 1."""
        self.providers.breaks[("implement", "codex")] = (lines, stderr, error)
        self.assertEqual(self.cli("new", "bug", "Keep path encoding stable")[0], 0)
        self.assertEqual(self.cli("refine", "F001")[0], 0)
        code, output = self.cli("run", "F001")
        self.assertEqual(code, 1, output)
        return output

    def test_a_failed_call_with_an_allowed_event_fails_and_resume_keeps_the_provider(self):
        output = self.run_until_implement_fails([event(status="allowed_warning", lifts=int(time.time()) + 6 * 24 * HOUR)])
        self.assertEqual("FAILED", self.state()["stage"],
                         f"[F065 regression] a call that failed by chance stops as a process error: {output}")
        self.assertEqual("IMPLEMENTATION", self.state()["resume_stage"], "[F065 regression] the checkpoint is kept")
        self.assertNotIn("out of quota", output, "[F065 regression] the owner is not told the provider is out of quota")
        self.assertIn("continue from the saved checkpoint", output,
                      "[F065 regression] the next step continues from the checkpoint")
        self.assertIn("./verrun resume F001", output, "[F065 regression] the next step is a resume")
        self.assertNotIn("--provider", output, "[F065 regression] the resume keeps the provider")

        code, output = self.cli("resume", "F001")
        self.assertEqual(code, 0, f"[F065 regression] the resume on the same provider goes on: {output}")
        implement = [provider for stage, provider, _ in self.providers.seen if stage == "implement"]
        self.assertEqual(["codex", "codex"], implement, "[F065 regression] the resume calls the same provider")

    def test_a_rejected_report_still_stops_as_quota_until_it_lifts(self):
        lifts = int(time.time()) + HOUR
        output = self.run_until_implement_fails([event(status="rejected", five=1.0, lifts=lifts)])
        self.assertEqual("BLOCKED", self.state()["stage"], f"[F065 regression] a refusal stops as quota: {output}")
        self.assertIn(f"is out of quota until {views.epoch(lifts)}, as it reported", output,
                      "[F065 regression] a rejected status shows the time it lifts")

    def test_an_error_text_refusal_stops_as_quota_without_a_time(self):
        output = self.run_until_implement_fails(
            [event(status="allowed", lifts=int(time.time()) + 6 * 24 * HOUR), result_event("You've hit your usage limit")],
            error="You've hit your usage limit")
        self.assertEqual("BLOCKED", self.state()["stage"], f"[F065 regression] a refusal stops as quota: {output}")
        self.assertIn("codex is out of quota. The checkpoint is saved", output,
                      "[F065 regression] a refusal known from its words is out of quota without a time")
        self.assertNotIn("as it reported", output, "[F065 regression] an allowed status gives no time it lifts")


if __name__ == "__main__":
    unittest.main()
