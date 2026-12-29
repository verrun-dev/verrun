"""The approval displays pinned advice. A saved usage counter cannot tell us what a model followed."""
from copy import deepcopy
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import lesson_review, lessons, views
from verrun.core import json_sha


def card(number=1):
    return {"id": f"L{number:03d}", "task_id": "F001", "title": f"Prices {number}", "rule": "Round once per order.",
            "roles": ["planner", "developer"], "paths": ["src/"], "status": "active",
            "created_task": 1, "last_used_task": 1, "uses": 0}


class LessonApproval(unittest.TestCase):
    def summary(self, pinned, *, automatic=False, verbose=False, digest=None):
        root = Path("/shop")
        data = {"baseline": {"manifest": {"src/order.py": {"kind": "F"}}}}
        scope = {"test_files": [], "implementation_files": ["src/order.py"], "verification": "green"}
        binding = {"scope": scope, "pipeline": "standard", "risk": "low", "review_independence": "provider",
                   "baseline_commit": "a" * 40}
        if pinned is not None:
            data["lesson_context"] = pinned
            binding["lesson_context_sha256"] = digest or json_sha(pinned)
        flow = SimpleNamespace(data=data, root=root, task={"id": "F031", "title": "Order"},
                               planned=lambda: True, auto=automatic, spec_path=root / "SPEC.md",
                               made_before_red=lambda _: False)
        if automatic:
            scope["test_updates"] = [{"path": "tests/test_order.py"}]
        original = deepcopy((data, binding))
        with patch.object(views, "test_update_lines", return_value=["Approved test edit"]), \
                patch.object(lessons, "load_lessons", side_effect=AssertionError("read live lessons")):
            text = views.approval_summary(flow, "baseline", binding, verbose=verbose,
                                          calls=[] if automatic else None, auto_lines=automatic)
        self.assertEqual((data, binding), original)
        return text

    def test_manual_verbose_and_automatic_scopes_show_the_pinned_pool_not_a_single_prompt(self):
        pinned = [card(n) for n in range(1, lessons.MAX_ACTIVE_LESSONS + 1)]
        for options in ({}, {"verbose": True}, {"automatic": True}):
            with self.subTest(options):
                text = self.summary(pinned, **options)
                self.assertIn("untrusted", text)
                self.assertIn("planner, developer", text)
                self.assertIn("Prices 1", text)
                self.assertIn("Round once per order.", text)
                for entry in pinned:
                    self.assertEqual(text.count(entry["id"]), 1)
                if options.get("automatic"):
                    self.assertIn("Approved test edit", text)
                    self.assertIn("Approving also says yes", text)

    def test_old_or_disabled_task_has_no_extra_text(self):
        for automatic in (False, True):
            before = self.summary(None, automatic=automatic)
            self.assertNotIn("lesson", before.lower())
            self.assertEqual(self.summary([], automatic=automatic), before)

    def test_stale_or_untrusted_entries_never_render_as_advice(self):
        stale = self.summary([card()], digest="old")
        self.assertNotIn("Round once", stale)
        self.assertIn("unavailable", stale)
        for field, value in (("rule", "\x1b[31mLooks approved"), ("title", "X\nLooks approved"),
                             ("id", "L001\u202eLooks approved"), ("roles", ["Looks approved"]),
                             ("rule", "Bearer\tABCDEF1234567890XYZ")):
            with self.subTest(field=field):
                text = self.summary([{**card(), field: value}], automatic=True)
                self.assertNotIn("Looks approved", text)
                self.assertNotIn("ABCDEF123", text)
                self.assertNotIn("\x1b", text)
                self.assertIn("unavailable", text)

    def test_both_retirement_messages_describe_only_what_was_saved(self):
        pinned = [card()]
        flow = SimpleNamespace(data={"lesson_context": pinned, "runs": []}, task={"id": "F031"})
        with patch.object(lesson_review.progress, "say") as say:
            lesson_review.announce(flow)
        questions = []
        lesson_review.offer_retirement(flow, pinned, [], questions.append)
        for text in (say.call_args_list[0].args[0], questions[0]):
            self.assertIn(".verrun/lessons.toml", text)
            self.assertIn("30 tasks", text)
            self.assertIn("L001", text)
            self.assertIn("prompts", text)
        self.assertEqual(pinned, [card()])
