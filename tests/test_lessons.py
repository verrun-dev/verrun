"""Tests for cumulative Git-stored lessons (.verrun/lessons.toml)."""
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.core import Blocked
from verrun.lessons import (LESSONS_PATH, MAX_ACTIVE_LESSONS, STALE_TASK_WINDOW, load_lessons, mark_lessons_used,
                            record_lesson, retire_lesson, save_lessons, select_lessons, stale_lessons)

MARK = "[lessons]"


class LessonsStoreTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()

    def test_roundtrip_deduplication_and_active_limit(self):
        self.assertEqual(load_lessons(self.root), [], MARK)
        first = record_lesson(
            self.root,
            task_id="F001",
            title="Keep build_paths rooted",
            rule="Use build_paths for .yarn/cache/ so .yarn/releases/ remains readable.",
            roles=["refiner", "developer"],
            paths=["src/verrun/core.py"],
        )
        self.assertEqual(first["id"], "L001", MARK)
        loaded = load_lessons(self.root)
        self.assertEqual(loaded, [first], MARK)
        self.assertTrue((self.root / LESSONS_PATH).is_file(), MARK)

        with self.assertRaisesRegex(Blocked, "Duplicate active lesson"):
            record_lesson(
                self.root,
                task_id="F002",
                title="keep build_paths rooted",
                rule="Use build_paths for .yarn/cache/ so .yarn/releases/ remains readable.",
                roles=["developer"],
            )

        for index in range(2, MAX_ACTIVE_LESSONS + 1):
            record_lesson(
                self.root,
                task_id=f"F{index:03d}",
                title=f"Rule {index}",
                rule=f"Follow convention number {index}.",
                roles=["developer"],
            )
        with self.assertRaisesRegex(Blocked, f"limit {MAX_ACTIVE_LESSONS}"):
            record_lesson(
                self.root,
                task_id="F099",
                title="One too many",
                rule="Should be rejected when 40 active lessons already exist.",
                roles=["developer"],
            )

        retire_lesson(self.root, "L001")
        extra = record_lesson(
            self.root,
            task_id="F099",
            title="Replacement rule",
            rule="Allowed once an older rule is retired.",
            roles=["developer"],
        )
        self.assertEqual(extra["id"], "L041", MARK)

    def test_rejects_secrets_control_characters_and_unsafe_paths(self):
        secret = "sk-" + "Q" * 16
        with self.assertRaisesRegex(Blocked, "Credential-shaped"):
            record_lesson(self.root, task_id="F001", title="Bad", rule=f"Use {secret}", roles=["developer"])
        with self.assertRaisesRegex(Blocked, "single line"):
            record_lesson(self.root, task_id="F001", title="Bad", rule="line one\nline two", roles=["developer"])
        with self.assertRaises(Blocked):
            record_lesson(self.root, task_id="F001", title="Bad", rule="Valid rule",
                          roles=["developer"], paths=["../escape.py"])
        with self.assertRaisesRegex(Blocked, "known roles"):
            record_lesson(self.root, task_id="F001", title="Bad", rule="Valid rule", roles=["ghost"])

    def test_select_ranks_deterministically_and_respects_item_and_byte_budgets(self):
        entries = [
            record_lesson(self.root, task_id="F001", title="Global", rule="Keep changes minimal.",
                          roles=["developer"], paths=[]),
            record_lesson(self.root, task_id="F002", title="Other", rule="Unrelated billing rule.",
                          roles=["developer"], paths=["billing/"]),
            record_lesson(self.root, task_id="F003", title="Same top", rule="Top-level src convention.",
                          roles=["developer"], paths=["src/other/"]),
            record_lesson(self.root, task_id="F004", title="Exact", rule="Cart total must round half up.",
                          roles=["developer", "tester"], paths=["src/cart/"]),
            record_lesson(self.root, task_id="F005", title="Reviewer only", rule="Check auth headers.",
                          roles=["security_reviewer"], paths=["src/cart/"]),
        ]
        selected, rendered = select_lessons(entries, role="developer", paths=["src/cart/total.py"])
        self.assertEqual([item["id"] for item in selected], ["L004", "L003", "L001"], MARK)
        self.assertIn("[L004] Exact:", rendered, MARK)
        self.assertNotIn("L002", rendered, MARK)
        self.assertNotIn("L005", rendered, MARK)

        long_entries = [
            {
                "id": f"L{i:03d}", "task_id": f"F{i:03d}", "title": f"Long {i}",
                "rule": "x" * 280, "roles": ["developer"], "paths": [],
                "status": "active", "created_task": i, "last_used_task": i, "uses": 0,
            }
            for i in range(1, 7)
        ]
        chosen, text = select_lessons(long_entries, role="developer", max_items=5, max_bytes=1024)
        self.assertLessEqual(len(chosen), 5, MARK)
        self.assertLessEqual(len(text.encode("utf-8")), 1024, MARK)
        self.assertEqual(len(chosen), 3, MARK)

    def test_stale_detection_and_usage_tracking(self):
        one = record_lesson(self.root, task_id="F001", title="Old rule", rule="Rarely needed.",
                            roles=["developer"])
        two = record_lesson(self.root, task_id="F010", title="Fresh rule", rule="Used recently.",
                            roles=["developer"])
        updated = mark_lessons_used([one, two], ["L002"], task_id="F025")
        save_lessons(self.root, updated)
        reloaded = load_lessons(self.root)
        by_id = {item["id"]: item for item in reloaded}
        self.assertEqual((by_id["L002"]["last_used_task"], by_id["L002"]["uses"]), (25, 1), MARK)
        stale = stale_lessons(reloaded, current_task=f"F{1 + STALE_TASK_WINDOW:03d}")
        self.assertEqual([item["id"] for item in stale], ["L001"], MARK)


if __name__ == "__main__":
    unittest.main()
