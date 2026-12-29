"""One engine, another language: a Python project goes from a sentence to a local commit.

The repository is the fixture in fixtures/python-project: two functions, their unittest tests, and a verrun.toml
that names only the project's checks, workspace and classification. Providers, roles, pipelines and every
governance document are the engine's defaults. It holds no Verrun prompt file and no Verrun code. The models are
fake; every build and test process is real: Git, python3 and the engine's unittest runner. No model is called.
"""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from threading import Event
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS / "src"))

from verrun import main as app
from verrun.build_execution import BuildPermit, setup_digest
from verrun.core import Blocked, State, load_config
from verrun.intake import HEADINGS
from verrun.providers import AgentResult, ProcessResult
from verrun.quality import Quality
from verrun.workflow import Workflow

FIXTURE = Path(__file__).resolve().parent / "fixtures/python-project"
TEST, PRODUCTION = "tests/test_calc.py", "src/calc.py"
MARKER = "[F001 regression]"
LAST_TEST = "    def test_double(self):\n        self.assertEqual(double(3), 6)\n"
REGRESSION = f'\n    def test_adds(self):\n        self.assertEqual(add(2, 2), 4, "{MARKER} sum")\n'
BUG, FIX = "    return a - b\n", "    return a + b\n"


class Models:
    """Fake agents that answer as a refiner, a test writer, a developer and a reviewer of this project would."""

    def __init__(self):
        self.cancel = Event()
        self.subscription = True
        self.claude = True
        self.stages = []
        self.prompts = {}
        self.added_test = REGRESSION  # what the test writer adds to the test file
        self.new_test_file = None     # or (path, text) of a test file it creates
        self.fix = FIX

    def invoke(self, role, model, prompt, cwd, schema):
        binding = dict(zip(("task_id", "stage"), re.match(r"Task (\S+) · (\S+) · ", prompt).groups()))
        stage = binding["stage"]
        self.stages.append(stage)
        self.prompts[stage] = prompt
        result = {**binding, "verdict": "APPROVED" if stage == "final-review" else "DELIVERED",
                  "report": "## Evidence\nSynthetic report.\n", "changes": []}
        if stage == "refine":
            result["report"] = f"# {binding['task_id']} · add subtracts\n\n" + "\n".join(
                f"## {heading}\n\nRelevant evidence or explicit scope.\n" for heading in HEADINGS)
            result["refinement"] = {
                "outcome": "ready", "risk": "low", "pipeline": "fast", "verification": "red",
                "title": "Fix add so that it adds", "paths": [PRODUCTION, TEST],
                "test_files": [self.new_test_file[0] if self.new_test_file else TEST],
                "implementation_files": [PRODUCTION], "findings": ["src/calc.py:2 subtracts"],
                "red_suite": Path(self.new_test_file[0]).stem if self.new_test_file else "test_calc"}
        elif stage == "tests":
            if self.new_test_file:
                result["changes"] = [{"path": self.new_test_file[0], "before": "", "after": self.new_test_file[1]}]
            else:
                result["changes"] = [{"path": TEST, "before": LAST_TEST, "after": LAST_TEST + self.added_test}]
        elif stage in {"implement", "correct"}:
            result["changes"] = [{"path": PRODUCTION, "before": BUG, "after": self.fix}]
        required = json.loads(schema.read_text())["required"]
        if "previous_findings" in required:
            result["previous_findings"] = []
        if "test_changes_required" in required:
            result["test_changes_required"] = False
        return AgentResult(ProcessResult(["fake"], 0, 0.01, "", ""), result, model["model"], {}, "fake-session")


@unittest.skipUnless(shutil.which("python3") and shutil.which("git"), "needs python3 and git on PATH")
class PythonProject(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve() / "calc"
        shutil.copytree(FIXTURE, self.root, ignore=shutil.ignore_patterns("build", "__pycache__", "local"))
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Owner")
        self.git("config", "user.email", "owner@example.invalid")
        self.git("add", "-A")
        self.git("commit", "-qm", "calc as the owner wrote it")
        self.models = Models()
        self.records = []  # every check the real Quality ran, in order

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, stderr=subprocess.STDOUT).decode().strip()

    def cli(self, *argv, answer=True, model_answer=True, tty=False, reply="y\n"):
        def build(root, cfg, task, state, args):
            quality = Quality(cfg, root / cfg["verrun"]["local_directory"] / "cache/checks",
                              root=root, task_id=task["id"])
            for name in ("red", "green"):
                setattr(quality, name, self.recording(getattr(quality, name)))
            return Workflow(root, cfg, task, state, self.models, quality)

        out = StringIO()
        with patch("verrun.main.flow_for", side_effect=build), patch("verrun.main.terminal_confirm", return_value=answer), \
                patch("verrun.main.model_confirm", return_value=model_answer), patch("verrun.main.terminal_answer", return_value=reply), \
                patch("verrun.main.at_terminal", return_value=tty), redirect_stdout(out), redirect_stderr(out):
            code = app.main(list(argv), self.root)
        return code, out.getvalue()

    def recording(self, run):
        def recorded(*arguments):
            found = run(*arguments)
            self.records += found
            return found
        return recorded

    def ok(self, *argv):
        code, output = self.cli(*argv)
        self.assertEqual(code, 0, output)
        return output

    def state(self):
        return json.loads((self.root / ".verrun/local/F001/state.json").read_text())

    def gates(self):
        return [(record["gate"], record["passed"]) for record in self.records]


class AutoBuildConsentTest(PythonProject):
    """Use the CLI's real flow factory and checks. Only provider calls and the owner's terminal are simulated."""

    def automatic(self, *args, answer="y\n", terminal=True):
        output = StringIO()
        self.questions = []

        def reply(question):
            self.questions.append((question, list(self.models.stages)))
            return answer

        def present():
            return terminal() if callable(terminal) else terminal

        with patch.object(app.Providers, "ready", return_value=None), \
                patch.object(app.Providers, "invoke", side_effect=self.models.invoke), \
                patch.object(app, "terminal_answer", side_effect=reply), \
                patch.object(app, "at_terminal", side_effect=present), \
                patch.object(app, "both_streams_terminal", side_effect=present), \
                redirect_stdout(output), redirect_stderr(output):
            code = app.main([*args, "--auto", "--subscription-only", "--authorize-claude"], self.root)
        return code, output.getvalue()

    def test_unready_run_never_requests_build_access(self):
        self.ok("new", "bug", "Add should not subtract")
        code, output = self.automatic("run", "F001")
        self.assertEqual(code, app.STOPPED, output)
        self.assertIn("it is not refined yet", output)
        self.assertEqual((self.questions, self.models.stages), ([], []))

    def test_clarification_precedes_build_permission_even_unattended(self):
        self.ok("new", "bug", "Add should not subtract")
        invoke = self.models.invoke

        def unclear(*args):
            result = invoke(*args)
            result.data["refinement"]["outcome"] = "needs_clarification"
            return result

        self.models.invoke = unclear
        self.ok("refine", "F001")
        before = self.state()
        for terminal in (True, False):
            code, output = self.automatic("resume", "F001", terminal=terminal)
            self.assertEqual(code, app.STOPPED, output)
            self.assertIn("the refinement says needs_clarification", output)
            self.assertEqual((self.questions, self.models.stages), ([], ["refine"]))
            self.assertEqual(self.state()["approvals"], before["approvals"])
            self.assertEqual(self.state()["stage"], "REFINED")

    def test_diff_uses_canonical_paths_when_the_temp_folder_is_a_symlink(self):
        # /tmp on macOS is an alias. Both diff operands must match their sandbox grants.
        link = self.root.parent / "scratch"
        link.symlink_to(self.root.parent, target_is_directory=True)
        allocate, green = tempfile.TemporaryDirectory, Quality.green
        checked = []

        def aliased(*args, **kwargs):
            if kwargs.get("prefix") == "green-workspace-":
                kwargs["dir"] = link
            return allocate(*args, **kwargs)

        def inspect(quality, task, workspace, evidence, before, *args):
            if args[0]:  # Only the candidate has changed files for git diff.
                checked.append((workspace, before))
            return green(quality, task, workspace, evidence, before, *args)

        with patch.object(tempfile, "TemporaryDirectory", side_effect=aliased), patch.object(Quality, "green", inspect):
            code, output = self.automatic("new", "bug", "add subtracts instead of adding")
        self.assertEqual(code, 0, output)
        self.assertTrue(checked)
        for workspace, before in checked:
            for path in (workspace, before):
                self.assertEqual(path, path.resolve())

    def test_one_yes_precedes_source_check_and_models_and_reaches_local_commit(self):
        def preflight(*args, **kwargs):
            self.assertEqual(len(self.questions), 1)
            self.assertEqual(self.models.stages, [])
            self.assertEqual(kwargs["task_id"], "F001")
            self.assertTrue(kwargs["quality"].require_permit)
            self.assertIsInstance(kwargs["quality"].permit, BuildPermit)
            self.assertEqual((kwargs["quality"].root, kwargs["quality"].task_id), (self.root, "F001"))
            return run(*args, **kwargs)

        run = app.check.run
        with patch.object(app.check, "run", side_effect=preflight) as check:
            code, output = self.automatic("new", "bug", "add subtracts instead of adding", "--max-calls", "4")
        self.assertEqual(code, 0, output)
        check.assert_called_once()
        (question, stages), = self.questions
        self.assertIn("UNITTEST", question)
        self.assertIn("generated code", question)
        self.assertIn("model calls", question)
        self.assertIn("limit 4", question)
        self.assertEqual(stages, [])
        self.assertEqual(self.models.stages, ["refine", "tests", "implement", "final-review"])
        state = self.state()
        self.assertEqual(state["stage"], "COMPLETED")
        self.assertTrue(state["gates"][-1]["negative_red"]["accepted"])
        self.assertEqual(set(state["approvals"]), {"baseline", "final"})
        self.assertTrue(all(item["actor"].startswith("automatic") for item in state["approvals"].values()))
        self.assertIn(FIX, self.git("show", f"verrun/F001:{PRODUCTION}") + "\n")

    def test_preserve_moves_a_large_block_through_the_real_gates(self):
        source = self.root / PRODUCTION
        dest = "src/helpers.py"
        block = "def double(a):\n" + "    # Keep this exact line.\n" * 700 + "    return a * 2\n"
        self.assertGreater(len(block), 16000)
        source.write_text(source.read_text().split("def double")[0] + block)
        self.git("add", PRODUCTION)
        self.git("commit", "-qm", "add the original block")
        original = self.models.invoke

        def invoke(role, model, prompt, cwd, schema):
            answer = original(role, model, prompt, cwd, schema)
            stage = answer.data["stage"]
            if stage == "refine":
                answer.data["refinement"].update(verification="preserve", test_files=[], red_suite=None,
                                                 implementation_files=[PRODUCTION, dest])
            elif stage == "implement":
                self.assertIn("<<MOVED_BLOCK>>", prompt)
                answer.data["changes"] = [{"op": "move_block", "source_path": PRODUCTION,
                                           "start": "def double(a):", "end": "    return a * 2\n",
                                           "source_after": "from helpers import double\n", "path": dest,
                                           "before": "", "after": "<<MOVED_BLOCK>>"}]
            return answer

        self.models.invoke = invoke
        code, output = self.automatic("new", "refactor", "Move double to helpers without changing it", "--no-check")
        self.assertEqual(code, 0, output)
        self.assertEqual(self.models.stages, ["refine", "implement", "final-review"])
        self.assertIn("preserve the baseline test inventory", output)
        self.assertEqual(self.git("show", f"verrun/F001:{dest}") + "\n", block)
        self.assertIn("from helpers import double", self.git("show", f"verrun/F001:{PRODUCTION}"))
        self.assertIn(block, source.read_text())
        self.assertTrue(any(gate.get("baseline_inventory") for gate in self.state()["gates"]))

    def reward_rule(self, *, late):
        """Two existing assertions in the same suite change. Only one supplies the RED proof."""
        old = """import unittest
from calc import points


class Rewards(unittest.TestCase):
    def test_rate(self):
        self.assertEqual(points(1), 2)

    def test_total(self):
        self.assertEqual(points(20), 40)

    def test_zero(self):
        self.assertEqual(points(0), 0)
"""
        source = "def points(amount):\n    return amount * 2\n"
        (self.root / PRODUCTION).write_text(source)
        (self.root / TEST).write_text(old)
        self.git("add", PRODUCTION, TEST)
        self.git("commit", "-qm", "Two reward points per euro")
        updates = [
            dict(path=TEST, phase="before_red", reason="The rate rises to three points per euro",
                 before="        self.assertEqual(points(1), 2)",
                 after=f'        self.assertEqual(points(1), 3, "{MARKER} new rate")'),
            dict(path=TEST, phase="before_green", reason="Apply the revised rate to an order",
                 before="        self.assertEqual(points(20), 40)", after="        self.assertEqual(points(20), 60)"),
        ]
        original = self.models.invoke

        def invoke(role, model, prompt, cwd, schema):
            answer = original(role, model, prompt, cwd, schema)
            data, stage = answer.data, answer.data["stage"]
            if stage == "refine":
                data["report"] = "# F001 · Rewards\n" + "".join(
                    f"\n## {heading}\n\nAward three points per euro, including zero for an empty order.\n"
                    for heading in HEADINGS)
                data["refinement"].update(title="Award three reward points per euro", findings=[],
                                          pipeline="standard" if late else "fast", test_updates=[] if late else updates)
            elif stage == "plan":
                data["plan_files"] = [{"path": PRODUCTION, "change": "modify"},
                                      {"path": TEST, "change": "add_tests" if late else "change_tests"}]
            elif stage == "review":
                data.update(verdict="APPROVED", findings=[])
            elif stage == "tests":
                data["changes"] = []
                if late and self.models.stages.count("tests") == 1:
                    data.update(verdict="SCOPE_REQUIRED", test_updates=updates, scope_request=[
                        dict(operation="update_existing_test", path=TEST, reason="The old assertions fix the old rate")])
            elif stage == "implement":
                data["changes"] = [dict(path=PRODUCTION, before=source, after=source.replace("* 2", "* 3"))]
            return answer

        self.models.invoke = invoke
        code, output = self.automatic("new", "refactor", "Refactor rewards and raise the rate to three points per euro")
        self.assertEqual(code, 0, output)
        (_, initial), (question, stages) = self.questions
        self.assertEqual(initial, [])
        self.assertEqual(stages[-1], "tests" if late else "refine")
        expected = old
        for item in updates:
            for part in (item["reason"], "-" + item["before"], "+" + item["after"]):
                self.assertIn(part, question)
            expected = expected.replace(item["before"], item["after"])
        self.assertIn("before_red" if late else "Made before RED", question)
        self.assertIn("before_green" if late else "Made before GREEN", question)
        state = self.state()
        self.assertEqual((state["stage"], state["pipeline"], state["corrections"]), ("COMPLETED", "standard", 0))
        self.assertEqual(state["approvals"]["baseline"]["actor"], "terminal owner")
        for kind in ("baseline", "plan", "final"):
            self.assertEqual(state["approvals"][kind]["binding"]["scope"]["test_updates"], updates)
        red, green = state["gates"][0], state["gates"][-1]
        self.assertEqual((red["tests"], red["failures"], green["tests"], green["accepted_red"]), (3, 1, 3, 1))
        self.assertEqual(green["negative_red"]["records"][0]["red_tests"], red["red_tests"])
        self.assertEqual(self.git("show", f"verrun/F001:{TEST}") + "\n", expected)
        self.assertEqual(self.git("show", f"verrun/F001:{PRODUCTION}") + "\n", source.replace("* 2", "* 3"))
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_refactor_rule_change_approves_exact_test_diff_once_and_commits(self):
        self.reward_rule(late=False)

    def test_refactor_rule_change_approved_at_test_stage_continues_directly_to_commit(self):
        self.reward_rule(late=True)

    def test_extension_after_red_verifies_again_under_the_new_scope_without_another_build_question(self):
        original = self.models.invoke
        def invoke(role, model, prompt, cwd, schema):
            answer = original(role, model, prompt, cwd, schema)
            if answer.data["stage"] == "implement" and self.models.stages.count("implement") == 1:
                answer.data.update(verdict="SCOPE_REQUIRED", changes=[], scope_request=[
                    {"path": "src/helper.py", "operation": "create_file", "reason": "Share arithmetic"}])
            return answer

        self.models.invoke = invoke
        code, output = self.automatic("new", "bug", "add subtracts instead of adding", "--no-check")
        self.assertEqual(code, 0, output)
        self.assertEqual(len(self.questions), 2)
        self.assertIn("src/helper.py", self.questions[1][0])
        self.assertEqual(self.models.stages, ["refine", "tests", "implement", "implement", "final-review"])
        self.assertIn("RED before the fix", self.models.prompts["final-review"])
        self.assertTrue(self.state()["gates"][-1]["negative_red"]["accepted"])

    def test_default_budget_and_one_permit_cover_refinement_run_and_secondary_checks(self):
        grants, processes = [], []
        allow, process = app.Auto.allow_builds, Quality.process

        def grant(auto, flow):
            accepted = allow(auto, flow)
            grants.append((auto.permit, flow.quality))
            return accepted

        def checked(quality, *args, **kwargs):
            processes.append(quality)
            return process(quality, *args, **kwargs)

        with patch.object(app.Auto, "allow_builds", grant), patch.object(Quality, "process", checked):
            code, output = self.automatic("new", "bug", "add subtracts instead of adding", "--no-check")
        self.assertEqual(code, 0, output)
        (question, stages), = self.questions
        self.assertEqual(stages, [])
        for phrase in ("model calls", "planned 9", "worst case 57", "within correction limits", "limit 57"):
            self.assertIn(phrase, question)
        self.assertEqual(len(grants), 2)  # the two chained commands share the owner's answer
        permit = grants[0][0]
        self.assertIsInstance(permit, BuildPermit)
        self.assertIs(grants[1][0], permit)
        self.assertTrue(permit.validate(root=self.root, task_id="F001", setup=setup_digest(grants[0][1].cfg),
                                        operation="check", mode="local"))
        self.assertGreaterEqual(len(set(processes)), 3, "candidate, cold baseline and negative RED control")
        for quality in [*processes, *(quality for _, quality in grants)]:
            self.assertTrue(quality.require_permit)
            self.assertIs(quality.permit, permit)
            self.assertEqual((quality.root, quality.task_id), (self.root, "F001"))
        self.assertNotIn(permit.run_id, json.dumps(self.state()), "permission is never saved")

    def test_consent_cannot_follow_another_task_repository_or_changed_build_setup(self):
        def flow(key="F001", root=self.root):
            cfg = load_config(self.root / ".verrun/verrun.toml")
            task = {"id": key, "directory": f".verrun/local/tasks/{key}"}
            state = State(root / ".verrun/local" / key, task)
            return Workflow(root, cfg, task, state, None, Quality(cfg, root=root, task_id=task["id"]))

        auto = app.Auto("run F001 --auto", person=True)
        original = flow()
        with patch.object(app, "at_terminal", return_value=True), \
                patch.object(app, "terminal_answer", return_value="y") as answer, redirect_stdout(StringIO()):
            self.assertTrue(auto.allow_builds(original))
            repeated = flow()
            self.assertTrue(auto.allow_builds(repeated))
            self.assertIs(repeated.quality.permit, original.quality.permit)
            repeated.quality.allowed("UNITTEST")
            changed = flow()
            changed.cfg["quality"]["checks"][0]["argv"].append("different")
            widened = flow()
            widened.cfg["workspace"]["files"].append("different")
            for other in (flow("F002"), flow(root=self.root.parent), changed, widened):
                self.assertFalse(auto.allow_builds(other))
                self.assertIsNone(other.quality.permit)
                with self.assertRaises(Blocked):
                    other.quality.allowed("UNITTEST")
            answer.assert_called_once()
            self.assertIs(original.quality.permit, auto.permit)

    def test_decline_empty_answer_and_unattended_resume_stop_before_any_checks_or_models(self):
        with patch.object(app.check, "run") as preflight, patch.object(Quality, "process") as process:
            code, output = self.automatic("new", "bug", "add subtracts instead of adding", "--check",
                                          "--max-calls", "4", answer="n\n")
            self.assertEqual(code, app.STOPPED, output)
            self.assertIn("resume F001 --auto --max-calls 4", output)
            for answer in ("\n", "", "maybe"):
                code, output = self.automatic("resume", "F001", answer=answer)
                self.assertEqual(code, app.STOPPED, output)
                self.assertEqual(len(self.questions), 1)
            for flags, terminal in [((), False), (("--non-interactive",), True)]:
                code, output = self.automatic("resume", "F001", *flags, terminal=terminal)
                self.assertEqual(code, app.STOPPED, output)
                self.assertIn("OS isolation", output)
                self.assertEqual(self.questions, [])
            preflight.assert_not_called()
            process.assert_not_called()
        self.assertEqual(self.models.stages, [])
        self.assertEqual(self.state()["stage"], "BACKLOG")
        self.assertEqual(self.state()["approvals"], {})

    def test_no_check_still_asks_and_a_new_command_needs_a_new_yes(self):
        with patch.object(app.check, "run") as preflight:
            code, output = self.automatic("new", "bug", "add subtracts instead of adding",
                                          "--no-check", "--max-calls", "1")
            self.assertEqual(code, app.STOPPED, output)
            self.assertEqual(len(self.questions), 1)
            self.assertEqual(self.models.stages, ["refine"])
            preflight.assert_not_called()
        code, output = self.automatic("run", "F001", answer="n\n")
        self.assertEqual(code, app.STOPPED, output)
        self.assertEqual(len(self.questions), 1)
        self.assertEqual(self.models.stages, ["refine"])
        self.assertEqual(self.state()["approvals"], {})
        code, output = self.automatic("resume", "F001", "--max-calls", "4")
        self.assertEqual(code, 0, output)
        self.assertEqual(len(self.questions), 1)
        self.assertEqual(self.state()["stage"], "COMPLETED")

    def test_losing_the_terminal_after_writing_tests_stops_before_red(self):
        with patch.object(Quality, "process") as process:
            code, output = self.automatic("new", "bug", "add subtracts instead of adding", "--no-check",
                                          terminal=lambda: "tests" not in self.models.stages)
        self.assertEqual(code, app.STOPPED, output)
        self.assertEqual(len(self.questions), 1)
        self.assertEqual(self.models.stages, ["refine", "tests"])
        self.assertIn("OS isolation", output)
        process.assert_not_called()
        code, output = self.automatic("resume", "F001", "--max-calls", "4")
        self.assertEqual(code, 0, output)
        self.assertEqual(len(self.questions), 1)
        self.assertEqual(self.models.stages, ["refine", "tests", "implement", "final-review"])

    def test_interactive_setting_off_stops_before_preflight_even_with_a_terminal(self):
        (self.root / ".verrun/verrun.local.toml").write_text("[verrun]\ninteractive = false\n")
        with patch.object(app.check, "run") as preflight:
            code, output = self.automatic("new", "bug", "add subtracts instead of adding", "--check")
        self.assertEqual(code, app.STOPPED, output)
        self.assertIn("OS isolation", output)
        self.assertEqual(self.questions, [])
        self.assertEqual(self.models.stages, [])
        self.assertFalse((self.root / ".verrun/local/tasks").exists(), "no task was registered")
        preflight.assert_not_called()


class WholeFlowTest(PythonProject):
    def test_a_sentence_becomes_a_tested_local_commit_with_real_red_and_green(self):
        self.assertFalse((self.root / ".verrun/prompts").exists(), "the project holds no Verrun prompt")
        self.assertEqual(list(self.root.rglob("verrun")), [], "and no Verrun code")
        before = self.git("rev-parse", "HEAD")
        self.ok("new", "bug", "add subtracts instead of adding")
        self.ok("refine", "F001")
        self.assertEqual(self.state()["stage"], "REFINED")
        output = self.ok("run", "F001")
        self.assertEqual(self.state()["stage"], "COMPLETED", output)
        self.assertEqual(self.models.stages, ["refine", "tests", "implement", "final-review"], "four model calls")

        # RED: the real runner, on the candidate with the new test and without the fix.
        red, diff, green = self.records[0], self.records[1:-1], self.records[-1]
        negative = green["negative_red"]
        self.assertEqual((negative["accepted"], negative["evidence"]), (1, "negative-red"))
        control, = negative["records"]
        self.assertEqual((control["gate"], control["passed"], control["exit_code"]), ("TEST-RED", True, 1))
        self.assertEqual(control["red_tests"], red["red_tests"])
        self.assertEqual(green["baseline_inventory"], {"evidence": "baseline-inventory", "reduced": []})
        self.assertEqual((red["gate"], red["passed"], red["exit_code"]), ("TEST-RED", True, 1))
        self.assertEqual((red["tests"], red["failures"], red["errors"], red["skipped"]), (3, 1, 0, 0))
        self.assertEqual([(d["suite"], d["test"], d["type"]) for d in red["failure_details"]],
                         [("test_calc", "CalcTest.test_adds", "AssertionError")])
        self.assertIn(MARKER, red["failure_details"][0]["message"])
        self.assertEqual(Path(red["command"][2]).name, "{engine_unittest_junit}", "recorded as the project wrote it")
        self.assertEqual(red["command"][-1], TEST, "RED ran the approved test file and nothing else")
        # GREEN: whitespace, then every test, with the fix.
        self.assertTrue(diff and all(record["gate"].startswith("DIFF-") and record["passed"] for record in diff))
        self.assertEqual((green["gate"], green["passed"], green["exit_code"]), ("UNITTEST", True, 0))
        self.assertEqual((green["tests"], green["failures"], green["errors"], green["skipped"]), (3, 0, 0, 0))
        self.assertEqual((green["jdk"], green["maven"]), (None, None), "no Java and no Maven anywhere")

        # What the models were told came from this project's settings, in the engine's wording.
        self.assertIn("test_files are .py files under tests", self.models.prompts["refine"])
        self.assertIn("(the name of the test file without .py)", self.models.prompts["refine"])
        self.assertIn(f'e.g. self.assertEqual(0, count, "{MARKER} reason")', self.models.prompts["tests"])
        for prompt in self.models.prompts.values():
            for word in ("Maven", "Kotlin", "kotlin", "Surefire", "JUnit", "src/main"):
                self.assertNotIn(word, prompt)

        # The owner's checkout is untouched until the local commit, which is a branch of its own.
        self.assertEqual((self.git("rev-parse", "HEAD"), self.git("status", "--porcelain")), (before, ""))
        self.assertIn("Committed ", self.ok("commit", "F001"))
        self.assertEqual(self.git("rev-parse", "verrun/F001^"), before)
        self.assertEqual(sorted(self.git("diff", "--name-only", before, "verrun/F001").splitlines()), [PRODUCTION, TEST])
        self.assertIn("return a + b", self.git("show", f"verrun/F001:{PRODUCTION}"))
        self.assertIn(MARKER, self.git("show", f"verrun/F001:{TEST}"))
        self.assertEqual((self.git("rev-parse", "HEAD"), self.git("symbolic-ref", "--short", "HEAD")), (before, "main"))
        self.assertEqual(self.models.stages, ["refine", "tests", "implement", "final-review"], "the commit called no model")


class ManualProposalTest(PythonProject):
    def test_worktree_to_resume_earns_new_evidence_and_review_even_for_the_same_patch(self):
        self.ok("new", "bug", "add subtracts instead of adding")
        self.ok("refine", "F001")
        self.ok("run", "F001")
        prior = self.state()
        self.assertIn("final", prior["approvals"])
        folder = self.root / ".verrun/local/F001"
        receipt = (folder / "SUMMARY.md").read_bytes()
        before = (folder / "state.json").read_bytes()
        shown = self.ok("worktree", "F001")
        self.assertIn("--output build/red.xml tests/test_calc.py", shown)
        self.assertIn("--output build/tests.xml --discover tests", shown)
        self.assertNotIn("{engine_unittest_junit}", shown)
        tree = self.root.parent / "calc-verrun/F001"
        self.git("-C", str(tree), "commit", "-am", "propose the same patch by hand")
        proposal = self.git("-C", str(tree), "rev-parse", "HEAD")
        args = ("resume", "F001", "--from-commit", proposal)
        self.assertIn(" ".join(args), self.ok("worktree", "F001"))
        self.records.clear()
        self.models.stages.clear()
        for tty, reply, ref in ((False, "yes", proposal), (True, "", proposal), (True, "y", "HEAD")):
            code, output = self.cli(*args[:-1], ref, tty=tty, reply=reply)
            self.assertEqual(code, 1, output)
            self.assertEqual(before, (folder / "state.json").read_bytes())
            self.assertFalse((folder / "attempts").exists())
            self.assertEqual((folder / "SUMMARY.md").read_bytes(), receipt)
            self.assertEqual((self.records, self.models.stages), ([], []))

        code, output = self.cli(*args, tty=True, answer=False)
        self.assertEqual(code, 0, output)
        self.assertIn("+    return a + b", output)
        data = self.state()
        self.assertEqual(data["stage"], "FINAL_APPROVAL_REQUIRED", output)
        self.assertNotIn("final", data["approvals"])
        self.assertEqual(data["adoption"]["commit"], proposal)
        archive = folder / data["adoption"]["archive"]
        self.assertEqual((archive / "state.json").read_bytes(), before)
        self.assertEqual((archive / "SUMMARY.md").read_bytes(), receipt)
        self.assertFalse((folder / "SUMMARY.md").exists())
        self.assertTrue((archive / prior["exported_diff"]["path"]).is_file())
        self.assertIn(proposal, data["autonomy"]["takeover"][-1]["note"])
        self.assertEqual(self.models.stages, ["final-review"])
        self.assertEqual(self.gates()[0], ("TEST-RED", True))
        self.assertEqual(self.gates()[-1], ("UNITTEST", True))
        self.assertTrue(self.records[-1]["negative_red"]["accepted"])
        self.assertEqual(data["edits"], prior["edits"])
        self.assertTrue({g["evidence"] for g in prior["gates"]}.isdisjoint(g["evidence"] for g in data["gates"]))
        self.ok("approve", "F001")
        self.assertEqual(self.state()["stage"], "COMPLETED")
        self.assertIn(proposal, self.ok("report", "F001"))
        self.assertIn(self.state()["verified_candidate"][:12], (folder / "SUMMARY.md").read_text())
        self.assertEqual(self.git("rev-parse", "HEAD"), prior["baseline"]["commit"])
        self.assertEqual(self.git("-C", str(tree), "rev-parse", "HEAD"), proposal)


class ReverifyTest(PythonProject):
    def test_live_review_and_reverify_share_complete_evidence_validation(self):
        from verrun.core import Blocked, State, load_config
        from verrun.intake import load_tasks
        from verrun.reverify import comparison_decision, verify_reuse
        self.ok("new", "bug", "add subtracts instead of adding")
        self.ok("refine", "F001")
        self.ok("run", "F001")
        self.ok("commit", "F001")
        cfg = load_config(self.root / ".verrun/verrun.toml")
        load_tasks(self.root, cfg)
        task = cfg["tasks"]["F001"]
        directory = self.root / ".verrun/local/F001"
        state = State(directory, task)
        flow = Workflow(self.root, cfg, task, state, self.models, Quality(cfg, root=self.root, task_id=task["id"]))
        comparison, _ = comparison_decision(self.root, flow.data, self.git("rev-parse", "verrun/F001"))
        self.assertIn("GREEN", flow.quality_summary())
        verify_reuse(flow, comparison)
        green = next(entry for entry in flow.data["quality_checkpoints"].values()
                     if entry["records"][0]["evidence"].startswith("green-evidence-"))
        path = directory / next(iter(green["evidence"]))
        before = flow.data["stage"]
        path.write_bytes(path.read_bytes() + b"tampered")
        for check in (flow.quality_summary, lambda: verify_reuse(flow, comparison)):
            with self.assertRaisesRegex(Blocked, "Cached verification evidence differs"):
                check()
        self.assertEqual(flow.data["stage"], before)

    def test_same_content_and_parent_creates_verified_not_approved_attempt_without_models(self):
        from verrun.core import State, load_config
        from verrun.intake import load_tasks
        from verrun.reverify import comparison_decision, verify_reuse, write_attempt
        self.ok("new", "bug", "add subtracts instead of adding")
        self.ok("refine", "F001")
        self.ok("run", "F001")
        self.ok("commit", "F001")
        prior_calls = list(self.models.stages)
        cfg = load_config(self.root / ".verrun/verrun.toml")
        load_tasks(self.root, cfg)
        task = cfg["tasks"]["F001"]
        directory = self.root / ".verrun/local/F001"
        state = State(directory, task)
        original = state.file.read_bytes()
        flow = Workflow(self.root, cfg, task, state, self.models, Quality(cfg, root=self.root, task_id=task["id"]))
        comparison, decision = comparison_decision(self.root, flow.data, self.git("rev-parse", "verrun/F001"))
        proof = verify_reuse(flow, comparison)
        attempt = write_attempt(directory, state_bytes=original, comparison=comparison, decision=decision, verified=proof)
        self.assertEqual((attempt["status"], attempt["approval"]), ("VERIFIED", "NOT_APPROVED"))
        self.assertEqual(state.file.read_bytes(), original)
        self.assertEqual(self.models.stages, prior_calls)
        output = self.ok("reverify", "F001", "--from-commit", self.git("rev-parse", "verrun/F001"), "--json")
        second = json.loads(output)
        self.assertEqual((second["attempt"], second["status"], second["approval"]), (2, "VERIFIED", "NOT_APPROVED"))
        self.assertEqual(state.file.read_bytes(), original)
        self.assertEqual(self.models.stages, prior_calls)


    def test_production_edit_reuses_locked_red_but_runs_green_and_independent_review(self):
        self.ok("new", "bug", "add subtracts instead of adding")
        self.ok("refine", "F001")
        self.ok("run", "F001")
        self.ok("commit", "F001")
        original = self.root / ".verrun/local/F001/state.json"
        old_bytes = original.read_bytes()
        receipt = original.with_name("SUMMARY.md").read_bytes()
        stages = list(self.models.stages)
        with tempfile.TemporaryDirectory() as temporary:
            other = Path(temporary) / "candidate"
            self.git("worktree", "add", "--detach", str(other), "verrun/F001")
            try:
                source = other / PRODUCTION
                source.write_text(source.read_text().replace("return a + b", "return b + a"))
                self.git("-C", str(other), "add", PRODUCTION)
                # Newer amend keeps the old trailer; lookup must not mistake it for verified content.
                with patch.dict("os.environ", {"GIT_COMMITTER_DATE": "2035-01-01T00:00:00+00:00"}):
                    self.git("-C", str(other), "commit", "--amend", "--no-edit")
                candidate = self.git("-C", str(other), "rev-parse", "HEAD")
                code, output = self.cli("reverify", "F001", "--from-commit", candidate, "--json", model_answer=False)
                self.assertEqual(code, 1, output)
                self.assertIn("PARKED_HUMAN", output)
                self.assertEqual(self.models.stages, stages)
                refused = original.parent / "attempts/1/state.json"
                refused_bytes = refused.read_bytes()
                code, output = self.cli("reverify", "F001", "--from-commit", candidate, "--json")
                self.assertEqual(code, 0, output)
                self.assertEqual(refused.read_bytes(), refused_bytes)
                # The single final-review result is not another writer or a human approval.
                self.assertEqual(self.models.stages, [*stages, "final-review"])
                attempt = json.loads((original.parent / "attempts/2/state.json").read_text())
                self.assertEqual((attempt["stage"], attempt["attempt_status"], attempt["approval"]),
                                 ("FINAL_APPROVAL_REQUIRED", "VERIFIED", "NOT_APPROVED"))
                self.assertEqual(original.read_bytes(), old_bytes)
                self.assertEqual(original.with_name("SUMMARY.md").read_bytes(), receipt)
                self.assertFalse((original.parent / "attempts/2/SUMMARY.md").exists())
            finally:
                self.git("worktree", "remove", str(other))


    def test_changed_tests_and_rebased_parent_require_fresh_human_binding_and_evidence(self):
        self.ok("new", "bug", "add subtracts instead of adding")
        self.ok("refine", "F001")
        self.ok("run", "F001")
        self.ok("commit", "F001")
        original = self.root / ".verrun/local/F001/state.json"
        old_bytes = original.read_bytes()
        old = json.loads(old_bytes)
        parent = self.git("rev-parse", "HEAD")
        old_ref = self.git("rev-parse", "verrun/F001")
        stages = list(self.models.stages)
        with tempfile.TemporaryDirectory() as temporary:
            other = Path(temporary) / "candidate"
            self.git("worktree", "add", "--detach", str(other), old_ref)
            try:
                test = other / TEST
                test.write_text(test.read_text().replace('add(2, 2), 4', 'add(3, 3), 6'))
                self.git("-C", str(other), "add", TEST)
                self.git("-C", str(other), "commit", "--amend", "--no-edit")
                candidate = self.git("-C", str(other), "rev-parse", "HEAD")
                self.records.clear()
                code, output = self.cli("reverify", "F001", "--from-commit", candidate, "--json", answer=False)
                self.assertEqual(code, 1, output)
                self.assertIn("approval declined", output)
                self.assertEqual(self.records, [])
                self.assertEqual(self.models.stages, stages)
                refused = original.parent / "attempts/1/state.json"
                refused_bytes = refused.read_bytes()
                # A new clean parent changes an unrelated source file. The actual candidate is rebased on it.
                (self.root / "src/other.py").write_text("# Unrelated baseline work\n")
                self.git("add", "src/other.py")
                self.git("commit", "-m", "unrelated baseline change")
                new_parent = self.git("rev-parse", "HEAD")
                self.git("-C", str(other), "rebase", "--onto", new_parent, parent)
                rebased = self.git("-C", str(other), "rev-parse", "HEAD")
                code, output = self.cli("reverify", "F001", "--from-commit", rebased, "--json")
                self.assertEqual(code, 0, output)
                attempt = json.loads((original.parent / "attempts/2/state.json").read_text())
                self.assertEqual((attempt["attempt_status"], attempt["approval"]), ("VERIFIED", "NOT_APPROVED"))
                self.assertEqual(attempt["baseline"]["commit"], new_parent)
                self.assertEqual(attempt["approvals"]["baseline"]["binding"]["baseline_commit"], new_parent)
                self.assertEqual(attempt["reverify_binding"]["binding"]["candidate_commit"], rebased)
                self.assertNotEqual(attempt["red_test_text"], old["red_test_text"])
                self.assertTrue(any(g.get("baseline_inventory") and g.get("negative_red") for g in attempt["gates"]))
                self.assertTrue(any(g["gate"] == "TEST-RED" and g["passed"] for g in attempt["gates"]))
                self.assertEqual(self.models.stages, [*stages, "final-review"])
                self.assertEqual(original.read_bytes(), old_bytes)
                self.assertEqual(refused.read_bytes(), refused_bytes)
                self.assertEqual(self.git("rev-parse", "verrun/F001"), old_ref)
            finally:
                self.git("worktree", "remove", str(other))


    def test_same_parent_changed_tests_pass_fresh_but_non_reproducing_test_parks(self):
        self.ok("new", "bug", "add subtracts instead of adding")
        self.ok("refine", "F001")
        self.ok("run", "F001")
        self.ok("commit", "F001")
        original = self.root / ".verrun/local/F001/state.json"
        old_bytes = original.read_bytes()
        old_ref = self.git("rev-parse", "verrun/F001")
        stages = list(self.models.stages)
        with tempfile.TemporaryDirectory() as temporary:
            other = Path(temporary) / "candidate"
            self.git("worktree", "add", "--detach", str(other), old_ref)
            try:
                test = other / TEST
                test.write_text(test.read_text().replace('add(2, 2), 4', 'add(3, 3), 6'))
                self.git("-C", str(other), "add", TEST)
                self.git("-C", str(other), "commit", "--amend", "--no-edit")
                candidate = self.git("-C", str(other), "rev-parse", "HEAD")
                code, output = self.cli("reverify", "F001", "--from-commit", candidate, "--json")
                self.assertEqual(code, 0, output)
                verified = original.parent / "attempts/1/state.json"
                verified_bytes = verified.read_bytes()
                self.assertEqual(self.models.stages, [*stages, "final-review"])
                # This changed regression passes even on the broken implementation, so GREEN/review must not run.
                test.write_text(test.read_text().replace('add(3, 3), 6', 'add(3, 0), 3'))
                self.git("-C", str(other), "add", TEST)
                self.git("-C", str(other), "commit", "--amend", "--no-edit")
                weak = self.git("-C", str(other), "rev-parse", "HEAD")
                self.records.clear()
                code, output = self.cli("reverify", "F001", "--from-commit", weak, "--json")
                self.assertEqual(code, 1, output)
                self.assertIn("Fresh RED did not demonstrate", output)
                self.assertFalse(any(r["gate"].startswith("GREEN") for r in self.records))
                self.assertEqual(self.models.stages, [*stages, "final-review"])
                self.assertEqual(original.read_bytes(), old_bytes)
                self.assertEqual(verified.read_bytes(), verified_bytes)
            finally:
                self.git("worktree", "remove", str(other))


class NothingElsePassesTest(PythonProject):
    """What a test writer or a developer can deliver that must not get past the real RED or the real GREEN."""

    NOTE = f'NOTE = "{MARKER}"\n'  # the marker in a string, so the controller's own text check is not what stops it

    def run_task(self):
        self.ok("new", "bug", "add subtracts instead of adding")
        self.ok("refine", "F001")
        code, output = self.cli("run", "F001")
        return code, output

    def test_red_is_not_satisfied_by_anything_but_an_assertion_failure_of_the_regression_test(self):
        cases = {
            "a test file that cannot be imported": {"added_test": "\n\nfrom nothing_here import missing\n" + self.NOTE},
            "a test file that cannot be parsed": {"added_test": "\n\ndef broken(:\n    pass\n" + self.NOTE},
            "a new test file without a single test": {"new_test_file": ("tests/test_adds.py", "import unittest\n" + self.NOTE)},
            "a failing assertion without the marker in its message": {
                "added_test": "\n    def test_adds(self):\n        self.assertEqual(add(2, 2), 4)\n\n\n" + self.NOTE},
            "an exception with the marker instead of an assertion": {
                "added_test": f'\n    def test_adds(self):\n        raise RuntimeError("{MARKER}")\n'},
            "a regression test marked as an expected failure": {
                "added_test": "\n    @unittest.expectedFailure" + REGRESSION},
            "a test that already passes": {
                "added_test": f'\n    def test_adds(self):\n        self.assertEqual(add(2, 0), 2, "{MARKER} sum")\n'},
        }
        for name, delivery in cases.items():
            with self.subTest(name):
                self.setUp()
                for key, value in delivery.items():
                    setattr(self.models, key, value)
                code, output = self.run_task()
                red = [record for record in self.records if record["gate"] == "TEST-RED"]
                self.assertTrue(red, output)
                self.assertFalse(any(record["passed"] for record in red), red)
                self.assertNotEqual((code, self.state()["stage"]), (0, "COMPLETED"), output)
                self.assertNotIn("implement", self.models.stages, "no developer is asked before a real RED")
                self.assertFalse([record for record in self.records if record["gate"] == "UNITTEST"], "and GREEN never ran")
                self.assertEqual(self.git("status", "--porcelain"), "", "the owner's checkout is untouched")
                self.doCleanups()

    def test_the_marker_in_a_comment_is_refused_before_red_runs(self):
        self.models.added_test = REGRESSION.replace(f'"{MARKER} sum"', f'"sum"  # {MARKER}')
        code, output = self.run_task()
        self.assertNotEqual(code, 0)
        self.assertIn("in the assertion's failure message, not in a comment", output)
        self.assertEqual(self.records, [])

    def test_green_is_not_satisfied_by_a_fix_that_does_not_fix_or_that_breaks_the_code(self):
        for name, fix in (("a change that leaves the bug", "    return a - b + 0\n"),
                          ("production code that cannot be imported", "    return a + b\n\n\nimport nothing_here\n"),
                          ("production code that cannot be parsed", "    return a + b +\n")):
            with self.subTest(name):
                self.setUp()
                self.models.fix = fix
                code, output = self.run_task()
                green = [record for record in self.records if record["gate"] == "UNITTEST"]
                self.assertTrue(self.records[0]["passed"], "RED was real")
                self.assertTrue(green and not any(record["passed"] for record in green), output)
                self.assertNotEqual((code, self.state()["stage"]), (0, "COMPLETED"), output)
                self.assertNotIn("final-review", self.models.stages, "nothing is reviewed that did not pass")
                self.assertNotIn("refs/heads/verrun/F001", self.git("for-each-ref", "--format=%(refname)"))
                self.doCleanups()


if __name__ == "__main__":
    unittest.main()
