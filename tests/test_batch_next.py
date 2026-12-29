"""The next step for a queue is a pure decision over facts that others have read."""
import json
from pathlib import Path
import subprocess
import sys
import unittest

SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC))

from verrun.cli_commands import batch_decisions as decisions
from verrun.cli_commands.batch_next import Source, note

FILE = ("src/a.py",)


def part(key="F001", **facts):
    """What the checkout holds of a finished part. Without more facts, all of it is here."""
    return Source(key, **facts)


def queue(tasks, *done, **stopped):
    """The queue facts both previews hand over, from {id: (required, ordered)}. done: completed tasks."""
    tasks = {key: {"requires_source": list(needs), "dependencies": [*needs, *after]}
             for key, (needs, after) in tasks.items()}
    stages = {**dict.fromkeys(tasks, "BACKLOG"), **dict.fromkeys(done, "COMPLETED"), **stopped}
    pending, completed = decisions.select_pending(tasks, stages)
    waiting = dict(pending)
    cyclic = decisions.dependency_cycles(waiting, set())
    return decisions.first_eligible(pending, completed), pending, stages, {
        key: decisions.blocking_dependencies(key, task["dependencies"], stages, waiting.keys(), cyclic)
        for key, task in pending}


class BatchNextTest(unittest.TestCase):
    def test_importing_the_decision_reads_no_checkout(self):
        code = (f"import sys, json; sys.path.insert(0, {str(SRC)!r}); "
                "import verrun.cli_commands.batch_next; print(json.dumps(list(sys.modules)))")
        loaded = json.loads(subprocess.check_output([sys.executable, "-B", "-c", code], text=True))
        for module in ("cli_commands.batch_queue", "core", "delivery", "commit", "workflow", "providers", "main"):
            self.assertNotIn("verrun." + module, loaded)

    def test_a_ready_or_empty_queue_has_nothing_to_add(self):
        sources = {"F001": part()}
        for facts in (queue({}), queue({"F001": ((), ())}), queue({"F002": (("F001",), ())}, "F001")):
            self.assertIsNone(note(*facts, sources))

    def test_each_fact_about_one_part_has_its_own_step(self):
        facts = queue({"F002": (("F001",), ())}, "F001")
        old = ("old name.py",)
        merge, compare = "run git merge verrun/F001", "git diff verrun/F001 -- src/a.py"
        status, saved = "./verrun status F001", "./verrun diff F001"
        for name, source, step in (
                ("only on its branch", part(missing=FILE, branch="unmerged"), merge),
                ("one file is as before it, and another part changed the other",
                 part(missing=(*FILE, *old), changed=FILE, branch="unmerged"), merge),
                ("taken out after a merge", part(missing=FILE, branch="merged"), compare),
                ("changed after a merge", part(missing=FILE, changed=FILE, branch="merged"), compare),
                ("a file of two words", part(missing=(*FILE, *old), branch="merged"), compare + " 'old name.py'"),
                ("other changes, as after a squash", part(missing=FILE, changed=FILE, branch="unmerged"), compare),
                ("other changes, and the branch deleted", part(missing=FILE, changed=FILE, branch="gone"), saved),
                ("other changes, and the branch moved", part(missing=FILE, changed=FILE, branch="other"), saved),
                ("no branch", part(missing=FILE, branch="gone"), status),
                ("a branch without the approved content", part(missing=FILE, branch="other"), status),
                ("Git cannot answer", part(missing=FILE), "see why with git fsck"),
                ("other changes, and Git cannot answer", part(missing=FILE, changed=FILE), "see why with git fsck"),
                ("evidence not verified", part(reason="evidence_unavailable"), "in .verrun/local/F001"),
                ("checkout not read", part(reason="source_unknown"), "./verrun check"),
                *((f"uncommitted, {branch}",
                   part(missing=(*old, *FILE), changed=FILE, uncommitted=FILE, branch=branch),
                   "git status --ignored -- src/a.py")
                  for branch in ("merged", "unmerged", "gone", "other", "unknown"))):
            with self.subTest(name):
                text = note(*facts, {"F001": source})
                self.assertTrue(text.startswith("Batch stops at F002: "), text)
                self.assertTrue(text.endswith(step), text)
                self.assertNotRegex(text, "checkout verrun|git rm|cancel|--depends-on|--requires-source")

    def test_the_first_part_in_the_registered_order_decides_as_it_does_for_the_engine(self):
        facts = queue({"F004": (("F002", "F001", "F003"), ())}, "F001", "F002", "F003")
        sources = {"F001": part(reason="evidence_unavailable"),
                   "F002": part("F002", missing=FILE, branch="unmerged"),
                   "F003": part("F003", missing=FILE, branch="merged")}
        for step in ("git merge verrun/F002", ".verrun/local/F001", "git diff verrun/F003 -- src/a.py"):
            text = note(*facts, sources)
            self.assertTrue(text.endswith(step), text)
            brought_in = next(key for key in ("F002", "F001", "F003") if not sources[key].here)
            sources[brought_in] = part(brought_in)

    def test_every_part_that_is_not_merged_is_named_and_the_step_takes_one(self):
        facts = queue({"F003": (("F002", "F001"), ())}, "F001", "F002")
        text = note(*facts, {key: part(key, missing=FILE, branch="unmerged") for key in ("F001", "F002")})
        self.assertIn("verrun/F002 and verrun/F001 are not merged into this checkout, and F003 requires their", text)
        self.assertTrue(text.endswith("git merge verrun/F002"), text)
        text = note(*facts, {"F002": part("F002", missing=FILE, branch="unmerged"),
                             "F001": part(missing=FILE, branch="unmerged", uncommitted=FILE)})
        self.assertIn("Batch stops at F003: verrun/F002 is not merged", text)

    def test_source_from_outside_the_dependencies_is_never_here(self):
        """The engine refuses it, whatever this checkout holds."""
        for required, stages, cause in ((["F899"], {}, "F899, which is not registered"),
                                        (["F001"], {"F001": "COMPLETED"}, "F001, which is not among its dependencies"),
                                        (["F002"], {}, "F002, which is not among its dependencies")):
            for sources in ({"F001": part()}, None):
                with self.subTest(required=required, sources=sources):
                    task = {"dependencies": [], "requires_source": required}
                    stages = {"F002": "BACKLOG", "F003": "BACKLOG", **stages}
                    pending = [("F002", task), ("F003", {"dependencies": []})]
                    self.assertEqual(
                        note(pending[0], pending, stages, {"F002": [], "F003": []}, sources),
                        f"Batch stops at F002: it requires source from {cause}. F003 does not wait for this. Next: "
                        "correct .verrun/local/tasks/F002/intake.json")
                    self.assertNotIn("F002", note(("F003", {"requires_source": ["F9"]}), pending, stages,
                                                  {"F002": [], "F003": []}, sources))

    def test_only_work_that_needs_nothing_missing_goes_on(self):
        facts = queue({"F003": (("F001",), ()), "F004": (("F002",), ()), "F005": (("F003",), ()),
                       "F006": (("F001", "F002"), ()), "F007": ((), ("F002",)), "F008": ((), ())}, "F001", "F002")
        sources = {"F001": part(missing=FILE, branch="unmerged"), "F002": part("F002")}
        self.assertIn(" F004, F007 and F008 do not wait for this.", note(*facts, sources))
        unread = note(*facts, None)
        self.assertIn(" F007 and F008 do not wait for this.", unread)
        self.assertTrue(unread.endswith("add --json to this command to check it"), unread)

    def test_independent_work_that_has_stopped_itself_is_not_offered(self):
        facts = queue({"F002": (("F001",), ()), "F003": ((), ()), "F004": ((), ())}, "F001", F003="PAUSED")
        self.assertIn(" F004 does not wait for this.", note(*facts, {"F001": part(missing=FILE, branch="unmerged")}))

    def test_started_work_is_finished_before_a_step_that_makes_a_commit_and_only_then(self):
        facts = queue({"F002": (("F001",), ()), "F003": ((), ()), "F004": ((), ())}, "F001")
        first = "Next: finish F003 first, because a new commit clears its approvals. Then "
        for source, commits in ((part(missing=FILE, branch="unmerged"), True),
                                (part(missing=FILE, branch="merged"), False),
                                (part(missing=FILE, branch="gone"), False),
                                (part(missing=FILE, branch="unmerged", uncommitted=FILE), False),
                                (part(reason="evidence_unavailable"), False)):
            with self.subTest(source=source):
                text = note(*facts, {"F001": source}, started=["F003"])
                self.assertEqual(first in text, commits, text)
                self.assertIn(" F004 does not wait for this." if commits else " F003 and F004 do not wait", text)
        both = note(*facts, {"F001": part(missing=FILE, branch="unmerged")}, started=["F003", "F004"])
        self.assertIn("finish F003 and F004 first, because a new commit clears their approvals", both)

    def test_ordering_alone_is_mentioned_only_while_a_file_is_certainly_as_before_the_part(self):
        facts = queue({"F002": ((), ("F001",)), "F003": ((), ())}, "F001")
        text = note(*facts, {"F001": part(missing=FILE, branch="unmerged")})
        self.assertEqual(text, "F002 is next, but verrun/F001 is not merged into this checkout, and --depends-on only "
                               "sets the order. Next: if F002 needs the changes, review the branch and run "
                               "git merge verrun/F001")
        for source in (part(missing=FILE, branch="merged"), part(missing=FILE, branch="gone"), part(missing=FILE),
                       part(missing=FILE, branch="other"), part(missing=FILE, uncommitted=FILE, branch="unmerged"),
                       part(missing=FILE, changed=FILE, branch="unmerged"),
                       part(reason="evidence_unavailable"), part(reason="source_unknown"), part()):
            with self.subTest(source=source):
                self.assertIsNone(note(*facts, {"F001": source}))
        self.assertIsNone(note(*facts, None))
        # Its scope was approved on this source, and a merge would clear that.
        self.assertIsNone(note(*facts, {"F001": part(missing=FILE, branch="unmerged")}, started=["F002"]))

    def test_a_stopped_first_task_is_named_before_its_source_as_run_all_does(self):
        facts = queue({"F002": (("F001",), ()), "F003": ((), ())}, "F001", F002="BLOCKED")
        stops = "Batch stops at F002, which is BLOCKED."
        step = " F003 does not wait for this. Next: ./verrun status F002"
        self.assertEqual(note(*facts, {"F001": part()}), stops + step)
        self.assertEqual(note(*facts, None), stops + step)
        for source in (part(missing=FILE, branch="unmerged"), part(reason="evidence_unavailable")):
            self.assertEqual(note(*facts, {"F001": source}), f"{stops} It also lacks verified source from F001.{step}")

    def test_a_closed_dependency_is_looked_at_and_not_given_up(self):
        text = note(*queue({"F002": (("F001",), ()), "F003": (("F002",), ())}, F001="CANCELLED"), {})
        self.assertEqual(text, "Nothing can start: F002 waits for F001, which is closed without a verified result. "
                               "Next: see why with ./verrun status F001")

    def test_a_cycle_is_named_where_it_can_be_broken(self):
        text = note(*queue({"F001": ((), ("F002",)), "F002": ((), ("F003",)), "F003": ((), ("F002",))}), {})
        self.assertIn("F002 waits for F003 in a dependency cycle", text)
        self.assertTrue(text.endswith(".verrun/local/tasks/F002/intake.json"), text)

    def test_a_cycle_through_a_task_of_another_priority_is_named_from_the_side_that_shows(self):
        waits = {"F001": [{"id": "F002", "reason": "cycle"}]}
        text = note(None, [("F001", {"dependencies": ["F002"]})], {"F001": "BACKLOG", "F002": "BACKLOG"}, waits, {})
        self.assertIn("F001 waits for F002 in a dependency cycle", text)

    def test_a_long_chain_and_a_wide_feature_keep_one_short_note(self):
        chain = {f"F{i:04}": ((f"F{i - 1:04}",) if i else (), ()) for i in range(2000)}
        many = tuple(f"src/{i}.py" for i in range(30))
        text = note(*queue(chain, "F0000"), {"F0000": part("F0000", missing=many, branch="merged")})
        self.assertIn("src/0.py, src/1.py, src/2.py and 27 more are not as approved in F0000", text)
        self.assertTrue(text.endswith("git diff verrun/F0000 -- src/0.py src/1.py src/2.py"), text)
        self.assertLess(len(text), 300)
        wide = {"F0000": ((), ()), "F0001": (("F0000",), ()), **{f"F{i:04}": ((), ()) for i in range(2, 2000)}}
        text = note(*queue(wide, "F0000"), {"F0000": part("F0000", missing=FILE, branch="unmerged")})
        self.assertIn("F0002, F0003, F0004 and 1995 more do not wait for this", text)
        self.assertLess(len(text), 400)
        ring = {f"F{i:04}": ((), (f"F{(i - 1) % 2000:04}",)) for i in range(2000)}
        self.assertIn("in a dependency cycle", note(*queue(ring), {}))


if __name__ == "__main__":
    unittest.main()
