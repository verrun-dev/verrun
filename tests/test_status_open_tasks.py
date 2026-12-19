"""F059: verrun status shows the open tasks, those that wait for you first, and hides the finished ones.

The real CLI runs in the synthetic Git repository of the other suites, with fake agents and gates: no model,
no Maven, no remote. Git's answer about a candidate is a stub keyed to that candidate's hash. Every state and
result.json written here is synthetic.
"""
import json
import os
import re
import shutil
import time
import unittest
from unittest.mock import patch

import test_commit as committing
from verrun import commit
from verrun.cli import cli
from verrun.core import json_sha

MARK = "[F059 regression]"
SHA = "c0ffee1234"  # the commit the stub says holds a candidate: synthetic, never looked up
HEADER = re.compile(r"^(F\d{3})(?: · |$)")
ROW = re.compile(r"^  (\S+(?: \S+)*) {2,}(\S.*)$")  # a whole label (words, single spaces), then its value
CONTINUED = re.compile(r"^ {3,}(\S.*)$")  # a further line of the row above
QUOTA = {"provider": "claude", "stage": "refine", "seconds": 1.0, "finished_at": "2026-12-12T10:00:00+00:00",
         "quota": {"status": "allowed", "windows": {"five_hour": {"used": 0.27}}}}
WORKING = "Verrun is working. Refresh this view to follow the running task."
DRIFTED = "See what changed and approve the new baseline. No model is called."
BY_HAND = "Finished by hand. Nothing more to run."


class OpenTasks(committing.Committing):
    def setUp(self):
        super().setUp()
        self.made = {}           # candidate hash: the branch Git says holds it
        self.unreadable = set()  # candidate hashes Git cannot be asked about

    def recorded(self, root, digest):
        """Git's answer per candidate: committed, not committed, or an error."""
        if digest in self.unreadable:
            raise OSError("synthetic: Git cannot be read")
        if digest in self.made:
            return SHA, [self.made[digest]]
        return None

    def shown(self, *argv):
        with patch.object(commit, "recorded", side_effect=self.recorded):
            return self.ok(*argv)

    def local(self):
        return self.root / ".verrun/local"

    def saved(self, key):
        return json.loads((self.local() / key / "state.json").read_text())

    def save(self, key, data):
        (self.local() / key / "state.json").write_text(json.dumps(data, indent=2))

    def candidate(self, key):
        data = self.saved(key)
        return json_sha({"baseline": data["baseline"]["fingerprint"], "edits": data["edits"]})

    def register(self, text, priority, kind="feature"):
        output = self.ok("new", kind, text, "--priority", priority)
        found = re.search(r"\b(F\d{3}) · registered", output)
        self.assertIsNotNone(found, f"the fixture registers a task: {output}")
        return found.group(1)

    def refined_task(self, text, priority):
        key = self.register(text, priority)
        self.ok("refine", key)
        return key

    def cancelled(self, text, priority):
        key = self.refined_task(text, priority)
        self.ok("cancel", key)
        self.assertEqual(self.saved(key)["stage"], "CANCELLED", "the fixture task is cancelled")
        return key

    def by_hand(self, text, priority):
        key = self.refined_task(text, priority)
        self.ok("close", key, "--delivered-by-hand")
        data = self.saved(key)
        self.assertEqual(data["stage"], "CANCELLED", "the fixture task is closed")
        self.assertIsInstance(data.get("delivered_by_hand"), dict, "the fixture task is delivered by hand")
        return key

    def completed_copy(self, text, priority):
        """Another completed task: F001's saved folder with its own task ID and a candidate of its own."""
        key = self.register(text, priority)
        shutil.copytree(self.local() / "F001", self.local() / key, ignore=shutil.ignore_patterns("lock"),
                        dirs_exist_ok=True)
        data = self.saved(key)
        data["task_id"] = key
        name = sorted(data["edits"])[0]
        data["edits"][name] += f"synthetic candidate of {key}\n"
        data["approvals"]["final"]["binding"]["diff_hash"] = json_sha(
            {"baseline": data["baseline"]["fingerprint"], "edits": data["edits"]})
        data.pop("engine_commit", None)
        self.save(key, data)
        self.assertNotEqual(self.candidate(key), self.candidate("F001"), "the candidates differ")
        return key

    def committed(self, key):
        self.made[self.candidate(key)] = f"verrun/{key}"

    def quota(self):
        folder = self.local() / "F900" / "refine-claude"
        folder.mkdir(parents=True)
        (folder / "result.json").write_text(json.dumps(QUOTA))

    def change_policy(self):
        path = self.root / ".verrun/policies/architecture.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text((path.read_text() if path.is_file() else "") + "\nSynthetic policy change.\n")

    def live_timer(self, key):
        data = self.saved(key)
        timing = data.setdefault("timing", {"active_seconds": 0.0, "extra_call_wait_seconds": 0.0})
        timing["active_seconds"] = timing.get("active_seconds") or 0.0
        timing["active"] = {"since": time.monotonic(), "pid": os.getpid()}
        self.save(key, data)

    def five(self):
        """The five tasks of the specification. Registration order differs from today's list order."""
        self.completed()                                                    # F001 · P1 · completed, not committed
        open_task = self.register("Add HEAD support", "P2")                 # F002 · open
        cancelled = self.cancelled("Document the query encoding", "P0")     # F003 · cancelled
        by_hand = self.by_hand("Trim trailing slashes in paths", "P0")      # F004 · delivered by hand
        committed = self.completed_copy("Report unknown headers clearly", "P3")  # F005 · committed
        self.committed(committed)
        self.quota()
        self.assertEqual((open_task, cancelled, by_hand, committed), ("F002", "F003", "F004", "F005"),
                         "the fixture's task IDs")

    def headers(self, output):
        return [found.group(1) for line in output.splitlines() if (found := HEADER.match(line))]

    def finished_lines(self, output):
        return [line for line in output.splitlines() if f"{cli()} list" in line and "finished" in line]

    def table(self, text):
        """The status rows as (whole label, its lines), so Next and Next model are two different rows."""
        found, last = [], None
        for line in text.splitlines():
            if (match := ROW.match(line)):
                last = (match.group(1), [match.group(2)])
                found.append(last)
            elif last is not None and (match := CONTINUED.match(line)):
                last[1].append(match.group(1))
            else:
                last = None
        return found

    def row(self, text, label):
        """The first value of every row whose whole label is `label`."""
        return [lines[0] for name, lines in self.table(text) if name == label]

    def values(self, text, label):
        """Every line of every row whose whole label is `label`."""
        return [lines for name, lines in self.table(text) if name == label]

    def info(self, key):
        return json.loads(self.shown("status", key, "--json"))["tasks"][0]

    def assertFinishedLine(self, output, count):
        """The one line that counts the finished tasks and names list, after every block. Returns it."""
        lines = self.finished_lines(output)
        self.assertEqual(len(lines), 1, f"{MARK} one line counts the finished tasks and names {cli()} list: {output}")
        self.assertTrue(lines[0].startswith(f"{count} finished "), f"{MARK} it counts {count}: {lines[0]}")
        all_lines = output.splitlines()
        at = all_lines.index(lines[0])
        blocks = [index for index, line in enumerate(all_lines) if HEADER.match(line)]
        self.assertTrue(all(index < at for index in blocks), f"{MARK} the line follows the blocks: {output}")
        return lines[0]


class OpenFirstTest(OpenTasks):
    def test_status_shows_the_uncommitted_task_then_the_open_one_and_counts_three_finished(self):
        self.five()
        output = self.shown("status")
        self.assertEqual(["F001", "F002"], self.headers(output),
                         f"{MARK} only the open tasks, the uncommitted one first: {output}")
        line = self.assertFinishedLine(output, 3)
        lines = output.splitlines()
        self.assertIn("Quota", lines, f"the Quota section is shown: {output}")
        self.assertLess(lines.index(line), lines.index("Quota"), f"{MARK} Quota comes last: {output}")

    def test_with_no_open_task_status_says_so_and_counts_the_finished(self):
        self.completed()
        self.committed("F001")
        self.cancelled("Document the query encoding", "P0")
        self.by_hand("Trim trailing slashes in paths", "P2")
        self.quota()
        output = self.shown("status")
        self.assertEqual([], self.headers(output), f"{MARK} no block for a finished task: {output}")
        lines = [line for line in output.splitlines() if line.strip()]
        self.assertIn("No open tasks.", lines, f"{MARK} status says there is no open task: {output}")
        line = self.assertFinishedLine(output, 3)
        self.assertEqual(lines.index("No open tasks.") + 1, lines.index(line),
                         f"{MARK} the finished line follows No open tasks.: {output}")
        self.assertIn("Quota", lines, f"the Quota section is shown: {output}")
        self.assertLess(lines.index(line), lines.index("Quota"), f"{MARK} Quota comes last: {output}")

    def test_with_no_finished_task_no_line_counts_them(self):
        self.refined()                                   # F001 · P1 · its scope waits for approval
        self.register("Add HEAD support", "P2")         # F002 · open
        output = self.shown("status")
        self.assertEqual(["F001", "F002"], self.headers(output), f"{MARK} both open tasks are shown: {output}")
        self.assertEqual([], self.finished_lines(output), f"nothing is hidden, so no line says so: {output}")

    def test_one_finished_task_is_counted_in_the_singular(self):
        self.cancelled("Document the query encoding", "P0")  # F001
        self.register("Add HEAD support", "P2")              # F002 · open
        output = self.shown("status")
        self.assertEqual(["F002"], self.headers(output), f"{MARK} only the open task: {output}")
        line = self.assertFinishedLine(output, 1)
        self.assertTrue(line.startswith("1 finished task "), f"{MARK} one task, in the singular: {line}")

    def test_waiting_tasks_come_first_and_each_group_keeps_todays_order(self):
        plain = self.register("Add HEAD support", "P0")                       # F001 · open
        scope = self.refined_task("Document the query encoding", "P3")         # F002 · scope waits
        extra = self.refined_task("Trim trailing slashes in paths", "P2")      # F003 · extra calls wait
        self.ok("approve", extra)
        later = self.register("Report unknown headers clearly", "P1")         # F004 · open
        data = self.saved(extra)
        timing = data.setdefault("timing", {"active_seconds": 0.0, "extra_call_wait_seconds": 0.0})
        timing.pop("active", None)
        timing["extra_calls_since"] = time.time() - 60
        self.save(extra, data)
        self.assertEqual(self.info(scope)["needs_approval"], "scope", "the fixture's scope waits")
        self.assertEqual(self.info(extra)["needs_approval"], "extra model calls", "the fixture's extra calls wait")
        output = self.shown("status")
        self.assertEqual([extra, scope, plain, later], self.headers(output),
                         f"{MARK} waiting tasks first, then the others, each in today's order: {output}")


class GitAnswerTest(OpenTasks):
    def test_a_completed_task_git_cannot_read_is_open_but_not_waiting(self):
        self.completed()                                                     # F001 · P1 · Git unreadable
        self.unreadable.add(self.candidate("F001"))
        plain = self.register("Add HEAD support", "P0")                      # F002 · open
        uncommitted = self.completed_copy("Document the query encoding", "P2")  # F003 · not committed
        output = self.shown("status")
        self.assertEqual([uncommitted, plain, "F001"], self.headers(output),
                         f"{MARK} the unreadable task is open and keeps its place among the others: {output}")

    def test_a_drifted_completed_task_git_cannot_read_waits_for_its_new_baseline(self):
        self.completed()                                                     # F001 · P1 · Git unreadable
        self.unreadable.add(self.candidate("F001"))
        data = self.saved("F001")
        data["stale"] = True
        self.save("F001", data)
        plain = self.register("Add HEAD support", "P0")                      # F002 · open
        self.assertEqual(self.info("F001")["needs_approval"], "new baseline", "the fixture task has drifted")
        output = self.shown("status")
        self.assertEqual(["F001", plain], self.headers(output),
                         f"{MARK} the drifted task waits for its approval and comes first: {output}")

    def test_a_committed_task_stays_hidden_after_a_drift(self):
        self.completed()
        self.committed("F001")
        data = self.saved("F001")
        data["stale"] = True
        self.save("F001", data)
        plain = self.register("Add HEAD support", "P0")
        self.change_policy()
        self.assertEqual(self.info("F001")["needs_approval"], "new baseline", "the fixture task has drifted")
        output = self.shown("status")
        self.assertEqual([plain], self.headers(output), f"{MARK} the committed task is finished: {output}")
        self.assertFinishedLine(output, 1)


class CancelledTest(OpenTasks):
    def test_a_cancelled_task_with_a_changed_policy_does_not_wait_for_approval(self):
        self.refined()
        self.ok("cancel", "F001")
        by_hand = self.by_hand("Trim trailing slashes in paths", "P2")
        self.change_policy()
        cases = (("F001", {"text": DRIFTED, "commands": [f"{cli()} approve F001 --baseline"]}),
                 (by_hand, {"text": BY_HAND, "commands": [f"{cli()} report {by_hand}"]}))
        for key, following in cases:
            with self.subTest(task=key):
                info = self.info(key)
                self.assertEqual(info["stage"], "CANCELLED", "the fixture task is cancelled")
                self.assertEqual(info["next"], following, "the policy drifted, and Next stays as it is")
                self.assertIsNone(info["needs_approval"], f"{MARK} a cancelled task waits for no approval: {info}")
                text = self.shown("status", key)
                self.assertEqual(["Cancelled"], self.row(text, "Activity"), f"{MARK} the Activity: {text}")
                self.assertEqual([], self.row(text, "Approve"), f"{MARK} no Approve row: {text}")
                self.assertEqual([[following["text"], *following["commands"]]], self.values(text, "Next"),
                                 f"the Next text and commands stay: {text}")
                unchanged = json.loads(self.shown("show", key, "--json"))["models"]
                self.assertTrue(unchanged, f"the fixture has a configured model: {info}")
                self.assertEqual(unchanged, info["models"], "a cancelled task keeps the models show names")
                shown = self.values(text, "Next model")
                self.assertEqual(1, len(shown), f"a cancelled task keeps its Next model row: {text}")
                self.assertEqual(len(info["models"]), len(shown[0]), f"one line per model: {text}")
                for line, model in zip(shown[0], info["models"]):
                    self.assertTrue(line.startswith(f"{model['role']}: {model['provider']} / {model['model']}"),
                                    f"the Next model row names the JSON model: {line}")

    def test_a_cancelled_task_with_a_live_timer_says_cancelled(self):
        self.refined()
        self.ok("cancel", "F001")
        self.live_timer("F001")
        info = self.info("F001")
        self.assertEqual(info["stage"], "CANCELLED", "the fixture task is cancelled")
        self.assertEqual(info["next"], {"text": WORKING, "commands": [f"{cli()} status F001"]},
                         "Next stays as it is")
        text = self.shown("status", "F001")
        self.assertEqual(["Cancelled"], self.row(text, "Activity"), f"{MARK} a cancelled task is not working: {text}")

    def test_an_open_task_with_a_live_timer_still_shows_working(self):
        self.refined()
        self.ok("approve", "F001")
        self.live_timer("F001")
        text = self.shown("status", "F001")
        self.assertEqual(["Working"], self.row(text, "Activity"), f"an open task keeps Working: {text}")


class UnchangedTest(OpenTasks):
    def test_status_with_an_id_shows_each_finished_task_in_full(self):
        self.five()
        for key in ("F003", "F004", "F005"):
            with self.subTest(task=key):
                output = self.shown("status", key)
                self.assertEqual([key], self.headers(output), f"status {key} shows its block: {output}")
                self.assertEqual([], self.finished_lines(output), "status ID has no finished line")
        output = self.shown("status", "F005")
        self.assertIn(f"Committed as {SHA}", output, "Next names the commit Git reports")
        self.assertIn(f"{cli()} diff F005", output, "Next lists the diff command")

    def test_status_json_and_list_hold_every_task_in_todays_order(self):
        self.five()
        order = ["F003", "F004", "F002", "F001", "F005"]
        tasks = json.loads(self.shown("status", "--json"))["tasks"]
        self.assertEqual(order, [task["id"] for task in tasks], "--json holds every task in today's order")
        lines = self.shown("list").splitlines()
        self.assertEqual(order, [line.split()[0] for line in lines[1:] if line.strip()], "list shows every task")

    def test_looking_at_status_writes_no_task_file(self):
        self.five()
        before = self.task_files()
        self.shown("status")
        self.shown("status", "F003")
        self.shown("status", "--json")
        self.assertEqual(before, self.task_files(), "status only reads")

    def test_with_no_task_registered_status_still_says_no_tasks_yet(self):
        output = self.shown("status")
        self.assertIn("No tasks yet", output, "the empty text stays")
        self.assertNotIn("No open tasks.", output, "no open-task text without a task")
        self.assertEqual([], self.finished_lines(output), "no finished line without a task")


if __name__ == "__main__":
    unittest.main()
