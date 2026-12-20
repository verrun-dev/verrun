from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import copy
import json
import re
import sys
from threading import Event
from unittest.mock import patch

import test_verrun as legacy
from init_support import PROJECT
from verrun import main as app
from verrun.core import Blocked, State, load_config, profile, selected, sha
from verrun.intake import (HEADINGS, apply_edit_contract, load_tasks, register, unapproved_new_files,
                           validate_refinement)
from verrun.intake import plan_file_conflicts, validate_plan_files
from verrun.providers import AgentResult, ProcessResult, run_streaming, tool_activity
from verrun.workflow import Workflow
import unittest


class FakeStages:
    def __init__(self):
        self.cancel = Event()
        self.calls = []
        self.invalid_anchor = False
        self.secret_fixture = False
        self.marker_in_comment = False
        self.inputs = []
        self.forced_verdicts = {}
        self.verdict_enums = {}
        self.detail = {
            "outcome": "ready", "risk": "normal", "pipeline": "standard", "verification": "red",
            "title": "Fix path encoding",
            "paths": [legacy.PROD_PATH, legacy.TEST_PATH], "test_files": [legacy.TEST_PATH],
            "implementation_files": [legacy.PROD_PATH], "findings": ["P.kt:1 existing behavior"], "red_suite": "pkg.T",
        }

    def invoke(self, role, model, prompt, cwd, schema):
        binding = dict(zip(("task_id", "stage"), re.match(r"Task (\S+) · (\S+) · ", prompt).groups()))
        stage = binding["stage"]
        self.calls.append((stage, role, model["model"]))
        self.inputs.append(prompt)
        self.verdict_enums[stage] = json.loads(schema.read_text())["properties"]["verdict"]["enum"]
        verdict = "APPROVED" if stage in {"review", "rereview", "final-review"} else "DELIVERED"
        verdict = self.forced_verdicts.pop(stage, verdict)
        item = legacy.sample_result(binding, verdict)
        if stage == "refine":
            item["report"] = "# " + binding["task_id"] + " · canonical\n\n" + "\n".join(
                f"## {heading}\n\nRelevant evidence or explicit scope.\n" for heading in HEADINGS)
            item["refinement"] = dict(self.detail)
        elif stage == "tests":
            before = "missing anchor\n" if self.invalid_anchor else "    companion object {\n"
            extra = '    val dummy = "https://fixture:invalid@localhost"\n' if self.secret_fixture else ""
            self.assertion = legacy.NEW_TEST.split("    companion object {")[0].split("class T {\n")[1]
            self.assertion = self.assertion.replace("[case]", f"[{binding['task_id']} regression]")
            if self.marker_in_comment:
                self.assertion = self.assertion.replace(f', "[{binding["task_id"]} regression]")',
                                                        f') // [{binding["task_id"]} regression]')
            item["changes"] = [{"path": legacy.TEST_PATH, "before": before,
                                "after": extra + self.assertion + "    companion object {\n"}]
        elif stage == "implement":
            path = self.detail["implementation_files"][0]
            item["changes"] = [{"path": path, "before": (cwd / path).read_text(),
                                "after": "implemented\n"}]
        required = json.loads(schema.read_text())["required"]
        if "previous_findings" in required:
            item["previous_findings"] = legacy.resolved_findings(prompt)
        if "test_changes_required" in required:
            item["test_changes_required"] = False
        return AgentResult(ProcessResult(["fake"], 0, 1.0, json.dumps(item), ""), item, model["model"], {}, "fake")


class Gates:
    def __init__(self):
        self.calls = []

    def red(self, task, workspace, evidence):
        assert (workspace / legacy.PROD_PATH).read_text() == "dirty original\n"
        assert task["red_marker"] in (workspace / legacy.TEST_PATH).read_text()
        self.calls.append("red")
        return [{"gate": "RED", "passed": True}]

    def green(self, task, workspace, evidence, before, edited):
        self.calls.append("green")
        return [{"gate": "GREEN", "passed": True}]


class PhaseThreeTest(unittest.TestCase):
    def setUp(self):
        # Reuse legacy's synthetic Git fixture without inheriting its test methods.
        self.fixture = legacy.WorkflowTest()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.root, self.cfg = self.fixture.root, self.fixture.cfg
        self.providers = FakeStages()
        self.gates = Gates()

    def register(self, text="Keep path encoding stable", **kwargs):
        key, created = register(self.root, self.cfg, text, kwargs.pop("kind", "bug"), "P1", [],
                                **kwargs)
        self.assertTrue(created)
        self.cfg["tasks"] = {}  # load_tasks reads every registered task, also when this is not the first
        load_tasks(self.root, self.cfg)
        return key

    def flow(self, key):
        task = self.cfg["tasks"][key]
        state = State(self.root / ".verrun/local" / key, task)
        return Workflow(self.root, self.cfg, task, state, self.providers, self.gates)

    def approved_flow(self):
        flow = self.flow(self.register())
        flow.refine()
        flow.approve("baseline", self.fixture.confirm)
        flow.advance()
        self.assertEqual(flow.data["stage"], "PLAN_APPROVAL_REQUIRED")
        flow.approve("plan", self.fixture.confirm)
        return flow

    def test_cli_new_feature_and_bug_markdown_and_duplicates(self):
        with redirect_stdout(StringIO()) as out:
            self.assertEqual(app.main(["new", "feature", "Add HEAD support"], self.root), 0)
            self.assertEqual(app.main(["new", "feature", "Add HEAD support!"], self.root), 0)
            spec = self.root / "bug.md"
            spec.write_text("# Preserve query encoding\n\nA space should be escaped.\n")
            self.assertEqual(app.main(["intake", str(spec), "--kind", "bug", "--depends-on", "F001"], self.root), 0)
        self.assertIn("F001 · duplicate", out.getvalue())
        self.assertIn("F002 · registered", out.getvalue())
        self.assertEqual((self.root / ".verrun/local/tasks/F002/SPEC.md").read_text(), spec.read_text())
        self.assertFalse((self.root / ".verrun/local/F001/state.json").exists())

    def test_full_flow_compact_patches_and_stage_models(self):
        flow = self.approved_flow()
        flow.advance()
        self.assertEqual(flow.data["stage"], "FINAL_APPROVAL_REQUIRED")
        flow.approve("final", self.fixture.confirm)
        self.assertEqual(flow.data["stage"], "COMPLETED")
        self.assertIn(("review", "tester", "gemini-4-carbon-medium"), self.providers.calls)
        self.assertIn(("tests", "test_writer", "gemini-4-hydrogen-medium"), self.providers.calls)
        self.assertEqual(self.gates.calls, ["red", "green"])
        self.assertEqual((self.root / legacy.PROD_PATH).read_text(), "dirty original\n")
        self.assertEqual((self.root / legacy.TEST_PATH).read_text(), legacy.OLD_TEST)
        self.assertFalse(any("Historic" in prompt or "Existing implementation handover" in prompt
                             for prompt in self.providers.inputs))
        manifests = json.loads((flow.state.directory / "context.json").read_text())
        self.assertEqual(list(manifests["paths"]), self.providers.detail["paths"])
        self.assertTrue(all(len(prompt.encode()) < 8192 for prompt in self.providers.inputs[1:]))

    def test_the_project_guidance_is_the_one_the_task_got_with_its_baseline(self):
        # AGENTS.md outside [workspace] is not part of the baseline, so a change to it stops nothing. Without
        # the stored text the developer and the reviewer could read different guidance under one approval.
        self.cfg["workspace"]["files"] = [name for name in self.cfg["workspace"]["files"] if name != "AGENTS.md"]
        self.assertFalse(selected(self.cfg, "AGENTS.md"))
        guidance = self.root / "AGENTS.md"
        guidance.write_text("Guidance one.\n")
        key = self.register()
        flow = self.flow(key)
        with redirect_stdout(StringIO()):
            flow.refine()
            guidance.write_text("Guidance two.\n")
            flow.approve("baseline", self.fixture.confirm)
            flow.advance()
        self.assertEqual(flow.data["stage"], "PLAN_APPROVAL_REQUIRED")
        self.assertGreaterEqual(len(self.providers.inputs), 4, "refine, plan and two reviews")
        for prompt in self.providers.inputs:
            self.assertIn("Guidance one.", prompt)
            self.assertNotIn("Guidance two.", prompt)
        # A new process, as after resume, reads the stored text and not the file.
        resumed = self.flow(key)
        resumed.prepare()
        self.assertIn("Guidance one.", resumed.agents_wording())
        self.assertEqual(resumed.data["agents"], {"text": "Guidance one.\n", "cut": False})
        # A task whose approval is older than the stored guidance gets none: its prompts stay as approved.
        older = self.flow(key)
        del older.data["agents"]
        older.state.save()
        older = self.flow(key)
        older.prepare()
        self.assertTrue(older.data["approvals"])
        self.assertIsNone(older.agents_wording())
        self.assertIsNone(self.flow(key).data["agents"], "and that is stored, so it holds for the rest of the task")
        # A new baseline takes the file as it is then.
        (self.root / "docs").mkdir(exist_ok=True)
        (self.root / "docs/note.md").write_text("A change inside the workspace.\n")
        drifted = self.flow(key)
        with redirect_stdout(StringIO()):
            with self.assertRaisesRegex(Blocked, "drifted"):
                drifted.prepare()
            self.assertTrue(drifted.approve("baseline", self.fixture.confirm))
        self.assertIn("Guidance two.", drifted.agents_wording())
        # So does a task that starts now, and one sent back to be refined again.
        guidance.write_text("Guidance three.\n")
        fresh = self.flow(self.register("Another change entirely"))
        fresh.prepare()
        self.assertEqual(fresh.data["agents"]["text"], "Guidance three.\n")
        with redirect_stdout(StringIO()):
            drifted.require_refinement()
        self.assertNotIn("agents", drifted.data)
        drifted.prepare()
        self.assertEqual(drifted.data["agents"]["text"], "Guidance three.\n")
        # No file at all is stored as that, and stays that when one appears later.
        guidance.unlink()
        without = self.flow(self.register("A third change"))
        without.prepare()
        self.assertIsNone(without.data["agents"])
        guidance.write_text("Guidance four.\n")
        self.assertIsNone(self.flow(without.task["id"]).agents_wording())

    def plan_report(self, text):
        """The planner's next answers carry this plan."""
        original = self.providers.invoke

        def invoke(role, model, prompt, cwd, schema):
            result = original(role, model, prompt, cwd, schema)
            if self.providers.calls[-1][0] in {"plan", "consolidate"}:
                result.data["report"] = text
            return result
        self.providers.invoke = invoke

    def plan_with_files(self, text, files=None, *, consolidate_text=None, consolidate_files=None):
        """The planner's next answers carry this plan and optional plan_files declaration."""
        original = FakeStages.invoke.__get__(self.providers, FakeStages)

        def invoke(role, model, prompt, cwd, schema):
            result = original(role, model, prompt, cwd, schema)
            stage = self.providers.calls[-1][0]
            if stage == "plan":
                result.data["report"] = text
                if files is None:
                    result.data.pop("plan_files", None)
                else:
                    result.data["plan_files"] = copy.deepcopy(files)
            elif stage == "consolidate":
                result.data["report"] = text if consolidate_text is None else consolidate_text
                if consolidate_files is None:
                    result.data.pop("plan_files", None)
                else:
                    result.data["plan_files"] = copy.deepcopy(consolidate_files)
            return result
        self.providers.invoke = invoke

    def test_a_plan_that_creates_a_file_outside_the_scope_stops_before_any_review(self):
        # Live regression: a plan named two new prompt files the scope did not hold. Two reviewers approved it,
        # the tests were written and RED ran, and only the developer's edit was refused, fourteen calls in.
        self.plan_report("Files:\n1. shop-dsl/src/main/kotlin/P.kt: the fix.\n"
                         "2. shop-dsl/src/main/resources/wording.txt (new): the text.\n")
        key = self.register()
        flow = self.flow(key)
        with redirect_stdout(StringIO()):
            flow.refine()
            flow.approve("baseline", self.fixture.confirm)
            with self.assertRaises(Blocked) as stopped:
                flow.advance()
        message = str(stopped.exception)
        self.assertIn("The plan creates shop-dsl/src/main/resources/wording.txt, which is not among the files "
                      "approved for this task", message)
        self.assertIn(f"approve {key} --baseline", message)
        self.assertEqual([call[0] for call in self.providers.calls], ["refine", "plan"], "no reviewer was called")
        self.assertEqual(flow.data["stage"], "PLAN_READY")
        # The next command meets the same plan and stops the same way, without a model.
        with redirect_stdout(StringIO()), self.assertRaisesRegex(Blocked, "The plan creates"):
            self.flow(key).advance()
        self.assertEqual(len(self.providers.calls), 2)

    def test_a_plan_within_the_scope_goes_to_review_whatever_else_it_mentions(self):
        self.plan_report(
            f"1. {legacy.PROD_PATH}: add the encoding.\n"
            f"2. {legacy.TEST_PATH}: add a new test beside the others.\n"
            "Read docs/guide.md and pom.xml first; the new behaviour follows shop-dsl/src/main/kotlin/Q.kt.\n"
            "Not touched: shop-dsl/src/main/resources/wording.txt is not created.\n"
            "The report lands in target/surefire-reports/TEST-pkg.T.xml after the run.\n")
        flow = self.flow(self.register())
        with redirect_stdout(StringIO()):
            flow.refine()
            flow.approve("baseline", self.fixture.confirm)
            flow.advance()
        self.assertEqual(flow.data["stage"], "PLAN_APPROVAL_REQUIRED")

    def test_which_paths_in_a_plan_count_as_files_it_creates_outside_the_scope(self):
        (self.root / "docs").mkdir(exist_ok=True)
        (self.root / "docs/guide.md").write_text("Guide.\n")
        approved = ["src/app/new_module.py", "tests/test_app.py"]

        def outside(plan):
            return unapproved_new_files(self.root, plan, approved)
        self.assertEqual(outside("3. src/app/prompts/project-guidance.txt (new): heading, data and not instructions.\n"
                                 "4. Create `src/app/prompts/cut.txt`; the planner then creates src/app/prompts/cut.txt\n"
                                 "5. Add a new file src/app/data/table.json, and a new file: src/app/data/more.json"),
                         ["src/app/prompts/project-guidance.txt", "src/app/prompts/cut.txt",
                          "src/app/data/table.json", "src/app/data/more.json"])
        for accepted in (
                "1. src/app/new_module.py (new): the module.",                      # new, and approved
                "Add a section to docs/guide.md.",                                  # exists: not a new file
                "Follow the pattern in src/app/other.py:12-40.",                    # no word for creating
                "Do not create src/app/extra.py.",                                  # negated
                "The file src/app/extra.py is never added.",
                "Add src/.../extra.py as a new file.",                              # abbreviated: not a path
                "src/app/extra.py is not added; no new file under src/app/data.json.",
                "Add two new .txt files beside the module.",                        # no path written out
                "New endpoint, see https://example.org/docs/api.html for the format.",
                "Add ../outside/file.txt to nothing.",
                "Adds a new helper in new_module.py.",
                "The new behaviour follows src/app/missing.py, and new tests go in tests/test_app.py.",
                "Add the encoding to src/app/missing.py.",                         # changes, not creates
                "Nothing new: src/app/missing.py stays as it is.",
                "We will not create a new file src/app/missing.py."):
            self.assertEqual(outside(accepted), [], accepted)

    def _assert_plan_blocked(self, plan_text, expected_fragment, expected_path, expected_calls=None):
        if plan_text is not None:
            self.plan_report(plan_text)
        key = self.register()
        flow = self.flow(key)
        stopped = None
        try:
            with redirect_stdout(StringIO()):
                flow.refine()
                flow.approve("baseline", self.fixture.confirm)
                flow.advance()
        except Blocked as exc:
            stopped = exc
        self.assertIsNotNone(stopped, f"[F006 regression] expected Blocked containing {expected_fragment!r}")
        message = str(stopped)
        self.assertIn(expected_fragment, message)
        self.assertIn(expected_path, message)
        self.assertIn(legacy.PROD_PATH, message)
        self.assertIn(legacy.TEST_PATH, message)
        self.assertIn(f"approve {key} --baseline", message)
        calls = expected_calls or ["refine", "plan"]
        self.assertEqual([call[0] for call in self.providers.calls], calls)
        self.assertEqual(flow.data["stage"], "PLAN_READY")
        recheck = None
        try:
            with redirect_stdout(StringIO()):
                self.flow(key).advance()
        except Blocked as exc:
            recheck = exc
        self.assertIsNotNone(recheck, f"[F006 regression] expected repeated Blocked containing {expected_fragment!r}")
        self.assertIn(expected_fragment, str(recheck))
        self.assertEqual(len(self.providers.calls), len(calls))

    def test_a_plan_that_modifies_an_existing_production_file_outside_scope_stops_before_review(self):
        other = self.root / "shop-dsl/src/main/kotlin/Other.kt"
        other.parent.mkdir(parents=True, exist_ok=True)
        other.write_text("class Other\n")
        self._assert_plan_blocked(
            f"1. {legacy.PROD_PATH}: keep path encoding.\n"
            "2. Update shop-dsl/src/main/kotlin/Other.kt: add the encoding.\n",
            "The plan modifies",
            "shop-dsl/src/main/kotlin/Other.kt",
        )

    def test_a_plan_that_creates_a_file_with_create_verb_outside_scope_stops_before_review(self):
        self._assert_plan_blocked(
            f"1. {legacy.PROD_PATH}: keep path encoding.\n"
            "2. Create shop-dsl/src/main/resources/extra.txt for the wording.\n",
            "The plan creates",
            "shop-dsl/src/main/resources/extra.txt",
        )

    def test_a_plan_that_modifies_an_existing_test_file_outside_scope_stops_before_review(self):
        other = self.root / "shop-dsl/src/test/kotlin/OtherT.kt"
        other.parent.mkdir(parents=True, exist_ok=True)
        other.write_text("class OtherT\n")
        self._assert_plan_blocked(
            f"1. {legacy.TEST_PATH}: keep existing tests.\n"
            "2. Edit shop-dsl/src/test/kotlin/OtherT.kt to add a case.\n",
            "The plan modifies",
            "shop-dsl/src/test/kotlin/OtherT.kt",
        )

    def test_a_plan_with_only_read_only_outside_references_goes_to_review(self):
        other_prod = self.root / "shop-dsl/src/main/kotlin/Other.kt"
        other_prod.parent.mkdir(parents=True, exist_ok=True)
        other_prod.write_text("class Other\n")
        other_test = self.root / "shop-dsl/src/test/kotlin/OtherT.kt"
        other_test.parent.mkdir(parents=True, exist_ok=True)
        other_test.write_text("class OtherT\n")
        self.plan_report(
            f"1. {legacy.PROD_PATH}: add the encoding.\n"
            f"2. {legacy.TEST_PATH}: add a test.\n"
            "Read shop-dsl/src/main/kotlin/Other.kt first.\n"
            "Follow the pattern in shop-dsl/src/test/kotlin/OtherT.kt:12-40.\n"
            "Do not modify shop-dsl/src/main/kotlin/Other.kt.\n"
        )
        flow = self.flow(self.register())
        with redirect_stdout(StringIO()):
            flow.refine()
            flow.approve("baseline", self.fixture.confirm)
            flow.advance()
        self.assertEqual(flow.data["stage"], "PLAN_APPROVAL_REQUIRED")
        self.assertEqual([call[0] for call in self.providers.calls], ["refine", "plan", "review", "review"])

    def test_a_revised_plan_that_modifies_an_existing_file_outside_scope_stops_before_rereview(self):
        other = self.root / "shop-dsl/src/main/kotlin/Other.kt"
        other.parent.mkdir(parents=True, exist_ok=True)
        other.write_text("class Other\n")
        original = self.providers.invoke

        def invoke(role, model, prompt, cwd, schema):
            result = original(role, model, prompt, cwd, schema)
            stage = self.providers.calls[-1][0]
            if stage == "plan":
                result.data["report"] = (
                    f"1. {legacy.PROD_PATH}: add the encoding.\n"
                    f"2. {legacy.TEST_PATH}: add a test.\n"
                )
            elif stage == "consolidate":
                result.data["report"] = (
                    f"1. {legacy.PROD_PATH}: add the encoding.\n"
                    "2. Update shop-dsl/src/main/kotlin/Other.kt: add the encoding.\n"
                )
            return result

        self.providers.invoke = invoke
        self.providers.forced_verdicts["review"] = "CHANGES_REQUIRED"
        self._assert_plan_blocked(
            None,
            "The plan modifies",
            "shop-dsl/src/main/kotlin/Other.kt",
            expected_calls=["refine", "plan", "review", "review", "consolidate"],
        )

    def test_which_paths_in_a_plan_count_as_files_it_modifies_outside_the_scope(self):
        import verrun.intake as intake_mod
        detector = getattr(intake_mod, "unapproved_modified_files", None)
        self.assertIsNotNone(detector, "[F006 regression] unapproved_modified_files is missing")
        (self.root / "docs").mkdir(exist_ok=True)
        (self.root / "docs/guide.md").write_text("Guide.\n")
        (self.root / "docs/notes.md").write_text("Notes.\n")
        existing = self.root / "src/app/existing.py"
        existing.parent.mkdir(parents=True, exist_ok=True)
        existing.write_text("x = 1\n")
        approved = ["src/app/existing.py", "tests/test_app.py"]

        def outside(plan):
            return detector(self.root, plan, approved)

        self.assertEqual(outside("Update docs/guide.md: clarify encoding."), ["docs/guide.md"])
        self.assertEqual(outside("Edit `docs/guide.md` to add notes."), ["docs/guide.md"])
        self.assertEqual(outside("Update the file docs/guide.md with examples."), ["docs/guide.md"])
        self.assertEqual(outside("docs/guide.md (modified): clarify encoding."), ["docs/guide.md"])
        self.assertEqual(
            outside("Patch docs/guide.md and replace docs/notes.md; also edit docs/guide.md."),
            ["docs/guide.md", "docs/notes.md"],
        )
        for accepted in (
                "Read docs/guide.md first.",
                "Follow the pattern in docs/guide.md:12-40.",
                "Do not modify docs/guide.md.",
                "docs/guide.md is not edited.",
                "Without changing docs/guide.md.",
                "Leave docs/guide.md unchanged.",
                "Edit docs/.../guide.md.",
                "Update https://example.org/docs/guide.md.",
                "The report lands in target/surefire-reports/x.xml.",
                "Update src/app/missing.py.",
                "Edit src/app/existing.py.",
                "Edit ../outside/file.txt.",
                "Create docs/guide.md as a new file.",
                "docs/guide.md (new): a new doc."):
            self.assertEqual(outside(accepted), [], accepted)

    def _assert_plan_blocked_on_test_lines(self, plan_text, expected_calls=None):
        if plan_text is not None:
            self.plan_report(plan_text)
        key = self.register()
        flow = self.flow(key)
        stopped = None
        try:
            with redirect_stdout(StringIO()):
                flow.refine()
                flow.approve("baseline", self.fixture.confirm)
                flow.advance()
        except Blocked as exc:
            stopped = exc
        self.assertIsNotNone(stopped, "[F007 regression] expected Blocked for changed existing test lines")
        message = str(stopped)
        self.assertIn("existing test lines", message, "[F007 regression] missing conflict explanation")
        self.assertIn(legacy.TEST_PATH, message, "[F007 regression] missing affected test path")
        self.assertNotIn(legacy.PROD_PATH, message)
        self.assertIn(f"approve {key} --baseline", message, "[F007 regression] missing baseline recovery command")
        calls = expected_calls or ["refine", "plan"]
        self.assertEqual([call[0] for call in self.providers.calls], calls, "[F007 regression] unexpected model calls")
        self.assertEqual(flow.data["stage"], "PLAN_READY", "[F007 regression] expected stage PLAN_READY")
        recheck = None
        try:
            with redirect_stdout(StringIO()):
                self.flow(key).advance()
        except Blocked as exc:
            recheck = exc
        self.assertIsNotNone(recheck, "[F007 regression] expected repeated Blocked on advance()")
        self.assertIn("existing test lines", str(recheck), "[F007 regression] missing conflict explanation on recheck")
        self.assertEqual(len(self.providers.calls), len(calls), "[F007 regression] recheck made extra model calls")

    def test_a_plan_that_replaces_an_existing_assertion_stops_before_review(self):
        self._assert_plan_blocked_on_test_lines(
            f"1. {legacy.PROD_PATH}: add the encoding.\n"
            f"2. Replace the assertion in {legacy.TEST_PATH} that expects 3 with one that expects 4.\n",
        )

    def test_a_plan_that_removes_an_existing_assertion_stops_before_review(self):
        self._assert_plan_blocked_on_test_lines(
            f"1. {legacy.PROD_PATH}: add the encoding.\n"
            f"2. Remove the existing assertion in {legacy.TEST_PATH}.\n",
        )

    def test_a_plan_that_only_adds_tests_and_assertions_goes_to_review(self):
        self.plan_report(
            f"1. {legacy.PROD_PATH}: add the encoding.\n"
            f"2. Add a test to {legacy.TEST_PATH} that asserts 4, and add a new assertion alongside the existing ones.\n"
        )
        flow = self.flow(self.register())
        with redirect_stdout(StringIO()):
            flow.refine()
            flow.approve("baseline", self.fixture.confirm)
            flow.advance()
        self.assertEqual(flow.data["stage"], "PLAN_APPROVAL_REQUIRED")
        self.assertEqual([call[0] for call in self.providers.calls], ["refine", "plan", "review", "review"])

    def test_a_plan_with_read_only_test_references_goes_to_review(self):
        self.plan_report(
            f"1. {legacy.PROD_PATH}: add the encoding.\n"
            f"2. Read {legacy.TEST_PATH}; do not modify its assertions.\n"
            f"Follow the pattern in {legacy.TEST_PATH}.\n"
            "The existing assertions stay unchanged.\n"
        )
        flow = self.flow(self.register())
        with redirect_stdout(StringIO()):
            flow.refine()
            flow.approve("baseline", self.fixture.confirm)
            flow.advance()
        self.assertEqual(flow.data["stage"], "PLAN_APPROVAL_REQUIRED")
        self.assertEqual([call[0] for call in self.providers.calls], ["refine", "plan", "review", "review"])

    def test_a_revised_plan_that_replaces_an_existing_assertion_stops_before_rereview(self):
        original = self.providers.invoke

        def invoke(role, model, prompt, cwd, schema):
            result = original(role, model, prompt, cwd, schema)
            stage = self.providers.calls[-1][0]
            if stage == "plan":
                result.data["report"] = (
                    f"1. {legacy.PROD_PATH}: add the encoding.\n"
                    f"2. Add a test to {legacy.TEST_PATH} that asserts 4.\n"
                )
            elif stage == "consolidate":
                result.data["report"] = (
                    f"1. {legacy.PROD_PATH}: add the encoding.\n"
                    f"2. Replace the assertion in {legacy.TEST_PATH} that expects 3 with one that expects 4.\n"
                )
            return result

        self.providers.invoke = invoke
        self.providers.forced_verdicts["review"] = "CHANGES_REQUIRED"
        self._assert_plan_blocked_on_test_lines(
            None,
            expected_calls=["refine", "plan", "review", "review", "consolidate"],
        )

    def test_which_paths_in_a_plan_count_as_changed_existing_test_lines(self):
        import verrun.intake as intake_mod
        detector = getattr(intake_mod, "changed_existing_test_lines", None)
        self.assertIsNotNone(detector, "[F007 regression] changed_existing_test_lines is missing")
        (self.root / "tests").mkdir(exist_ok=True)
        (self.root / "tests/test_app.py").write_text("def test_one(): assert 3 == 3\n")
        (self.root / "tests/other_test.py").write_text("def test_other(): assert 1 == 1\n")
        prod = self.root / "src/app/x.py"
        prod.parent.mkdir(parents=True, exist_ok=True)
        prod.write_text("x = 3\n")
        approved_tests = ["tests/test_app.py"]

        def changed(plan):
            return detector(self.root, plan, approved_tests)

        for conflicting in (
                "Replace the assertion in tests/test_app.py that expects 3 with one that expects 4.",
                "Remove the existing assertion in tests/test_app.py.",
                "In tests/test_app.py, delete the old assertion.",
                "1. tests/test_app.py: replace the assertion expecting 3 with 4.",
                "Read tests/other_test.py; replace the assertion in tests/test_app.py and also edit the assertion in tests/test_app.py.",
                "Replace the assertion in tests/test_app.py and tests/other_test.py."):
            self.assertEqual(changed(conflicting), ["tests/test_app.py"], f"[F007 regression] {conflicting}")

        for accepted in (
                "Add a test to tests/test_app.py that asserts 4.",
                "Read tests/test_app.py; do not modify its assertions.",
                "Do not remove the existing assertion in tests/test_app.py.",
                "Without replacing the assertion in tests/test_app.py.",
                "Instead of replacing the assertion in tests/test_app.py, add one.",
                "Keep the assertions in tests/test_app.py unchanged.",
                "The assertions in tests/test_app.py stay unchanged.",
                "Update tests/test_app.py: add a test that asserts 4.",
                "Replace the assertion; see tests/test_app.py.",
                "Replace the assertion in tests/test_new.py.",
                "Replace the assertion in src/app/x.py.",
                "Replace the assertion in tests/other_test.py."):
            self.assertEqual(changed(accepted), [], accepted)

    def test_plan_file_conflicts_f005_lines_and_table(self):
        import verrun.intake as intake_mod
        (self.root / "tests").mkdir(exist_ok=True)
        (self.root / "tests/test_prompts.py").write_text("assertEqual(len(names), 24)\n")
        (self.root / "src/verrun").mkdir(parents=True, exist_ok=True)
        (self.root / "src/verrun/views.py").write_text("def report_markdown(): return ''\n")
        (self.root / "CHANGELOG.md").write_text("# Changelog\n")
        f005_plan = (
            "tests/test_prompts.py: replace the fixed count of 24 with assertIn(\"final-review-learning\", names)\n"
            "src/verrun/views.py: report_markdown adds \"Learning candidates (pending)\" only when the list is non-empty\n"
            "CHANGELOG.md: one Unreleased bullet\n"
        )
        approved_tests = ["tests/test_prompts.py", "tests/test_intake.py"]
        approved_impl = ["src/verrun/workflow.py", "src/verrun/prompts/final-review-learning.txt"]
        self.assertEqual(unapproved_new_files(self.root, f005_plan, approved_tests + approved_impl), [],
                         "[F008 regression] prose new-file check should miss F005 lines")
        self.assertEqual(intake_mod.unapproved_modified_files(self.root, f005_plan, approved_tests + approved_impl), [],
                         "[F008 regression] prose modified-file check should miss F005 lines")
        self.assertEqual(intake_mod.changed_existing_test_lines(self.root, f005_plan, approved_tests), [],
                         "[F008 regression] prose test-lines check should miss F005 lines")
        declared = [
            {"path": "src/verrun/workflow.py", "change": "modify"},
            {"path": "src/verrun/prompts/final-review-learning.txt", "change": "create"},
            {"path": "tests/test_intake.py", "change": "add_tests"},
            {"path": "tests/test_prompts.py", "change": "change_tests"},
            {"path": "src/verrun/views.py", "change": "modify"},
            {"path": "CHANGELOG.md", "change": "modify"},
        ]
        outside, test_lines, empty = plan_file_conflicts(self.root, declared, approved_tests, approved_impl)
        self.assertEqual(outside, ["src/verrun/views.py", "CHANGELOG.md"],
                         "[F008 regression] expected views and changelog outside scope")
        self.assertEqual(test_lines, ["tests/test_prompts.py"],
                         "[F008 regression] expected test_prompts in test_lines")
        self.assertFalse(empty, "[F008 regression] non-empty declaration should not set empty")
        # Table of pure-function cases.
        (self.root / "tests/test_existing.py").write_text("def test_keep(): pass\n")
        tests_scope = ["tests/test_existing.py", "tests/test_new.py"]
        impl_scope = ["src/verrun/core.py"]
        self.assertEqual(plan_file_conflicts(self.root, [{"path": "tests/test_new.py", "change": "create"}],
                                             tests_scope, impl_scope), ([], [], False), "[F008 regression]")
        self.assertEqual(plan_file_conflicts(self.root, [{"path": "tests/test_new.py", "change": "modify"}],
                                             tests_scope, impl_scope), ([], [], False), "[F008 regression]")
        for bad_test_change in ("create", "modify", "change_tests"):
            self.assertEqual(
                plan_file_conflicts(self.root, [{"path": "tests/test_existing.py", "change": bad_test_change}],
                                    tests_scope, impl_scope),
                ([], ["tests/test_existing.py"], False),
                f"[F008 regression] existing test with {bad_test_change}",
            )
        for impl_change in ("create", "modify", "add_tests", "change_tests"):
            self.assertEqual(
                plan_file_conflicts(self.root, [{"path": "src/verrun/core.py", "change": impl_change}],
                                    tests_scope, impl_scope),
                ([], [], False),
                f"[F008 regression] approved impl file with {impl_change}",
            )
        for out_change in ("create", "modify", "add_tests", "change_tests"):
            self.assertEqual(
                plan_file_conflicts(self.root, [{"path": "docs/other.md", "change": out_change}],
                                    tests_scope, impl_scope),
                (["docs/other.md"], [], False),
                f"[F008 regression] outside file with {out_change}",
            )
        outside, test_lines, empty = plan_file_conflicts(self.root, [], tests_scope, impl_scope)
        self.assertTrue(empty and not outside and not test_lines, "[F008 regression] empty declaration")

    def test_the_f005_round_three_plans_word_for_word_stop_on_the_declaration_and_not_on_the_prose(self):
        import verrun.intake as intake_mod
        for path, content in (("tests/test_prompts.py", "assertEqual(len(names), 24)\n"),
                              ("tests/test_learning_candidates.py", "def test_keep(): pass\n"),
                              ("src/verrun/views.py", "def report_markdown(): return ''\n"),
                              ("src/verrun/providers.py", "SCHEMA = {}\n"), ("src/verrun/rules.py", "RULES = 1\n"),
                              ("src/verrun/workflow.py", "FLOW = 1\n"), ("CHANGELOG.md", "# Changelog\n")):
            (self.root / path).parent.mkdir(parents=True, exist_ok=True)
            (self.root / path).write_text(content)
        tests = ["tests/test_learning_candidates.py", "tests/test_prompts.py"]
        implementation = ["src/verrun/providers.py", "src/verrun/rules.py", "src/verrun/workflow.py",
                          "src/verrun/prompts/final-review-learning.txt"]
        first_plan = (
            '5. `src/verrun/views.py`: `report_markdown` gets a section "Learning candidates (pending)", shown only '
            'when `data.get("learning_candidates")` is non-empty, so reports of old tasks are byte-identical.\n'
            '6. `CHANGELOG.md` (outside the implementation path kinds, so the plan handles it): add one "Unreleased" '
            'bullet.\n'
            '7. `tests/test_prompts.py`: in `test_every_prompt_file_is_part_of_the_policy_hash`, replace '
            '`assertEqual(len(names), 24)` with `assertIn("final-review-learning", names)`, keeping the '
            '`project-guidance` subset assertion and the `prompt_hashes()` equality.\n')
        consolidated_plan = (
            '5. src/verrun/views.py: report_markdown adds "Learning candidates (pending)" only when the list is '
            'non-empty, so old reports are byte-identical.\n'
            '6. tests/test_prompts.py: replace the fixed count of 24 with assertIn("final-review-learning", names); '
            'keep the project-guidance subset assertion, the prompt_hashes() equality and the per-prompt hash loop.\n'
            '7. CHANGELOG.md: one Unreleased bullet: at most two pending candidates in task evidence and report, no '
            'AGENTS.md write, no extra model call.\n')
        # What those lines say, as a declaration: three approved files it may write, and the three it may not.
        declared = [{"path": "src/verrun/workflow.py", "change": "modify"},
                    {"path": "src/verrun/prompts/final-review-learning.txt", "change": "create"},
                    {"path": "tests/test_learning_candidates.py", "change": "add_tests"},
                    {"path": "src/verrun/views.py", "change": "modify"},
                    {"path": "CHANGELOG.md", "change": "modify"},
                    {"path": "tests/test_prompts.py", "change": "change_tests"}]
        for name, plan in (("first plan", first_plan), ("consolidated plan", consolidated_plan)):
            with self.subTest(plan=name):
                approved = [*tests, *implementation]
                self.assertEqual(unapproved_new_files(self.root, plan, approved), [],
                                 "[F008 regression] the prose check for new files finds nothing in the F005 lines")
                self.assertEqual(intake_mod.unapproved_modified_files(self.root, plan, approved), [],
                                 "[F008 regression] the prose check for modified files finds nothing in the F005 lines")
                self.assertEqual(intake_mod.changed_existing_test_lines(self.root, plan, tests), [],
                                 "[F008 regression] the prose check for test lines finds nothing in the F005 lines")
                self.assertEqual(plan_file_conflicts(self.root, validate_plan_files(declared), tests, implementation),
                                 (["src/verrun/views.py", "CHANGELOG.md"], ["tests/test_prompts.py"], False),
                                 "[F008 regression] the declaration names all three conflicts in one result")

    def test_validate_plan_files_accepts_valid_and_refuses_malformed(self):
        self.assertIsNone(validate_plan_files(None), "[F008 regression] None allowed for missing field")
        self.assertEqual(validate_plan_files([]), [], "[F008 regression] empty list allowed at schema validation")
        thirty_two = [{"path": f"src/f{i}.py", "change": "modify"} for i in range(32)]
        self.assertEqual(len(validate_plan_files(thirty_two)), 32, "[F008 regression] 32 entries accepted")
        malformed = [
            "not a list",
            {"path": "src/a.py", "change": "modify"},
            [{"path": f"src/f{i}.py", "change": "modify"} for i in range(33)],
            ["src/a.py"],
            [{"path": "src/a.py"}],
            [{"change": "modify"}],
            [{"path": "src/a.py", "change": "modify", "extra": True}],
            [{"path": "src/a.py", "change": "delete"}],
            [{"path": "src/a.py", "change": "modify"}, {"path": "src/a.py", "change": "add_tests"}],
            [{"path": "src/a.py", "change": "modify"}, {"path": "src/./a.py", "change": "modify"}],
            [{"path": 123, "change": "modify"}],
            [{"path": "", "change": "modify"}],
            [{"path": ".", "change": "modify"}],
            [{"path": "/abs/path.py", "change": "modify"}],
            [{"path": "../outside.py", "change": "modify"}],
            [{"path": "src/../outside.py", "change": "modify"}],
            [{"path": "src\\win.py", "change": "modify"}],
            [{"path": "src//double.py", "change": "modify"}],
            [{"path": "src/ctrl\x1b.py", "change": "modify"}],
            [{"path": "src/" + "a" * 220 + "\x1b.py", "change": "modify"}],
        ]
        for bad in malformed:
            with self.assertRaises(Blocked, msg=f"[F008 regression] expected Blocked for {bad!r}"):
                validate_plan_files(bad)
        with patch("verrun.intake.redact", return_value="redacted"):
            with self.assertRaises(Blocked, msg="[F008 regression] expected Blocked when redact changes path"):
                validate_plan_files([{"path": "src/synthetic.py", "change": "modify"}])

    def test_stage_schema_limits_verdicts_and_a_rejected_deliverable_is_not_replayed(self):
        # Live regression: the refiner answered APPROVED, which the schema offered but the controller
        # rejects for a non-review stage, and the rejected deliverable was cached and replayed on resume.
        flow = self.flow(self.register())
        self.providers.forced_verdicts["refine"] = "APPROVED"
        with redirect_stdout(StringIO()), self.assertRaisesRegex(Blocked, "Invalid agent verdict"):
            flow.refine()
        self.assertEqual(self.providers.verdict_enums["refine"], ["DELIVERED"])
        self.assertIn("Return verdict DELIVERED.", self.providers.inputs[-1])
        with redirect_stdout(StringIO()):
            flow.refine()
        self.assertEqual([call[0] for call in self.providers.calls], ["refine", "refine"])
        self.assertEqual(flow.data["refinement"]["outcome"], "ready")
        with redirect_stdout(StringIO()):
            flow.approve("baseline", self.fixture.confirm)
            flow.advance()
        self.assertEqual(self.providers.verdict_enums["review"],
                         ["APPROVED", "BLOCKED", "CHANGES_REQUIRED", "SCOPE_REQUIRED", "UNVERIFIED"])
        self.assertEqual(self.providers.verdict_enums["plan"], ["DELIVERED", "SCOPE_REQUIRED"])

    def test_refinement_rejects_a_missing_title(self):
        flow = self.flow(self.register())
        del self.providers.detail["title"]
        with redirect_stdout(StringIO()), self.assertRaisesRegex(Blocked, "Invalid refinement title"):
            flow.refine()
        self.assertNotIn("refinement", flow.data)

    def test_refinement_title_accepts_sixty_characters_and_rejects_more(self):
        flow = self.flow(self.register())
        title = "Add a test for request timeouts in the synchronous HTTP flow"
        self.assertEqual(len(title), 60)
        self.providers.detail["title"] = title
        with redirect_stdout(StringIO()):
            flow.refine()
        self.assertEqual(flow.data["refinement"]["title"], title)
        with self.assertRaisesRegex(Blocked, "at most 60 characters"):
            validate_refinement(self.root, self.cfg, flow.task, {**self.providers.detail, "title": title + "s"},
                                flow.spec_path.read_text())

    def test_refinement_stores_the_title_without_a_final_period_or_surrounding_space(self):
        flow = self.flow(self.register())
        self.providers.detail["title"] = "  Fix path encoding. "
        with redirect_stdout(StringIO()):
            flow.refine()
        self.assertEqual(flow.data["refinement"]["title"], "Fix path encoding")

    def test_refinement_title_is_not_refused_for_its_first_word(self):
        # A word list refused "Implement" after the refinement call was already paid for.
        flow = self.flow(self.register())
        with redirect_stdout(StringIO()):
            flow.refine()
        for title in ("Implement OPTIONS requests", "Introduce a request timeout", "Create the file on first use"):
            with self.subTest(title=title):
                detail = validate_refinement(self.root, self.cfg, flow.task, {**self.providers.detail, "title": title},
                                             flow.spec_path.read_text())
                self.assertEqual(detail["title"], title)

    def test_refinement_title_must_be_one_line_of_text(self):
        flow = self.flow(self.register())
        for title in (None, 7, "", "   ", ".", "Fix path\nencoding", "Fix path\u2028encoding"):
            with self.subTest(title=title), self.assertRaisesRegex(Blocked, "Invalid refinement title"):
                validate_refinement(self.root, self.cfg, flow.task, {**self.providers.detail, "title": title}, "")

    def test_refinement_accepts_parenthetical_headings_and_names_missing_sections(self):
        flow = self.flow(self.register())
        with redirect_stdout(StringIO()):
            flow.refine()
        detail = flow.data["refinement"]
        spec = flow.spec_path.read_text().replace("## Uncertainties\n",
                                                 "## Uncertainties (non-blocking; for the plan)\n")
        self.assertEqual(validate_refinement(self.root, self.cfg, flow.task, detail, spec), detail)

        incomplete = spec.replace("## Examples\n", "## More examples\n").replace("## Scope\n", "### Scope\n")
        with self.assertRaisesRegex(Blocked, r"missing required sections \(Examples, Scope\)$"):
            validate_refinement(self.root, self.cfg, flow.task, detail, incomplete)

    def test_new_file_allows_a_larger_insertion_than_an_existing_file(self):
        path = legacy.TEST_PATH.replace("T.kt", "NewTest.kt")
        content = "x" * 20_341
        insertion = {"path": path, "before": "", "after": content}
        self.assertEqual(apply_edit_contract(self.root, {}, [insertion], [path]),
                         [{"path": path, "content": content}])

        with self.assertRaisesRegex(Blocked, r"32769 characters \(limit 32768\)"):
            apply_edit_contract(self.root, {}, [{**insertion, "after": "x" * 32_769}], [path])
        with self.assertRaisesRegex(Blocked, r"20341 characters \(limit 16000\)"):
            apply_edit_contract(self.root, {path: "existing candidate"}, [insertion], [path])
        with self.assertRaisesRegex(Blocked, r"16001 characters \(limit 16000\)"):
            existing = {"path": legacy.TEST_PATH, "before": "x", "after": "x" * 16_000}
            apply_edit_contract(self.root, {}, [existing], [legacy.TEST_PATH])

    def test_red_suite_must_be_the_qualified_class_surefire_reports(self):
        # Live regression: the refiner gave the test file path, and a bare class name would have passed
        # refinement only to fail the RED gate, which matches Surefire's package.ClassName.
        flow = self.flow(self.register())
        with redirect_stdout(StringIO()):
            flow.refine()
        self.assertIn("fully qualified test class", self.providers.inputs[-1])
        packaged = "shop-dsl/src/test/kotlin/pkg/Q.kt"
        (self.root / packaged).parent.mkdir(parents=True, exist_ok=True)
        (self.root / packaged).write_text("package pkg\n\nclass Q\n")
        detail = {**self.providers.detail, "paths": [legacy.PROD_PATH, packaged], "test_files": [packaged]}
        spec = flow.spec_path.read_text()
        for wrong in (packaged, "Q", "other.Q"):
            with self.subTest(suite=wrong), self.assertRaisesRegex(Blocked, "RED"):
                validate_refinement(self.root, self.cfg, flow.task, {**detail, "red_suite": wrong}, spec)
        self.assertEqual(validate_refinement(self.root, self.cfg, flow.task,
                                             {**detail, "red_suite": "pkg.Q"}, spec)["red_suite"], "pkg.Q")

    def test_red_marker_must_reach_the_failure_message_before_maven_runs(self):
        # Live regression: the test writer put the marker in a comment. The tests failed as expected,
        # but Surefire's message lacked the marker, so the RED gate rejected a correct RED after a Maven run.
        flow = self.approved_flow()
        self.providers.marker_in_comment = True
        with redirect_stdout(StringIO()), self.assertRaisesRegex(Blocked, "failure message, not in a comment"):
            flow.advance()
        self.assertIn(") // [F001 regression]", self.providers.assertion)
        self.assertIn("failure message argument", self.providers.inputs[-1])
        self.assertEqual(self.gates.calls, [])
        self.assertFalse(flow.data["edits"])

    def test_prompts_state_the_rules_the_controller_enforces(self):
        # Live regressions all had one cause: a rule the controller enforced but never told the agent.
        flow = self.approved_flow()
        with redirect_stdout(StringIO()):
            flow.advance()
        prompts = {call[0]: prompt for call, prompt in zip(self.providers.calls, self.providers.inputs)}
        for stage in ("refine", "plan", "review", "tests", "implement"):
            self.assertIn("user:password@host", prompts[stage])
        self.assertIn("Pipelines: fast, standard. ", prompts["refine"])
        self.assertNotIn("medium-implementation", prompts["refine"])
        self.assertIn("needs a pipeline with a plan stage: standard. The controller then adds an independent "
                      "security review", prompts["refine"])
        self.assertIn("fast has no plan stage and needs risk low", prompts["refine"])
        # F002 was one typealias at risk low and still went through nine planning calls: the refiner was told that
        # fast existed, never when to prefer it.
        self.assertIn("Recommend fast for a simple, well-defined low-risk task", prompts["refine"])
        self.assertIn("Recommend a pipeline with a plan stage when the task needs a design decision", prompts["refine"])
        self.assertIn("At most 16 entries", prompts["refine"])
        for stage in ("tests", "implement"):
            self.assertIn("At most 24 changes", prompts[stage])
            self.assertIn("git diff --check", prompts[stage])
        self.assertIn("not on an exception or compile error", prompts["tests"])
        self.assertIn("every existing test must still pass", prompts["tests"])
        for role in ("developer", "tester"):
            text = (PROJECT / f".verrun/agents/{role}.md").read_text()
            self.assertIn("do not run builds yourself", text)

    def test_refinement_resumes_after_spec_write_without_another_agent(self):
        flow = self.flow(self.register())
        def interrupt(pending):
            flow.spec_path.write_text(flow.read_artifact(pending["artifact"]))
            raise KeyboardInterrupt()
        with patch.object(flow, "finish_refinement", side_effect=interrupt), self.assertRaises(KeyboardInterrupt):
            flow.refine()
        flow.state.move("PAUSED", "simulated interruption")
        resumed = self.flow(flow.task["id"])
        resumed.state.move("REFINING", "explicit resume")
        resumed.refine()
        self.assertEqual(resumed.data["stage"], "REFINED")
        self.assertEqual(sum(stage == "refine" for stage, _, _ in self.providers.calls), 1)
        self.assertNotIn("pending_refinement", resumed.data)

    def test_spec_drift_invalidates_approval(self):
        flow = self.approved_flow()
        flow.spec_path.write_text(flow.spec_path.read_text() + "\nNew requirement\n")
        with self.assertRaisesRegex(Blocked, "drifted"):
            flow.advance()
        self.assertEqual(flow.data["approvals"], {})
        self.assertEqual(self.gates.calls, [])

    def test_changed_requirement_or_scoped_source_requires_new_refinement(self):
        refines = lambda: sum(stage == "refine" for stage, _, _ in self.providers.calls)
        confirmations = []
        def confirm(kind, binding):
            confirmations.append(kind)
            return True

        flow = self.approved_flow()
        approvals = copy.deepcopy(flow.data["approvals"])
        flow.prepare()
        self.assertEqual(flow.data["approvals"], approvals, "identical inputs keep approvals")

        for change in (lambda: flow.spec_path.write_text(flow.spec_path.read_text() + "\nNew requirement\n"),
                       lambda: (self.root / legacy.PROD_PATH).write_text("changed scoped source\n")):
            with self.subTest(change=change):
                change()
                with self.assertRaisesRegex(Blocked, "drifted"):
                    flow.prepare()
                with redirect_stdout(StringIO()):
                    self.assertFalse(flow.approve("baseline", confirm))
                self.assertEqual(confirmations, [], "old scope is never offered for approval")
                self.assertEqual(flow.data["stage"], "BACKLOG")
                self.assertNotIn("refinement", flow.data)
                self.assertEqual(flow.data["approvals"], {})
                # A fresh process sees the same reset state and can refine again.
                flow = self.flow(flow.task["id"])
                before = refines()
                flow.prepare()  # as the CLI does before approve
                with self.assertRaisesRegex(Blocked, "ready specification"):
                    flow.approve("baseline", confirm)
                with redirect_stdout(StringIO()):
                    flow.refine()
                    self.assertTrue(flow.approve("baseline", confirm))
                self.assertEqual(refines(), before + 1)
                self.assertEqual(flow.data["stage"], "REFINED")
                confirmations.clear()

        (self.root / "README.md").write_text("Unrelated documentation change\n")
        with self.assertRaisesRegex(Blocked, "drifted"):
            flow.prepare()
        scope = flow.data["refinement"]
        with redirect_stdout(StringIO()):
            self.assertTrue(flow.approve("baseline", confirm))
        self.assertEqual(confirmations, ["new source baseline"])
        self.assertEqual(flow.data["refinement"], scope)
        self.assertEqual(flow.data["stage"], "REFINED")
        self.assertTrue(flow.has_approval("baseline"))

    def cli(self, *argv):
        # The real CLI with fake agents and gates in place of live providers and Maven.
        self.providers.subscription = True
        build = lambda root, cfg, task, state, args: Workflow(root, cfg, task, state, self.providers, self.gates)
        with patch("verrun.main.flow_for", side_effect=build), redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            return app.main(list(argv), self.root)

    def interrupted_refinement(self, key):
        flow = self.flow(key)
        flow.prepare()
        flow.state.move("REFINING", "simulated agent start")
        flow.state.move("PAUSED", "simulated interruption")

    def test_interrupted_refinement_recovers_after_drift(self):
        key = self.register()
        self.interrupted_refinement(key)
        self.assertEqual(self.cli("approve", key), 1)
        self.assertEqual(self.flow(key).data["stage"], "PAUSED", "a refused approval does not block the task")

        (self.root / legacy.PROD_PATH).write_text("changed during the pause\n")
        self.assertEqual(self.cli("approve", key, "--baseline"), 1)
        data = self.flow(key).data
        self.assertEqual((data["stage"], data["approvals"]), ("BACKLOG", {}))
        self.assertNotIn("refinement", data)

        self.interrupted_refinement(key)
        (self.root / legacy.PROD_PATH).write_text("changed again\n")
        self.assertEqual(self.cli("refine", key), 0)
        self.assertEqual(self.flow(key).data["stage"], "REFINED")
        self.assertEqual(sum(stage == "refine" for stage, _, _ in self.providers.calls), 1)

    def test_claude_replaces_codex_only_with_session_independence(self):
        config = self.root / ".verrun/verrun.toml"
        local = config.parent / "verrun.local.toml"
        roles = "".join(f'[roles.{role}]\nprovider="claude"\nmodel="claude-opus-5-5"\n'
                        for role in ("refiner", "planner", "orchestrator", "developer"))
        local.write_text(roles)
        with self.assertRaisesRegex(Blocked, "cross-provider"):
            load_config(config)
        local.write_text(roles + "".join(f'[pipelines.{name}]\nindependence="session"\n'
                                         for name in self.cfg["pipelines"]))
        cfg = load_config(config)
        for role in ("refiner", "planner", "developer"):
            self.assertEqual((profile(cfg, role)["provider"], profile(cfg, role)["model"]),
                             ("claude", "claude-opus-5-5"))
        self.assertEqual(profile(cfg, "test_writer")["provider"], "gemini")
        self.assertEqual(profile(cfg, "code_reviewer")["model"], "claude-fable-5-2")

    def test_failed_scope_validation_reuses_safe_delivery(self):
        flow = self.approved_flow()
        self.providers.invalid_anchor = True
        # The refused proposal returns to the test writer, who sends the same again: the task stops there.
        # The second run replays the saved proposals: a resume buys no further model call.
        for _ in range(2):
            with self.assertRaisesRegex(Blocked, "one exact anchor"):
                flow.advance()
            self.assertEqual(sum(stage == "tests" for stage, _, _ in self.providers.calls), 2)
        self.assertFalse(flow.data["edits"])
        self.assertTrue(list((flow.state.directory / "deliverables").glob("*.json")))

    def test_credential_shaped_candidate_never_cached_or_applied(self):
        flow = self.approved_flow()
        before = len(list((flow.state.directory / "deliverables").glob("*.json")))
        self.providers.secret_fixture = True
        with self.assertRaisesRegex(Blocked, "Credential-shaped"):
            flow.advance()
        self.assertEqual(before, len(list((flow.state.directory / "deliverables").glob("*.json"))))
        files = list(flow.state.directory.glob("tests-*/stdout.log"))
        self.assertEqual(len(files), 1)
        self.assertIn("[redacted]", files[0].read_text())
        self.assertNotIn("fixture:invalid@", files[0].read_text())
        self.assertEqual(flow.data["edits"], {})

    def test_docs_green_only_and_risk_constraints(self):
        self.providers.detail.update(verification="green", test_files=[], red_suite=None,
                                     implementation_files=["README.md"])
        (self.root / "README.md").write_text("Old description\n")
        flow = self.approved_flow()
        flow.advance()
        self.assertEqual(self.gates.calls, ["green"])
        self.assertIn(("implement", "documentation", "gemini-4-hydrogen-medium"), self.providers.calls)
        with self.assertRaisesRegex(Blocked, "risk"):
            validate_refinement(self.root, self.cfg, {**flow.task, "kind": "security"},
                                {**self.providers.detail, "pipeline": "fast"}, flow.spec_path.read_text())

    def test_security_risk_gets_its_security_review_in_standard(self):
        # There is no security pipeline to choose any more: the review follows the risk the scope approval binds.
        self.providers.detail.update(risk="security", pipeline="standard")
        flow = self.approved_flow()
        self.assertEqual(flow.data["pipeline"], "standard")
        self.assertEqual([call["role"] for call in flow.planned_calls() if call["stage"] == "final-review"],
                         ["security_reviewer", "code_reviewer"])
        flow.advance()
        self.assertIn(("review", "security_reviewer", "claude-fable-5-2"), self.providers.calls)
        self.assertIn(("final-review", "security_reviewer", "claude-fable-5-2"), self.providers.calls)
        self.assertLess(self.providers.calls.index(("final-review", "security_reviewer", "claude-fable-5-2")),
                        self.providers.calls.index(("final-review", "code_reviewer", "claude-fable-5-2")))
        flow.approve("final", self.fixture.confirm)
        self.assertTrue(flow.data["approvals"]["final"]["binding"]["security_review"])

    def test_the_final_approval_of_security_work_needs_the_security_review(self):
        self.providers.detail.update(risk="deep", pipeline="standard")
        flow = self.approved_flow()
        flow.advance()
        self.assertEqual(flow.data["stage"], "FINAL_APPROVAL_REQUIRED")
        flow.data.pop("security_final_review")
        with self.assertRaises((Blocked, KeyError)):
            flow.approve("final", self.fixture.confirm)
        self.assertNotIn("final", flow.data["approvals"])

    def test_other_risk_gets_no_security_review_and_no_call_for_one(self):
        self.providers.detail.update(risk="normal", pipeline="standard")
        flow = self.approved_flow()
        flow.advance()
        self.assertFalse(flow.security_review())
        self.assertNotIn("security_reviewer", [role for _, role, _ in self.providers.calls])
        flow.approve("final", self.fixture.confirm)
        self.assertNotIn("security_review", flow.data["approvals"]["final"]["binding"])

    def test_quality_checkpoint_reused_for_identical_source_only(self):
        flow = self.approved_flow()
        flow.advance()
        flow.quality_run("green")
        self.assertEqual(self.gates.calls, ["red", "green"])
        flow.data["edits"][legacy.PROD_PATH] += "# additional change\n"
        flow.quality_run("green")
        self.assertEqual(self.gates.calls, ["red", "green", "green"])

    def test_local_overrides_do_not_modify_portable_defaults(self):
        config = self.root / ".verrun/verrun.toml"
        digest = sha(config.read_bytes())
        (config.parent / "verrun.local.toml").write_text(
            '[verrun]\nsubscription_confirmed=true\n[roles.test_writer]\nmodel="gemini-4-carbon-medium"\n'
            '[quality.jdk_homes]\n"11"="/opt/java-11"\n')
        self.assertEqual(load_config(config)["roles"]["test_writer"]["model"], "gemini-4-carbon-medium")
        self.assertEqual(load_config(config, include_local=False)["roles"]["test_writer"]["model"],
                         "gemini-4-hydrogen-medium")
        self.assertEqual(sha(config.read_bytes()), digest)
        (config.parent / "verrun.local.toml").write_text("[budget]\nallow_paid_apis=true\n")
        with self.assertRaises(Blocked):
            load_config(config)

    def test_scope_validation_and_batch_dependency_order(self):
        first = self.register()
        cfg = copy.deepcopy(self.cfg)
        second, _ = register(self.root, cfg, "Second task", "feature", "P0", [first])
        calls = []
        original = app.main
        def invoke(argv, root):
            if argv[0] == "run":
                key = argv[1]
                calls.append(key)
                if key == first:
                    fresh = load_config(root / ".verrun/verrun.toml")
                    load_tasks(root, fresh)
                    state = State(root / ".verrun/local" / first, fresh["tasks"][first])
                    state.data["stage"] = "COMPLETED"
                    state.save()
                return 0
            return original(argv, root)
        with patch("verrun.main.main", side_effect=invoke), redirect_stdout(StringIO()) as output:
            original(["run-all", "--dry-run"], self.root)
            self.assertIn(f"waiting for {first}", output.getvalue())
            self.assertEqual(calls, [])
            # The fake batch runner above only writes state and never starts a build.
            with patch.object(app, "unattended_execution_available", return_value=True):
                original(["run-all", "--subscription-only"], self.root)
        self.assertEqual(calls, [first, second])
        with self.assertRaisesRegex(Blocked, "out-of-scope"):
            apply_edit_contract(self.root, {}, [{"path": "../unrelated", "before": "", "after": "hi"}],
                                [legacy.PROD_PATH])
        # The refusal names the file, so the owner sees what the approved scope lacks.
        with self.assertRaises(Blocked) as refused:
            apply_edit_contract(self.root, {}, [{"path": "src/new-wording.txt\x1b[0m", "before": "", "after": "hi"}],
                                [legacy.PROD_PATH])
        self.assertEqual(str(refused.exception), "Invalid or out-of-scope edit hunk: src/new-wording.txt?[0m is "
                                                 "not a file approved for this stage")

    def test_backlog_ids_and_archived_completion(self):
        with redirect_stdout(StringIO()) as output:
            self.assertEqual(app.main(["show", "R1"], self.root), 0)
            self.assertEqual(app.main(["show", "R12"], self.root), 0)
        self.assertIn("R1", output.getvalue())
        self.assertIn("R12", output.getvalue())
        flow = self.approved_flow()
        flow.advance()
        flow.approve("final", self.fixture.confirm)
        before = flow.state.file.read_bytes()
        (self.root / legacy.PROD_PATH).write_text("new unrelated baseline\n")
        flow.prepare()
        self.assertEqual(flow.state.file.read_bytes(), before)

    def test_independent_sessions_require_explicit_mode(self):
        config = self.root / ".verrun/verrun.toml"
        local = config.parent / "verrun.local.toml"
        roles = ("architect", "tester", "test_writer", "documentation", "code_reviewer", "security_reviewer")
        overrides = "".join(f'[roles.{role}]\nprovider="codex"\nmodel="gpt-6.2-sol"\n' for role in roles)
        for name in ("standard", "fast"):
            overrides += f'[pipelines.{name}]\nindependence="session"\n'
        local.write_text(overrides)
        self.assertEqual(load_config(config)["pipelines"]["standard"]["independence"], "session")
        local.write_text(overrides.replace('independence="session"', 'independence="provider"', 1))
        with self.assertRaisesRegex(Blocked, "cross-provider"):
            load_config(config)

    def test_stream_progress_uses_real_events_from_fake_process(self):
        event = '{"type":"item.completed","item":{"type":"command_execution","command":"private arguments"}}'
        code = "import sys,time; assert sys.stdin.read()=='prompt'; print(" + repr(event) + ", flush=True); time.sleep(.4)"
        with redirect_stdout(StringIO()) as output:
            result = run_streaming([sys.executable, "-c", code], self.root, "fake", 5, 1, "prompt", {}, Event())
        self.assertEqual(result.code, 0)
        self.assertIn("command_execution: completed", output.getvalue())
        self.assertNotIn("private arguments", output.getvalue())

    def test_observability_parser_does_not_echo_tool_arguments(self):
        self.assertEqual(tool_activity(json.dumps({"event": "step_update", "step_update": {
            "tool_name": "read_file", "state": "DONE", "tool_info": {"secret": "not printed"}}})), "read_file: DONE")
        self.assertIsNone(tool_activity("liveness without structured tool events"))

    def test_declared_plan_files_avoids_prose_false_positive_and_blocks_conflicts(self):
        sentence = f"Remove the assertion helper from {legacy.PROD_PATH} and add a test to {legacy.TEST_PATH}."
        # Without declaration, prose check stops the false positive.
        self.plan_report(sentence)
        with redirect_stdout(StringIO()), self.assertRaisesRegex(Blocked, "existing test lines"):
            f_no_decl = self.flow(self.register("False positive without decl"))
            f_no_decl.refine()
            f_no_decl.approve("baseline", self.fixture.confirm)
            f_no_decl.advance()
        # With declaration, the same sentence proceeds to review.
        self.providers.calls.clear()
        self.plan_with_files(
            sentence,
            [{"path": legacy.PROD_PATH, "change": "modify"}, {"path": legacy.TEST_PATH, "change": "add_tests"}],
        )
        ok_flow = self.flow(self.register("False positive with decl"))
        with redirect_stdout(StringIO()):
            ok_flow.refine()
            ok_flow.approve("baseline", self.fixture.confirm)
            ok_flow.advance()
        self.assertEqual(ok_flow.data["stage"], "PLAN_APPROVAL_REQUIRED", "[F008 regression]")
        self.assertEqual([c[0] for c in self.providers.calls], ["refine", "plan", "review", "review"],
                         "[F008 regression] expected refine, plan, review, review")

        # Before first review: outside scope + existing test lines in one message, declaration order, 200-char cut.
        long_outside = "docs/" + "a" * 220 + ".md"
        self.providers.calls.clear()
        self.plan_with_files(
            "Plan text.",
            [
                {"path": "CHANGELOG.md", "change": "modify"},
                {"path": legacy.TEST_PATH, "change": "change_tests"},
                {"path": long_outside, "change": "create"},
            ],
        )
        key = self.register("Combined conflicts before first review")
        blocked_flow = self.flow(key)
        with redirect_stdout(StringIO()), self.assertRaises(Blocked) as stopped:
            blocked_flow.refine()
            blocked_flow.approve("baseline", self.fixture.confirm)
            blocked_flow.advance()
        msg = str(stopped.exception)
        self.assertIn("No review was started", msg, "[F008 regression]")
        self.assertIn("CHANGELOG.md", msg, "[F008 regression]")
        self.assertIn(legacy.TEST_PATH, msg, "[F008 regression]")
        self.assertIn("docs/" + "a" * 195, msg, "[F008 regression] expected 200-char cut")
        self.assertNotIn("a" * 201, msg, "[F008 regression] path exceeded 200 chars")
        self.assertLess(msg.index("CHANGELOG.md"), msg.index("docs/" + "a" * 195),
                         "[F008 regression] expected declaration order")
        self.assertIn("commit of your own", msg, "[F008 regression]")
        self.assertIn("only adds tests", msg, "[F008 regression]")
        self.assertIn(f"approve {key} --baseline", msg, "[F008 regression]")
        self.assertIn("cancel the task", msg, "[F008 regression]")
        self.assertEqual([c[0] for c in self.providers.calls], ["refine", "plan"], "[F008 regression]")
        self.assertEqual(blocked_flow.data["stage"], "PLAN_READY", "[F008 regression]")
        with redirect_stdout(StringIO()), self.assertRaises(Blocked) as again:
            self.flow(key).advance()
        self.assertIn("No review was started", str(again.exception), "[F008 regression]")
        self.assertEqual(len(self.providers.calls), 2, "[F008 regression] second advance made a call")

        # Empty declaration stops before first review.
        self.providers.calls.clear()
        self.plan_with_files("Empty plan.", [])
        empty_key = self.register("Empty plan_files")
        empty_flow = self.flow(empty_key)
        with redirect_stdout(StringIO()), self.assertRaises(Blocked) as empty_stop:
            empty_flow.refine()
            empty_flow.approve("baseline", self.fixture.confirm)
            empty_flow.advance()
        self.assertIn("No review was started", str(empty_stop.exception), "[F008 regression]")
        self.assertEqual([c[0] for c in self.providers.calls], ["refine", "plan"], "[F008 regression]")
        self.assertEqual(empty_flow.data["stage"], "PLAN_READY", "[F008 regression]")
        with redirect_stdout(StringIO()), self.assertRaises(Blocked):
            self.flow(empty_key).advance()
        self.assertEqual(len(self.providers.calls), 2, "[F008 regression]")

    def test_declared_plan_files_rereview_block_malformed_refusal_replacement_and_single_read(self):
        # Before re-review: clean first plan sent back; consolidated plan declares change_tests.
        self.providers.forced_verdicts["review"] = "CHANGES_REQUIRED"
        self.plan_with_files(
            "Initial plan.",
            [{"path": legacy.PROD_PATH, "change": "modify"}, {"path": legacy.TEST_PATH, "change": "add_tests"}],
            consolidate_text="Consolidated plan.",
            consolidate_files=[{"path": legacy.PROD_PATH, "change": "modify"},
                               {"path": legacy.TEST_PATH, "change": "change_tests"}],
        )
        key = self.register("Stop before rereview")
        flow = self.flow(key)
        with redirect_stdout(StringIO()), self.assertRaises(Blocked) as stopped:
            flow.refine()
            flow.approve("baseline", self.fixture.confirm)
            flow.advance()
        msg = str(stopped.exception)
        self.assertIn("existing test lines", msg, "[F008 regression]")
        self.assertIn(legacy.TEST_PATH, msg, "[F008 regression]")
        self.assertNotIn(legacy.PROD_PATH, msg, "[F008 regression]")
        self.assertEqual([c[0] for c in self.providers.calls],
                         ["refine", "plan", "review", "review", "consolidate"], "[F008 regression]")
        with redirect_stdout(StringIO()), self.assertRaises(Blocked):
            self.flow(key).advance()
        self.assertEqual(len(self.providers.calls), 5, "[F008 regression]")

        # Malformed declaration through flow (duplicate path, 33 entries) refuses and caches/stores nothing.
        for bad_files in (
            [{"path": legacy.PROD_PATH, "change": "modify"}, {"path": legacy.PROD_PATH, "change": "modify"}],
            [{"path": f"src/f{i}.py", "change": "modify"} for i in range(33)],
        ):
            self.plan_with_files("Bad plan.", bad_files)
            bad_flow = self.flow(self.register(f"Bad {len(bad_files)}"))
            with redirect_stdout(StringIO()):
                bad_flow.refine()
                bad_flow.approve("baseline", self.fixture.confirm)
                before_cache = len(list((bad_flow.state.directory / "deliverables").glob("*.json")))
                with self.assertRaises(Blocked, msg="[F008 regression] malformed plan_files must be refused"):
                    bad_flow.advance()
            self.assertNotIn("plan", bad_flow.data, "[F008 regression]")
            self.assertNotIn("plan_files", bad_flow.data, "[F008 regression]")
            self.assertEqual(len(list((bad_flow.state.directory / "deliverables").glob("*.json"))),
                             before_cache, "[F008 regression] nothing cached on refusal")

        # Replacement and stale-hash fallback.
        self.providers.forced_verdicts["review"] = "CHANGES_REQUIRED"
        self.plan_with_files(
            "First plan.",
            [{"path": legacy.PROD_PATH, "change": "modify"}],
            consolidate_text="2. Create shop-dsl/src/main/resources/extra.txt for wording.\n",
            consolidate_files=None,
        )
        rep_flow = self.flow(self.register("Consolidate drops declaration"))
        with redirect_stdout(StringIO()), self.assertRaisesRegex(Blocked, "The plan creates"):
            rep_flow.refine()
            rep_flow.approve("baseline", self.fixture.confirm)
            rep_flow.advance()
        self.assertIsNone(rep_flow.declared_files(), "[F008 regression] consolidate without decl clears it")

        # Stale hash in stored plan_files falls back to prose checks and single read_artifact.
        self.plan_with_files("Clean plan.", [{"path": legacy.PROD_PATH, "change": "modify"}])
        stale_flow = self.flow(self.register("Stale hash and single read"))
        with redirect_stdout(StringIO()):
            stale_flow.refine()
            stale_flow.approve("baseline", self.fixture.confirm)
            stale_flow.advance()
        orig_read = stale_flow.read_artifact
        reads = []
        def counted_read(ref):
            reads.append(ref)
            return orig_read(ref)
        with patch.object(stale_flow, "read_artifact", side_effect=counted_read):
            stale_flow.require_plan_in_scope()
        self.assertEqual(len(reads), 1, "[F008 regression] expected single read with declaration")
        self.assertIsNotNone(stale_flow.declared_files(), "[F008 regression] the first read had a declaration")
        stale_flow.data["plan_files"]["plan_sha256"] = "0" * 64
        self.assertIsNone(stale_flow.declared_files(), "[F008 regression] mismatched hash ignored")
        reads.clear()
        with patch.object(stale_flow, "read_artifact", side_effect=counted_read):
            stale_flow.require_plan_in_scope()
        self.assertEqual(len(reads), 1, "[F008 regression] expected single read without declaration")
        stale_flow.data["plan"]["sha256"] = "0" * 64
        with self.assertRaisesRegex(Blocked, "Stale local artifact",
                                    msg="[F008 regression] a stale plan file must stop the plan check"):
            stale_flow.require_plan_in_scope()

    def test_plan_files_planner_and_reviewer_prompt_wording(self):
        # Baseline without declaration.
        self.plan_report(f"1. {legacy.PROD_PATH}: fix.\n2. {legacy.TEST_PATH}: add test.\n")
        self.providers.forced_verdicts["review"] = "CHANGES_REQUIRED"
        base_flow = self.flow(self.register("Baseline prompts"))
        with redirect_stdout(StringIO()):
            base_flow.refine()
            base_flow.approve("baseline", self.fixture.confirm)
            base_flow.advance()
        base_prompts = [(c[0], c[1], p) for c, p in zip(self.providers.calls, self.providers.inputs)]
        base_reviews = {(s, r): p for s, r, p in base_prompts if s in {"review", "rereview"}}

        # With declaration and security risk (includes security_reviewer).
        self.providers.calls.clear()
        self.providers.inputs.clear()
        self.providers.detail["risk"] = "security"
        self.providers.forced_verdicts["review"] = "CHANGES_REQUIRED"
        decl = [{"path": legacy.PROD_PATH, "change": "modify"}, {"path": legacy.TEST_PATH, "change": "add_tests"}]
        self.plan_with_files(f"1. {legacy.PROD_PATH}: fix.\n2. {legacy.TEST_PATH}: add test.\n", decl,
                             consolidate_files=decl)
        sec_flow = self.flow(self.register("Declared prompts"))
        with redirect_stdout(StringIO()):
            sec_flow.refine()
            sec_flow.approve("baseline", self.fixture.confirm)
            sec_flow.advance()
            sec_flow.approve("plan", self.fixture.confirm)
            sec_flow.advance()
        sec_prompts = [(c[0], c[1], p) for c, p in zip(self.providers.calls, self.providers.inputs)]
        for stage in ("plan", "consolidate"):
            prompt = next(p for s, _, p in sec_prompts if s == stage)
            for token in ("create", "modify", "add_tests", "change_tests"):
                self.assertIn(token, prompt, f"[F008 regression] {stage} prompt missing {token}")
            self.assertNotIn("{test_scope}", prompt, "[F008 regression]")
            self.assertNotIn("{implementation_scope}", prompt, "[F008 regression]")
        for stage in ("review", "rereview"):
            roles_seen = [r for s, r, _ in sec_prompts if s == stage]
            self.assertIn("security_reviewer", roles_seen, "[F008 regression]")
            for _, role, prompt in [x for x in sec_prompts if x[0] == stage]:
                self.assertIn(f"{legacy.PROD_PATH}: modify", prompt, f"[F008 regression] {stage} {role}")
                self.assertIn(f"{legacy.TEST_PATH}: add_tests", prompt, f"[F008 regression] {stage} {role}")
                self.assertIn("CHANGES_REQUIRED", prompt, f"[F008 regression] {stage} {role}")
        for _, role, prompt in [x for x in sec_prompts if x[0] == "final-review"]:
            self.assertNotIn(f"{legacy.PROD_PATH}: modify", prompt, "[F008 regression] final-review unchanged")

        # Without declaration under normal risk: review/rereview prompts match baseline byte for byte.
        self.providers.calls.clear()
        self.providers.inputs.clear()
        self.providers.detail["risk"] = "normal"
        self.providers.forced_verdicts["review"] = "CHANGES_REQUIRED"
        self.plan_with_files(f"1. {legacy.PROD_PATH}: fix.\n2. {legacy.TEST_PATH}: add test.\n")
        no_decl_flow = self.flow(self.register("No decl prompts"))
        with redirect_stdout(StringIO()):
            no_decl_flow.refine()
            no_decl_flow.approve("baseline", self.fixture.confirm)
            no_decl_flow.advance()
        no_decl_reviews = {(c[0], c[1]): p for c, p in zip(self.providers.calls, self.providers.inputs)
                           if c[0] in {"review", "rereview"}}
        norm = lambda text, tid: re.sub(
            r'"source_fingerprint": "[0-9a-f]+"', '"source_fingerprint": "<fp>"',
            text.replace(tid, base_flow.task["id"]),
        )
        for key_sr, expected_prompt in base_reviews.items():
            self.assertEqual(
                norm(no_decl_reviews[key_sr], no_decl_flow.task["id"]),
                norm(expected_prompt, base_flow.task["id"]),
                f"[F008 regression] {key_sr} prompt changed without declaration",
            )
