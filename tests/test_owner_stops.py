"""A looser strictness removes the questions the owner already answered by choosing it, and no others."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.cli_commands.approval_rules import RULES, SCOPE, FINAL, Pending, refusal
from verrun.policy import owner_stops
from verrun.policy.strictness import PROFILES, resolve

FLOW, STANDARD, STRICT = (PROFILES[name] for name in ("flow", "standard", "strict"))
LARGE = "The scope has 24 files, more than the review limit of 15 files"


def decide(gates, pending, **facts):
    return refusal(pending, owner_stops.remaining(RULES, owner_stops.waived(gates, **facts)))


class WaivedStopsTest(unittest.TestCase):
    def test_every_approval_rule_is_either_waivable_or_permanent(self):
        self.assertEqual(owner_stops.unclassified(RULES), ())
        self.assertFalse(set(owner_stops.ALWAYS) & set(owner_stops.WAIVABLE))
        names = {rule.__name__ for rule in RULES}
        self.assertEqual(names, set(owner_stops.ALWAYS) | set(owner_stops.WAIVABLE))

    def test_a_large_scope_stops_an_unattended_standard_run_and_not_a_flow_run(self):
        pending = Pending(SCOPE, scope_warning=LARGE, budget=40, calls=7)
        self.assertEqual(decide(STANDARD, pending, files=24), LARGE)
        self.assertEqual(decide(STRICT, pending, files=24), LARGE)
        self.assertIsNone(decide(FLOW, pending, files=24))

    def test_a_scope_over_the_owners_own_limit_still_stops_a_flow_run(self):
        pending = Pending(SCOPE, scope_warning=LARGE, budget=40, calls=7)
        self.assertEqual(decide(resolve({"profile": "flow", "max_files": 20}), pending, files=24), LARGE)

    def test_a_contract_changed_with_a_migration_stays_with_the_owner(self):
        warning = "The scope changes an API contract together with a migration"
        pending = Pending(SCOPE, scope_warning=warning, budget=40, calls=7)
        self.assertEqual(decide(FLOW, pending, files=4, contract_migration=True), warning)

    def test_changed_test_lines_stop_a_standard_run_and_not_a_flow_run_inside_its_limit(self):
        pending = Pending(SCOPE, test_updates=True, budget=40, calls=7)
        self.assertIn("existing test lines", decide(STANDARD, pending, test_updates=2))
        self.assertIsNone(decide(FLOW, pending, test_updates=2))
        tight = resolve({"profile": "flow", "max_test_updates": 1})
        self.assertIn("existing test lines", decide(tight, pending, test_updates=2))

    def test_only_an_autonomous_run_waives_anything(self):
        for gates in (STANDARD, STRICT, resolve({"profile": "flow", "approvals": "guided"})):
            with self.subTest(profile=gates.profile):
                self.assertEqual(owner_stops.waived(gates, files=3, test_updates=1), frozenset())


class PermanentStopsTest(unittest.TestCase):
    def test_a_flow_run_still_stops_for_every_permanent_reason(self):
        cases = {
            "changed_grounds": Pending("new source baseline", budget=40, calls=7),
            "person_risk": Pending(SCOPE, risk="deep", budget=40, calls=7),
            "named_outside_scope": Pending(SCOPE, contradictions=("pom.xml",), budget=40, calls=7),
            "production_without_tests": Pending(SCOPE, untested_production=True, budget=40, calls=7),
            "tests_changed_after_failure": Pending(FINAL, changed_tests=("test_total",), commit_offer=True,
                                                   budget=40, calls=7),
            "over_budget": Pending(SCOPE, budget=10, calls=11),
            "nothing_to_commit": Pending(FINAL, budget=40, calls=7),
        }
        self.assertEqual(set(cases), set(owner_stops.ALWAYS))
        for name, pending in cases.items():
            with self.subTest(rule=name):
                self.assertIsNotNone(decide(FLOW, pending, files=FLOW.max_files, test_updates=5))

    def test_a_permanent_rule_cannot_be_dropped_by_name(self):
        kept = owner_stops.remaining(RULES, set(owner_stops.ALWAYS) | set(owner_stops.WAIVABLE))
        self.assertEqual({rule.__name__ for rule in kept}, set(owner_stops.ALWAYS))
        self.assertEqual([rule.__name__ for rule in owner_stops.remaining(RULES, ())],
                         [rule.__name__ for rule in RULES])


class SeriesAndRouteTest(unittest.TestCase):
    def test_only_a_manual_run_confirms_each_part_of_a_series(self):
        self.assertEqual([owner_stops.between_parts_asks_owner(g) for g in (FLOW, STANDARD, STRICT)],
                         [False, False, True])

    def test_an_autonomous_run_moves_to_the_pipeline_with_a_plan_without_asking(self):
        self.assertEqual([owner_stops.route_change_asks_owner(g) for g in (FLOW, STANDARD, STRICT)],
                         [False, True, True])


if __name__ == "__main__":
    unittest.main()
