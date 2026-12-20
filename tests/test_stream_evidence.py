"""Synthetic reports from native test runners."""
import hashlib
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.evidence import Counts, InvalidEvidence
from verrun.evidence.go_json import GoTestJsonParser
from verrun.evidence.trx import TrxParser


def stream(*events, package="demo/order"):
    return b"".join(json.dumps({"Package": package, "Action": action,
                               **({"Test": rest[0]} if rest else {}),
                               **({"Output": rest[1]} if len(rest) == 2 else {})}).encode() + b"\n"
                    for action, *rest in events)


class EventTest(unittest.TestCase):
    def test_fresh_identity_includes_package_and_not_test_failure_output(self):
        prefix = stream(("start",), ("run", "TestOrder"))
        fail = stream(("output", "TestOrder", "    cart_test.go:13: [T001] expected"), ("fail", "TestOrder"), ("fail",))
        parser = GoTestJsonParser(source_prefix="demo")
        report = parser.parse(prefix + fail)
        self.assertEqual(report.original_sha256, hashlib.sha256(prefix + fail).hexdigest())
        case = report.suites[0].cases[0]
        self.assertEqual(case.failure_origin, "order/cart_test.go::TestOrder")
        self.assertIn("[T001]", case.message)
        self.assertEqual(report.counts, Counts(1, 1))
        passed = parser.parse(prefix + stream(("pass", "TestOrder"), ("pass",)))
        self.assertEqual(case.identity, passed.suites[0].cases[0].identity)

    def test_interleaved_packages_and_parallel_tests(self):
        first = stream(("start",), ("run", "TestOrder"), ("pause", "TestOrder"))
        second = stream(("start",), ("run", "TestOrder"), ("skip", "TestOrder"), ("pass",), package="demo/cart")
        last = stream(("cont", "TestOrder"), ("pass", "TestOrder"), ("pass",))
        parsed = GoTestJsonParser().parse(first + second + last)
        self.assertEqual(parsed.counts, Counts(2, skipped=1))
        self.assertEqual({s.name for s in parsed.suites}, {"demo/order", "demo/cart"})

    def test_build_and_package_failures_without_a_test_are_errors(self):
        for data in (stream(("start",), ("fail",)), b'{"Action":"build-fail","ImportPath":"demo/order"}\n',
                     stream(("start",), ("run", "TestOrder"), ("pass", "TestOrder"), ("fail",))):
            with self.subTest(data=data):
                self.assertEqual(GoTestJsonParser().parse(data).counts.errors, 1)

    def test_unknown_contradictory_or_incomplete_stream_is_not_evidence(self):
        first = stream(("start",), ("run", "Test"))
        for data in (b"", first, first + stream(("pass",)), first + stream(("fail", "Test"), ("pass",)),
                     first + stream(("run", "Test")), first + stream(("pass", "Test"), ("pass", "Test"), ("pass",)),
                     first + stream(("pass", "Other"), ("pass",)), stream(("start",), ("pass",), ("pass",)),
                     first + b'{"Action":"fail","Action":"pass","Package":"demo/order","Test":"Test"}\n'
                     + stream(("pass",)), first + b'{"Action":[]}', first + b'invalid',
                     stream(("start",), ("skip",), package="demo/../../other")):
            with self.subTest(data=data), self.assertRaises(InvalidEvidence):
                GoTestJsonParser(source_prefix="demo").parse(data)


RUN = '''<TestRun xmlns="http://microsoft.com/schemas/VisualStudio/TeamTest/2010">
    <Results>
        <UnitTestResult testName="Tests.Cart.Full" testId="a" outcome="Passed"/>
        <UnitTestResult testName="Tests.Cart.Empty" testId="b" outcome="Failed">
            <Output><ErrorInfo><Message>[T001] expected</Message></ErrorInfo></Output>
        </UnitTestResult>
        <UnitTestResult testName="Tests.Cart.Next" testId="c" outcome="NotExecuted"/>
    </Results>
    <TestDefinitions>
        <UnitTest id="a"><TestMethod className="Tests.Cart" name="Full"/></UnitTest>
        <UnitTest id="b"><TestMethod className="Tests.Cart" name="Empty"/></UnitTest>
        <UnitTest id="c"><TestMethod className="Tests.Cart" name="Next"/></UnitTest>
    </TestDefinitions>
    <ResultSummary outcome="Failed">
        <Counters total="3" executed="2" passed="1" failed="1" error="0" notExecuted="0"/>
    </ResultSummary>
</TestRun>'''


class ResultTest(unittest.TestCase):
    def test_definition_ownership_messages_and_actual_skips(self):
        report = TrxParser().parse(RUN.encode(), module="shop")
        self.assertEqual(report.counts, Counts(3, 1, skipped=1))
        case = report.suites[0].cases[1]
        self.assertEqual(case.identity.module, "shop")
        self.assertEqual(case.identity.classname, "Tests.Cart")
        self.assertEqual(case.message, "[T001] expected")
        self.assertEqual(report.original_sha256, hashlib.sha256(RUN.encode()).hexdigest())

    def test_no_inconsistent_summaries_missing_test_or_entity_expansion(self):
        for text in ('<!DOCTYPE TestRun>' + RUN, '<TestRun/>', RUN.replace('total="3"', 'total="4"'),
                     RUN.replace('executed="2"', 'executed="3"'), RUN.replace('passed="1"', 'passed="2"'),
                     RUN.replace('notExecuted="0"', 'notExecuted="3"'), RUN.replace('id="b"', 'id="a"'),
                     RUN.replace('testId="b"', 'testId="z"'), RUN.replace('outcome="Passed"', 'outcome="Opaque"'),
                     RUN.replace('<ResultSummary outcome="Failed">', '<ResultSummary outcome="Completed">'),
                     RUN.replace('</Results>', '</Results><Results/>'),
                     RUN.replace('</TestRun>', '<UnitTestResult outcome="Failed"/></TestRun>')):
            with self.subTest(text=text), self.assertRaises(InvalidEvidence):
                TrxParser().parse(text.encode())
