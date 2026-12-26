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
        # The registry keeps a resolved finding in front, so the open IDs and the entries are not in step.
        data = {"finding_registry": {"final": {"code_reviewer": {"round": 3, "entries": [
            {"id": "CR-001", "first_round": 1, "status": "resolved"},
            {"id": "CR-002", "first_round": 2, "status": "open", "origin": "missed"},
            {"id": "CR-003", "first_round": 3, "status": "open", "origin": "introduced"}]}}}}
        # The report lists the new blocker before the unresolved one, so its order differs from the open IDs too.
        review = {"open_finding_ids": ["CR-002", "CR-003"],
                  "findings": [{"text": "new", "severity": "blocking", "origin": "introduced"},
                               {"text": "old", "severity": "blocking", "origin": "unresolved"}]}
        self.assertEqual(metrics.finding_refs(data, review),
                         [{"id": "CR-002", "origin": "unresolved"}, {"id": "CR-003", "origin": "introduced"}])
        self.assertEqual(metrics.finding_refs({}, {"open_finding_ids": ["CR-001"]}),
                         [{"id": "CR-001", "origin": None}])

    def test_a_registry_of_an_unknown_shape_gives_no_origin_and_never_stops_the_correction(self):
        review = {"open_finding_ids": ["CR-001", "CR-002"]}
        known = {"id": "CR-002", "first_round": 2, "origin": "missed"}
        for registry in (None, [], {"final": None}, {"final": {"code_reviewer": None}},
                         {"final": {"code_reviewer": {"round": 2, "entries": None}}},
                         {"final": {"code_reviewer": {"round": 2, "entries": ["CR-001", {"first_round": 1},
                                                                             {"id": ["CR-001"], "first_round": 1}]}}}):
            with self.subTest(registry=registry):
                self.assertEqual(metrics.finding_refs({"finding_registry": registry}, review),
                                 [{"id": "CR-001", "origin": None}, {"id": "CR-002", "origin": None}])
        # A round nobody recorded cannot say whether a finding was carried over. The other entries keep theirs.
        for slot in ({"entries": [{"id": "CR-001", "first_round": 1}, known]},
                     {"round": "2", "entries": [{"id": "CR-001", "first_round": 1}, known]}):
            with self.subTest(slot=slot):
                self.assertEqual(metrics.finding_refs({"finding_registry": {"final": {"code_reviewer": slot}}}, review),
                                 [{"id": "CR-001", "origin": None}, {"id": "CR-002", "origin": None}])
        for first in ({"id": "CR-001"}, {"id": "CR-001", "first_round": None}, {"id": "CR-001", "first_round": True}):
            with self.subTest(first=first):
                slot = {"round": 2, "entries": [first, known]}
                self.assertEqual(metrics.finding_refs({"finding_registry": {"final": {"code_reviewer": slot}}}, review),
                                 [{"id": "CR-001", "origin": None}, {"id": "CR-002", "origin": "missed"}])

    def test_finding_ids_of_an_unknown_shape_name_no_finding_and_never_stop_the_correction(self):
        registry = {"final": {"code_reviewer": {"round": 2, "entries": [{"id": "CR-001", "first_round": 1}]}}}
        data = {"finding_registry": registry}
        for stored in (None, 5, True, "CR-001", {"CR-001": 1}, [{"id": "CR-001"}], [["CR-001"]], ["CR-001", 1]):
            with self.subTest(open_finding_ids=stored):
                self.assertEqual(metrics.finding_refs(data, {"open_finding_ids": stored}), [])
            # Without usable report IDs the open IDs still find their origin in the registry.
            with self.subTest(blocking_ids=stored):
                review = {"blocking_ids": stored, "open_finding_ids": ["CR-001"],
                          "findings": [{"text": "old", "severity": "blocking", "origin": "missed"}]}
                self.assertEqual(metrics.finding_refs(data, review), [{"id": "CR-001", "origin": "unresolved"}])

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
