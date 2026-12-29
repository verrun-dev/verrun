"""Hierarchy and totals are part of the proof, even when suite names contain separators."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.evidence import Counts, InvalidEvidence
from verrun.evidence.inventory import compare, inventory
from verrun.evidence.junit import JUnitParser
from verrun.quality import parsed_cases


def suite(name, body, total=1, failures=0):
    return (f'<testsuite name="{name}" tests="{total}" failures="{failures}" errors="0">'
            f'{body}</testsuite>')


TEST = '<testcase classname="OrderTest" name="total"/>'


class NestedReportTest(unittest.TestCase):
    def parse(self, body):
        return JUnitParser().parse(f'<testsuites>{body}</testsuites>'.encode())

    def test_aggregate_counters_are_verified_but_only_direct_cases_count(self):
        failed = '<testcase name="rejected"><failure message="marked"/></testcase>'
        leaf = suite("inner", failed, failures=1)
        report = self.parse(suite("outer", TEST + leaf, total=2, failures=1))
        self.assertEqual(report.counts, Counts(2, 1))
        self.assertEqual([s.counts for s in report.suites], [Counts(1), Counts(1, 1)])
        self.assertEqual(report.suites[1].cases[0].message, "marked")

    def test_inventory_and_saved_identity_include_every_ancestor(self):
        for case in (TEST, TEST.replace('/>', ' origin="tests/file.py::OrderTest.total"/>')):
            first = suite('a/b', suite('c', case))
            other = suite('a', suite('b/c', case))
            before, after = self.parse(first + other), self.parse(other + other)
            self.assertEqual(len(compare(inventory(before.suites), inventory(after.suites)).missing), 1)
            self.assertNotEqual(*parsed_cases(before))

    def test_no_hidden_or_contradictory_evidence(self):
        child = suite("inner", TEST)
        for body in (suite("outer", child, total=0),
                     suite("outer", child, failures=1),
                     suite("outer", suite("inner", TEST, total=2)),
                     suite("outer", "<properties>" + child + "</properties>", total=0),
                     suite("outer", "<error/>" + child), "<properties>" + child + "</properties>",
                     suite("outer", child + TEST.replace('/>', '><skipped/></testcase>'), total=2)
                     .replace('name="outer"', 'name="outer" skipped="0"'),
                     TEST, suite("outer", TEST.replace('/>', '><flakyFailure/></testcase>')),
                     suite("outer", TEST.replace('/>', '><failure xmlns="hidden"/></testcase>')),
                     suite("outer", TEST.replace('/>', '>' + child + '</testcase>'))):
            with self.subTest(body=body), self.assertRaises(InvalidEvidence):
                self.parse(body)

    def test_binary_runner_requires_matching_owner_and_maps_direct_integration_target(self):
        def parse(owner, suite_name):
            body = suite(suite_name, TEST.replace('OrderTest', owner))
            return JUnitParser(report_identity="binary_name").parse(body.encode())

        identity = parse('shop::order', 'shop::order').suites[0].cases[0].identity
        self.assertEqual(identity.origin, "tests/order.rs::total")
        with self.assertRaises(InvalidEvidence):
            parse('shop::order', 'shop::another')

    def test_binary_name_cannot_be_a_literal_path_or_come_from_two_packages(self):
        def binary(name):
            return suite(name, TEST.replace("OrderTest", name))
        parser = JUnitParser(report_identity="binary_name")
        for body in (binary("tests/order.rs"), binary("shop::sub::order"), binary("shop::order") + binary("other::order")):
            with self.subTest(body=body), self.assertRaises(InvalidEvidence):
                parser.parse(f"<testsuites>{body}</testsuites>".encode())
        other = parser.parse(binary("shop::bin/cli").encode())
        self.assertIsNone(other.suites[0].cases[0].identity.origin)

    def test_depth_overflow_is_a_controlled_rejection(self):
        body = TEST
        for i in range(1200):
            body = suite(str(i), body)
        with self.assertRaises(InvalidEvidence):
            self.parse(body)
