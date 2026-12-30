"""./verrun commit: the approved candidate as one local commit on its own branch.

Every test runs in the synthetic repository of the other suites, a real Git repository in a temporary
folder, with fake agents and gates: no model, no Maven, no remote.
"""
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
import sys
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import test_verrun as legacy
import test_presentation as presentation
from verrun import main as app
from verrun import commit, rules, worktree
from verrun.core import Blocked, VerrunError, State
from verrun.intake import validate_refinement

BRANCH = "verrun/F001"


class Committing(presentation.Presentation):
    """The fixture leaves the owner's source uncommitted. Most tests start from a committed baseline instead."""

    committed = True

    def setUp(self):
        super().setUp()
        self.git("config", "user.name", "Owner")
        self.git("config", "user.email", "owner@example.invalid")
        if self.committed:
            self.git("add", "--", "shop-dsl", "consumer-tests")
            self.git("commit", "-qm", "the owner's own work")
        self.look = "y\n"  # the owner's answer to: create this branch and commit?

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, stderr=subprocess.STDOUT).decode().strip()

    def branches(self):
        return self.git("for-each-ref", "--format=%(refname) %(objectname)")

    def everything(self):
        """HEAD, the current branch, the index and every file on disk outside Git and the task state."""
        files = {path.relative_to(self.root).as_posix(): path.read_bytes() for path in sorted(self.root.rglob("*"))
                 if path.is_file() and ".git" not in path.parts and "local" not in path.parts}
        return (self.git("rev-parse", "HEAD"), self.git("symbolic-ref", "HEAD"), self.git("ls-files", "--stage"),
                self.git("status", "--porcelain", "--untracked-files=all"), files)

    def fail_to_commit(self, *argv):
        code, output = self.cli("commit", "F001", *argv)
        self.assertEqual(code, 1, output)
        return self.err.getvalue()


class CompareCommitTest(Committing):
    def completed(self):
        fake_green = self.gates.green

        def green(*args):
            return [dict(record, tests=2, failures=0, errors=0, skipped=0) for record in fake_green(*args)]

        with patch.object(self.gates, "green", side_effect=green):
            return super().completed()

    def comparison(self, sha):
        code, output = self.cli("report", "F001", "--compare-commit", sha, "--json")
        return code, json.loads(output)

    def candidate(self):
        self.completed()
        self.ok("commit", "F001")
        return self.git("rev-parse", BRANCH)

    def test_matches_tested_content_after_head_moves_and_leaves_task_and_checkout_alone(self):
        sha = self.candidate()
        self.git("commit", "-q", "--allow-empty", "-m", "HEAD has advanced")
        (self.root / legacy.PROD_PATH).write_text("unsaved changes in the owner's checkout\n")
        before = self.everything(), self.branches(), self.task_files()
        calls = list(self.providers.calls), list(self.gates.calls)
        with patch("verrun.main.Workflow", side_effect=AssertionError("comparison must not open a workflow")):
            code, report = self.comparison(sha[:12].upper())
        self.assertEqual(code, 0, report)
        self.assertEqual((report["commit"], report["content"], report["green"], report["tests"],
                          report["final_review"], report["final_approval"]),
                         (sha, "match", "recorded", 2, "APPROVED", "recorded"))
        self.assertEqual((self.everything(), self.branches(), self.task_files()), before)
        self.assertEqual((self.providers.calls, self.gates.calls), calls)

    def test_extra_file_is_reported_and_green_stays_scoped_to_the_candidate(self):
        self.candidate()
        self.git("checkout", "-q", BRANCH)
        (self.root / "extra.txt").write_text("additional content\n")
        self.git("add", "extra.txt")
        self.git("commit", "--amend", "-qm", "candidate and extra file")
        code, report = self.comparison(self.git("rev-parse", "HEAD"))
        self.assertEqual((code, report["content"], report["green"]), (1, "different", "recorded"))
        self.assertEqual(report["differences"], [{"path": "extra.txt", "reason": "change outside the saved candidate"}])

    def test_same_bytes_differ_if_the_parent_mode_or_type_changed(self):
        sha = self.candidate()
        self.git("checkout", "-q", BRANCH)
        changed_parent = self.git("commit-tree", f"{sha}^{{tree}}", "-p", sha, "-m", "new parent")
        code, report = self.comparison(changed_parent)
        self.assertEqual((code, report["content"]), (1, "different"))
        self.assertIn("only parent", report["differences"][0]["reason"])
        self.git("update-index", "--chmod=+x", legacy.PROD_PATH)
        self.git("commit", "--amend", "-qm", "same bytes, executable")
        code, report = self.comparison(self.git("rev-parse", "HEAD"))
        self.assertEqual((code, report["content"]), (1, "different"))
        self.assertEqual(report["differences"], [{"path": legacy.PROD_PATH, "reason": "file mode or type differs"}])
        path = self.root / legacy.PROD_PATH
        path.unlink()
        path.symlink_to("target")
        self.git("add", "--", legacy.PROD_PATH)
        self.git("commit", "--amend", "-qm", "same path, symlink")
        code, report = self.comparison(self.git("rev-parse", "HEAD"))
        self.assertEqual((code, report["content"]), (1, "different"))
        self.assertEqual(report["differences"], [{"path": legacy.PROD_PATH, "reason": "file mode or type differs"}])

    def test_green_is_separate_from_review_and_must_match_the_saved_candidate(self):
        sha = self.candidate()
        path = self.root / ".verrun/local/F001/state.json"
        data = self.state()
        data["stage"] = "BLOCKED"
        del data["approvals"]["final"]
        data["final_review"]["verdict"] = "CHANGES_REQUIRED"
        path.write_text(json.dumps(data))
        code, report = self.comparison(sha)
        self.assertEqual((code, report["content"], report["green"], report["final_review"], report["final_approval"]),
                         (0, "match", "recorded", "CHANGES_REQUIRED", "not_recorded"))
        path.write_text(json.dumps({**data, "gates": []}))
        code, report = self.comparison(sha)
        self.assertEqual((code, report["green"], report["tests"]), (0, "recorded", 2))
        # The test run could also belong to an older candidate while the contents and review still match.
        for gate in data["gates"]:
            gate["candidate"] = "0" * 64
        data.pop("quality_checkpoints", None)
        path.write_text(json.dumps(data))
        code, report = self.comparison(sha)
        self.assertEqual((code, report["content"], report["green"], report["tests"]), (1, "match", "not_recorded", 0))

    def test_writer_edit_preserves_the_baselines_executable_bit(self):
        self.git("update-index", "--chmod=+x", legacy.PROD_PATH)
        self.git("commit", "-qm", "executable baseline")
        (self.root / legacy.PROD_PATH).chmod(0o700)
        green = self.gates.green

        def check_modes(task, workspace, *args):
            self.assertEqual((workspace / legacy.PROD_PATH).stat().st_mode & 0o777, 0o700)
            self.assertEqual((workspace / legacy.TEST_PATH).stat().st_mode & 0o777, 0o600)
            return green(task, workspace, *args)

        with patch.object(self.gates, "green", side_effect=check_modes) as checked:
            sha = self.candidate()
        checked.assert_called_once()
        code, report = self.comparison(sha)
        self.assertEqual((code, report["content"]), (0, "match"))
        self.git("checkout", "-q", BRANCH)
        self.git("update-index", "--chmod=-x", legacy.PROD_PATH)
        self.git("commit", "--amend", "-qm", "removed executable bit")
        code, report = self.comparison(self.git("rev-parse", "HEAD"))
        self.assertEqual((code, report["content"]), (1, "different"))
        self.assertEqual(report["differences"], [{"path": legacy.PROD_PATH, "reason": "file mode or type differs"}])

    def test_unavailable_commit_or_candidate_is_unknown(self):
        self.refined()
        head = self.git("rev-parse", "HEAD")
        before = self.everything(), self.branches(), self.task_files()
        for sha, message in ((head, "no saved candidate"), ("0" * len(head), "unavailable locally"),
                             ("HEAD", "hexadecimal")):
            with self.subTest(sha=sha):
                code, report = self.comparison(sha)
                self.assertEqual((code, report["content"]), (1, "unknown"))
                self.assertIn(message, report["reason"])
        with patch("verrun.commit.git", return_value=subprocess.CompletedProcess([], 0, b"a\nb\n")):
            code, report = self.comparison("1234")
        self.assertEqual((code, report["content"]), (1, "unknown"))
        self.assertIn("ambiguous", report["reason"])
        self.assertEqual((self.everything(), self.branches(), self.task_files()), before)

    def test_baseline_with_uncommitted_source_cannot_bind_the_commit(self):
        self.candidate()
        sha = self.git("rev-parse", BRANCH)
        path = self.root / ".verrun/local/F001/state.json"
        data = self.state()
        baseline = data["baseline"]
        baseline["manifest"][legacy.PROD_PATH]["sha256"] = "0" * 64
        baseline["fingerprint"] = commit.fingerprint(baseline["manifest"])
        path.write_text(json.dumps(data))
        code, report = self.comparison(sha)
        self.assertEqual((code, report["content"]), (1, "unknown"))
        self.assertIn("saved source did not match", report["reason"])
        self.assertEqual(report["differences"], [{"path": legacy.PROD_PATH, "reason": "baseline differs from saved source"}])


class CommitTest(Committing):
    def test_verified_commit_keeps_tracked_environment_file_and_leaves_local_edits_alone(self):
        name = "shop-dsl/src/main/kotlin/.env.azure"
        path = self.root / name
        path.write_text("original")
        self.git("add", "-f", "--", name)
        self.git("commit", "-qm", "tracked environment file")
        path.write_text("local edit")
        self.completed()
        self.assertNotIn(name, self.state()["baseline"]["manifest"])
        self.ok("commit", "F001")
        self.assertEqual(self.git("rev-parse", f"{BRANCH}:{name}"), self.git("rev-parse", f"HEAD:{name}"))
        self.assertEqual(path.read_text(), "local edit")
        self.assertEqual(self.git("diff", "--cached", "--name-only"), "")

    def test_the_commit_is_the_baseline_plus_exactly_the_candidate_on_its_own_branch(self):
        self.completed()
        state = self.state()
        base, before, calls = state["baseline"]["commit"], self.everything(), list(self.providers.calls)
        output = self.ok("commit", "F001")
        made = self.git("rev-parse", BRANCH)
        self.assertEqual(self.git("rev-parse", f"{BRANCH}^"), base, "the branch starts at the approved baseline")
        self.assertEqual(self.git("rev-list", "--count", f"{base}..{BRANCH}"), "1")
        self.assertEqual(sorted(self.git("diff", "--name-only", base, BRANCH).splitlines()), sorted(state["edits"]))
        for name, content in state["edits"].items():
            self.assertEqual(self.git("show", f"{BRANCH}:{name}") + "\n", content)
        self.assertEqual(self.everything(), before, "HEAD, the branch you are on, the index and every file are as before")
        self.assertEqual(len(self.git("worktree", "list").splitlines()), 1)
        self.assertEqual(self.git("remote"), "")
        self.assertEqual((self.providers.calls, self.gates.calls), (calls, ["red", "green"]), "no model, no build")
        after = self.state()
        self.assertEqual(after.pop("engine_commit")["sha"], made, "the state notes the commit the engine made")
        self.assertEqual(after, state, "the task and its approvals are untouched")
        self.assertIn(f"Committed {made[:10]} on {BRANCH}", output)
        self.assertIn("Nothing was merged or pushed", output)
        self.assertIn(f"git merge --ff-only {BRANCH}", output)

    def test_the_message_uses_the_refinement_title_and_names_the_candidate(self):
        self.completed()
        self.ok("commit", "F001")
        message = self.git("log", "-1", "--format=%B", BRANCH)
        self.assertEqual(message.splitlines()[0], "fix(dsl): Fix path encoding")
        self.assertIn("Verrun task F001 (standard): Fix path encoding", message)
        self.assertIn("Final approval by the owner: ", message)
        self.assertIn("Co-Authored-By: Verified Run <noreply@verrun.dev>\nVerrun-Task: F001\n", message)
        self.assertEqual(self.git("log", "-1", "--format=%(trailers:key=Co-Authored-By,valueonly)", BRANCH),
                         "Verified Run <noreply@verrun.dev>")
        self.assertEqual(self.git("log", "-1", "--format=%(trailers:key=Verrun-Task,valueonly)", BRANCH), "F001")
        self.assertEqual(self.git("log", "-1", "--format=%(trailers:key=Verrun-Candidate,valueonly)", BRANCH),
                         self.state()["approvals"]["final"]["binding"]["diff_hash"])
        self.assertEqual(self.git("log", "-1", "--format=%an <%ae>", BRANCH), "Owner <owner@example.invalid>")

    def test_repository_can_opt_out_of_attribution_without_losing_evidence(self):
        self.completed()
        self.git("config", "verrun.coAuthor", "off")
        self.ok("commit", "F001", "--message", "Custom subject")
        message = self.git("log", "-1", "--format=%B", BRANCH)
        self.assertNotIn("Co-Authored-By:", message)
        self.assertIn("Verrun-Task: F001\nVerrun-Candidate:", message)

    def test_the_first_line_can_be_given_and_the_rest_is_still_generated(self):
        self.completed()
        self.ok("commit", "F001", "--message", "fix(dsl): keep the path encoding stable")
        message = self.git("log", "-1", "--format=%B", BRANCH)
        self.assertEqual(message.splitlines()[0], "fix(dsl): keep the path encoding stable")
        self.assertIn("Verrun-Candidate: ", message)
        self.git("branch", "-D", BRANCH)
        self.assertIn("one line", self.fail_to_commit("--message", "two\nlines"))

    def test_a_legacy_task_without_a_refinement_title_requires_a_message(self):
        self.completed()
        flow = self.flow()
        del flow.data["refinement"]["title"]
        flow.state.save()
        refs = self.branches()
        error = self.fail_to_commit()
        self.assertIn("no saved refinement title", error)
        self.assertIn("Pass --message", error)
        self.assertEqual(self.branches(), refs)
        self.ok("commit", "F001", "--message", "fix(dsl): preserve path encoding")
        self.assertEqual(self.git("log", "-1", "--format=%s", BRANCH), "fix(dsl): preserve path encoding")

    def test_the_first_line_follows_the_kind_of_task_and_the_one_module_it_changes(self):
        cases = [("bug", "Keep it", ["shop-dsl/src/main/A.kt", "CHANGELOG.md"], "fix(dsl): Keep it"),
                 ("feature", "Add HEAD support", ["shop-functions/src/main/A.kt"],
                  "feat(functions): Add HEAD support"),
                 ("security", "Redact headers", ["shop-dsl/a", "shop-functions/b"], "fix: Redact headers"),
                 ("docs", "Document HEAD", ["README.md"], "docs: Document HEAD"),
                 (None, "Update guide", ["docs/a.md"], "chore(docs): Update guide"),
                 # One module with its code straight under src: there is no module to name.
                 ("feature", "Add lookup", ["src/main/A.kt", "src/test/ATest.kt", "README.md"], "feat: Add lookup"),
                 ("feature", "Add lookup", ["src/main/A.kt", "docs/a.md"], "feat: Add lookup")]
        for kind, title, names, expected in cases:
            self.assertEqual(commit.header(kind, names, title, project="shop"), expected)
        long = commit.header("feature", ["shop-functions/a"], "Add " + "word " * 10 + "words", project="shop")
        self.assertLessEqual(len(long), 72)
        self.assertTrue(long.endswith("word…"), long)

    def test_unrelated_changes_in_the_working_tree_and_the_index_never_come_along(self):
        self.completed()
        (self.root / "AGENTS.md").write_text("the owner's unfinished note\n")
        self.git("add", "AGENTS.md")
        (self.root / legacy.PROD_PATH).write_text("something else entirely\n")
        (self.root / "shop-dsl/src/main/kotlin/New.kt").write_text("untracked\n")
        before = self.everything()
        self.ok("commit", "F001")
        base, edits = self.state()["baseline"]["commit"], self.state()["edits"]
        self.assertEqual(sorted(self.git("diff", "--name-only", base, BRANCH).splitlines()), sorted(edits))
        self.assertEqual(self.git("show", f"{BRANCH}:{legacy.PROD_PATH}") + "\n", edits[legacy.PROD_PATH])
        self.assertEqual(self.git("show", f"{BRANCH}:AGENTS.md"), "fixture")
        self.assertEqual(self.everything(), before, "the staged note and the unfinished files are still the owner's")

    def test_the_ide_worktree_is_never_what_gets_committed(self):
        place = worktree.location(self.root, "F001")
        self.addCleanup(shutil.rmtree, place.parent, ignore_errors=True)
        self.completed()
        self.ok("worktree", "F001",
                screen=presentation.Tools("idea").display({"diff_viewer": "intellij", "worktree": "on"}))
        (place / legacy.PROD_PATH).write_text("changed by hand in the IDE\n")
        self.ok("commit", "F001")
        self.assertEqual(self.git("show", f"{BRANCH}:{legacy.PROD_PATH}") + "\n", self.state()["edits"][legacy.PROD_PATH])
        self.assertEqual((place / legacy.PROD_PATH).read_text(), "changed by hand in the IDE\n")

    def test_a_second_commit_of_the_same_candidate_is_recognised_and_creates_nothing(self):
        self.completed()
        self.ok("commit", "F001")
        made, refs = self.git("rev-parse", BRANCH), self.branches()
        self.questions.clear()
        output = self.ok("commit", "F001")
        self.assertIn(f"already committed: {made[:10]} on {BRANCH}", output)
        self.assertEqual(self.branches(), refs)
        self.assertNotIn("Create this branch", "".join(map(str, self.questions)), "nothing left to confirm")
        # Merged and the branch deleted: the candidate is still recognised by its trailer.
        self.git("merge", "--quiet", "--ff-only", BRANCH)
        self.git("branch", "-D", BRANCH)
        error = self.fail_to_commit()
        self.assertIn(f"already committed as {made[:10]}", error)
        self.assertIn(self.git("symbolic-ref", "--short", "HEAD"), error)
        self.assertNotIn(BRANCH, self.branches())

    def test_a_branch_of_that_name_holding_something_else_is_left_as_it_is(self):
        self.completed()
        self.git("branch", BRANCH)
        refs = self.branches()
        self.assertIn(f"{BRANCH} already exists and is not exactly this candidate", self.fail_to_commit())
        self.assertEqual(self.branches(), refs)

    def test_a_baseline_that_head_has_moved_past_is_said_and_the_commit_still_starts_at_the_baseline(self):
        self.completed()
        base = self.state()["baseline"]["commit"]
        (self.root / "AGENTS.md").write_text("later\n")
        self.git("commit", "-qam", "later, elsewhere")
        self.look = "\n"
        code, output = self.cli("commit", "F001")
        self.assertEqual(code, 1)
        self.assertIn("HEAD is 1 commit past the approved baseline; none of them changes a file of the candidate", output)
        (self.root / legacy.PROD_PATH).write_text("later, in the same file\n")
        self.git("commit", "-qam", "later, in the candidate's file")
        self.look = "y\n"
        output = self.ok("commit", "F001")
        self.assertIn("HEAD is 2 commits past the approved baseline", output)
        self.assertIn(f"they change files the candidate changes: {legacy.PROD_PATH}", output)
        self.assertNotIn("--ff-only", output)
        self.assertEqual(self.git("rev-parse", f"{BRANCH}^"), base)

    def test_a_baseline_commit_that_no_longer_exists_is_refused(self):
        self.completed()
        base = self.state()["baseline"]["commit"]
        self.git("commit", "-q", "--amend", "-m", "history rewritten")
        self.git("reflog", "expire", "--expire=now", "--all")
        self.git("gc", "--quiet", "--prune=now")
        self.assertIn(f"baseline commit {base[:10]} is no longer in this repository", self.fail_to_commit())
        self.assertNotIn(BRANCH, self.branches())

    def test_a_candidate_that_is_not_the_approved_one_is_refused(self):
        self.completed()
        path = self.root / ".verrun/local/F001/state.json"
        approved = path.read_text()
        state = json.loads(approved)
        state["edits"][legacy.PROD_PATH] += "// slipped in after the approval\n"
        path.write_text(json.dumps(state))
        self.assertIn("Archived final approval differs from its candidate", self.fail_to_commit())
        state = json.loads(approved)
        state["baseline"]["manifest"][legacy.PROD_PATH]["sha256"] = "0" * 64  # the hashes still agree, the files do not
        path.write_text(json.dumps(state))
        self.assertIn("not the one the final approval names", self.fail_to_commit())
        self.assertNotIn(BRANCH, self.branches())

    def test_a_task_without_a_final_approval_is_refused(self):
        self.refined()
        self.ok("approve", "F001")
        self.ok("run", "F001", "--non-interactive")
        self.assertIn("has no final approval yet", self.fail_to_commit())
        self.assertNotIn(BRANCH, self.branches())

    def test_declining_creates_nothing(self):
        self.completed()
        self.look = "\n"
        code, output = self.cli("commit", "F001")
        self.assertEqual(code, 1)
        self.assertIn(f"Branch    {BRANCH}", output)
        self.assertIn("Nothing was created.", output)
        self.assertTrue(self.questions[-1].endswith("Create this branch and commit? y or yes creates it, "
                                                     "Enter or n declines: "))
        self.assertNotIn(BRANCH, self.branches())

    def test_status_names_the_command_and_comparison_is_in_the_policy_hash(self):
        self.completed()
        self.assertIn("./verrun commit F001", self.ok("status", "F001"))
        self.assertIn("commit.py", rules.guarded_sources())

    def test_status_says_committed_on_the_task_branch_once_the_candidate_is_committed(self):
        self.completed()
        self.ok("commit", "F001")
        status = self.ok("status", "F001")
        self.assertRegex(status, rf"Status\s+Completed, committed on {BRANCH}", "[F002 regression] status names the branch")
        self.assertNotIn("ready for you to apply", status, "[F002 regression] no apply instruction for a commit")

    def test_list_says_committed_on_the_task_branch_once_the_candidate_is_committed(self):
        self.completed()
        self.ok("commit", "F001")
        listing = self.ok("list")
        self.assertIn(f"Completed, committed on {BRANCH}", listing, "[F002 regression] list names the branch")
        self.assertNotIn("ready for you to apply", listing, "[F002 regression] no apply instruction for a commit")

    def test_an_uncommitted_completed_task_keeps_the_apply_wording_in_status_and_list(self):
        self.completed()
        wording = "Completed, the candidate diff is ready for you to apply"
        self.assertIn(wording, self.ok("status", "F001"))
        self.assertIn(wording, self.ok("list"))
        self.assertNotIn("committed on", self.ok("list"))

    def test_status_and_list_keep_the_apply_wording_when_git_cannot_be_read(self):
        self.completed()
        self.ok("commit", "F001")
        wording = "Completed, the candidate diff is ready for you to apply"
        with patch.object(commit, "recorded", side_effect=VerrunError("git is unreadable")):
            self.assertIn(wording, self.ok("status", "F001"))
            self.assertIn(wording, self.ok("list"))

    def test_recorded_leaves_out_a_symbolic_remote_head_like_origin_head(self):
        candidate = "f010-synthetic-candidate"
        message = f"synthetic commit\n\n{commit.trailer(candidate)}\n"
        made = self.git("commit-tree", "HEAD^{tree}", "-p", "HEAD", "-m", message)
        self.git("update-ref", "refs/heads/verrun/F010", made)
        self.git("update-ref", "refs/remotes/origin/main", made)
        self.git("symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
        found = commit.recorded(self.root, candidate)
        self.assertIsNotNone(found)
        self.assertEqual(found[0], made)
        branches = found[1]
        self.assertIn("origin/main", branches)
        self.assertIn("verrun/F010", branches)
        self.assertNotIn("origin", branches,
                         "[F010 regression] the symbolic ref origin/HEAD is listed as a bare origin")
        self.assertEqual(["verrun/F010", "origin/main"], branches,
                         "[F010 regression] only real branches, in the same order")


class UncommittedBaselineTest(Committing):
    committed = False

    def test_a_baseline_with_uncommitted_source_is_refused_and_the_files_are_named(self):
        self.completed()
        before = self.everything()
        error = self.fail_to_commit()
        self.assertIn("were not committed", error)
        self.assertIn(legacy.PROD_PATH, error)                    # modified, not committed
        self.assertIn("consumer-tests/src/fixture.kt", error)     # never tracked
        self.assertIn("git apply", error)
        self.assertNotIn(BRANCH, self.branches())
        self.assertEqual(self.everything(), before)

    def test_no_local_commit_is_offered_at_the_final_approval_and_the_reason_is_given(self):
        self.refined()
        self.ok("approve", "F001")
        self.ok("run", "F001", "--non-interactive")
        self.ok("approve", "F001")
        self.ok("run", "F001", "--non-interactive")
        output = self.ok("approve", "F001")
        self.assertEqual(self.offers[-1], ("final", None))
        self.assertIn("No local commit is offered", output)
        self.assertEqual(self.state()["stage"], "COMPLETED")


class ApproveAndCommitTest(Committing):
    def awaiting_final_approval(self):
        self.refined()
        self.ok("approve", "F001")
        self.ok("run", "F001", "--non-interactive")
        self.ok("approve", "F001")
        self.ok("run", "F001", "--non-interactive")
        self.assertEqual(self.state()["stage"], "FINAL_APPROVAL_REQUIRED")

    def test_one_answer_approves_and_commits_locally(self):
        self.awaiting_final_approval()
        self.answer = "commit"
        output = self.ok("approve", "F001")
        self.assertEqual(self.offers[-1], ("final", BRANCH))
        self.assertEqual(self.state()["stage"], "COMPLETED")
        self.assertEqual(self.git("rev-parse", f"{BRANCH}^"), self.state()["baseline"]["commit"])
        self.assertLess(output.index("Approved: final candidate"), output.index(f"on {BRANCH}"))
        self.assertNotIn("Create this branch", "".join(map(str, self.questions)), "the answer was the confirmation")

    def test_a_plain_yes_approves_as_before_and_commits_nothing(self):
        self.awaiting_final_approval()
        self.ok("approve", "F001")
        self.assertEqual(self.state()["stage"], "COMPLETED")
        self.assertNotIn(BRANCH, self.branches())

    def test_only_the_final_approval_offers_it_and_only_c_or_commit_takes_it(self):
        self.refined()
        self.ok("approve", "F001")
        self.assertEqual(self.offers[-1], ("baseline", None))
        asked = []
        with patch("verrun.main.terminal_answer", side_effect=lambda question: asked.append(question) or "C\n"):
            self.assertEqual(app.terminal_confirm("final", {}, "Final approval · F001", commit=BRANCH), "commit")
            self.assertIs(app.terminal_confirm("final", {}, "Final approval · F001"), False,
                          "c approves nothing where no commit was offered")
        self.assertTrue(asked[0].endswith(f"Approve? y or yes approves, c approves and commits it locally on {BRANCH}, "
                                          "Enter or n declines: "))
        self.assertTrue(asked[1].endswith("Approve? y or yes approves, Enter or n declines: "))
        for answer, expected in (("commit\n", "commit"), ("y\n", True), ("\n", False), ("cc\n", False)):
            with patch("verrun.main.terminal_answer", return_value=answer):
                self.assertEqual(app.terminal_confirm("final", {}, "x", commit=BRANCH), expected)

    def test_a_commit_that_fails_never_takes_the_approval_back(self):
        self.awaiting_final_approval()
        self.answer = "commit"
        with patch("verrun.commit.create", side_effect=VerrunError("no identity configured")):
            output = self.ok("approve", "F001")
        self.assertEqual(self.state()["stage"], "COMPLETED")
        self.assertIn("Approved: final candidate", output)
        self.assertIn("Not committed: no identity configured", self.err.getvalue())
        self.assertIn("./verrun commit F001", self.err.getvalue())
        self.assertNotIn(BRANCH, self.branches())


class ChangelogScopeTest(Committing):
    """A change to shipped code has CHANGELOG.md in its scope before the owner approves that scope."""

    def changelog(self):
        (self.root / "CHANGELOG.md").write_text("# Changelog\n\n## 1.2.0 (not released yet)\n")
        self.git("add", "CHANGELOG.md")
        self.git("commit", "-qm", "changelog")

    def test_the_controller_adds_the_changelog_to_the_scope_the_owner_approves(self):
        self.changelog()
        self.refined()
        files = self.state()["refinement"]["implementation_files"]
        self.assertEqual(files, [legacy.PROD_PATH, "CHANGELOG.md"])
        self.ok("approve", "F001")
        self.assertIn("CHANGELOG.md", self.asked[-1][2], "the owner sees it in the scope before approving")
        self.assertEqual(self.state()["approvals"]["baseline"]["binding"]["scope"]["implementation_files"], files)
        self.ok("run", "F001")
        self.assertEqual(self.state()["stage"], "COMPLETED", "a candidate that leaves the changelog alone still passes")

    def test_it_is_added_once_and_only_for_shipped_code_in_a_repository_that_has_one(self):
        self.refined()
        self.assertEqual(self.state()["refinement"]["implementation_files"], [legacy.PROD_PATH], "no changelog file")
        self.changelog()
        flow = self.flow()
        spec = flow.spec_path.read_text()
        detail = {**self.providers.detail, "pipeline": "standard"}
        once = validate_refinement(self.root, flow.cfg, flow.task, detail, spec)
        self.assertEqual(once["implementation_files"], [legacy.PROD_PATH, "CHANGELOG.md"])
        self.assertEqual(validate_refinement(self.root, flow.cfg, flow.task, once, spec), once)
        docs = {**detail, "implementation_files": ["README.md"], "test_files": [], "verification": "green",
                "red_suite": None}
        self.assertEqual(validate_refinement(self.root, flow.cfg, flow.task, docs, spec)["implementation_files"],
                         ["README.md"])


class WorktreeCleanupTest(Committing):
    """After the commit the IDE worktree has done its job: it goes, unless it holds something the owner made."""

    def setUp(self):
        super().setUp()
        self.place = worktree.location(self.root, "F001")
        self.addCleanup(shutil.rmtree, self.place.parent, ignore_errors=True)
        self.screen = presentation.Tools("idea").display({"diff_viewer": "intellij", "worktree": "on"})

    def with_a_worktree(self):
        self.completed()
        self.ok("worktree", "F001", screen=self.screen)
        self.assertTrue((self.place / legacy.PROD_PATH).is_file())

    def gone(self):
        return (not self.place.exists() and len(self.git("worktree", "list").splitlines()) == 1
                and not (self.root / ".verrun/local/F001" / worktree.RECORD).exists())

    def test_the_commit_removes_a_worktree_that_holds_only_the_candidate(self):
        self.with_a_worktree()
        output = self.ok("commit", "F001")
        self.assertTrue(self.gone())
        self.assertIn(f"[VERRUN] IDE worktree · removed: {self.place}", output)
        self.assertEqual(self.git("rev-parse", f"{BRANCH}^"), self.state()["baseline"]["commit"])

    def test_without_a_worktree_nothing_is_said_about_one(self):
        self.completed()
        self.assertNotIn("IDE worktree", self.ok("commit", "F001"))

    def test_a_worktree_with_the_owners_own_file_is_kept_and_the_commit_stands(self):
        self.with_a_worktree()
        (self.place / "notes.txt").write_text("mine\n")
        output = self.ok("commit", "F001")
        self.assertIn("IDE worktree · kept, because Verrun did not write these", output)
        self.assertIn("  notes.txt", output)
        self.assertEqual((self.place / "notes.txt").read_text(), "mine\n")
        made = self.git("rev-parse", BRANCH)
        # Moved away and asked again: the commit is recognised and the worktree goes now.
        (self.place / "notes.txt").unlink()
        output = self.ok("commit", "F001")
        self.assertIn(f"already committed: {made[:10]}", output)
        self.assertTrue(self.gone())

    def test_a_worktree_with_a_commit_made_there_is_kept_and_the_commit_stands(self):
        self.with_a_worktree()
        subprocess.check_call(["git", "-c", "user.name=Owner", "-c", "user.email=o@example.invalid", "commit", "-qam",
                               "made in the IDE"], cwd=self.place)
        output = self.ok("commit", "F001")
        self.assertIn("IDE worktree · not removed: a commit was made there", output)
        self.assertTrue(self.place.exists())
        self.assertIn(BRANCH, self.branches())

    def test_a_cleanup_that_fails_is_reported_and_never_undoes_the_commit(self):
        self.with_a_worktree()
        with patch("verrun.worktree.remove", side_effect=OSError("disk says no")):
            output = self.ok("commit", "F001")
        self.assertIn("IDE worktree · not removed: disk says no", output)
        self.assertIn(f"on {BRANCH}", output)
        self.assertIn(BRANCH, self.branches())

    def test_approving_and_committing_in_one_answer_removes_it_too_and_declining_the_commit_keeps_it(self):
        self.refined()
        self.ok("approve", "F001", screen=self.screen)
        self.ok("run", "F001", "--non-interactive", screen=self.screen)
        self.ok("approve", "F001", screen=self.screen)
        self.ok("run", "F001", "--non-interactive", screen=self.screen)
        self.assertTrue(self.place.exists())
        self.look = "\n"
        self.answer = "commit"
        output = self.ok("approve", "F001", screen=self.screen)
        self.assertIn(BRANCH, self.branches())
        self.assertIn("IDE worktree · removed", output)
        self.assertTrue(self.gone())

    def test_a_declined_commit_leaves_the_worktree_alone(self):
        self.with_a_worktree()
        self.look = "\n"
        self.assertEqual(self.cli("commit", "F001")[0], 1)
        self.assertTrue((self.place / legacy.PROD_PATH).is_file())


class ReviewFindingsTest(Committing):
    """Found by an independent review of the first version: each of these went wrong, or was not tested."""

    def setUp(self):
        super().setUp()
        self.place = worktree.location(self.root, "F001")
        self.addCleanup(shutil.rmtree, self.place.parent, ignore_errors=True)
        self.screen = presentation.Tools("idea").display({"diff_viewer": "intellij", "worktree": "on"})

    def on_top(self, message="one more, made by hand"):
        """A commit on top of the task's branch, made without touching the working tree."""
        made = self.git("commit-tree", f"{BRANCH}^{{tree}}", "-p", BRANCH, "-m", message)
        self.git("update-ref", f"refs/heads/{BRANCH}", made)
        return made

    def test_c_during_a_run_removes_the_worktree_and_the_run_does_not_bring_it_back(self):
        self.refined()
        self.look = "\n"
        self.answer = "commit"
        output = self.ok("run", "F001", screen=self.screen)
        self.assertEqual(self.state()["stage"], "COMPLETED")
        self.assertIn(BRANCH, self.branches())
        self.assertIn("IDE worktree · removed", output)
        self.assertFalse(self.place.exists(), "the run wrote it again after the commit had removed it")
        self.assertEqual(len(self.git("worktree", "list").splitlines()), 1)
        self.assertNotIn("The IDE worktree is still there", output)
        self.assertEqual([offer for offer in self.offers if offer[1]], [("final", BRANCH)], "offered once, at the end")

    def test_an_interrupt_after_the_approval_leaves_the_task_completed(self):
        for target in ("verrun.commit.create", "verrun.worktree.remove"):
            with self.subTest(interrupted=target):
                self.setUp()
                self.refined()
                for _ in range(2):
                    self.ok("approve", "F001", screen=self.screen)
                    self.ok("run", "F001", "--non-interactive", screen=self.screen)
                self.answer = "commit"
                with patch(target, side_effect=KeyboardInterrupt):
                    code, _ = self.cli("approve", "F001", screen=self.screen)
                self.assertEqual(code, 130)
                state = self.state()
                self.assertEqual(state["stage"], "COMPLETED", "an approved task was paused by Ctrl-C")
                self.assertNotIn("resume_stage", state)
                self.assertIn("final", state["approvals"])
                self.look = "y\n"
                self.ok("commit", "F001")
                self.assertEqual(self.git("rev-parse", f"{BRANCH}^"), state["baseline"]["commit"])

    def test_a_branch_with_more_than_the_candidate_is_never_called_committed(self):
        self.completed()
        self.ok("worktree", "F001", screen=self.screen)
        self.ok("commit", "F001")
        self.ok("worktree", "F001", screen=self.screen)  # looked at again afterwards
        extra = self.on_top()
        error = self.fail_to_commit()
        self.assertIn(f"{BRANCH} already exists and is not exactly this candidate", error)
        self.assertNotIn("--ff-only", error)
        self.assertEqual(self.git("rev-parse", BRANCH), extra, "left as it is")
        self.assertTrue(self.place.exists(), "nothing was cleaned up on the strength of that branch")

    def test_a_branch_of_that_name_made_from_a_later_commit_is_never_called_committed(self):
        self.completed()
        self.ok("commit", "F001")
        self.git("merge", "--quiet", "--ff-only", BRANCH)
        self.git("commit", "--quiet", "--allow-empty", "-m", "later work")
        self.git("branch", "--force", BRANCH)
        self.assertIn("is not exactly this candidate", self.fail_to_commit())

    def test_the_same_commit_reworded_by_the_owner_is_still_the_candidate(self):
        self.completed()
        self.ok("commit", "F001")
        base = self.state()["baseline"]["commit"]
        reworded = self.git("commit-tree", f"{BRANCH}^{{tree}}", "-p", base, "-m", "fix(dsl): in the owner's words")
        self.git("update-ref", f"refs/heads/{BRANCH}", reworded)
        self.assertIn(f"already committed: {reworded[:10]} on {BRANCH}", self.ok("commit", "F001"))

    def test_status_stops_suggesting_the_commit_once_it_exists(self):
        self.refined()
        for _ in range(2):
            self.ok("approve", "F001")
            self.ok("run", "F001", "--non-interactive")
        self.answer = "commit"
        output = self.ok("approve", "F001")
        made = self.git("rev-parse", BRANCH)
        self.assertNotIn("./verrun commit F001", output)
        status = self.ok("status", "F001")
        self.assertIn(f"Committed as {made[:10]}", status)
        self.assertIn(BRANCH, status)
        self.assertNotIn("./verrun commit F001", status)

    def test_a_new_file_and_an_executable_file_keep_the_right_modes(self):
        script = self.root / "scripts/release.sh"
        script.parent.mkdir(exist_ok=True)
        script.write_text("#!/bin/sh\n")
        script.chmod(0o755)
        self.git("add", "scripts/release.sh")
        self.git("commit", "-qm", "an executable file")
        base = self.git("rev-parse", "HEAD")
        planned = {"base": base, "branch": "verrun/modes", "message": "test\n",
                   "edits": {"scripts/release.sh": "#!/bin/sh\necho changed\n",
                             "shop-dsl/src/main/kotlin/Brand New.kt": "class New\n"}}
        made = commit.create(self.root, planned)
        listed = dict(line.split("\t")[::-1] for line in self.git("ls-tree", "-r", made).splitlines())
        self.assertTrue(listed["scripts/release.sh"].startswith("100755 blob"))
        self.assertTrue(listed["shop-dsl/src/main/kotlin/Brand New.kt"].startswith("100644 blob"))
        self.assertEqual(self.git("show", f"{made}:shop-dsl/src/main/kotlin/Brand New.kt"), "class New")
        self.assertEqual(self.git("status", "--porcelain", "--", "scripts", "shop-dsl"), "")

    def test_a_commit_never_runs_beside_another_controller_of_the_same_task(self):
        self.completed()
        task = self.flow().task
        with State(self.root / ".verrun/local/F001", task).lock():
            with self.assertRaisesRegex(Blocked, "Another controller owns this task"):
                self.cli("commit", "F001")
        self.assertNotIn(BRANCH, self.branches())

    def test_without_a_git_identity_nothing_is_created_and_the_task_is_untouched(self):
        self.completed()
        for key in ("user.name", "user.email"):
            self.git("config", "--unset", key)
        self.git("config", "user.useConfigOnly", "true")
        state = self.state()
        with tempfile.TemporaryDirectory() as home, \
                patch.dict(os.environ, {"HOME": home, "XDG_CONFIG_HOME": home, "GIT_CONFIG_NOSYSTEM": "1"}):
            error = self.fail_to_commit()
        self.assertIn("Not committed: git commit-tree failed", error)
        self.assertNotIn(BRANCH, self.branches())
        self.assertEqual(self.state(), state)

    def test_a_detached_head_and_signing_explicitly_off_still_work(self):
        self.completed()
        self.git("config", "commit.gpgsign", "false")
        self.git("config", "gpg.program", "/nonexistent/gpg")
        self.git("checkout", "--quiet", "--detach")
        head = self.git("rev-parse", "HEAD")
        code, output = self.cli("commit", "F001")
        self.assertEqual(code, 0, output + self.err.getvalue())
        self.assertEqual(self.git("rev-parse", "HEAD"), head)
        self.assertEqual(self.git("log", "-1", "--format=%G?", BRANCH), "N", "no signature, as the guide says")

    def test_signing_failure_keeps_the_approved_candidate_and_does_not_fall_back(self):
        self.completed()
        self.git("config", "commit.gpgsign", "yes")
        self.git("config", "gpg.format", "openpgp")
        self.git("config", "gpg.openpgp.program", "/nonexistent/gpg")
        before = self.branches(), self.everything(), self.state()
        with patch("verrun.commit.git", wraps=commit.git) as run:
            error = self.fail_to_commit()
        attempts = [call for call in run.call_args_list if "commit-tree" in call.args]
        self.assertEqual(len(attempts), 1)
        self.assertIn("-S", attempts[0].args)
        self.assertTrue(attempts[0].kwargs["signing"])
        self.assertIn("unlock", error)
        self.assertIn("verrun commit F001", error)
        self.assertEqual((self.branches(), self.everything(), self.state()), before)

    def test_an_invalid_signing_config_never_defaults_to_unsigned(self):
        self.completed()
        self.git("config", "commit.gpgsign", "typo")
        self.assertIn("commit.gpgSign", self.fail_to_commit())
        self.assertNotIn(BRANCH, self.branches())

    def test_signing_success_preserves_the_real_git_trailers_without_a_terminal(self):
        self.completed()
        # Git launches a deterministic local stand-in, never the owner's keys or a real provider.
        signer = Path(self.enterContext(tempfile.TemporaryDirectory())) / "signer"
        signer.write_text("#!/bin/sh\n"
                          "test ! -t 0 && test ! -t 1 && test ! -t 2 || exit 2\n"
                          "test \"$SSH_ASKPASS_REQUIRE\" = never || exit 3\n"
                          "if ( : </dev/tty ) 2>/dev/null; then exit 4; fi\n"
                          "cat >/dev/null\n"
                          "echo '[GNUPG:] SIG_CREATED D 1 10 00 0 00000000' >&2\n"
                          "echo '-----BEGIN PGP SIGNATURE-----'\necho 'synthetic'\n"
                          "echo '-----END PGP SIGNATURE-----'\n")
        signer.chmod(0o700)
        self.git("config", "commit.gpgsign", "on")
        self.git("config", "gpg.format", "openpgp")
        self.git("config", "gpg.openpgp.program", str(signer))
        self.ok("commit", "F001")
        raw = self.git("cat-file", "commit", BRANCH)
        self.assertIn("\ngpgsig -----BEGIN PGP SIGNATURE-----", raw)
        self.assertIn("\nCo-Authored-By: Verified Run <noreply@verrun.dev>\nVerrun-Task: F001", raw)

    def test_signer_timeout_is_actionable_before_any_ref_is_created(self):
        self.git("config", "commit.gpgsign", "true")
        base = self.git("rev-parse", "HEAD")
        tree = self.git("rev-parse", "HEAD^{tree}")
        with patch("verrun.commit._sign", side_effect=subprocess.TimeoutExpired("git", 30)):
            with self.assertRaisesRegex(Blocked, "Signing timed out"):
                commit.commit_tree(self.root, tree, base, "Test", retry="retry the commit")
        self.assertNotIn(BRANCH, self.branches())

    def test_unsigned_batch_keeps_repo_identity_without_copying_signing_settings(self):
        from verrun.cli_commands.feature import _clone

        self.git("config", "commit.gpgsign", "false")
        self.git("config", "user.name", "Local owner")
        self.git("config", "user.email", "local@example.invalid")
        self.git("config", "user.signingkey", "/example/unused.pub")
        clone = Path(self.enterContext(tempfile.TemporaryDirectory())) / "batch"
        _clone(self.root, clone, self.git("rev-parse", "HEAD"), "verrun/batch/" + "b" * 32)
        self.assertEqual(commit.text(clone, "config", "user.name"), "Local owner")
        self.assertEqual(commit.text(clone, "config", "user.email"), "local@example.invalid")
        self.assertNotIn("signingkey", commit.text(clone, "config", "--local", "--list"))
        self.assertEqual(commit.credit(clone), [commit.ATTRIBUTION])

    def test_batch_inherits_signing_identity_and_credit_without_unrelated_settings(self):
        from verrun.cli_commands.feature import _clone

        for key, setting in (("commit.gpgsign", "yes"), ("verrun.coAuthor", "false"),
                             ("user.signingkey", "/example/key.pub"), ("gpg.format", "ssh"),
                             ("credential.helper", "fake")):
            self.git("config", key, setting)
        clone = Path(self.enterContext(tempfile.TemporaryDirectory())) / "batch"
        _clone(self.root, clone, self.git("rev-parse", "HEAD"), "verrun/batch/" + "a" * 32)
        self.assertTrue(commit.preference(clone, "commit.gpgsign", False))
        self.assertEqual(commit.credit(clone), [])
        self.assertEqual(commit.text(clone, "config", "user.email"), "owner@example.invalid")
        self.assertEqual(commit.text(clone, "config", "user.signingkey"), "/example/key.pub")
        self.assertEqual(commit.text(clone, "config", "gpg.format"), "ssh")
        self.assertNotIn("credential.helper", commit.text(clone, "config", "--local", "--list"))
