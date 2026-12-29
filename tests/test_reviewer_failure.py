"""F044: one reviewer that fails in a parallel review no longer cancels the reviews of the others.

The workflow runs with a cancel-aware fake provider built on the fakes of test_verrun: no model, network or CLI
is used.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import re
import sys
from threading import Barrier, Event
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_verrun as base
from verrun.core import Blocked
from verrun.providers import ProcessFailure
from verrun.workflow import Workflow

MARK = "[F044 regression]"
WAIT = 2.0  # how long a waiting reviewer waits for the failing one to fail


class CancelAwareProviders(base.FakeProviders):
    """Review roles in `fail` raise at once; the others answer unless the shared cancel flag is set meanwhile."""

    def __init__(self):
        super().__init__()
        self.fail = {}
        self.failed = Event()
        self.review_start = None
        self.cancelled = []

    def invoke(self, role, model, prompt, cwd, schema):
        binding = dict(zip(("task_id", "stage"), re.match(r"Task (\S+) · (\S+) · ", prompt).groups()))
        stage = binding["stage"]
        if stage != "review":
            return super().invoke(role, model, prompt, cwd, schema)
        if self.review_start is not None:
            self.review_start.wait(timeout=10)
        error = self.fail.get(role)
        if error is not None:
            self.calls.append((stage, role, cwd))
            self.failed.set()
            raise error
        if self.review_start is not None:
            stopped = self.cancel.wait()
        elif self.fail:
            self.failed.wait(WAIT)
            stopped = self.cancel.wait(0.5)
        else:
            stopped = self.cancel.is_set()
        if stopped:
            self.calls.append((stage, role, cwd))
            self.cancelled.append(role)
            raise ProcessFailure("cancelled", "fake")
        return super().invoke(role, model, prompt, cwd, schema)


class ReviewerFailureTest(unittest.TestCase):
    flow = base.WorkflowTest.flow
    git = base.WorkflowTest.git
    load = base.WorkflowTest.load
    confirm = base.WorkflowTest.confirm
    refined = base.WorkflowTest.refined

    def setUp(self):
        base.WorkflowTest.setUp(self)
        self.providers = CancelAwareProviders()
        self.cfg["verrun"]["parallel_reviews"] = True
        security = patch.object(Workflow, "security_review", return_value=True)
        security.start()
        self.addCleanup(security.stop)

    def stopped(self, fail):
        """Runs the plan reviews with the given reviewers failing and returns the error the task stopped with."""
        self.providers.fail = fail
        with redirect_stdout(StringIO()):
            self.refined()
            self.flow.approve("baseline", self.confirm)
            with self.assertRaises((Blocked, ProcessFailure)) as raised:
                self.flow.advance()
        return raised.exception

    def saved(self):
        return set(self.flow.data["reviews"].get("review", {}))

    def test_quota_failure_keeps_other_reviews(self):
        quota = ProcessFailure("quota", "fake")
        error = self.stopped({"tester": quota})
        self.assertIs(error, quota, f"{MARK} the quota failure is raised unchanged")
        self.assertEqual(error.kind, "quota", f"{MARK} the task stops on the quota failure")
        self.assertFalse(self.providers.cancel.is_set(), f"{MARK} a reviewer failure does not cancel the others")
        self.assertEqual(self.saved(), {"architect", "security_reviewer"},
                         f"{MARK} the reviews of the other reviewers are saved")

    def test_resume_calls_only_failed_reviewer(self):
        self.stopped({"tester": ProcessFailure("quota", "fake")})
        self.providers.cancel.clear()  # a new command starts with a clear flag
        self.providers.fail = {}
        before = len(self.providers.calls)
        with redirect_stdout(StringIO()):
            self.flow.state.move("BLOCKED", "quota")
            resumed = self.load()
            resumed.state.move(resumed.data["resume_stage"], "resume")
            resumed.advance()
        new = [role for stage, role, _ in self.providers.calls[before:] if stage == "review"]
        self.assertEqual(new, ["tester"], f"{MARK} resume calls only the reviewer without a saved result")
        self.assertEqual(resumed.data["stage"], "PLAN_APPROVAL_REQUIRED", f"{MARK} the resumed reviews complete")

    def test_ctrl_c_cancels_all_reviewers(self):
        # Start all three reviewers before the interrupt. Their wait expires when
        # the pool starts shutting down, so a missing cancellation cannot hang the test.
        self.providers.fail = {"tester": KeyboardInterrupt()}
        self.providers.review_start = Barrier(3)
        released = Event()
        expired = Event()

        class ReviewCancellation(Event):
            def set(self):
                super().set()
                released.set()

            def wait(self, timeout=None):
                if not released.wait(10 if timeout is None else timeout):
                    expired.set()
                return self.is_set()

        class ReviewPool(ThreadPoolExecutor):
            def shutdown(self, *args, **kwargs):
                if not released.is_set():
                    expired.set()
                    released.set()
                super().shutdown(*args, **kwargs)

        self.providers.cancel = ReviewCancellation()
        with redirect_stdout(StringIO()):
            self.refined()
            self.flow.approve("baseline", self.confirm)
            with patch("verrun.workflow_reviews.ThreadPoolExecutor", ReviewPool), self.assertRaises(KeyboardInterrupt):
                self.flow.advance()
        self.assertTrue(self.providers.cancel.is_set(), "Ctrl-C sets the cancel flag")
        self.assertEqual(sorted(self.providers.cancelled), ["architect", "security_reviewer"],
                         "every other reviewer is stopped")
        self.assertEqual(self.saved(), set(), "no review of a stopped reviewer is saved")
        self.assertFalse(expired.is_set(), "cancellation releases the reviewers before their wait expires")
        journals = [json.loads(path.read_text()) for path in self.flow.state.directory.glob("*/result.json")]
        stopped = [r for r in journals if r["stage"] == "review"]
        self.assertEqual(len(stopped), 3)
        self.assertTrue(all(r.get("unfinished") and r.get("failure_kind") == "interrupted" for r in stopped))
        self.assertEqual(self.flow.interrupted_calls(), 3)

    def test_two_failures_name_both_roles(self):
        error = self.stopped({"architect": ProcessFailure("timeout", "fake"),
                              "tester": ProcessFailure("quota", "fake")})
        self.assertIsInstance(error, Blocked, f"{MARK} two failures stop the task with one combined error")
        message = str(error)
        for part in ("architect", "timeout", "tester", "quota"):
            self.assertIn(part, message, f"{MARK} the message names {part}: {message}")
        self.assertIn("security_reviewer", self.saved(), f"{MARK} the review that succeeded is saved")
        self.assertFalse(self.providers.cancel.is_set(), f"{MARK} a reviewer failure does not cancel the others")

    def test_two_quota_failures_of_one_provider_stay_a_quota_failure(self):
        failures = {role: ProcessFailure("quota", "fake") for role in ("architect", "tester")}
        for failure in failures.values():
            failure.resets_at = 1_800_000_000
        self.cfg["roles"]["tester"] = dict(self.cfg["roles"]["architect"])
        error = self.stopped(failures)
        self.assertIsInstance(error, ProcessFailure, "the command still knows that the quota is empty")
        self.assertEqual((error.kind, error.resets_at), ("quota", 1_800_000_000))
        for role in failures:
            self.assertIn(role, str(error))


if __name__ == "__main__":
    unittest.main()
