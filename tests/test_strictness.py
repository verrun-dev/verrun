"""A [strictness] table resolves to one plain value, and no table can switch off what keeps a run safe."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.kernel.errors import Blocked
from verrun.policy import strictness
from verrun.policy.strictness import PROFILES, at_least, resolve


class ResolveTest(unittest.TestCase):
    def test_no_table_is_the_standard_profile(self):
        self.assertEqual(resolve(), PROFILES["standard"])
        self.assertEqual(resolve({}), PROFILES["standard"])
        self.assertEqual(resolve({"profile": "standard"}).profile, "standard")

    def test_each_named_profile_resolves_to_itself(self):
        for name in ("flow", "standard", "strict"):
            with self.subTest(profile=name):
                gates = resolve({"profile": name})
                self.assertEqual((gates.profile, gates.base, gates.overrides), (name, name, ()))

    def test_one_gate_replaces_the_profile_value_and_the_result_is_custom(self):
        gates = resolve({"profile": "flow", "review": "cross-provider", "max_files": 20})
        self.assertEqual((gates.review, gates.max_files, gates.approvals), ("cross-provider", 20, "autonomous"))
        self.assertEqual((gates.profile, gates.base, gates.overrides), ("custom", "flow", ("max_files", "review")))

    def test_naming_a_gate_with_the_profile_value_is_not_an_override(self):
        gates = resolve({"profile": "strict", "verification": "red"})
        self.assertEqual((gates.profile, gates.overrides), ("strict", ()))

    def test_unknown_values_are_refused_with_the_allowed_ones(self):
        cases = [({"profile": "enterprise"}, "flow, standard, strict"),
                 ({"approvals": "auto"}, "autonomous, guided, manual"),
                 ({"planning": True}, "off, plan, reviewed-plan"),
                 ({"verification": "tdd"}, "green, preserve, red"),
                 ({"review": "peer"}, "none, same-provider, cross-provider"),
                 ({"max_files": 33}, "from 1 to 32"),
                 ({"max_files": 0}, "from 1 to 32"),
                 ({"max_files": True}, "from 1 to 32"),
                 ({"max_test_updates": 6}, "from 0 to 5"),
                 ({"allow_skipped_tests": "yes"}, "true or false"),
                 ({"strict": True}, "Unknown [strictness] setting strict")]
        for table, expected in cases:
            with self.subTest(table=table):
                with self.assertRaises(Blocked) as caught:
                    resolve(table)
                self.assertIn(expected, str(caught.exception))

    def test_a_table_that_is_not_a_table_is_refused(self):
        with self.assertRaises(Blocked):
            resolve("flow")

    def test_the_safety_floor_is_not_a_gate(self):
        self.assertFalse(set(strictness.FLOOR) & set(strictness.GATES))
        for name in strictness.FLOOR:
            with self.subTest(floor=name):
                with self.assertRaises(Blocked) as caught:
                    resolve({"profile": "flow", name: False})
                self.assertIn("No profile turns it off", str(caught.exception))

    def test_nobody_but_the_writer_seeing_a_change_is_refused(self):
        with self.assertRaises(Blocked) as caught:
            resolve({"profile": "flow", "review": "none"})
        self.assertIn("nobody but the writer", str(caught.exception))
        self.assertEqual(resolve({"profile": "flow", "review": "none", "approvals": "guided"}).review, "none")

    def test_a_reviewed_plan_needs_a_reviewer(self):
        with self.assertRaises(Blocked):
            resolve({"profile": "strict", "review": "none"})


class GatesTest(unittest.TestCase):
    def test_owner_approvals_follow_the_approval_gate_and_the_plan_stage(self):
        self.assertEqual(PROFILES["flow"].ask_at(), ())
        self.assertEqual(PROFILES["standard"].ask_at(), ("final",))
        self.assertEqual(PROFILES["strict"].ask_at(), ("scope", "plan", "final"))
        self.assertEqual(resolve({"approvals": "manual"}).ask_at(), ("scope", "final"))

    def test_a_stricter_proof_than_the_gate_is_accepted_and_a_weaker_one_is_not(self):
        strict, flow = PROFILES["strict"], PROFILES["flow"]
        self.assertTrue(strict.accepts_verification("red"))
        self.assertFalse(strict.accepts_verification("preserve"))
        self.assertFalse(strict.accepts_verification("green"))
        self.assertTrue(all(flow.accepts_verification(mode) for mode in ("green", "preserve", "red")))
        self.assertFalse(flow.accepts_verification("none"))

    def test_a_pipeline_without_a_plan_is_refused_when_a_plan_is_required(self):
        fast = {"workflow": "tdd", "independence": "provider", "plan": False}
        standard = {"workflow": "tdd", "independence": "provider"}
        session = {"workflow": "tdd", "independence": "session"}
        self.assertFalse(PROFILES["strict"].accepts_pipeline(fast))
        self.assertTrue(PROFILES["strict"].accepts_pipeline(standard))
        self.assertFalse(PROFILES["strict"].accepts_pipeline(session))
        self.assertTrue(PROFILES["standard"].accepts_pipeline(fast))
        self.assertTrue(PROFILES["flow"].accepts_pipeline(session))

    def test_the_value_is_plain_data(self):
        value = PROFILES["flow"].as_dict()
        self.assertEqual(value["overrides"], [])
        self.assertEqual(set(value), {"profile", "base", "overrides", *strictness.GATES})


class OrderTest(unittest.TestCase):
    def test_profiles_are_ordered_from_flow_to_strict(self):
        flow, standard, strict = (PROFILES[name] for name in ("flow", "standard", "strict"))
        self.assertTrue(at_least(strict, standard) and at_least(standard, flow) and at_least(strict, flow))
        self.assertFalse(at_least(flow, standard))
        self.assertFalse(at_least(standard, strict))

    def test_one_looser_gate_is_enough_to_fall_below_a_team_minimum(self):
        team = PROFILES["standard"]
        for change in ({"review": "same-provider"}, {"approvals": "autonomous"}, {"max_files": 16},
                       {"max_test_updates": 1}, {"allow_skipped_tests": True}):
            with self.subTest(change=change):
                self.assertFalse(at_least(resolve({"profile": "standard", **change}), team))
        self.assertTrue(at_least(resolve({"profile": "standard", "require_changelog": True}), team))
        self.assertTrue(at_least(resolve({"profile": "standard", "max_files": 8}), team))


if __name__ == "__main__":
    unittest.main()
