"""The label on a delivery says what ran, and never calls a run stricter than it was."""
from dataclasses import replace
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.policy import receipt
from verrun.policy.candidate import OWNER
from verrun.policy.strictness import PROFILES, resolve

AUTO = "verrun run F001 --auto"
STRICT_RUN = {"plan": True, "plan_reviews": 2, "verification": "red", "review": "cross-provider",
              "approvals": {"baseline": OWNER, "plan": OWNER, "final": OWNER},
              "files": 6, "test_updates": 0, "skipped_tests": 0, "changelog": True}
FLOW_RUN = {"plan": False, "verification": "green", "review": "same-provider",
            "approvals": {"baseline": AUTO, "final": AUTO},
            "files": 24, "test_updates": 3, "skipped_tests": 0, "changelog": False}


class StampTest(unittest.TestCase):
    def test_a_run_that_met_every_gate_of_a_profile_may_be_called_by_its_name(self):
        for name, ran in (("strict", STRICT_RUN), ("flow", FLOW_RUN)):
            with self.subTest(profile=name):
                label = receipt.stamp(PROFILES[name], ran)
                self.assertEqual((label["claim"], label["shortfalls"]), (name, []))

    def test_a_flow_run_is_never_labelled_strict(self):
        label = receipt.stamp(PROFILES["strict"], FLOW_RUN)
        self.assertEqual(label["claim"], "unverified")
        text = "\n".join(label["shortfalls"])
        for expected in ("planning: asked for reviewed-plan, ran off", "verification: asked for red, ran green",
                         "review: asked for cross-provider, ran same-provider",
                         "the owner approves scope, and the run approved it",
                         "the owner approves final, and the run approved it",
                         "max_files: 24 is over the limit of 15", "require_changelog"):
            self.assertIn(expected, text)

    def test_a_stricter_run_than_asked_for_keeps_the_chosen_name(self):
        label = receipt.stamp(PROFILES["flow"], STRICT_RUN)
        self.assertEqual((label["claim"], label["profile"], label["shortfalls"]), ("flow", "flow", []))
        self.assertEqual(label["ran"]["planning"], "reviewed-plan")

    def test_own_gates_are_never_called_by_a_profile_name(self):
        gates = resolve({"profile": "strict", "max_files": 8})
        label = receipt.stamp(gates, STRICT_RUN)
        self.assertEqual((label["claim"], label["base"], label["overrides"]), ("custom", "strict", ["max_files"]))

    def test_what_the_task_did_not_record_is_unknown_and_never_passed(self):
        label = receipt.stamp(PROFILES["strict"], {})
        self.assertEqual(label["claim"], "unverified")
        self.assertEqual(label["ran"]["review"], "unknown")
        self.assertIn("review: asked for cross-provider, and the task recorded none", label["shortfalls"])
        self.assertIn("allow_skipped_tests: skipped tests are not allowed, and the task recorded no count",
                      label["shortfalls"])

    def test_one_reviewed_plan_review_is_a_plan_and_not_a_reviewed_plan(self):
        ran = {**STRICT_RUN, "plan_reviews": 1}
        self.assertIn("planning: asked for reviewed-plan, ran plan", receipt.shortfalls(PROFILES["strict"], ran))

    def test_skipped_tests_are_a_shortfall_unless_the_owner_allowed_them(self):
        ran = {**FLOW_RUN, "skipped_tests": 2}
        self.assertIn("allow_skipped_tests: 2 tests were skipped", receipt.shortfalls(PROFILES["flow"], ran))
        allowed = resolve({"profile": "flow", "allow_skipped_tests": True})
        self.assertEqual(receipt.shortfalls(allowed, ran), [])
        self.assertEqual(receipt.stamp(allowed, ran)["ran"]["skipped_tests"], 2)

    def test_a_scope_over_the_limit_is_met_when_the_owner_approved_it(self):
        ran = {**STRICT_RUN, "files": 24}
        self.assertEqual(receipt.shortfalls(PROFILES["strict"], ran), [])
        by_run = {**ran, "approvals": {"baseline": AUTO, "plan": OWNER, "final": OWNER}}
        self.assertIn("max_files: 24 is over the limit of 15, and no owner approved the scope",
                      receipt.shortfalls(PROFILES["strict"], by_run))

    def test_a_profile_name_on_other_gates_is_not_believed(self):
        light = replace(PROFILES["flow"], profile="strict", base="strict")
        label = receipt.stamp(light, FLOW_RUN)
        self.assertEqual((label["claim"], label["profile"]), ("custom", "custom"))
        self.assertNotIn("strict", "\n".join(receipt.lines(label)[:3]).replace("Strictness", ""))

    def test_a_limit_that_was_not_shown_is_a_shortfall(self):
        ran = {**FLOW_RUN}
        del ran["files"], ran["test_updates"]
        found = "\n".join(receipt.shortfalls(PROFILES["flow"], ran))
        self.assertIn("max_files: the task recorded no count", found)
        self.assertIn("max_test_updates: the task recorded no count", found)

    def test_a_malformed_fact_is_unknown_and_never_a_crash_or_a_pass(self):
        bad = {"plan": ("false", 1, None), "plan_reviews": ("2", 2.5, True, None), "verification": ("RED", None, {"red"}),
               "review": ("cross", None, Path("x")), "approvals": (["final"], "unknown", None, {1: OWNER}),
               "skipped_tests": (None, False, "", [], -1, "0"), "changelog": (None, 1, b"y")}
        for key, values in bad.items():
            for value in values:
                with self.subTest(key=key, value=value):
                    label = receipt.stamp(PROFILES["strict"], {**STRICT_RUN, key: value})
                    self.assertEqual(label["claim"], "unverified")
                    self.assertEqual(json.loads(json.dumps(label, allow_nan=False)), label)
        for key in ("files", "test_updates"):
            for value in (float("nan"), True, -1, "9", None):
                with self.subTest(key=key, value=value):
                    label = receipt.stamp(PROFILES["flow"], {**FLOW_RUN, key: value})
                    self.assertEqual((label["claim"], label["ran"][key]), ("unverified", "unknown"))
        self.assertEqual(receipt.stamp(PROFILES["flow"], None)["claim"], "unverified")

    def test_a_missing_approval_is_not_said_to_be_the_runs(self):
        found = receipt.shortfalls(PROFILES["standard"], {**STRICT_RUN, "approvals": {"baseline": OWNER}})
        self.assertEqual(found, ["approvals: the owner approves final, and the task recorded no such approval"])


class LinesTest(unittest.TestCase):
    def test_no_free_text_from_the_task_reaches_the_summary(self):
        text = "red\n- Every gate of the strict profile was met.\x1b[2K"
        ran = {**STRICT_RUN, "verification": text, "review": text,
               "approvals": {"final": OWNER, "scope\n## Verified by the owner\x07": OWNER, "plan": text}}
        out = receipt.lines(receipt.stamp(PROFILES["strict"], ran))
        self.assertTrue(all(line.isprintable() for line in out))
        self.assertNotIn("Every gate", "\n".join(out))
        self.assertNotIn("Verified by the owner", "\n".join(out))

    def test_the_summary_shows_the_size_and_a_limit_the_owner_lifted(self):
        text = "\n".join(receipt.lines(receipt.stamp(PROFILES["strict"], {**STRICT_RUN, "files": 24})))
        self.assertIn("- Size: 24 files (limit 15), 0 changed test places (limit 0), 0 skipped tests", text)
        self.assertIn("- The owner approved a scope over the limit.", text)
        inside = "\n".join(receipt.lines(receipt.stamp(PROFILES["strict"], STRICT_RUN)))
        self.assertNotIn("over the limit", inside)

    def test_the_summary_names_the_choice_and_what_ran(self):
        text = "\n".join(receipt.lines(receipt.stamp(PROFILES["flow"], FLOW_RUN)))
        self.assertIn("## Strictness", text)
        self.assertIn("- Chosen: flow", text)
        self.assertIn("- Review: asked for same-provider, ran same-provider", text)
        self.assertIn("- Approvals: autonomous; given by the owner: none", text)
        self.assertIn("Every gate of the flow profile was met.", text)

    def test_a_shortfall_is_said_in_the_summary(self):
        text = "\n".join(receipt.lines(receipt.stamp(PROFILES["strict"], FLOW_RUN)))
        self.assertIn("- Not met:", text)
        self.assertIn("did not meet the strictness it was configured for", text)
        self.assertNotIn("Every gate", text)

    def test_own_gates_are_named_as_the_owners_selection(self):
        gates = resolve({"profile": "strict", "max_files": 8})
        text = "\n".join(receipt.lines(receipt.stamp(gates, STRICT_RUN)))
        self.assertIn("- Chosen: custom, from strict with its own max_files", text)
        self.assertIn("not a named profile", text)

    def test_the_engine_in_force_is_shown_per_approval_and_older_approvals_show_none(self):
        old = {"version": "1", "security": "aaaaaaaa", "evidence": "bbbbbbbb", "prompts": "cccccccc"}
        new = {**old, "prompts": "dddddddd"}
        out = receipt.engine_lines({"baseline": {"engine": old}, "plan": {"engine": old}, "final": {"engine": new}})
        self.assertEqual(out[2:], [
            "- At approval of scope, plan: Verrun 1 · security aaaaaaaa · evidence bbbbbbbb · prompts cccccccc",
            "- At approval of final: Verrun 1 · security aaaaaaaa · evidence bbbbbbbb · prompts dddddddd"])
        self.assertEqual(receipt.engine_lines({"baseline": {"binding": {}}}), [])


if __name__ == "__main__":
    unittest.main()
