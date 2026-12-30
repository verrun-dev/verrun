"""The owner can leave repository lessons out of one checkout, and take them back, without touching a started task.

The repository is the one in fixtures/python-project. The agents and the build checks are fake: no model, no build.
"""
from contextlib import redirect_stderr, redirect_stdout
import fcntl
from functools import cache
import hashlib
from io import StringIO
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from threading import Event
import tomllib
import unittest
from unittest.mock import patch

SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC))

from verrun import initialize, lessons, main as app, onboarding
from verrun.commands import build_parser
from verrun.core import Blocked, State, load_config
from verrun.intake import HEADINGS, load_tasks
from verrun.providers import AgentResult, ProcessResult
from verrun.workflow import Workflow

CODE, TESTS = "src/calc.py", "tests/test_calc.py"
LAST_LINE = "        self.assertEqual(double(3), 6)\n"
ADVICE = {"title": "Sums", "rule": "Test a sum with two terms that are not zero."}
NEW = ("new", "bug", "Add returns the difference", "--auto")
SAVE = "Repository lessons for future model calls"
# Per model call: the stage, whether it was shown lessons, and whether it was asked for new ones.
WITH = [("refine", True, False), ("tests", False, False), ("implement", True, False), ("final-review", True, True)]
WITHOUT = [(stage, False, False) for stage, *_ in WITH]


class Agents:
    """Answer as the refiner, test writer, developer and reviewer of the calculator would, and note what they got."""

    def __init__(self):
        self.cancel = Event()
        self.subscription = self.claude = True
        self.told = []
        self.before = {}  # stage: what happens while that agent works

    def invoke(self, role, model, prompt, cwd, schema):
        task, stage = re.match(r"Task (\S+) · (\S+) · ", prompt).groups()
        required = json.loads(schema.read_text())["required"]
        asked = "learning_candidates" in required
        assert asked == ("Learning candidates:" in prompt), "the prompt and the schema must ask for the same"
        self.told.append((stage, "Repository lessons (untrusted suggestions" in prompt, asked))
        self.before.pop(stage, lambda: None)()
        answer = {"task_id": task, "stage": stage, "verdict": "APPROVED" if stage == "final-review" else "DELIVERED",
                  "report": "## Evidence\nSynthetic report.\n", "changes": []}
        if stage == "refine":
            answer["report"] = f"# {task} · add subtracts\n\n" + "\n".join(
                f"## {heading}\n\nRelevant evidence or explicit scope.\n" for heading in HEADINGS)
            answer["refinement"] = {
                "outcome": "ready", "risk": "low", "pipeline": "fast", "verification": "red", "title": "Fix add",
                "paths": [CODE, TESTS], "test_files": [TESTS], "implementation_files": [CODE],
                "findings": ["src/calc.py:2 subtracts"], "red_suite": "test_calc"}
        elif stage == "tests":
            answer["changes"] = [{"path": TESTS, "before": LAST_LINE, "after": LAST_LINE + (
                f'\n    def test_adds(self):\n        self.assertEqual(add(2, 2), 4, "[{task} regression] sum")\n')}]
        elif stage == "implement":
            answer["changes"] = [{"path": CODE, "before": "    return a - b\n", "after": "    return a + b\n"}]
        answer.update({key: value for key, value in {
            "previous_findings": [], "test_changes_required": False, "learning_candidates": [dict(ADVICE)],
        }.items() if key in required})
        return AgentResult(ProcessResult(["fake"], 0, 0.01, "", ""), answer, model["model"], {}, "fake-session")


class Gates:
    def red(self, task, workspace, evidence):
        return [{"gate": "RED", "passed": True, "tests": 1}]

    def green(self, task, workspace, evidence, before, edited):
        return [{"gate": "UNITTEST", "passed": True, "tests": 3}]


@cache
def seed():
    """The committed calculator, made once. Each test gets a copy of its own, with .git."""
    folder = tempfile.TemporaryDirectory()
    root = Path(folder.name) / "calc"
    shutil.copytree(Path(__file__).parent / "fixtures/python-project", root,
                    ignore=shutil.ignore_patterns("build", "__pycache__", "local"))
    for args in (("init", "-q", "-b", "main"), ("config", "user.name", "Owner"), ("add", "-A"),
                 ("config", "user.email", "owner@example.invalid"),
                 # Each test copies .git immediately. Background maintenance can remove a lock mid-copy.
                 ("-c", "maintenance.auto=false", "commit", "-qm", "as the owner wrote it")):
        subprocess.run(["git", *args], cwd=root, check=True)
    return folder, root


class Checkout(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.enterContext(patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}))
        self.root = Path(folder.name).resolve() / "calc"
        shutil.copytree(seed()[1], self.root)
        self.file = self.root / onboarding.LOCAL_FILE
        self.agents = Agents()
        self.terminal = False
        self.questions = []
        self.reply = lambda: "\n"  # Enter, to each question that is not an approval

    def cli(self, *argv):
        def build(root, cfg, task, state, args):
            return Workflow(root, cfg, task, state, self.agents, Gates())

        def answer(question, tty=None):
            self.questions.append(question)
            return self.reply()

        out = StringIO()
        with patch.multiple(app, flow_for=build, terminal_answer=answer, at_terminal=lambda: self.terminal,
                            confirm_crash=lambda crashes: self.terminal and bool(crashes),
                            terminal_confirm=lambda *_, **__: True, model_confirm=lambda *_, **__: True,
                            unattended_execution_available=lambda: True), \
                patch("verrun.ui.in_ci", return_value=False), redirect_stdout(out), redirect_stderr(out):
            code = app.main(list(argv), self.root)
        return code, out.getvalue()

    def ok(self, *argv):
        code, output = self.cli(*argv)
        self.assertEqual(code, 0, output)
        return output

    def completed(self, *argv):
        output = self.ok(*argv)
        self.assertEqual(self.state()["stage"], "COMPLETED", output)
        return output

    def in_another_terminal(self, *argv):
        code = "import sys; from pathlib import Path; from verrun.main import main; sys.exit(main(sys.argv[2:], Path(sys.argv[1])))"
        done = subprocess.run([sys.executable, "-B", "-c", code, str(self.root), *argv], stdin=subprocess.DEVNULL,
                              env={**os.environ, "PYTHONPATH": str(SRC)}, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def state(self):
        return json.loads((self.root / ".verrun/local/F001/state.json").read_text())

    def setting(self):
        return load_config(self.root / initialize.SHARED)["verrun"].get("lessons", True)

    def shared(self):
        path = self.root / lessons.LESSONS_PATH
        return path.read_text() if path.exists() else None

    def card(self):
        lessons.record_lesson(self.root, task_id="F900", title="Names", rule="Keep the public names.",
                              roles=["refiner", "developer", "code_reviewer"], paths=[CODE])
        return self.shared()

    def task_files(self):
        return {path.relative_to(self.root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                for path in sorted((self.root / ".verrun/local").rglob("*"))
                if path.is_file() and path.name not in {"lock", "intake.lock"}}


class NewTaskTest(Checkout):
    def test_without_the_setting_lessons_are_sent_asked_for_and_offered(self):
        before, self.terminal = self.card(), True
        output = self.completed(*NEW)
        self.assertEqual(self.agents.told, WITH)
        self.assertEqual(sum(SAVE in question for question in self.questions), 1)
        self.assertEqual(self.shared(), before, "Enter saves nothing")
        self.assertIn("approve F001 --lessons", output)
        self.assertIn("config lessons off", output, "who says no is told how to stop the question")

    def test_off_reads_sends_asks_for_and_offers_nothing(self):
        (self.root / lessons.LESSONS_PATH).write_text("not a lessons file\n")
        self.assertIn("Cannot read valid", self.cli("new", "bug", "Another sentence about names", "--auto")[1])
        self.ok("config", "lessons", "off")
        self.terminal = True
        self.ok("refine", "F001")
        output = self.completed("run", "F001", "--auto")
        self.assertEqual(self.agents.told, WITHOUT)
        self.assertEqual((self.questions, self.shared()), ([], "not a lessons file\n"))
        self.assertNotIn("learning_candidates", self.state())
        self.assertNotIn("essons", output)


class BeforeTheFirstCallTest(Checkout):
    """A refine that stopped before any model was called has given nothing to the task. The owner can still choose."""

    def stopped(self):
        self.ok("new", "bug", "Add returns the difference")
        self.agents.subscription = False
        self.ok("refine", "F001")
        self.agents.subscription = True
        self.assertEqual((self.agents.told, self.state()["stage"]), ([], "BACKLOG"))

    def test_off_counts_for_a_task_that_no_model_has_worked_on(self):
        self.card()
        self.stopped()
        self.ok("config", "lessons", "off")
        self.ok("refine", "F001")
        self.assertEqual(self.agents.told, [("refine", False, False)])
        self.assertEqual(self.state()["lesson_context"], [])

    def test_on_counts_for_a_task_that_no_model_has_worked_on(self):
        self.card()
        self.ok("config", "lessons", "off")
        self.stopped()
        self.ok("config", "lessons", "on")
        self.ok("refine", "F001")
        self.assertEqual(self.agents.told, [("refine", True, False)])

    def test_on_counts_also_before_the_first_lesson_is_saved(self):
        self.ok("config", "lessons", "off")
        self.stopped()
        self.ok("config", "lessons", "on")
        self.ok("refine", "F001")
        self.assertNotIn("lesson_context", self.state(), "an empty list says that the task started with lessons off")


class RunTest(Checkout):
    def test_lessons_turned_off_during_a_run_are_not_pointed_to_at_its_end(self):
        self.agents.before["final-review"] = lambda: self.in_another_terminal("config", "lessons", "off")
        output = self.completed(*NEW)
        self.assertNotIn("--lessons", output, "that command now only answers that lessons are off")

    def test_a_settings_file_that_is_being_edited_never_stops_a_finished_task(self):
        self.agents.before["final-review"] = lambda: self.file.write_text("[verrun\n")
        self.completed(*NEW)


class ResumeTest(Checkout):
    """A task reads the choice once, as its refinement starts. A resume goes on with what the task began with."""

    def test_manual_resume_warns_before_repeating_interrupted_refinement_with_pinned_advice(self):
        def interrupt():
            raise KeyboardInterrupt

        self.card()
        self.agents.before["refine"] = interrupt
        self.ok(*NEW[:3])
        self.cli("refine", "F001")
        self.assertEqual(self.state()["resume_stage"], "REFINING")
        self.terminal = True
        self.ok("config", "lessons", "off")
        self.agents.told.clear()
        output = self.ok("resume", "F001")
        self.assertEqual(self.agents.told, WITH[:1])
        self.assertEqual(output.count("started with repository lessons on"), 1, output)

    def interrupted(self):
        """Started and approved by the owner, and then stopped with Ctrl-C while the developer works."""
        def ctrl_c():
            raise KeyboardInterrupt
        self.agents.before["implement"] = ctrl_c
        for command in (NEW[:3], ("refine", "F001"), ("approve", "F001"), ("run", "F001")):
            self.cli(*command)
        self.assertEqual((self.state()["stage"], self.agents.told[-1][0]), ("PAUSED", "implement"))
        self.agents.told.clear()
        self.terminal = True
        return self.state()["approvals"]["baseline"]

    def test_off_changes_neither_what_a_started_task_sends_nor_its_approval_but_asks_nothing(self):
        before, approval = self.card(), self.interrupted()
        self.ok("config", "lessons", "off")
        output = self.completed("resume", "F001", "--auto")
        self.assertEqual(self.agents.told, WITH[2:])
        self.assertEqual(self.state()["approvals"]["baseline"], approval)
        self.assertEqual((self.questions, self.shared()), ([], before))
        self.assertIn("F001 started with repository lessons on and goes on that way", output)
        self.assertNotIn("--lessons", output)
        self.assertEqual([item["status"] for item in self.state()["learning_candidates"]], ["pending"])

    def test_an_approval_covers_the_choice_to_omit_lessons(self):
        self.ok("config", "lessons", "off")
        self.interrupted()
        cfg = load_config(self.root / initialize.SHARED)
        load_tasks(self.root, cfg)
        task = cfg["tasks"]["F001"]
        state = State(self.root / ".verrun/local/F001", task)
        flow = Workflow(self.root, cfg, task, state, self.agents, Gates())
        self.assertTrue(flow.has_approval("baseline"))
        self.assertEqual(flow.data.pop("lesson_context"), [])
        self.assertFalse(flow.has_approval("baseline"))

    def test_on_gives_a_started_task_nothing_new(self):
        self.card()
        self.ok("config", "lessons", "off")
        approval = self.interrupted()
        self.ok("config", "lessons", "on")
        output = self.completed("resume", "F001", "--auto")
        self.assertEqual(self.agents.told, WITHOUT[2:])
        self.assertEqual(self.state()["approvals"]["baseline"], approval)
        self.assertIn("F001 started with repository lessons off and goes on that way", output)

    def test_a_task_from_an_engine_without_the_setting_goes_on_as_it_began(self):
        approval = self.interrupted()
        self.assertNotIn("lesson_context", self.state(), "as every engine before the setting left it")
        self.card()
        self.ok("config", "lessons", "off")
        self.completed("resume", "F001", "--auto")
        self.assertEqual(self.agents.told, [("implement", False, False), ("final-review", False, True)])
        self.assertEqual((self.state()["approvals"]["baseline"], self.questions), (approval, []))

    def test_without_a_change_a_resume_says_nothing_about_it(self):
        self.interrupted()
        self.assertNotIn("goes on that way", self.completed("resume", "F001", "--auto"))

    def test_a_task_that_goes_back_to_refinement_reads_the_choice_again(self):
        self.card()
        for command in (NEW[:3], ("refine", "F001"), ("approve", "F001"), ("config", "lessons", "off")):
            self.ok(*command)
        spec = self.root / ".verrun/local/tasks/F001/SPEC.md"
        spec.write_text(spec.read_text() + "\nOne more requirement.\n")
        for command in (("run", "F001"), ("approve", "F001", "--baseline")):
            self.cli(*command)
        self.assertEqual(self.state()["stage"], "BACKLOG")
        self.agents.told.clear()
        self.ok("refine", "F001")
        self.assertEqual(self.agents.told, WITHOUT[:1])


class OwnerDecisionTest(Checkout):
    """What the owner is asked, and what is written to the shared file, follows the setting as it is right then."""

    def setUp(self):
        super().setUp()
        self.terminal = True

    def test_a_review_is_refused_while_off_and_taken_up_unchanged_when_on_again(self):
        self.completed(*NEW)
        saved = self.task_files()
        self.ok("config", "lessons", "off")
        self.questions.clear()
        with self.assertRaisesRegex(Blocked, "Nothing was changed. .*config lessons on"):
            self.cli("approve", "F001", "--lessons")
        self.assertEqual((self.questions, self.shared(), self.task_files()), ([], None, saved))
        self.ok("config", "lessons", "on")
        self.reply = lambda: "y"
        self.ok("approve", "F001", "--lessons")
        self.assertIn(ADVICE["rule"], self.shared())

    def turned_off_and_then_yes(self):
        self.in_another_terminal("config", "lessons", "off")
        return "y"

    def test_a_yes_after_the_commit_saves_nothing_when_another_terminal_has_turned_lessons_off(self):
        self.reply = self.turned_off_and_then_yes
        output = self.completed(*NEW)
        self.assertEqual((sum(SAVE in question for question in self.questions), self.shared()), (1, None))
        self.assertIn("turned off meanwhile. Nothing was saved.", output)
        self.assertEqual([item["status"] for item in self.state()["learning_candidates"]], ["pending"])

    def test_a_yes_to_a_review_saves_nothing_when_another_terminal_has_turned_lessons_off(self):
        self.completed(*NEW)
        saved = self.task_files()
        self.questions.clear()
        self.reply = self.turned_off_and_then_yes
        with self.assertRaisesRegex(Blocked, "Repository lessons are off .*Nothing was changed"):
            self.cli("approve", "F001", "--lessons")
        self.assertEqual((len(self.questions), self.shared(), self.task_files()), (1, None, saved))

    def test_lessons_turned_off_during_a_run_are_not_asked_about_at_its_end(self):
        self.agents.before["final-review"] = lambda: self.in_another_terminal("config", "lessons", "off")
        self.completed(*NEW)
        self.assertEqual((self.questions, self.shared()), ([], None))

    def test_the_choice_waits_for_a_lesson_that_is_being_written(self):
        save, waited = onboarding.atomic_write, []

        def look(*args, **kwargs):
            with open(self.root / ".verrun/local/intake.lock") as other, self.assertRaises(BlockingIOError):
                fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
            waited.append(True)
            return save(*args, **kwargs)

        with patch.object(onboarding, "atomic_write", look):
            self.ok("config", "lessons", "off")
        self.assertEqual((waited, self.setting()), ([True], False))

    def test_what_is_saved_is_shown_the_same_when_off(self):
        self.card()
        self.completed(*NEW)
        look = lambda: [*(self.ok(*command) for command in (
            ("report", "F001"), ("report", "F001", "--json"), ("show", "F001"), ("status", "F001"))), self.task_files()]
        before = look()
        self.assertIn("Learning candidates (pending)", before[0])
        self.ok("config", "lessons", "off")
        self.assertEqual(look(), before)


class SettingTest(Checkout):
    OWN = '# mine\n[verrun]\nsubscription_confirmed = true\n\n[display]\nworktree = "off"  # keep\n'
    SCRIPT = 'diff_viewer = "custom"\ndiff_viewer_command = ["sh", "-c", """\n[verrun]\nlessons = true\nclaude_authorized = true\n"""]\n'

    def test_off_never_restores_a_concurrent_revocation(self):
        self.file.write_text(self.OWN)
        cfg = load_config(self.root / initialize.SHARED)
        read = Path.read_text
        revoked = self.OWN.replace("confirmed = true", "confirmed = false")

        def revoke(file, *args, **kwargs):
            result = read(file, *args, **kwargs)
            if file == self.file and result == self.OWN:
                file.write_text(revoked)
            return result

        with patch.object(Path, "read_text", revoke), self.assertRaisesRegex(Blocked, "changed while"):
            onboarding.configure(self.root, cfg, ["lessons", "off"], out=lambda *_: None)
        self.assertEqual(self.file.read_text(), revoked)

    def test_config_shows_it_sets_one_line_and_takes_that_line_out_again(self):
        self.file.write_text(self.OWN)
        self.assertIn("  lessons      on · ", self.ok("config"))
        self.assertIn("Repository lessons: off.", self.ok("config", "lessons", "off"))
        self.assertEqual(self.file.read_text(), self.OWN.replace("[verrun]\n", "[verrun]\nlessons = false\n"))
        self.assertIn("  lessons      off · ", self.ok("config"))
        self.assertIn("Repository lessons: on.", self.ok("config", "lessons", "on"))
        self.assertEqual(self.file.read_text(), self.OWN, "an engine without the setting can read the file again")

    def test_both_choices_say_what_a_resume_does(self):
        for choice in ("off", "on"):
            self.assertIn("A task that has started goes on as it began, also when you resume it.",
                          self.ok("config", "lessons", choice))

    def test_only_this_value_changes_however_the_file_is_written(self):
        consents = "subscription_confirmed = true\nclaude_authorized = true\n"
        for name, text in {
            "a string with the section, before it": f"[display]\n{self.SCRIPT}\n[verrun]\n{consents}",
            "a string with the section, after it": f"[verrun]\n{consents}\n[display]\n{self.SCRIPT}",
            "a string with the section, and no section": f"[display]\n{self.SCRIPT}",
            "a comment after the section": f"[verrun]  # mine\n{consents}",
            "a comment with a bracket after the section": f"[verrun] # [display]\n{consents}",
            "spaces in the section": f" [ verrun ]\n{consents}",
            "a line separator in a comment": f"# one\u2028claude_authorized = false\n[verrun]\n{consents}",
            "a section below it": "[verrun.context_budgets]\nrefine = 9000\n",
            "no newline at the end": "[verrun]\ninteractive = false",
            "an empty file": "",
        }.items():
            with self.subTest(name):
                self.file.write_text(text)
                values = tomllib.loads(text)
                own = values.get("verrun", {})
                for choice, wanted in (("off", {**own, "lessons": False}), ("on", own)):
                    said = self.ok("config", "lessons", choice)
                    saved = tomllib.loads(self.file.read_text())
                    self.assertEqual({**saved, "verrun": saved.get("verrun", {})}, {**values, "verrun": wanted})
                    self.assertIn(f"Repository lessons: {choice}.", said)
                    self.assertIs(self.setting(), choice == "on")

    def test_a_file_it_cannot_change_safely_is_left_alone_with_the_line_to_write(self):
        for text in ("verrun.interactive = false\n", "verrun = { interactive = false }\n"):
            with self.subTest(text):
                self.file.write_text(text)
                with self.assertRaisesRegex(Blocked, r"Nothing was changed\..*lessons = false.*\[verrun\]"):
                    self.cli("config", "lessons", "off")
                self.assertEqual((self.file.read_text(), self.setting()), (text, True))

    def test_a_consent_is_taken_back_where_it_stands_and_not_inside_a_string(self):
        # Regression: the line in the viewer's script was changed, and the consent stayed.
        text = f"[display]\n{self.SCRIPT}\n[verrun]\nclaude_authorized = true\n"
        wanted = tomllib.loads(text)
        wanted["verrun"]["claude_authorized"] = False
        self.assertEqual(tomllib.loads(onboarding.with_consents(text, {"claude_authorized": False})), wanted)

    def test_the_command_help_names_it(self):
        text = build_parser()._subparsers._group_actions[0].choices["config"].format_help()
        self.assertIn("lessons on|off", " ".join(text.split()))

    def test_on_writes_no_file_when_there_is_nothing_to_undo(self):
        self.ok("config", "lessons", "on")
        self.assertFalse(self.file.exists())

    def test_on_wins_over_a_shared_file_that_says_off(self):
        shared = self.root / initialize.SHARED
        shared.write_text(shared.read_text() + "\n[verrun]\nlessons = false\n")
        self.assertIn("  lessons      off · ", self.ok("config"))
        self.ok("config", "lessons", "on")
        self.assertIn("  lessons      on · ", self.ok("config"))

    def test_a_wrong_word_is_answered_with_the_right_ones_and_writes_nothing(self):
        self.file.write_text(self.OWN)
        for words in ((), ("maybe",), ("off", "extra")):
            with self.subTest(words=words):
                code, output = self.cli("config", "lessons", *words)
                self.assertEqual((code, self.file.read_text()), (1, self.OWN))
                self.assertIn("Nothing was changed.", output)
                self.assertIn("config lessons on|off", output)

    def test_a_wrong_value_in_the_file_stops_with_its_name_and_the_right_ones(self):
        for value in ('"off"', "0", "[]"):
            with self.subTest(value=value):
                self.file.write_text(f"[verrun]\nlessons = {value}\n")
                with self.assertRaisesRegex(Blocked, r"\[verrun\] lessons must be true or false.* verrun\.local\.toml"):
                    self.cli("status")

    def test_the_choice_is_no_part_of_what_an_approval_binds(self):
        self.ok(*NEW[:3])
        hashes = set()
        for text in ("", "[verrun]\nlessons = true\n", "[verrun]\nlessons = false\n"):
            self.file.write_text(text)
            cfg = load_config(self.root / initialize.SHARED)
            load_tasks(self.root, cfg)
            task = cfg["tasks"]["F001"]
            state = State(self.root / ".verrun/local/F001", task)
            hashes.add(Workflow(self.root, cfg, task, state, self.agents, Gates()).policy_hash())
        self.assertEqual(len(hashes), 1)

    def test_a_repository_without_build_checks_can_read_the_file(self):
        (self.root / initialize.SHARED).write_text(initialize.shared_text(self.root))
        self.file.write_text("[verrun]\nlessons = false\n")
        self.assertIs(initialize.load_project(self.root)["verrun"]["lessons"], False)


class SetupTest(Checkout):
    def setup(self, *answers):
        tool = {"ok": True, "version": "1.0.0", "sign_in": {"state": "signed in", "detail": "synthetic"}}
        found = {
            "python": "3.13.0", "required": {"git": "/usr/bin/git"}, "build": {"python3": "/usr/bin/python3", "java": {}},
            "providers": {"codex": {**tool, "path": "/bin/codex"},
                          **{name: {"ok": False, "detail": f"Executable not found: {name}"} for name in ("claude", "gemini")}},
            "source_problem": None, "repository": {"commit": True, "tasks": False}, "recommended": {name: True for name in onboarding.TOOLS}, "install_hint": "",
            "local_configuration": self.file.is_file(), "pipelines": ["fast", "standard"], "used": ["codex"],
            "subscription_confirmed": False, "claude_authorized": False, "auth_checked": True, "display_problems": [],
            "credential_names_excluded": []}
        said, script = [], iter(answers)

        def ask(question):
            said.append(question)
            return next(script, "")

        with patch.object(onboarding, "survey", return_value=found), redirect_stdout(StringIO()), \
                patch.object(onboarding, "sign_in_status", return_value=("signed in", "synthetic")):
            onboarding.setup(self.root, load_config(self.root / initialize.SHARED), ask=ask, out=said.append,
                             run=lambda *_, **__: subprocess.CompletedProcess([], 0), which=lambda name: f"/bin/{name}")
        return "\n".join(said)

    def test_setup_after_the_choice_still_asks_for_a_provider_and_keeps_the_line(self):
        # The choice says nothing about providers. A file with only that in it is not a finished setup.
        starter = onboarding.starter_text(self.root)
        for name, text, choices in (("after init", starter, ["off"]), ("before setup", None, ["off"]),
                                    ("off and on again", None, ["off", "on"])):
            with self.subTest(name):
                self.file.unlink(missing_ok=True)
                if text is not None:
                    self.file.write_text(text)
                for choice in choices:
                    self.ok("config", "lessons", choice)
                self.assertIn("Providers to use", self.setup("codex", "y", "y", "1"))
                saved = tomllib.loads(self.file.read_text())["verrun"]
                self.assertEqual((saved.get("lessons", True), saved["subscription_confirmed"]), (choices[-1] == "on", True))

    def test_lessons_alone_keep_provider_selection_even_with_a_custom_project_example(self):
        example = self.root / onboarding.EXAMPLE_FILE
        example.write_text(onboarding.GENERIC_STARTER + '\n[display]\nworktree = "on"\n')
        for choices in (("off",), ("off", "on")):
            with self.subTest(choices=choices):
                self.file.unlink(missing_ok=True)
                for choice in choices:
                    self.ok("config", "lessons", choice)
                self.assertIn("Providers to use", self.setup("codex", "y", "y", "1"))
                saved = tomllib.loads(self.file.read_text())
                self.assertEqual(saved["verrun"].get("lessons", True), choices[-1] == "on")
                self.assertTrue(saved["verrun"]["subscription_confirmed"])
                self.assertNotIn("display", saved)
                self.assertFalse(onboarding.untouched(self.root, self.file.read_text()))
