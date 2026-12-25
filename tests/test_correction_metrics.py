"""Measurement never infers a cause or a finding ID from the wording of a review."""
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import correction_metrics as metrics
from verrun.log_safety import redact_history


class CorrectionMeasurements(unittest.TestCase):
    def test_combined_reports_keep_new_then_unresolved_even_with_identical_text(self):
        findings = [{"text": "same", "severity": "blocking", "origin": origin}
                    for origin in ("introduced", "unresolved", "missed")]
        findings.insert(1, {"severity": "note", "text": "same"})
        review = {"open_finding_ids": ["SR-001", "SR-002", "CR-001"],
                  "blocking_ids": ["SR-002", "SR-001", "CR-001"], "findings": findings}
        self.assertEqual(metrics.finding_refs({}, review),
                         [{"id": "SR-002", "origin": "introduced"}, {"id": "SR-001", "origin": "unresolved"},
                          {"id": "CR-001", "origin": "missed"}])

    def test_without_detailed_handoffs_lookup_by_id_not_the_position_in_the_report(self):
        data = {"finding_registry": {"final": {"code_reviewer": {"round": 2, "entries": [
            {"id": "CR-001", "first_round": 1}, {"id": "CR-002", "first_round": 2, "origin": "missed"}]}}}}
        review = {"open_finding_ids": ["CR-001", "CR-002"]}
        self.assertEqual(metrics.finding_refs(data, review),
                         [{"id": "CR-001", "origin": "unresolved"}, {"id": "CR-002", "origin": "missed"}])
        self.assertEqual(metrics.finding_refs({}, {"open_finding_ids": ["CR-001"]}),
                         [{"id": "CR-001", "origin": None}])

    def test_failure_identities_ignore_messages_and_deduplicate_within_a_suite(self):
        detail = {"suite": "first", "test": "example", "message": "sensitive"}
        records = [{"failure_details": [detail, detail]}, {"failure_details": [{**detail, "suite": "second"}]}]
        self.assertEqual(metrics.failing_tests(None, records, redact_history),
                         [{"suite": "first", "test": "example"}, {"suite": "second", "test": "example"}])

    def test_partial_or_legacy_measurements_never_hide_the_stop(self):
        for entry in ({"round": 1}, {"measurement_start": "legacy"}, {"measurement_start": {"calls": 2}},
                      {"measurement_start": {"seconds": "unknown"}}):
            flow = SimpleNamespace(data={"correction_history": [entry], "stage": "IMPLEMENTATION"},
                                   calls_made=lambda: 3)
            with self.assertRaisesRegex(ValueError, "original stop"), metrics.measure_advance(flow):
                raise ValueError("original stop")

    def test_pause_and_resume_count_work_once_and_never_charge_owner_waits(self):
        clock = {"active_seconds": 20.0, "active": {"since": 100.0}}
        data = {"timing": clock, "stage": "IMPLEMENTATION", "edits": {"README.md": "text"}}
        flow = SimpleNamespace(data=data, calls_made=lambda: calls,
                               cfg={"file_rules": SimpleNamespace(category=lambda path: "documentation")})
        calls = 4
        with patch("verrun.timing.monotonic", return_value=102.0):
            entry = metrics.start_round(flow, [], metrics.Reason.GREEN, None, None, None, redact_history)
        self.assertEqual(entry["changed_files"]["other"], ["README.md"])
        data["correction_history"] = [entry]
        with self.assertRaises(KeyboardInterrupt), metrics.measure_advance(flow):
            calls += 1
            clock.pop("active")
            clock["active_seconds"] = 25.0
            raise KeyboardInterrupt
        self.assertEqual((entry["calls"], entry["seconds"]), (1, 3.0))
        clock["active"] = {"since": 900.0}
        with patch("verrun.timing.monotonic", return_value=901.5), metrics.measure_advance(flow):
            calls += 1
            data["stage"] = "FINAL_APPROVAL_REQUIRED"
        self.assertEqual((entry["calls"], entry["seconds"]), (2, 4.5))
        self.assertNotIn("measurement_start", entry)


if __name__ == "__main__":
    unittest.main()
