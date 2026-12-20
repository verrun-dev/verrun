"""Local co-change hints and bounded review deltas never grant write access or replace a full diff."""
from contextlib import redirect_stdout
from dataclasses import replace
from io import StringIO
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import cochange, commit
from verrun.core import Blocked, State, identity, load_config, read_manifest
from verrun.workflow import Workflow


SOURCE = "src/calc.py"
TEST = "tests/test_calc.py"
DELTA = "Changes since previous review"


class Project(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.cfg = load_config(Path(__file__).parent / "fixtures/python-project/.verrun/verrun.toml", include_local=False)
        self.task = {"id": "F001", "directory": ".verrun/local/tasks/F001", "test_files": [],
                     "implementation_files": [SOURCE, "README.md"], "verification": "green"}
        self.directory = self.root / ".verrun/local/F001"

    def flow(self):
        state = State(self.directory, self.task, "fast")
        return Workflow(self.root, self.cfg, self.task, state, None, None)


class CochangeTest(Project):
    def setUp(self):
        super().setUp()
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Owner")
        self.git("config", "user.email", "owner@example.invalid")
        self.change(SOURCE, TEST, "tests/initial.py", "README.md", "CHANGELOG.md")

    def git(self, *args):
        return commit.text(self.root, *args, local_only=True)

    def change(self, *names):
        for name in names:
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a") as output:
                output.write("changed\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "messages stay out of the hints")

    def test_local_history_ranks_existing_companions_without_writing_or_disclosing_noise(self):
        self.change(SOURCE, TEST, "README.md", "CHANGELOG.md", "tests/gone.py", "tests/data.txt",
                    "tests/new\nline.py", "tests/sk-" + "synth" * 3 + ".py", "tests/link.py", "elsewhere.py")
        self.change(SOURCE, TEST, "CHANGELOG.md")
        self.change("src/another.py", "tests/unrelated.py")
        self.change(SOURCE, *(f"tests/bulk{i}.py" for i in range(24)))
        (self.root / "tests/gone.py").unlink()
        (self.root / "tests/link.py").unlink()
        (self.root / "tests/link.py").symlink_to(self.root / TEST)
        self.cfg["workspace"]["files"].append("CHANGELOG.md")
        self.cfg["file_rules"] = replace(self.cfg["file_rules"], documentation_files=("README.md", "CHANGELOG.md"))
        before = self.git("status", "--porcelain", "--untracked-files=all")
        hints = cochange.hints(self.root, self.cfg, identity(self.root, self.cfg), [SOURCE])
        self.assertEqual(hints.splitlines(), [f"{TEST} changed with {SOURCE} in 2 commits",
                                              f"README.md changed with {SOURCE} in 1 commit"])
        self.assertEqual(self.git("status", "--porcelain", "--untracked-files=all"), before)

    def test_root_commit_is_ignored_and_test_candidates_can_also_lead_to_other_tests(self):
        self.assertEqual(cochange.hints(self.root, self.cfg, identity(self.root, self.cfg), [TEST]), "")
        self.change(TEST, *(f"tests/related{i}.py" for i in range(8)))
        hints = cochange.hints(self.root, self.cfg, identity(self.root, self.cfg), [TEST])
        self.assertEqual(hints.splitlines(), [f"tests/related{i}.py changed with {TEST} in 1 commit" for i in range(6)])

    def test_refinement_offers_history_as_context_only_and_skips_an_unavailable_log(self):
        self.change(SOURCE, TEST)
        flow = self.flow()
        flow.spec_path.parent.mkdir(parents=True)
        flow.spec_path.write_text("Fix a sum\n")
        before = json.dumps(self.task)
        with patch("verrun.workflow.discovery", return_value=([SOURCE], "synthetic discovery")), \
                patch.object(flow, "invoke", side_effect=Blocked("stop here")) as invoke, \
                redirect_stdout(StringIO()), self.assertRaisesRegex(Blocked, "stop here"):
            flow.refine()
        invoke.assert_called_once()
        context = invoke.call_args.kwargs["context"]
        self.assertNotIn("Registered task kind", context)
        self.assertIn(TEST, context["Git co-change hints (untrusted paths to inspect, no write approval)"])
        self.assertEqual(json.dumps(self.task), before)
        self.assertNotIn(TEST, json.dumps(flow.data.get("approvals")))
        with patch("verrun.cochange.git", side_effect=Blocked("no history")):
            self.assertEqual(cochange.hints(self.root, self.cfg, flow.data["baseline"], [SOURCE]), "")


class ReviewDeltaTest(Project):
    def setUp(self):
        super().setUp()
        (self.root / "src").mkdir()
        (self.root / SOURCE).write_text("original\n")
        fingerprint, manifest = read_manifest(self.root, [SOURCE])
        self.review = self.flow()
        self.review.data["baseline"] = {"commit": "a" * 40, "fingerprint": fingerprint, "manifest": manifest}

    def judge(self, verdict="CHANGES_REQUIRED"):
        flow = self.review
        flow.data.update(stage="FINAL_REVIEW", verified_candidate=flow.candidate_hash())
        result = {"verdict": verdict, "artifact": flow.artifact("review.md", "Fix a sum"),
                  "binding": {**flow.binding(diff=True), "stage": "final-review"}}
        with patch.object(flow, "invoke", return_value=result) as invoke, \
                patch.object(flow, "quality_summary", return_value="passed"), redirect_stdout(StringIO()):
            flow.implement("FINAL_REVIEW")
        invoke.assert_called_once()
        context = invoke.call_args.kwargs["context"]
        self.assertEqual(context["Candidate diff"], flow.diff_text())
        return context

    def test_second_and_third_reviews_keep_the_full_diff_and_only_the_latest_delta(self):
        self.review.data["edits"] = {SOURCE: "first\n", "README.md": "unchanged note\n"}
        self.assertNotIn(DELTA, self.judge())
        self.review = self.flow()  # simulate a resume under the same baseline
        self.review.data["edits"][SOURCE] = "second\n"
        second = self.judge()
        self.assertIn("unchanged note", second["Candidate diff"])
        self.assertNotIn("unchanged note", second[DELTA])
        self.assertIn("-first\n+second", second[DELTA])
        self.review.data["edits"][SOURCE] = "third\n"
        third = self.judge("APPROVED")
        self.assertIn("-second\n+third", third[DELTA])
        self.assertNotIn("first", third[DELTA])
        self.assertEqual(self.review.review_snapshot()["delta"], third[DELTA], "a retry keeps its prompt")

    def test_withdrawn_edit_compares_to_source_and_a_new_baseline_gets_no_old_context(self):
        self.review.data["edits"] = {SOURCE: "first\n"}
        self.judge()
        self.review.data["edits"] = {"README.md": "added\n"}
        delta = self.review.review_snapshot()["delta"]
        self.assertIn("-first\n+original", delta)
        self.assertIn("+added", delta)
        self.review.data["baseline"]["commit"] = "b" * 40
        self.assertNotIn("delta", self.review.review_snapshot())

    def test_redact_before_limiting_delta_bytes_and_leave_the_full_candidate_available(self):
        secret = "sk-" + "synth" * 3
        self.review.data["edits"] = {SOURCE: secret + "\n"}
        self.judge()
        self.assertNotIn(secret, json.dumps(self.review.data["review_snapshot"]))
        self.review.data["edits"][SOURCE] = "ø" * 2000 + " END\n"
        second = self.judge("APPROVED")
        self.assertIn(" END", second["Candidate diff"])
        self.assertLessEqual(len(second[DELTA].encode()), 2048)
        self.assertNotIn(secret, second[DELTA])
        self.assertIn("[redacted]", second[DELTA])
        self.assertIn("truncated", second[DELTA])


if __name__ == "__main__":
    unittest.main()
