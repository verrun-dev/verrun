"""A preserve move must trade one exact, approved identity for fresh passing evidence."""
from collections import Counter
from copy import deepcopy
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.evidence import inventory as inv
from verrun.evidence.junit import JUnitParser
from verrun.kernel import Blocked
from verrun.quality import Quality


def identity(module, owner="example.SkuFormatterTest", method="rejectsEmpty"):
    return dict(group="BUILD-" + module.replace("/", "-"), module=module, owner=owner, method=method)


def reports(*entries):
    groups = {}
    for item, count in entries:
        key = inv.MethodId(item["module"], item["owner"], item["method"])
        groups.setdefault(item["group"], Counter())[key] += count
    return groups


class TestMoves(unittest.TestCase):
    def setUp(self):
        self.source = identity("order-service")
        self.target = identity("libs/shared")
        self.stable = identity("order-service", method="upperCasesAndDashes")
        self.base = reports((self.source, 2), (self.stable, 2))
        self.moves = [{"from": self.source, "to": [self.target]}]
        self.quality = Quality({"quality": {}})
        self.quality.inventories = reports((self.stable, 2), (self.target, 2))

    def check(self):
        return self.quality.compare_baseline_inventory(self.base, test_moves=self.moves)

    def test_target_cannot_be_borrowed_from_another_report_module_class_or_method(self):
        for key, value in (("group", "OTHER"), ("module", "shared"), ("owner", "other.SkuFormatterTest"),
                           ("method", "rejectsEmptyElsewhere")):
            with self.subTest(key=key), self.assertRaisesRegex(Blocked, "moved.*not found.*rejectsEmpty"):
                self.quality.inventories = reports((self.stable, 2), ({**self.target, key: value}, 2))
                self.check()

    def test_all_destinations_of_a_split_must_be_reported(self):
        other = identity("libs/shared", "example.ShippingTest", "rejectsNegative")
        self.moves[0]["to"].append(other)
        with self.assertRaisesRegex(Blocked, "moved.*not found.*rejectsNegative") as failure:
            self.check()
        self.assertEqual(failure.exception.code, "missing_evidence")
        self.quality.inventories.update(reports((self.target, 2), (other, 2)))
        with patch("verrun.quality.progress.say") as say:
            self.assertEqual(self.check(), [])
        self.assertIn("moved and found", str(say.call_args))

    def test_a_declared_move_never_covers_an_undeclared_loss_or_reduction(self):
        for count in (0, 1):
            self.quality.inventories = reports((self.stable, count), (self.target, 2))
            with self.subTest(count=count), self.assertRaisesRegex(Blocked, "without.*move.*upperCasesAndDashes"):
                self.check()

    def test_wrong_counts_old_destination_or_phantom_source_do_not_earn_evidence(self):
        for count in (0, 1, 3):
            self.quality.inventories = reports((self.stable, 2), (self.target, count))
            with self.subTest(count=count), self.assertRaisesRegex(Blocked, "rejectsEmpty"):
                self.check()
        self.quality.inventories = reports((self.stable, 2), (self.target, 2))
        for old in (reports((self.stable, 2)), reports((self.stable, 2), (self.source, 2), (self.target, 2))):
            with self.subTest(old=old), self.assertRaisesRegex(Blocked, "rejectsEmpty"):
                self.quality.compare_baseline_inventory(old, test_moves=self.moves)

    def test_copy_with_original_still_present_is_not_a_move(self):
        self.quality.inventories[self.source["group"]].update(self.base[self.source["group"]])
        with self.assertRaisesRegex(Blocked, "still present"):
            self.check()

    def test_skipped_and_failed_cases_cannot_confirm_a_move(self):
        for status in ("failure", "error", "skipped"):
            xml = (f'<testsuite name="s" tests="2" failures="{int(status == "failure")}" '
                   f'errors="{int(status == "error")}" skipped="{int(status == "skipped")}">'
                   '<testcase classname="example.SkuFormatterTest" name="rejectsEmpty(int)[1]"/>'
                   '<testcase classname="example.SkuFormatterTest" name="rejectsEmpty(int)[2]">'
                   f'<{status}/></testcase></testsuite>')
            suites = JUnitParser().parse(xml.encode(), module=self.target["module"]).suites
            self.quality.inventories[self.target["group"]] = inv.inventory(suites)
            with self.subTest(status=status), self.assertRaisesRegex(Blocked, "rejectsEmpty"):
                self.check()

    def test_move_validation_rejects_ambiguous_and_malformed_entries(self):
        move, = self.moves
        for bad in (None, {}, False, [{}], [dict(move, extra=True)], [dict(move, to=[])],
                    [dict(move, to=self.target)], [dict(move, to=[self.source])],
                    [dict(move, to=[self.target, self.target])], [move, move],
                    [move, {"from": self.stable, "to": [self.target]}],
                    [move, {"from": self.target, "to": [self.stable]}]):
            with self.subTest(bad=bad), self.assertRaises(Blocked):
                inv.validate_test_moves(bad)
        for name, value in (("owner", ""), ("group", " "), ("method", None), ("method", "enter\n"),
                            ("module", ".."), ("module", "/root"), ("module", "api//test"), ("unused", "foo")):
            with self.subTest(name=name), self.assertRaises(Blocked):
                inv.validate_test_moves([dict(move, to=[{**self.target, name: value}])])

    def test_positive_match_keeps_evidence_and_approval_unchanged(self):
        snapshot = deepcopy((self.base, self.quality.inventories, self.moves))
        with patch("verrun.quality.progress.say"):
            self.assertEqual(self.check(), [])
        self.assertEqual((self.base, self.quality.inventories, self.moves), snapshot)
        # A stale field from another run must not activate any move implicitly.
        self.quality.test_moves = self.moves
        for kwargs in ({}, {"test_moves": []}):
            with self.subTest(kwargs=kwargs), self.assertRaisesRegex(Blocked, "lost methods.*rejectsEmpty"):
                self.quality.compare_baseline_inventory(self.base, **kwargs)

    def test_changing_display_values_are_not_equivalent(self):
        self.target["method"] = "refund for Product@abcde"
        actual = {**self.target, "method": "refund for Product@fedcb"}
        self.quality.inventories = reports((self.stable, 2), (actual, 2))
        with self.assertRaisesRegex(Blocked, "moved.*not found"):
            self.check()
