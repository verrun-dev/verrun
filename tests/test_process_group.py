"""What the end of a check's process group means: gone, still running, or not certain."""

import json
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
from threading import Event
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import providers
from verrun.kernel import Blocked
from verrun.model_call import recorded_call
from verrun.providers import ProcessFailure, run_process, run_streaming

LIVE, GONE, DENIED = None, ProcessLookupError, PermissionError


class Clock:
    def __init__(self):
        self.now = 0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class Group:
    """The system's answers for one process group, in order; the last one repeats. No real signal is sent."""

    def __init__(self, *answers):
        self.answers, self.sent = list(answers), []

    def __call__(self, pgid, sig):
        self.sent.append(sig)
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if answer is not None:
            raise answer()

    @property
    def signals(self):
        return [sig for sig in self.sent if sig]


class Leader:
    """A leader that has finished, or runs until its group is signalled."""
    pid = 424242

    def __init__(self, group, runs=False):
        self.group, self.runs, self.returncode = group, runs, None

    def poll(self):
        if not self.runs or self.group.signals:
            self.returncode = 0
        return self.returncode

    def communicate(self, input=None, timeout=None):
        if self.poll() is None:
            raise subprocess.TimeoutExpired("fixture", timeout)
        return "out", ""


class ProcessGroupTest(unittest.TestCase):
    def run_check(self, group, call=run_process, runs=False, **options):
        options = {"timeout": 0 if runs else 60, "progress": False, "quiescent": True, **options}
        with (patch.object(providers.os, "killpg", group), patch.object(providers, "time", Clock()),
              patch.object(providers.subprocess, "Popen", lambda *_, **__: Leader(group, runs))):
            return call(["fixture"], Path("."), label="DIFF-2", **options)

    def test_a_group_that_is_gone_is_accepted_at_once(self):
        group = Group(GONE)
        self.assertEqual(self.run_check(group).stdout, "out")
        self.assertEqual(group.sent, [0])

    def test_exiting_members_are_waited_for_until_the_group_is_gone(self):
        group = Group(DENIED, DENIED, GONE)
        self.assertEqual(self.run_check(group).code, 0)
        self.assertEqual(group.sent, [0, 0, 0])

    def test_a_running_member_is_refused_and_stopped(self):
        group = Group(LIVE)
        with self.assertRaisesRegex(Blocked, "^DIFF-2: background processes remained after the check$"):
            self.run_check(group)
        self.assertEqual(group.signals, [signal.SIGTERM, signal.SIGKILL])

    def test_an_id_responding_again_after_denial_is_not_safe_to_signal(self):
        group = Group(DENIED, LIVE)
        with self.assertRaisesRegex(Blocked, "cannot inspect"):
            self.run_check(group)
        self.assertEqual(group.sent, [0, 0])

    def test_an_answer_that_stays_uncertain_is_refused_without_a_signal(self):
        group = Group(DENIED)
        with self.assertRaisesRegex(Blocked, "^DIFF-2: cannot inspect the check process group$"):
            self.run_check(group)
        self.assertEqual(group.signals, [])
        self.assertGreater(len(group.sent), 1)
        self.assertLess(len(group.sent), 500)

    def test_a_timeout_stays_a_timeout_when_the_members_exit_during_the_cleanup(self):
        group = Group(LIVE, DENIED, DENIED, GONE)  # TERM reaches them, KILL finds them exiting
        with self.assertRaises(ProcessFailure) as stopped:
            self.run_check(group, runs=True)
        self.assertEqual(stopped.exception.kind, "timeout")

    def test_a_cleanup_that_stays_uncertain_names_the_timeout_and_is_no_plain_timeout(self):
        with self.assertRaisesRegex(Blocked, "^DIFF-2: timeout; DIFF-2: cannot terminate the check process group$"):
            self.run_check(Group(LIVE, DENIED), runs=True)

    def test_a_group_seen_gone_is_never_signalled_again(self):
        group = Group(LIVE, GONE)
        with self.assertRaises(ProcessFailure):
            self.run_check(group, runs=True)
        self.assertEqual(group.sent, [signal.SIGTERM, signal.SIGKILL])

    def test_denied_term_can_only_be_followed_by_read_only_checks(self):
        group = Group(DENIED, LIVE)
        with self.assertRaisesRegex(Blocked, "cannot terminate"):
            self.run_check(group, runs=True)
        self.assertEqual(group.sent, [signal.SIGTERM, 0])

    def test_a_cancelled_check_only_cleans_up_once(self):
        cancel = Event()
        with patch.object(cancel, "is_set", side_effect=[False, True]):
            group = Group(LIVE, GONE)
            with self.assertRaises(ProcessFailure) as stopped:
                self.run_check(group, cancel=cancel)
            self.assertEqual(stopped.exception.kind, "cancelled")
            self.assertEqual(group.sent, [signal.SIGTERM, signal.SIGKILL])

    def test_ctrl_c_is_not_hidden_by_a_denied_cleanup(self):
        def call(argv, cwd, *, label, **_):
            return run_streaming(argv, cwd, label, 60, 60, None, {}, None)

        with patch.object(providers.os, "pread", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.run_check(Group(DENIED), call, runs=True)

    def test_model_interruption_is_saved_even_if_cleanup_fails(self):
        cancel = Event()
        cancel.set()

        def call(argv, cwd, *, label, **_):
            return run_streaming(argv, cwd, label, 60, 60, None, {}, cancel)

        for answers in ((LIVE, DENIED, GONE), (DENIED,), (DENIED, LIVE)):
            with self.subTest(answers=answers), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                work = root / "work"
                work.mkdir()
                group = Group(*answers)
                record = {"stage": "implement", "counted": 1}
                with self.assertRaises(ProcessFailure) as stopped:
                    with recorded_call(root, record, work, {"provider": "codex"}, time.monotonic(), str):
                        self.run_check(group, call, runs=True)
                self.assertEqual(stopped.exception.kind, "cancelled")
                saved = json.loads((root / "result.json").read_text())
                self.assertTrue(saved["unfinished"])
                self.assertEqual(saved["failure_kind"], "interrupted")
                self.assertEqual(saved["counted"], 1)
                self.assertEqual(group.signals, [signal.SIGTERM, signal.SIGKILL] if answers[0] is LIVE
                                 else [signal.SIGTERM])


if __name__ == "__main__":
    unittest.main()
