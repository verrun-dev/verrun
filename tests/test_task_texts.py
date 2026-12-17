"""F050: four texts that Verrun prints tell the truth about the task's files and calls.

The real CLI runs here with the fake agents and build checks of the other suites, in a real Git repository in a
temporary folder: no model, no Maven, no remote. What is proved: the commit prefix and the Files line follow the
files that differ from the baseline, the status line says who allowed calls beyond the approved number, and a
duplicate of a closed task is not told to resume.
"""
import hashlib
import inspect
import re
import unittest

import test_verrun as legacy
import test_auto_run as auto_run
from verrun import main as app
from verrun import commit
from verrun.core import load_config

BRANCH = "verrun/F001"
BASELINE = "dirty original\n"  # the production file as the approved baseline holds it
FEATURE = ("new", "feature", "Keep path encoding stable", "--auto")
ADVICE = "A new task needs a different first line."


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


class CommitFilesTest(auto_run.AutoRun):
    """A feature task whose correction writes the production file back to the baseline."""

    def restored(self):
        """Complete the task by --auto, free its branch, and return the output of ./verrun commit."""
        self.fail_the_first_build()  # the correction, and so the restore, only runs after a failed build
        original = self.providers.invoke

        def invoke(role, model, prompt, cwd, schema):
            result = original(role, model, prompt, cwd, schema)
            if result.data["stage"] == "correct":
                result.data["changes"] = [{"path": legacy.PROD_PATH, "before": (cwd / legacy.PROD_PATH).read_text(),
                                           "after": BASELINE}]
            return result

        self.providers.invoke = invoke
        code, output = self.auto(*FEATURE)
        self.assertEqual((code, self.state()["stage"]), (0, "COMPLETED"), "setup: the task did not complete " + output)
        edits = self.state()["edits"]
        self.assertEqual(edits.get(legacy.PROD_PATH), BASELINE, "setup: the production file is not back at the baseline")
        self.assertIn(legacy.TEST_PATH, edits, "setup: the test file is not among the edits")
        self.assertEqual(self.flow().task["kind"], "feature", "setup: the task is not a feature")
        self.git("branch", "-D", BRANCH)  # the automatic run committed it already
        self.look = "y\n"
        return self.ok("commit", "F001")

    @staticmethod
    def line(output, label):
        found = re.search(rf"^  {label} .*$", output, re.MULTILINE)
        return found.group(0) if found else ""

    def test_a_feature_task_that_changes_only_test_files_gets_the_test_prefix(self):
        output = self.restored()
        subject = self.line(output, "Message").removeprefix("  Message").strip()
        self.assertTrue(subject.startswith("test("),
                        f"[F050 regression] a feature task whose differing files are all tests: {subject!r}")
        self.assertEqual(self.git("log", "-1", "--format=%s", BRANCH), subject,
                         "[F050 regression] the commit has the subject the preview showed")

    def test_the_files_line_leaves_out_a_file_that_is_back_at_the_baseline(self):
        output = self.restored()
        files = self.line(output, "Files")
        self.assertEqual(files, f"  Files     {legacy.TEST_PATH}",
                         "[F050 regression] the Files line names only the files that differ from the baseline")
        self.assertNotIn(legacy.PROD_PATH, files, "[F050 regression] the restored file is not named")

    def test_the_scope_and_prefix_are_chosen_from_the_differing_files_only(self):
        rules = load_config(self.root / ".verrun/verrun.toml")["file_rules"]
        self.assertEqual(rules.category(legacy.TEST_PATH), "test", "setup: the project rules call T.kt a test")
        differing = getattr(commit, "differing", None)
        self.assertIsNotNone(differing, "[F050 regression] commit has no differing(edits, manifest)")
        self.assertIn("rules", inspect.signature(commit.header).parameters,
                      "[F050 regression] header takes the project file rules")
        restored = "shop-functions/src/main/kotlin/A.kt"
        manifest = {legacy.TEST_PATH: {"kind": "F", "sha256": sha("old test\n")},
                    restored: {"kind": "F", "sha256": sha("same\n")}}
        edits = {legacy.TEST_PATH: "new test\n", restored: "same\n", "shop-dsl/src/main/kotlin/Added.kt": "new\n"}
        self.assertEqual(differing(edits, manifest), ["shop-dsl/src/main/kotlin/Added.kt", legacy.TEST_PATH],
                         "[F050 regression] a file missing from the manifest or with another sha256 differs")
        del edits["shop-dsl/src/main/kotlin/Added.kt"]
        names = differing(edits, manifest)
        self.assertEqual(names, [legacy.TEST_PATH], "[F050 regression] the restored file is left out")
        self.assertEqual(commit.header("feature", names, "Add HEAD support", project="shop", rules=rules),
                         "test(dsl): Add HEAD support",
                         "[F050 regression] the scope follows the differing files, not the restored one")
        self.assertEqual(commit.header("feature", [], "Add HEAD support", project="shop", rules=rules),
                         "feat: Add HEAD support", "[F050 regression] no files keep today's prefix")
        self.assertEqual(commit.header("feature", [legacy.TEST_PATH, legacy.PROD_PATH], "Add HEAD support",
                                       project="shop", rules=rules),
                         "feat(dsl): Add HEAD support", "[F050 regression] a production file keeps today's prefix")


class ExtraCallsByTest(auto_run.AutoRun):
    def status_after(self, record, extra=None):
        flow = self.flow()
        if record is None:
            flow.data.pop("extra_calls_by", None)
        else:
            flow.data["extra_calls_by"] = record
        if extra is not None:
            calls = flow.data["model_calls"]
            calls["planned"]["correct"] = calls["planned"].get("correct", 0) + extra - calls["extra"]
            calls["extra"] = extra
        flow.state.save()
        return self.ok("status", "F001")

    def test_status_says_who_allowed_the_calls_beyond_the_approved_number(self):
        self.fail_the_first_build()
        code, output = self.auto(*auto_run.NEW)
        self.assertEqual((code, self.state()["stage"]), (0, "COMPLETED"), "setup: " + output)
        self.assertEqual(self.state()["model_calls"]["extra"], 1, "setup: one extra call was taken")
        status = self.ok("status", "F001")
        self.assertIn("1 beyond the 3 approved with the scope, taken by the automatic run", status,
                      "[F050 regression] the automatic run took the round itself")
        self.assertNotIn("each with your yes", status, "[F050 regression] the owner said no yes to it")

        status = self.status_after({"owner": 1, "automatic": 2}, extra=3)
        self.assertIn("3 beyond the 3 approved with the scope, 1 with your yes and 2 taken by the automatic run",
                      status, "[F050 regression] both kinds of rounds are counted")

        status = self.status_after({"owner": 0, "automatic": 1})
        self.assertIn("3 beyond the 3 approved with the scope", status, "setup: the count is shown")
        for phrase in ("each with your yes", "taken by the automatic run"):
            self.assertNotIn(phrase, status, "[F050 regression] a record that does not add up is not used")

        status = self.status_after(None)
        self.assertIn("3 beyond the 3 approved with the scope", status, "setup: the count is shown")
        for phrase in ("each with your yes", "taken by the automatic run"):
            self.assertNotIn(phrase, status, "[F050 regression] a state with no record says only the count")


class ClosedDuplicateTest(auto_run.Consenting):
    def test_a_duplicate_of_a_completed_task_is_not_told_to_resume(self):
        self.local(auto_run.BOTH)
        code, output = self.auto(*auto_run.NEW)
        self.assertEqual((code, self.state()["stage"]), (0, "COMPLETED"), "setup: " + output)
        self.providers.seen.clear()
        code, output = self.cli(*auto_run.NEW)
        self.assertEqual((code, self.stages()), (app.STOPPED, []), "setup: nothing starts " + output)
        self.assertIn("duplicate of existing task", output, "setup: the duplicate notice is printed")
        self.assertIn("status COMPLETED", output, "setup: the notice names the stage")
        self.assertNotIn("Continue it with", output, "[F050 regression] a completed task cannot be resumed")
        self.assertTrue(output.rstrip().endswith(ADVICE),
                        f"[F050 regression] the output ends with the first-line advice: {output!r}")

    def test_a_duplicate_of_a_refined_task_is_still_told_to_resume(self):
        # Guards what stays: passes before and after the change.
        self.local(auto_run.BOTH)
        self.refined()
        code, output = self.cli(*auto_run.NEW)
        self.assertEqual((code, self.stages()), (app.STOPPED, []), output)
        self.assertIn("Continue it with ./verrun resume F001 --auto\n", output, "F050 guard: a refined task resumes")
        self.assertNotIn(ADVICE, output, "F050 guard: a refined task needs no new first line")


class DifferingTest(unittest.TestCase):
    def test_a_new_file_counts_also_when_it_is_empty(self):
        same = commit.hashlib.sha256(b"a\n").hexdigest()
        empty = commit.hashlib.sha256(b"").hexdigest()
        manifest = {"same.py": {"kind": "F", "sha256": same}, "new.py": {"kind": "M", "sha256": empty}}
        edits = {"same.py": "a\n", "new.py": "", "unknown.py": "b\n"}
        self.assertEqual(commit.differing(edits, manifest), ["new.py", "unknown.py"])


if __name__ == "__main__":
    unittest.main()
