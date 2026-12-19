"""Synthetic test-report contract, no tool execution."""

import hashlib
import json
import tempfile
from unittest.mock import patch
from dataclasses import FrozenInstanceError
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.evidence import Counts, InvalidEvidence
from verrun.evidence.junit import JUnitParser
from verrun.quality import Quality
from verrun.core import Blocked


def suite(cases, *, tests, failures=0, errors=0, skipped=0, name="Example"):
    return (f'<testsuite name="{name}" tests="{tests}" failures="{failures}" '
            f'errors="{errors}" skipped="{skipped}">{cases}</testsuite>')


class EvidenceTest(unittest.TestCase):
    def parse(self, text):
        return JUnitParser().parse(text.encode(), module="shop")

    def test_matches_cases_and_digest_with_no_mutable_values(self):
        text = suite('<testcase classname="a.Example" name="works"/>', tests=1)
        report = self.parse(text)
        self.assertEqual(report.original_sha256, hashlib.sha256(text.encode()).hexdigest())
        self.assertEqual(report.counts, Counts(1))
        case = report.suites[0].cases[0]
        self.assertEqual((case.identity.module, case.identity.classname, case.status), ("shop", "a.Example", "passed"))
        with self.assertRaises(FrozenInstanceError):
            case.status = "error"

    def test_reports_can_contain_multiple_suites_and_duplicate_logical_cases(self):
        text = suite('<testcase name="same" origin="tests/x.py::C.same"/>', tests=1)
        report = self.parse(f'<testsuites tests="2">{text}{text}</testsuites>')
        self.assertEqual(report.counts, Counts(2))
        self.assertEqual(report.suites[0].cases[0].identity.origin, "tests/x.py::C.same")

    def test_rejects_inconsistent_evidence_per_suite_before_summing(self):
        for text in (
                suite('<testcase name="x"/>' * 25, tests=26),
                suite('<testcase name="x"><skipped/></testcase>', tests=1),
                suite('<testcase name="x"><failure/></testcase>', tests=1),
                suite('<testcase name="x"/>', tests=-1),
                suite('<testcase name="x"><failure/><error/></testcase>', tests=1, failures=1, errors=1),
                suite('<error/>', tests=0),
                suite('<testcase name="x" status="notrun"/>', tests=1),
                suite('<testcase name="x" status="passed"><error/></testcase>', tests=1, errors=1),
                suite('<testcase name="x"/>', tests=1).replace('skipped="0"', 'skipped="0" disabled="1"'),
                suite('<testcase name="x"><properties><error/></properties></testcase>', tests=1),
                '<testsuites tests="2">' + suite('<testcase name="x"/>', tests=1) + '</testsuites>',
                '<testsuites>' + suite('<testcase name="x"/>', tests=0) + suite('', tests=1) + '</testsuites>'):
            with self.subTest(text=text), self.assertRaises(InvalidEvidence):
                self.parse(text)

    def test_empty_report_is_valid_only_with_explicit_zero_counts(self):
        self.assertEqual(self.parse('<testsuites tests="0" failures="0" errors="0" skipped="0"/>').counts, Counts())
        for text in ('<testsuites/>', '<testsuites tests="1" failures="0" errors="0" skipped="0"/>',
                     '<!DOCTYPE testsuites [<!ENTITY x "name">]><testsuites/>'):
            with self.subTest(text=text), self.assertRaises(InvalidEvidence):
                self.parse(text)

    def test_consistent_import_and_teardown_errors_remain_errors(self):
        report = self.parse(suite('<testcase classname="a.Example"><error type="ImportError"/></testcase>'
                                  '<testcase name="works"><error type="TeardownError"/></testcase>',
                                  tests=2, errors=2))
        self.assertEqual(report.counts, Counts(2, errors=2))
        self.assertEqual([case.failure_type for case in report.suites[0].cases], ["ImportError", "TeardownError"])


class CollectionTest(unittest.TestCase):
    def test_one_read_supplies_counts_identities_and_both_digests(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            report = root / "build/report.xml"
            report.parent.mkdir()
            secret = "s" + "k-" + "a" * 24
            original = suite(f'<testcase name="{secret}"/>', tests=1).encode()
            report.write_bytes(original)
            evidence = root / "evidence"
            quality = Quality({"quality": {"build_directories": ["build"]}})
            calls = []
            read_bytes = Path.read_bytes

            def mutate(path):
                data = read_bytes(path)
                if path == report:
                    calls.append(path)
                    report.write_bytes(suite('<testcase name="replacement"/>', tests=1).encode())
                return data

            with patch.object(Path, "read_bytes", mutate):
                counts, failures = quality.collect(root, "build/*.xml", evidence, "group")
            self.assertEqual(len(calls), 1)
            self.assertEqual((counts["tests"], failures), (1, []))
            saved = (evidence / "group/report.xml").read_bytes()
            digests = json.loads((evidence / "group.digests.json").read_text())["report.xml"]
            self.assertEqual(digests["original_sha256"], hashlib.sha256(original).hexdigest())
            self.assertEqual(digests["saved_sha256"], hashlib.sha256(saved).hexdigest())
            self.assertNotIn(secret.encode(), saved)
            self.assertNotIn(b"replacement", saved)
            self.assertEqual(quality.cases["group"][0][0]["name"], "[redacted]")

    def test_inconsistent_report_blocks_the_gate(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "build").mkdir()
            (root / "build/report.xml").write_text(suite('<testcase name="x"/>', tests=2))
            quality = Quality({"quality": {"build_directories": ["build"]}})
            with self.assertRaisesRegex(Blocked, "invalid JUnit XML evidence"):
                quality.collect(root, "build/*.xml", root / "evidence", "group")


if __name__ == "__main__":
    unittest.main()
