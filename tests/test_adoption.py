"""Manual Git proposals are read locally, without checking out or modifying the proposed tree."""
from contextlib import redirect_stdout
from copy import deepcopy
from io import StringIO
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import adoption
from verrun.core import Blocked, State, derived_entries, identity, load_config
from verrun.providers import ProcessResult
from verrun.quality import Quality
from verrun.workflow import Workflow


TEST, IMPL = "tests/test_calc.py", "src/calc.py"
ORIGINAL = "def test_original():\n    assert 1\n"
ADDITION = 'def test_added():\n    assert 2, "[T1 regression] reason"\n'
FIX = "value = 2\n"


class AdoptionTest(unittest.TestCase):
    def git(self, *args):
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
        return subprocess.check_output(["git", "-c", "user.name=Test", "-c", "user.email=t@example.invalid",
                                        *args], cwd=self.root, env=env).decode().strip()

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.git("init", "-q")
        for path, text in ((TEST, ORIGINAL), (IMPL, "value = 1\n")):
            (self.root / path).parent.mkdir()
            (self.root / path).write_text(text)
        self.git("add", "src", "tests")
        self.git("commit", "-qm", "baseline")
        cfg = load_config(Path(__file__).parent / "fixtures/python-project/.verrun/verrun.toml", include_local=False)
        task = {"id": "T1", "directory": "task"}
        state = State(self.root / "task", task)
        state.data.update(baseline=identity(self.root, cfg), approvals={"final": {"binding": "old"}},
                          edits={IMPL: "prior edit"}, refinement={"verification": "red", "red_suite": "test_calc",
                                                                 "test_files": [TEST], "implementation_files": [IMPL],
                                                                 "paths": []})
        self.flow = Workflow(self.root, cfg, task, state, None, None)
        self.flow.state.save()
        self.base = state.data["baseline"]["commit"]

    def commit(self, edits, *, executable=False):
        for name, text in edits.items():
            path = self.root / name
            if text is None:
                path.unlink()
            elif isinstance(text, bytes):
                path.write_bytes(text)
            elif isinstance(text, Path):
                path.unlink()
                path.symlink_to(text)
            else:
                path.write_text(text)
        if executable:
            (self.root / IMPL).chmod(0o755)
        self.git("add", "--", *edits)
        self.git("commit", "-qm", "candidate")
        sha = self.git("rev-parse", "HEAD")
        self.git("checkout", "-q", "--detach", self.base)
        return sha

    def test_exact_proposal_without_mutating_the_attempt_or_checkout(self):
        edits = {TEST: ORIGINAL + ADDITION, IMPL: FIX}
        sha = self.commit(edits)
        old = deepcopy(self.flow.data)
        self.assertEqual((sha, edits), adoption.propose(self.flow, sha[:12]))
        self.assertEqual(old, self.flow.data)
        self.assertEqual(self.base, self.git("rev-parse", "HEAD"))
        self.assertEqual(ORIGINAL, (self.root / TEST).read_text())

    def test_only_a_local_sha_with_the_single_approved_parent(self):
        sha = self.commit({TEST: ORIGINAL + ADDITION})
        tree = self.git("rev-parse", sha + "^{tree}")
        next_sha = self.git("commit-tree", tree, "-p", sha, "-m", "wrong parent")
        merge = self.git("commit-tree", tree, "-p", self.base, "-p", sha, "-m", "merge")
        for ref in ("HEAD", "abc", tree, self.base, next_sha, merge):
            with self.subTest(ref=ref), self.assertRaises(Blocked):
                adoption.propose(self.flow, ref)
        (self.root / IMPL).write_text("local drift\n")
        with self.assertRaisesRegex(Blocked, "committed parent"):
            adoption.propose(self.flow, sha)

    def test_reject_unapproved_paths_deletions_links_mode_changes_and_derived_outputs(self):
        tests = {TEST: ORIGINAL + ADDITION}
        for edits in ({"outside.txt": "x"}, {IMPL: None}, {IMPL: Path("../tests/test_calc.py")}):
            with self.subTest(edits=edits), self.assertRaises(Blocked):
                adoption.propose(self.flow, self.commit({**tests, **edits}))
        with self.assertRaisesRegex(Blocked, "modes"):
            adoption.propose(self.flow, self.commit({**tests, IMPL: FIX}, executable=True))
        self.flow.cfg["quality"]["derived"] = [{"name": "generated", "paths": [IMPL]}]
        with self.assertRaisesRegex(Blocked, "derived"):
            adoption.propose(self.flow, self.commit({**tests, IMPL: FIX}))

    def test_only_safe_text_and_preserved_test_lines_and_definitions(self):
        for text in (b"\xff", b"\0", "", "key = 'ghp_1234567890abcdef'\n"):
            with self.subTest(text=text), self.assertRaises(Blocked):
                adoption.propose(self.flow, self.commit({TEST: ORIGINAL + ADDITION, IMPL: text}))
        for text in (ADDITION, ORIGINAL + ADDITION.replace("test_added", "test_original"), ORIGINAL + "# comment\n"):
            with self.subTest(text=text), self.assertRaises(Blocked):
                adoption.propose(self.flow, self.commit({TEST: text}))
        with self.assertRaisesRegex(Blocked, "RED test file"):
            adoption.propose(self.flow, self.commit({IMPL: FIX}))

    def test_approved_updates_are_reapplied_by_the_engine_and_must_match(self):
        before, after = "    assert 1", '    assert 2, "[T1 regression] changed"'
        self.flow.data["refinement"]["test_updates"] = [
            {"path": TEST, "before": before, "after": after, "reason": "Changed requirement"}]
        updated = ORIGINAL.replace(before, after)
        sha = self.commit({TEST: updated})
        self.assertEqual((sha, {}), adoption.propose(self.flow, sha))
        sha = self.commit({TEST: updated + ADDITION})
        self.assertEqual((sha, {TEST: ORIGINAL + ADDITION}), adoption.propose(self.flow, sha))
        for text in (ORIGINAL + ADDITION, updated.replace("assert 2", "assert 3")):
            with self.subTest(text=text), self.assertRaises(Blocked):
                adoption.propose(self.flow, self.commit({TEST: text}))

    def test_green_route_accepts_production_only_and_limits_new_files(self):
        new = "src/new.py"
        self.flow.data["refinement"].update(verification="green", test_files=[], implementation_files=[IMPL, new])
        self.flow.configure_scope(self.flow.data["refinement"])
        sha = self.commit({IMPL: FIX, new: "pass\n"})
        self.assertEqual((sha, {IMPL: FIX, new: "pass\n"}), adoption.propose(self.flow, sha))
        with self.assertRaisesRegex(Blocked, "bounded"):
            adoption.propose(self.flow, self.commit({new: "x" * 32769}))

    def test_green_adoption_generates_derived_files_and_requires_a_fresh_final_review_without_red(self):
        sha = self.commit({IMPL: FIX})
        flow = self.flow
        generated = "src/generated.py"
        flow.cfg["quality"]["derived"] = [{"name": "GENERATE", "argv": ["python3", "generate.py"],
                                            "paths": [generated]}]
        derived_entries(flow.cfg)
        flow.quality = Quality(flow.cfg)
        flow.providers = SimpleNamespace(subscription=True)
        flow.spec_path.write_text("Update the value and its generated copy.\n")
        flow.data.pop("baseline")
        flow.data.update(stage="REFINED", approvals={}, edits={})
        flow.data["refinement"].update(outcome="ready", risk="low", pipeline="fast",
                                       verification="green", test_files=[])
        flow.configure_scope(flow.data["refinement"])
        flow.prepare()
        self.assertTrue(flow.approve("baseline", lambda *_: True))
        flow.data.update(stage="FINAL_APPROVAL_REQUIRED", final_review={"verdict": "APPROVED"},
                         gates=[{"gate": "OLD", "passed": True}], verified_candidate="old")
        flow.data["approvals"]["final"] = {"binding": "old"}
        flow.data["role_providers"] = {"developer": ["codex"]}
        flow.state.save()

        def build(argv, cwd, *, label, **kwargs):
            if label == "GENERATE":
                self.assertEqual((cwd / IMPL).read_text(), FIX)
                (cwd / generated).write_text("# generated\n" + FIX)
            elif label == "UNITTEST":
                if (cwd / IMPL).read_text() == FIX:
                    self.assertEqual((cwd / generated).read_text(), "# generated\n" + FIX)
                (cwd / "build").mkdir()
                (cwd / "build/tests.xml").write_text(
                    '<testsuite name="calc" tests="1" errors="0" failures="0">'
                    '<testcase classname="calc" name="test_original"/></testsuite>')
            else:
                self.assertIn(label, ("DIFF-1", "DIFF-2"))
            return ProcessResult(argv, 0, 0.01, "", "")

        def review(stage, role, *, edited, context):
            self.assertEqual((stage, role, edited), ("final-review", "code_reviewer", True))
            self.assertIn(generated, context["Candidate diff"])
            self.assertIn("GENERATE", context["Quality results"])
            self.assertIn("UNITTEST", context["Quality results"])
            return {"verdict": "APPROVED", "binding": {**flow.binding(diff=True), "stage": stage},
                    "artifact": flow.artifact("fresh-review.md", "Reviewed the fresh candidate.\n")}

        flow.invoke = Mock(side_effect=review)
        with redirect_stdout(StringIO()), patch("verrun.quality.run_process", side_effect=build), \
                patch("verrun.quality.java_runtimes", return_value={}), \
                patch.object(Quality, "runtime_identity", return_value=[{"python3": [sys.executable, 1]}, {}]), \
                patch.object(Quality, "red", side_effect=AssertionError("Unexpected RED")):
            self.assertTrue(flow.adopt(sha, lambda *_: True))
            self.assertEqual(flow.data["stage"], "GREEN_VERIFICATION")
            self.assertNotIn("final_review", flow.data)
            self.assertFalse(flow.data.get("role_providers"))
            flow.advance()
        flow.invoke.assert_called_once()
        self.assertEqual(flow.data["stage"], "FINAL_APPROVAL_REQUIRED")
        self.assertEqual(flow.data["derived"], {generated: "GENERATE"})
        self.assertEqual(flow.data["edits"], {IMPL: FIX, generated: "# generated\n" + FIX})
        self.assertEqual(flow.data["verified_candidate"], flow.candidate_hash())
        self.assertEqual(flow.data["final_review"]["binding"], flow.binding(diff=True))
        self.assertNotIn("final", flow.data["approvals"])
        self.assertEqual({gate["gate"] for gate in flow.data["gates"]}, {"GENERATE", "UNITTEST", "DIFF-1", "DIFF-2"})
        self.assertFalse((self.root / generated).exists())

    def test_a_changelog_the_engine_added_to_the_scope_keeps_the_approval_valid(self):
        # Regression: every import was refused as stale in a project whose CHANGELOG.md the engine had added itself.
        flow, edits = self.flow, {TEST: ORIGINAL + ADDITION, IMPL: FIX}
        sha = self.commit(edits)
        flow.quality, flow.providers = Quality(flow.cfg), SimpleNamespace(subscription=True)
        flow.spec_path.write_text("Update the value.\n")
        flow.data.pop("baseline")
        flow.data.update(stage="REFINED", approvals={}, edits={}, automatic_changelog=True)
        flow.data["refinement"].update(outcome="ready", risk="low", pipeline="fast")
        flow.configure_scope(flow.data["refinement"])
        with redirect_stdout(StringIO()):
            flow.prepare()
            self.assertTrue(flow.approve("baseline", lambda *_: True))
            approved = deepcopy(flow.data["approvals"]["baseline"])
            self.assertTrue(flow.adopt(sha, lambda *_: True))
        self.assertTrue(approved["binding"]["scope"]["automatic_changelog"])
        self.assertEqual(flow.data["approvals"], {"baseline": approved})
        self.assertTrue(flow.has_approval("baseline"))
        self.assertEqual((flow.data["stage"], flow.data["edits"], flow.data["set_aside"]),
                         ("RED_VERIFICATION", {TEST: edits[TEST]}, {IMPL: FIX}))

    def test_changes_scheduled_after_red_do_not_supply_the_red_proof(self):
        self.flow.data["refinement"]["test_updates"] = [
            {"path": TEST, "before": "    assert 1", "after": "    assert 2", "reason": "Changed requirement"}]
        updated = ORIGINAL.replace("assert 1", "assert 2")
        with self.assertRaisesRegex(Blocked, "before RED"):
            adoption.propose(self.flow, self.commit({TEST: updated, IMPL: FIX}))
        sha = self.commit({TEST: updated + ADDITION})
        self.assertEqual((sha, {TEST: ORIGINAL + ADDITION}), adoption.propose(self.flow, sha))
        self.flow.data["refinement"]["verification"] = "green"
        self.flow.configure_scope(self.flow.data["refinement"])
        with self.assertRaisesRegex(Blocked, "approved test change"):
            adoption.propose(self.flow, self.commit({IMPL: FIX}))

    def test_archive_keeps_approvals_and_nested_evidence_without_lock_or_other_attempts(self):
        directory = self.flow.state.directory
        previous = self.flow.state.file.read_bytes()
        proof = directory / "runs/1/result"
        proof.parent.mkdir(parents=True)
        proof.write_bytes(b"report")
        with self.flow.state.lock():
            self.assertEqual("attempts/1", adoption.archive(self.flow))
            proof.write_bytes(b"replacement")
            self.flow.data["approvals"].clear()
            self.flow.state.save()
            self.assertEqual("attempts/2", adoption.archive(self.flow))
        self.assertEqual(previous, (directory / "attempts/1/state.json").read_bytes())
        self.assertEqual(b"report", (directory / "attempts/1/runs/1/result").read_bytes())
        self.assertFalse((directory / "attempts/2/attempts").exists())
        self.assertFalse((directory / "attempts/2/lock").exists())

    def test_archive_refuses_links_before_publishing_state(self):
        directory = self.flow.state.directory
        (directory / "evidence").symlink_to(self.root / "src")
        with self.assertRaises(Blocked):
            adoption.archive(self.flow)
        self.assertFalse((directory / "attempts/1/state.json").exists())
        self.assertTrue(self.flow.state.file.is_file())


if __name__ == "__main__":
    unittest.main()
