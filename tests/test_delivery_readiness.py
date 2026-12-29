"""One answer to whether a verified local commit can be made: ready, blocked or unknown.

The same check serves suggest, new and resume. These tests hold it to three things: a state that could not be
read is never treated as clean, the owner can have the check made again where the command stopped, and Verrun
changes nothing in the owner's index or files while it looks.
"""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_auto_run as automatic
import test_verrun as legacy
from verrun import commit, delivery, main as app, precheck, suggest
from verrun.core import identity, load_config

NEW = ("new", "bug", "Keep path encoding stable", "--auto")
RECHECK = "r checks again"


class Project(automatic.AutoRun):
    """The legacy fixture with an owner whose terminal answers can differ from question to question."""

    @property
    def look(self):
        value = self._look
        return value() if callable(value) else value

    @look.setter
    def look(self, value):
        self._look = value

    def cfg(self):
        return load_config(self.root / ".verrun/verrun.toml")

    def readiness(self, task_id=None):
        return delivery.readiness(self.root, self.cfg(), task_id)

    def edit_source(self):
        path = self.root / legacy.PROD_PATH
        self.original = path.read_bytes()
        path.write_bytes(self.original + b"// the owner went on working\n")
        return path

    def index(self):
        return self.git("-c", "core.quotePath=false", "diff", "--cached", "--name-only").splitlines()


class ReadinessTest(Project):
    def test_a_clean_tree_is_ready(self):
        found = self.readiness()
        self.assertEqual((found["state"], found["blockers"], found["reason"]), (delivery.READY, None, None))
        self.assertEqual(found["commit"], self.git("rev-parse", "HEAD").strip())

    def test_a_modified_source_file_is_blocked_and_named(self):
        self.edit_source()
        found = self.readiness()
        self.assertEqual(found["state"], delivery.BLOCKED)
        self.assertEqual(found["blockers"]["files"], [legacy.PROD_PATH])

    def test_an_untracked_workspace_file_is_blocked_and_named(self):
        (self.root / "AGENTS.md").write_text("# Agents\n", encoding="utf-8")
        found = self.readiness()
        self.assertEqual((found["state"], found["blockers"]["files"]), (delivery.BLOCKED, ["AGENTS.md"]))

    def test_a_partly_staged_file_is_blocked_and_the_index_is_left_as_it_was(self):
        path = self.edit_source()
        self.git("add", "--", legacy.PROD_PATH)
        path.write_bytes(path.read_bytes() + b"// and again, not staged\n")
        staged = self.git("diff", "--cached")
        found = self.readiness()
        self.assertEqual((found["state"], found["blockers"]["files"]), (delivery.BLOCKED, [legacy.PROD_PATH]))
        self.assertEqual(self.git("diff", "--cached"), staged, "nothing was staged, unstaged or restored")
        self.assertEqual(self.index(), [legacy.PROD_PATH])

    def test_a_staged_change_whose_file_is_back_at_the_commit_does_not_block(self):
        # The check reads the files a build would read. An index entry alone is not what a task builds on.
        path = self.edit_source()
        self.git("add", "--", legacy.PROD_PATH)
        path.write_bytes(self.original)
        self.assertEqual(self.readiness()["state"], delivery.READY)
        self.assertEqual(self.index(), [legacy.PROD_PATH], "the owner's index is still theirs")

    def test_a_changed_file_mode_is_blocked(self):
        if self.git("config", "--get", "core.fileMode").strip() != "true":
            self.skipTest("this file system does not record the executable bit")
        (self.root / legacy.PROD_PATH).chmod(0o755)
        found = self.readiness()
        self.assertEqual((found["state"], found["blockers"]["files"]), (delivery.BLOCKED, [legacy.PROD_PATH]))

    def test_a_clean_filter_that_hides_a_change_from_git_diff_still_blocks(self):
        # Git compares the cleaned text with the commit and lists nothing, while a build reads other bytes.
        name = "shop-dsl/src/main/kotlin/Q.kt"
        path = self.root / name
        path.write_bytes(b"VAL Q = 1\n")
        self.git("add", "--", name)
        self.git("commit", "-qm", "Add Q")
        self.git("config", "filter.upper.clean", "tr a-z A-Z")
        self.git("config", "filter.upper.smudge", "cat")
        info = self.root / ".git/info"
        info.mkdir(exist_ok=True)
        (info / "attributes").write_text("Q.kt filter=upper\n")
        path.write_bytes(b"val q = 1\n")
        self.assertEqual(self.git("diff", "HEAD", "--name-only").strip(), "", "Git itself lists no change")
        self.assertFalse(suggest.uncommitted(self.root, identity(self.root, self.cfg()), None))
        found = self.readiness()
        self.assertEqual((found["state"], found["blockers"]["files"]), (delivery.BLOCKED, [name]))

    def test_an_existing_task_branch_is_blocked_only_for_that_task(self):
        self.git("branch", "verrun/F001")
        self.assertEqual(self.readiness()["state"], delivery.READY)
        found = self.readiness("F001")
        self.assertEqual((found["state"], found["blockers"]["branch_conflict"]), (delivery.BLOCKED, "verrun/F001"))
        self.assertEqual(found["blockers"]["files"], [])

    def test_fatal_git_errors_are_not_missing_refs(self):
        real = commit.git
        for ref in ("HEAD^{commit}", "refs/heads/verrun/F001"):
            def fail(root, *args, **kwargs):
                if args[-1] == ref and "--quiet" in args:
                    return subprocess.CompletedProcess(args, 128, b"", b"internal git error")
                return real(root, *args, **kwargs)

            with self.subTest(ref=ref), patch.object(commit, "git", side_effect=fail):
                found = self.readiness("F001")
                self.assertEqual((found["state"], found["blockers"]), (delivery.UNKNOWN, None))
                self.assertNotIn("internal git error", found["reason"])

    def test_a_source_that_cannot_be_read_is_unknown_and_never_ready(self):
        failures = (OSError("Permission denied: 'P.kt'"),
                    subprocess.TimeoutExpired(["git", "ls-files", "--secret-token=abc"], 30),
                    subprocess.CalledProcessError(128, ["git", "rev-parse", "--secret-token=abc"]))
        for failure in failures:
            with self.subTest(failure=type(failure).__name__), patch.object(delivery, "identity", side_effect=failure):
                found = self.readiness("F001")
                self.assertEqual((found["state"], found["blockers"]), (delivery.UNKNOWN, None))
                self.assertTrue(found["reason"])
                self.assertNotIn("secret-token", found["reason"], "a failed command line is not repeated")

    def test_a_tree_git_cannot_list_is_unknown(self):
        with patch.object(commit, "tree", side_effect=commit.Blocked("git ls-tree failed: bad object")):
            found = self.readiness()
        self.assertEqual((found["state"], found["blockers"]), (delivery.UNKNOWN, None))
        self.assertIn("ls-tree failed", found["reason"])

    def test_a_repository_with_no_commit_is_blocked_and_a_folder_that_is_no_repository_is_unknown(self):
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(delivery.readiness(Path(folder), self.cfg())["state"], delivery.UNKNOWN)
            subprocess.run(["git", "init", "-q"], cwd=folder, check=True)
            (Path(folder) / "shop-dsl").mkdir()
            found = delivery.readiness(Path(folder), self.cfg())
            self.assertEqual((found["state"], found["blockers"]["unborn_head"]), (delivery.BLOCKED, True))
            self.assertIn("no initial commit exists yet", commit.blocker_summary(found["blockers"]))

    def test_the_note_before_a_check_says_nothing_when_the_state_is_unknown(self):
        with patch.object(delivery, "identity", side_effect=OSError("unreadable")):
            self.assertIsNone(precheck.uncommitted_note(self.root, self.cfg()))


class StartupStopTest(Project):
    def state_file(self):
        return self.root / ".verrun/local/F001/state.json"

    def stops(self):
        """The recorded stops: in the task's state once it has one, beside it before that."""
        if self.state_file().exists():
            return self.state()["delivery_stops"]
        return json.loads((self.root / ".verrun/local/F001" / app.EARLY_STOPS).read_text())

    def stopped_without_a_call(self, *argv):
        code, output = self.auto(*argv)
        self.assertEqual(code, app.STOPPED, output)
        self.assertEqual(self.providers.seen, [], "no model call before the owner's files are in order")
        self.assertFalse(self.committed())
        return output

    def test_rechecking_does_not_resume_a_task_cancelled_during_the_question(self):
        path = self.edit_source()
        self.terminal = True

        def answer():
            self.assertEqual(app.main(["cancel", "F001"], self.root), 0)
            path.write_bytes(self.original)
            return "r\n"

        self.look = answer
        self.stopped_without_a_call(*NEW)
        self.assertEqual(self.state()["stage"], "CANCELLED")

    def test_choosing_a_patch_cannot_override_a_pause_during_resume(self):
        (self.root / "AGENTS.md").write_text("# Agents\n")
        self.ok("new", "bug", "Keep path encoding stable", "--non-interactive")
        self.terminal = True

        def answer():
            self.assertEqual(app.main(["pause", "F001"], self.root), 0)
            return "p\n"

        self.look = answer
        self.stopped_without_a_call("resume", "F001", "--auto")
        self.assertEqual(self.state()["stage"], "PAUSED")
        self.assertNotIn("patch_delivery", self.state())

    def test_patch_choice_stands_when_the_branch_becomes_available(self):
        self.git("branch", "verrun/F001")
        self.terminal = True

        def answer():
            self.git("branch", "-m", "verrun/F001", "elsewhere")
            return "p\n"

        self.look = answer
        for command in (NEW, ("resume", "F001", "--auto")):
            code, output = self.auto(*command)
            self.assertEqual((code, self.state()["stage"], self.committed()), (0, "COMPLETED", False), output)
            self.assertIn("git apply", output)
            self.assertNotIn("./verrun commit F001", output)
        self.git("apply", "--check", ".verrun/local/F001/candidate.diff")

    def test_missing_patch_cannot_be_reported_as_verified_on_resume(self):
        (self.root / "AGENTS.md").write_text("# Agents\n")
        self.terminal, self.look = True, "p\n"
        self.ok(*NEW)
        (self.state_file().parent / "candidate.diff").unlink()
        code, output = self.auto("resume", "F001", "--auto")
        self.assertEqual(code, app.STOPPED, output)
        self.assertNotIn("Automatic run finished", output)

    def test_report_counts_an_early_stop_without_pinning_the_pipeline(self):
        self.edit_source()
        self.stopped_without_a_call(*NEW)
        info = json.loads(self.ok("report", "F001", "--json"))
        self.assertEqual(info["benchmark"]["delivery_stops"], {"total": 1, "blocked": 1, "unknown": 0})
        self.assertFalse(self.state_file().exists())

    def test_patch_survives_a_failed_precheck_without_pinning_the_pipeline(self):
        (self.root / "AGENTS.md").write_text("# Agents\n")
        self.terminal, self.look = True, "p\n"
        with patch.object(precheck, "gate", return_value=False) as gate:
            self.stopped_without_a_call(*NEW, "--check")
        gate.assert_called_once()
        self.assertEqual((self.state()["stage"], self.state()["patch_delivery"]), ("BACKLOG", True))
        default = self.cfg()["default_pipeline"]
        other = next(name for name in self.cfg()["pipelines"] if name != default)
        with patch.object(precheck, "gate", return_value=True):
            output = self.ok("resume", "F001", "--auto", "--pipeline", other)
        self.assertEqual((self.state()["pipeline"], self.committed()), (other, False), output)
        self.assertIn("git apply", output)
        with self.assertRaisesRegex(app.Blocked, "Pipeline is pinned"):
            self.auto("resume", "F001", "--auto", "--pipeline", default)

    def test_resuming_a_refined_task_checks_the_branch_before_any_new_call(self):
        self.registered()
        self.git("branch", "verrun/F001")
        code, output = self.auto("resume", "F001", "--auto")
        self.assertEqual((code, self.stages(), self.state()["stage"]), (app.STOPPED, [], "REFINED"), output)
        self.assertEqual([stop["phase"] for stop in self.stops()], ["startup"])
        self.terminal, self.look = True, "p\n"
        output = self.ok("resume", "F001", "--auto")
        self.assertIn("git apply", output)
        self.assertTrue(self.state()["patch_delivery"])
        self.assertNotIn("refine", self.stages())

    def test_two_commands_waiting_on_the_same_task_keep_both_stops(self):
        self.edit_source()
        self.stopped_without_a_call(*NEW)
        first, second = self.flow(), self.flow()
        for flow, count in ((first, 2), (second, 3)):
            app.record_delivery_stop(flow, {"phase": "startup", "state": "blocked", "files": count})
        self.assertEqual([stop["files"] for stop in self.stops()], [1, 2, 3])
        self.assertFalse(self.state_file().exists())

    def test_an_unknown_state_stops_before_any_model_call_and_offers_no_patch(self):
        self.terminal, self.look = True, "p\n"
        with patch.object(delivery, "identity", side_effect=OSError("unreadable index")):
            output = self.stopped_without_a_call(*NEW)
        self.assertIn("Could not check whether a verified local commit on verrun/F001 is possible", output)
        self.assertIn("not treated as clean", output)
        question, = [text for text in self.questions if isinstance(text, str) and RECHECK in text]
        self.assertNotIn("patch", question, "a patch is offered for known blocking files only")
        self.assertFalse(self.state_file().exists(), "a stop saves no state for a task that had none")
        self.assertEqual([stop["state"] for stop in self.stops()], [delivery.UNKNOWN])

    def test_checking_again_after_the_file_is_restored_continues_in_the_same_command(self):
        path = self.edit_source()
        self.terminal = True
        asked = []

        def answer():
            asked.append(len(self.providers.seen))
            if len(asked) == 1:
                path.write_bytes(self.original)  # the owner puts the file back, then asks for the check again
                return "r\n"
            return "\n"

        self.look = answer
        code, output = self.auto(*NEW)
        self.assertEqual((code, self.state()["stage"], self.committed()), (0, "COMPLETED", True), output)
        self.assertEqual(asked[0], 0, "the question came before the first model call")
        self.assertIn(legacy.PROD_PATH, output)
        self.assertIn("A verified local commit is possible now. Continuing.", output)
        self.assertNotIn("resume", output.split("A verified local commit is possible now")[0].split("Blocking files")[1],
                         "no new command was needed")
        self.assertEqual([(stop["state"], stop["files"]) for stop in self.state()["delivery_stops"]],
                         [(delivery.BLOCKED, 1)])

    def test_checking_again_while_the_file_still_differs_asks_again_and_enter_stops(self):
        self.edit_source()
        self.terminal = True
        answers = iter(["r\n", "\n"])
        self.look = lambda: next(answers)
        output = self.stopped_without_a_call(*NEW)
        self.assertEqual(output.count("Blocking files:"), 2)
        self.assertEqual(len(self.stops()), 2)
        self.assertIn("./verrun resume F001 --auto", output)

    def test_the_check_is_not_repeated_without_end(self):
        self.edit_source()
        self.terminal, self.look = True, "r\n"
        output = self.stopped_without_a_call(*NEW)
        self.assertEqual(output.count("Blocking files:"), app.RECHECKS + 1)

    def test_yes_explains_the_choices_without_treating_it_as_a_recheck_or_permission(self):
        self.terminal = True
        answers = iter(["y", "r", ""])
        self.look = lambda: next(answers)
        with patch.object(delivery, "identity", side_effect=OSError("unreadable index")) as check:
            output = self.stopped_without_a_call(*NEW)
        self.assertIn("Choose r to check again or press Enter to stop", output)
        self.assertEqual(check.call_count, 2)
        self.assertEqual(len(self.stops()), 2)
        self.assertNotIn("verified patch", output)
        self.assertFalse(self.state_file().exists())

    def test_yes_is_not_an_answer_to_a_question_with_three_choices(self):
        self.edit_source()
        self.terminal, self.look = True, "y\n"
        self.stopped_without_a_call(*NEW)
        self.assertFalse(self.state_file().exists(), "no patch was chosen and no state was saved")

    def test_a_stop_pins_no_pipeline_so_the_next_command_can_name_one(self):
        # A stop saved the whole state once, default pipeline included, and the resume below was refused with
        # "Pipeline is pinned to the task".
        path = self.edit_source()
        self.stopped_without_a_call(*NEW)
        self.assertFalse(self.state_file().exists())
        path.write_bytes(self.original)
        other = next(name for name in self.cfg()["pipelines"] if name != self.cfg()["default_pipeline"])
        code, output = self.auto("resume", "F001", "--auto", "--pipeline", other)
        self.assertNotIn("Pipeline is pinned", output)
        self.assertEqual((code, self.state()["pipeline"], self.committed()), (0, other, True), output)
        self.assertEqual([(stop["state"], stop["files"]) for stop in self.state()["delivery_stops"]],
                         [(delivery.BLOCKED, 1)], "the stop of the earlier command is kept with the task")
        self.assertFalse((self.root / ".verrun/local/F001" / app.EARLY_STOPS).exists())

    def test_a_stop_changes_only_its_own_record_in_a_saved_state(self):
        # While the question waited, another command cancelled the task. The stop wrote the state it had in
        # memory and brought the task back.
        self.edit_source()
        self.stopped_without_a_call(*NEW)
        flow = self.flow()
        saved = dict(flow.data, stage="CANCELLED", events=[{"note": "cancelled by another command"}])
        self.state_file().write_text(json.dumps(saved))
        app.record_delivery_stop(flow, {"at": "2026-01-01T00:00:00Z", "phase": "startup", "state": "blocked", "files": 1})
        after = json.loads(self.state_file().read_text())
        self.assertEqual((after["stage"], after["events"]), ("CANCELLED", saved["events"]))
        self.assertEqual(len(after["delivery_stops"]), 2, "the stop kept beside the task and the new one")

    def test_a_repository_without_a_commit_is_offered_no_patch(self):
        with tempfile.TemporaryDirectory() as folder:
            fresh = Path(folder).resolve() / "project"
            shutil.copytree(self.root, fresh, ignore=shutil.ignore_patterns(".git", "local"))
            subprocess.run(["git", "-c", "core.fsmonitor=false", "init", "-q"], cwd=fresh, check=True)
            self.root = fresh
            self.terminal, self.look = True, "p\n"
            output = self.stopped_without_a_call(*NEW)
        self.assertIn("no initial commit exists yet", output)
        self.assertIn("Make the first commit of this repository yourself", output)
        self.assertNotIn("differ from the last commit", output, "there is no last commit to differ from")
        question, = [text for text in self.questions if isinstance(text, str) and RECHECK in text]
        self.assertNotIn("patch", question, "a patch is the difference from a commit")

    def test_without_a_terminal_nobody_is_asked(self):
        self.edit_source()
        output = self.stopped_without_a_call(*NEW)
        self.assertEqual([text for text in self.questions if isinstance(text, str) and RECHECK in text], [])
        self.assertIn("No model was called.", output)

    def test_a_source_file_is_not_called_project_setup(self):
        self.edit_source()
        output = self.stopped_without_a_call(*NEW)
        self.assertNotIn("Commit project setup", output)
        self.assertIn("Verrun does not stage, stash, restore or commit them.", output)
        self.assertIn("or deliver this task as a patch", output)
        self.assertEqual(self.index(), [], "and nothing was staged")

    def test_files_init_writes_are_still_offered_as_one_setup_commit(self):
        (self.root / "AGENTS.md").write_text("# Agents\n", encoding="utf-8")
        output = self.stopped_without_a_call(*NEW)
        self.assertIn('commit -m "chore: Commit project setup"', output)
        self.assertTrue(delivery.setup_only(["AGENTS.md", ".verrun/verrun.toml", ".gitignore"]))
        self.assertFalse(delivery.setup_only(["AGENTS.md", legacy.PROD_PATH]))
        self.assertFalse(delivery.setup_only([]))

    def test_a_file_changed_after_the_stop_and_restored_lets_resume_finish(self):
        path = self.edit_source()
        self.stopped_without_a_call(*NEW)
        path.write_bytes(self.original)
        code, output = self.auto("resume", "F001", "--auto")
        self.assertEqual((code, self.state()["stage"], self.committed()), (0, "COMPLETED", True), output)


class SuggestTextTest(unittest.TestCase):
    FOUND = {"commit": "0123456789abcdef", "uncommitted_changes": False, "commit_blockers": None,
             "commit_state": delivery.READY, "commit_state_reason": None, "type": None, "path": None,
             "provider": "Codex", "model": "m", "record": ".verrun/local/suggest/x", "suggestions": [],
             "dropped": [], "failure": None}
    BLOCKERS = {"unborn_head": False, "files": ["src/Other.java"], "branch_conflict": None}

    def shown(self, **changes):
        return suggest.text({**self.FOUND, **changes})

    def test_a_tree_is_called_clean_only_when_both_checks_found_nothing(self):
        self.assertIn("Built on commit 012345678, with a clean working tree.", self.shown())
        self.assertIn("with uncommitted changes in the working tree.", self.shown(uncommitted_changes=True))
        hidden = self.shown(commit_blockers=self.BLOCKERS, commit_state=delivery.BLOCKED)
        self.assertNotIn("clean working tree", hidden)
        self.assertIn("Git lists no change, but the workspace is not ready for a local commit", hidden)
        self.assertIn("Local commit blocked until committed", hidden)

    def test_a_folder_is_named_when_only_it_was_looked_at(self):
        self.assertIn("with a clean working tree.", self.shown(path="app"), "the whole workspace was clean")
        self.assertIn("with uncommitted changes in app/.", self.shown(path="app", uncommitted_changes=True))
        outside = self.shown(path="app", commit_blockers=self.BLOCKERS, commit_state=delivery.BLOCKED)
        self.assertIn("with no uncommitted changes in app/.", outside)
        self.assertNotIn("clean", outside)
        self.assertIn("src/Other.java", outside)

    def test_a_filtered_change_inside_the_folder_is_not_called_clean(self):
        inside = self.shown(path="src", commit_blockers=self.BLOCKERS, commit_state=delivery.BLOCKED)
        self.assertIn("with uncommitted changes in src/.", inside)
        unknown = self.shown(path="src", commit_state=delivery.UNKNOWN, commit_state_reason="unreadable")
        self.assertNotIn("no uncommitted changes", unknown)

    def test_an_unknown_state_is_said_and_is_not_called_clean(self):
        unknown = self.shown(commit_state=delivery.UNKNOWN, commit_state_reason="Git could not read the repository")
        self.assertNotIn("clean working tree", unknown)
        self.assertIn("Local commit could not be checked: Git could not read the repository", unknown)

    def test_a_record_from_before_the_state_was_stored_reads_as_before(self):
        old = {key: value for key, value in self.FOUND.items() if not key.startswith("commit_state")}
        self.assertIn("with a clean working tree.", suggest.text(old))


if __name__ == "__main__":
    unittest.main()
