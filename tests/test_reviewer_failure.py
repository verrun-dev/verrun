"""F044: one reviewer that fails in a parallel review no longer cancels the reviews of the others.

The workflow runs with a cancel-aware fake provider built on the fakes of test_verrun: no model, network or CLI
is used.
"""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import re
import sys
from threading import Event
import time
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
        self.settle = 0.5
        self.cancelled = []

    def invoke(self, role, model, prompt, cwd, schema):
        binding = json.loads(re.search(r"Echo these exact JSON identity fields: (.+)", prompt).group(1))
        stage = binding["stage"]
        if stage != "review":
            return super().invoke(role, model, prompt, cwd, schema)
        error = self.fail.get(role)
        if error is not None:
            self.calls.append((stage, role, cwd))
            self.failed.set()
            raise error
        if self.fail:
            self.failed.wait(WAIT)
            stopped = self.cancel.wait(self.settle)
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
        # Behaviour that stays: this test may pass before the change.
        self.providers.fail = {"tester": KeyboardInterrupt()}
        self.providers.settle = WAIT
        with redirect_stdout(StringIO()):
            self.refined()
            self.flow.approve("baseline", self.confirm)
            start = time.monotonic()
            with self.assertRaises(KeyboardInterrupt):
                self.flow.advance()
        elapsed = time.monotonic() - start
        self.assertTrue(self.providers.cancel.is_set(), "Ctrl-C sets the cancel flag")
        self.assertEqual(sorted(self.providers.cancelled), ["architect", "security_reviewer"],
                         "every other reviewer is stopped")
        self.assertEqual(self.saved(), set(), "no review of a stopped reviewer is saved")
        self.assertLess(elapsed, 1.5, "the reviewers stop at once, not after their wait")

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
