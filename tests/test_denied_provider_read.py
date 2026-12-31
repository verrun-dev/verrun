"""An empty result after a denied snapshot read is not a retryable schema error."""
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.providers import AntigravityProvider, ProcessResult, failure_kind
import test_auto_run as autorun


def result(**updates):
    end = {"status": "SUCCESS", "response": "",
           "denied_actions": [{"action": "read_file", "display_name": "private details"}], **updates}
    stream = json.dumps({"event": "result", "result": end})
    return AntigravityProvider().parse(ProcessResult(["agy"], 0, 1, stream, ""), "test-model")


class DeniedReadTest(unittest.TestCase):
    def test_empty_result_names_only_the_failure_kind(self):
        answer = result()
        self.assertIsNone(answer.data)
        self.assertEqual(failure_kind(answer.error or ""), "permission")
        self.assertNotIn("private details", answer.error)

    def test_valid_report_survives_an_unrelated_denial(self):
        report = {"report": "complete"}
        for fields in ({"structured_output": report}, {"response": json.dumps(report)}):
            answer = result(**fields)
            self.assertIsNone(answer.error)
            self.assertEqual(answer.data, report)

    def test_no_inference_from_malformed_or_unrelated_fields(self):
        for fields in ({"denied_actions": value} for value in (
                [], None, "read_file", {"action": "read_file"}, [None], [{}], [{"action": "other"}])):
            with self.subTest(fields=fields):
                self.assertIsNone(result(**fields).error)
        self.assertIsNone(result(response="malformed").error)
        self.assertIsNone(result(structured_output={}).error)
        self.assertEqual(result(status="FAILED", error="quota").error, "quota")


class DeniedPlanTest(autorun.AutoRun):
    def test_automatic_planning_does_not_repeat_a_denied_read(self):
        self.providers.detail.update(risk="normal", pipeline="standard")
        original = self.providers.invoke

        def denied(role, *args):
            answer = original(role, *args)
            return result() if role == "planner" else answer

        self.providers.invoke = denied
        code, output = self.auto(*autorun.NEW)
        self.assertNotEqual(code, 0)
        self.assertEqual(self.stages(), ["refine", "plan"], output)
        self.assertIn("permission", output.lower())
        self.assertNotIn("private details", output)
        self.assertFalse(self.committed())
