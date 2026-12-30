"""A scoped extension is a separate owner decision and costs no correction round."""
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import test_verrun as legacy
from test_auto_run import AutoRun, NEW
from verrun import class_evidence, main
from verrun.evidence.inventory import MethodId

EXTRA = legacy.PROD_PATH.replace("P.kt", "Helper.kt")
CREATE = {"operation": "create_file", "path": EXTRA, "reason": "Share the encoder"}


class ScopeRequests(AutoRun):
    def request(self, stage="implement", entry=CREATE, updates=None, mixed=False):
        original = self.providers.invoke
        self.sent = False

        def invoke(role, model, prompt, cwd, schema):
            result = original(role, model, prompt, cwd, schema)
            if not self.sent and result.data["stage"] == stage:
                self.sent = True
                self.definition = json.loads(schema.read_text())
                result.data.update(verdict="SCOPE_REQUIRED", scope_request=[entry], test_updates=updates or [])
                if not mixed:
                    result.data["changes"] = []
            elif self.sent and result.data["stage"] == "implement" and entry == CREATE:
                self.assertIn(EXTRA, prompt)
                result.data["changes"].append({"path": EXTRA, "before": "", "after": "class Helper\n"})
            return result
        self.providers.invoke = invoke

    def test_first_production_extension_includes_automatic_changelog_in_the_one_approval(self):
        (self.root / "CHANGELOG.md").write_text("# Changelog\n")
        (self.root / "README.md").write_text("# Project\n")
        self.git("add", "README.md", "CHANGELOG.md")
        self.git("commit", "-qm", "changelog")
        self.providers.detail.update(implementation_files=["README.md"])
        self.providers.after_tests = lambda: self.providers.detail.update(implementation_files=[legacy.PROD_PATH])
        self.request(entry={"operation": "modify_file", "path": legacy.PROD_PATH, "reason": "Fix the encoder"})
        self.terminal, self.look = True, "y"
        code, output = self.auto(*NEW)
        self.assertEqual(code, 0, output)
        question, = self.questions
        self.assertIn(legacy.PROD_PATH, question)
        self.assertIn("modify_file  CHANGELOG.md", question)
        self.assertEqual(question.count("CHANGELOG.md"), 1)
        self.assertEqual(self.state()["scope_extensions"][0]["automatic"][0]["path"], "CHANGELOG.md")
        scope = self.state()["approvals"]["baseline"]["binding"]["scope"]
        self.assertEqual(scope["implementation_files"], ["README.md", legacy.PROD_PATH, "CHANGELOG.md"])
        self.assertTrue(self.committed())

    def test_one_yes_keeps_red_and_continues_in_the_same_command(self):
        self.request()
        self.terminal, self.look = True, "y"
        code, output = self.auto(*NEW)
        self.assertEqual(code, 0, output)
        self.assertEqual(self.stages(), ["refine", "tests", "implement", "implement", "final-review"])
        self.assertEqual(self.state()["corrections"], 0)
        self.assertTrue(self.committed())
        self.assertIn(EXTRA, self.state()["approvals"]["baseline"]["binding"]["scope"]["implementation_files"])
        self.assertEqual(self.state()["approvals"]["baseline"]["actor"], "terminal owner")
        self.assertIn("SCOPE_REQUIRED", self.definition["properties"]["verdict"]["enum"])
        self.assertIn("scope_request", self.definition["required"])
        question, = self.questions
        self.assertIn(EXTRA, question)
        self.assertIn(CREATE["reason"], question)

    def test_unattended_pause_and_explicit_approval_then_resume(self):
        self.request()
        code, output = self.auto(*NEW)
        self.assertEqual((code, self.state()["stage"]), (main.STOPPED, "PAUSED"), output)
        self.assertIn("approve F001", output)
        self.assertEqual(self.state()["corrections"], 0)
        self.assertNotIn(EXTRA, self.state()["refinement"]["implementation_files"])
        self.assertEqual(self.auto("resume", "F001", "--auto")[0], main.STOPPED)
        self.assertEqual(self.stages(), ["refine", "tests", "implement"])
        self.terminal, self.look = True, "y"
        self.ok("approve", "F001")
        self.ok("resume", "F001", "--auto")
        self.assertTrue(self.committed())
        self.assertEqual(self.stages().count("tests"), 1)

    def test_rejection_keeps_the_checkpoint_and_a_changed_baseline_cannot_be_approved(self):
        self.request()
        self.terminal, self.look = True, "n"
        self.assertEqual(self.auto(*NEW)[0], main.STOPPED)
        self.assertEqual(self.state()["stage"], "PAUSED")
        (self.root / legacy.PROD_PATH).write_text("different\n")
        self.look = "y"
        self.assertNotEqual(self.cli("approve", "F001")[0], 0)
        self.assertNotIn(EXTRA, self.state()["refinement"]["implementation_files"])
        self.assertEqual(len(self.questions), 1)

    def test_a_request_cannot_smuggle_in_an_edit(self):
        self.request(mixed=True)
        self.terminal, self.look = True, "y"
        self.assertEqual(self.auto(*NEW)[0], main.STOPPED)
        self.assertNotIn("pending_scope", self.state())
        self.assertEqual(self.questions, [])

    def test_explicit_existing_lines_only_in_standard_with_plan_and_exact_diff(self):
        self.providers.detail.update(risk="normal", pipeline="standard")
        entry = dict(CREATE, path=legacy.TEST_PATH, operation="update_existing_test")
        update = dict(path=legacy.TEST_PATH, before="class T {", after="internal class T {",
                      reason="Use module visibility", phase="before_green")
        self.request(entry=entry, updates=[update])
        self.terminal, self.look = True, "y"
        code, output = self.auto(*NEW)
        self.assertEqual(code, 0, output)
        self.assertIn("internal class T {", self.state()["edits"][legacy.TEST_PATH])
        self.assertIn("[F001 regression]", self.state()["edits"][legacy.TEST_PATH])
        for kind in ("baseline", "plan", "final"):
            self.assertEqual(self.state()["approvals"][kind]["binding"]["scope"]["test_updates"], [update])
        question, = self.questions
        for text in ("-class T {", "+internal class T {", "before_green"):
            self.assertIn(text, question)

    def test_plan_request_is_retried_with_the_new_scope_before_the_reviews(self):
        self.providers.detail.update(risk="normal", pipeline="standard")
        self.request(stage="plan")
        self.terminal, self.look = True, "y"
        code, output = self.auto(*NEW)
        self.assertEqual(code, 0, output)
        self.assertEqual(self.stages()[:3], ["refine", "plan", "plan"])
        self.assertEqual(self.state()["plan_revisions"], 0)
        self.assertTrue(self.committed())

    def test_owner_can_approve_a_large_initial_scope_without_another_command(self):
        self.providers.detail["implementation_files"].extend(
            legacy.PROD_PATH.replace("P.kt", f"P{number}.kt") for number in range(14))
        self.terminal = True
        code, output = self.auto(*NEW)
        self.assertEqual(code, 0, output)
        self.assertEqual([item[0] for item in self.asked], ["baseline"])
        self.assertIn("Large scope", self.asked[0][2])
        self.assertTrue(self.committed())

    def from_review(self, mixed):
        self.terminal, self.look = True, "y"
        path = legacy.TEST_PATH.replace("T.kt", "Edge.kt")
        entries = [dict(CREATE, path=path, reason="Cover Unicode separately")]
        if mixed:
            entries.append(CREATE)
            self.providers.detail.update(verification="green", red_suite=None)
        original_green = self.gates.green

        def green(task, workspace, evidence, before, edited):
            records = original_green(task, workspace, evidence, before, edited)
            added = {p for p in task["test_files"] if (workspace / p).is_file()
                     and "fun redaction(" in (workspace / p).read_text()
                     and (not (before / p).exists() or "fun redaction(" not in (before / p).read_text())}
            if mixed:
                records[-1]["baseline_inventory"] = {"new_test_methods": len(added), "reduced": []}
            group = "MAVEN-JAVA-21-shop-dsl"
            classes = [class_evidence.RequiredClass(p, group, "shop-dsl", Path(p).stem) for p in added]
            methods = {MethodId(item.module, item.owner, "redaction"): 1 for item in classes}
            class_evidence.record(evidence, classes, {}, {group: methods})
            return records

        self.gates.green = green
        original = self.providers.invoke

        def invoke(role, model, prompt, cwd, schema):
            result = original(role, model, prompt, cwd, schema)
            if self.stages().count("final-review") == 1 and result.data["stage"] == "final-review":
                result.data.update(verdict="SCOPE_REQUIRED", changes=[], scope_request=entries)
            elif self.stages().count("tests") == 2 and result.data["stage"] == "tests":
                result.data["changes"] = [{"path": path, "before": "",
                                           "after": legacy.expected_test().replace("class T", "class Edge")}]
            elif result.data["stage"] == "correct":
                result.data["changes"] = [{"path": EXTRA, "before": "", "after": "class Helper\n"}]
            return result

        self.providers.invoke = invoke
        code, output = self.auto(*NEW, "--max-calls", "10")
        self.assertEqual(code, 0, output)
        self.assertEqual(self.stages().count("correct"), int(mixed))
        self.assertEqual(self.stages().count("final-review"), 2)
        self.assertEqual(self.state()["corrections"], 0)
        self.assertIn(path, self.state()["edits"])
        self.assertIn(legacy.TEST_PATH, self.state()["edits"])
        self.assertEqual(EXTRA in self.state()["edits"], mixed)

    def test_final_review_needing_only_an_extra_test_repeats_red_without_another_developer(self):
        self.from_review(False)

    def test_final_review_needing_tests_and_production_runs_both_writers_before_green(self):
        self.from_review(True)

    def test_scope_retry_is_charged_to_the_typed_budget(self):
        self.request()
        self.terminal, self.look = True, "y"
        code, output = self.auto(*NEW, "--max-calls", "4")
        self.assertEqual(code, main.STOPPED, output)
        self.assertLessEqual(len(self.stages()), 4)
        self.assertEqual(self.state()["corrections"], 0)
        self.assertFalse(self.committed())

    def test_existing_lines_need_an_exact_update_even_when_the_test_is_in_scope(self):
        self.request(entry=dict(CREATE, path=legacy.TEST_PATH, operation="update_existing_test"))
        self.terminal, self.look = True, "y"
        self.assertEqual(self.auto(*NEW)[0], main.STOPPED)
        self.assertEqual(self.questions, [])
        self.assertNotIn("pending_scope", self.state())

    def request_build_file(self, answer):
        path = "shop-dsl/pom.xml"
        (self.root / path).write_text("<project/>\n")
        self.git("add", "--", path)
        self.git("commit", "-qm", "Add the module descriptor")
        self.providers.detail.update(risk="normal", pipeline="standard")
        entry = {"operation": "modify_file", "path": path, "reason": "Add the encoding dependency"}
        self.request(stage="plan", entry=entry)
        self.terminal, self.look = answer is not None, answer
        code, output = self.auto(*NEW)
        if self.terminal:
            self.assertEqual(len(self.questions), 1, output)
            question, = self.questions
            self.assertIn(f"A person must approve changes to the build file {path}", question)
            self.assertIn(f"modify_file  {path}", question)
            self.assertIn(entry["reason"], question)
        else:
            self.assertEqual(self.questions, [])
            self.assertIn("approve F001", output)
        return path, code, output

    def test_planner_can_request_a_build_file_with_one_owner_approval(self):
        path, code, output = self.request_build_file("y")
        self.assertEqual(code, 0, output)
        self.assertEqual(self.stages(), ["refine", "plan", "plan", "review", "review",
                                         "tests", "implement", "final-review"])
        state = self.state()
        extension, = state["scope_extensions"]
        self.assertEqual(extension["actor"], "terminal owner")
        self.assertEqual(state["approvals"]["baseline"]["actor"], "terminal owner")
        for approval in ("baseline", "plan", "final"):
            self.assertIn(path, state["approvals"][approval]["binding"]["scope"]["implementation_files"])
        self.assertNotIn("pending_scope", state)
        self.assertTrue(self.committed())

    def check_build_file_pending(self, answer):
        path, code, output = self.request_build_file(answer)
        state = self.state()
        self.assertEqual((code, state["stage"]), (main.STOPPED, "PAUSED"), output)
        self.assertEqual(self.stages(), ["refine", "plan"])
        self.assertEqual(state["pending_scope"]["request"]["entries"][0]["path"], path)
        self.assertFalse(state.get("scope_extensions"))
        self.assertNotIn(path, state["refinement"]["implementation_files"])
        self.assertNotIn(path, state["approvals"]["baseline"]["binding"]["scope"]["implementation_files"])
        self.assertFalse(self.committed())

    def test_declined_build_file_request_never_expands_scope(self):
        self.check_build_file_pending("n")

    def test_unattended_build_file_request_never_expands_scope(self):
        self.check_build_file_pending(None)


if __name__ == "__main__":
    unittest.main()
