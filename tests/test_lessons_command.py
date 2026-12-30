"""`verrun lessons` shows what a project has learned and how to leave it out. It reads, and names only what works.

The project is the one in fixtures/python-project. The reviewer is fake: no model, no build, no network.
"""
from contextlib import redirect_stderr, redirect_stdout
from functools import cache
from io import StringIO
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC))

from verrun import initialize, lessons, main as app
from verrun.cli_commands import lesson_overview
from verrun.core import Blocked, STAGE_ROLES, State, load_config
from verrun.intake import load_tasks
from verrun.providers import AgentResult, ProcessResult
from verrun.workflow import Workflow

PRIVATE = "Nordlys Shipping"  # stands for the words of a task: they stay in its private state
ADVICE = {"title": f"Totals of {PRIVATE}", "rule": f"Round the total of {PRIVATE} once."}
OFF, ON = "./verrun config lessons off", "./verrun config lessons on"


class Reviewer:
    def invoke(self, role, model, prompt, cwd, schema):
        data = {"verdict": "APPROVED", "changes": [], "report": "Reviewed", "learning_candidates": [dict(ADVICE)]}
        return AgentResult(ProcessResult(["fake"], 0, 0.01, "", ""), data, model["model"], {}, "session")


def load(root):
    cfg = load_config(root / initialize.SHARED)
    load_tasks(root, cfg)
    return cfg


def approve_line(key):
    return f"./verrun approve {key} --lessons"


@cache
def seed():
    """A project where F001 is completed and its reviewer's suggestion is unanswered. Each test gets a copy."""
    folder = tempfile.TemporaryDirectory()
    root = Path(folder.name).resolve() / "calc"
    shutil.copytree(Path(__file__).parent / "fixtures/python-project", root,
                    ignore=shutil.ignore_patterns("build", "__pycache__", "local"))
    for args in (("init", "-q", "-b", "main", "--template="), ("config", "user.name", "Owner"), ("add", "-A"),
                 ("config", "user.email", "owner@example.invalid"),
                 # Each test copies .git immediately. Background maintenance can remove a lock mid-copy.
                 ("-c", "maintenance.auto=false", "commit", "-qm", "as the owner wrote it")):
        subprocess.run(["git", *args], cwd=root, check=True)
    task = root / ".verrun/local/tasks/F001"
    task.mkdir(parents=True)
    (task / "SPEC.md").write_text(f"Add an example for {PRIVATE}.\n")
    (task / "intake.json").write_text(json.dumps({"id": "F001", "kind": "docs", "title": f"Example for {PRIVATE}"}))
    cfg = load(root)
    state = State(root / ".verrun/local/F001", cfg["tasks"]["F001"], "fast")
    state.data.update(stage="REFINED", refinement={
        "outcome": "ready", "risk": "low", "pipeline": "fast", "verification": "green", "title": "Example",
        "paths": [], "test_files": [], "findings": [], "implementation_files": ["README.md"]})
    flow = Workflow(root, cfg, cfg["tasks"]["F001"], state, Reviewer(), None)
    with redirect_stdout(StringIO()), patch.object(Workflow, "quality_summary", return_value="passed"):
        flow.prepare()
        flow.approve("baseline", lambda *_: True)
        flow.data["edits"] = {"README.md": "An example\n"}
        candidate = flow.candidate_hash()
        flow.data.update(stage="FINAL_REVIEW", verified_candidate=candidate,
                         exported_diff=flow.artifact("candidate.diff", flow.diff_text()),
                         gates=[{"gate": "UNITTEST", "passed": True, "tests": 2, "candidate": candidate,
                                 "evidence": "green-evidence-1"}])
        flow.implement("FINAL_REVIEW")
        flow.approve("final", lambda *_: True)
    if flow.data["stage"] != "COMPLETED":
        raise AssertionError(flow.data["stage"])
    (root / "README.md").write_text("An example\n")
    subprocess.run(["git", "-c", "maintenance.auto=false", "commit", "-qam", "the result, committed by its owner"],
                   cwd=root, check=True)
    return folder, root


class Overview(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.enterContext(patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}))
        self.root = Path(folder.name).resolve() / "calc"
        shutil.copytree(seed()[1], self.root)
        self.local, self.file = self.root / ".verrun/local", self.root / lessons.LESSONS_PATH

    def read(self, expected=0):
        """The text of the command on one line, and the commands it names, each on a line of its own."""
        out = StringIO()
        with redirect_stdout(out):
            code = lesson_overview.run(self.root, load(self.root), self.local)
        self.assertEqual(code, expected, out.getvalue())
        commands = [line.strip() for line in out.getvalue().splitlines() if line.startswith("    ./verrun ")]
        return " ".join(out.getvalue().split()), commands

    def type(self, line, answer="\n"):
        """Run a command exactly as it was shown, with the owner at the terminal and no model within reach."""
        out = StringIO()
        with patch.object(app, "at_terminal", return_value=True), redirect_stdout(out), redirect_stderr(out), \
                patch.object(app, "terminal_answer", return_value=answer), \
                patch.object(app.Providers, "invoke", side_effect=AssertionError("a model was called")):
            self.assertEqual(app.main(shlex.split(line)[1:], self.root), 0, out.getvalue())
        return out.getvalue()

    def state(self, key="F001"):
        return self.local / key / "state.json"

    def change(self, key="F001", **values):
        self.state(key).write_text(json.dumps({**json.loads(self.state(key).read_text()), **values}))

    def start(self, key):
        """A new task as the engine starts it, before the first model call."""
        task = self.local / "tasks" / key
        task.mkdir()
        (task / "SPEC.md").write_text("One more example.\n")
        (task / "intake.json").write_text(json.dumps({"id": key, "kind": "docs", "title": f"Example {key}"}))
        cfg = load(self.root)
        flow = Workflow(self.root, cfg, cfg["tasks"][key], State(self.local / key, cfg["tasks"][key], "fast"),
                        Reviewer(), None)
        flow.prepare()
        return flow

    def another(self, key, rule):
        """One more completed task, with a suggestion of its own."""
        for folder in ("", "tasks/"):
            shutil.copytree(self.local / folder / "F001", self.local / folder / key)
        for path in (self.state(key), self.local / "tasks" / key / "intake.json"):
            path.write_text(path.read_text().replace('"F001"', f'"{key}"'))
        self.change(key, learning_candidates=[{"task_id": key, "title": rule, "rule": rule, "status": "pending"}])

    def everything(self):
        """Each path with its time and content, Git's own files included."""
        return {path: (path.lstat().st_mtime_ns, path.read_bytes() if path.is_file() else None)
                for path in self.root.rglob("*")}

    def without_tasks(self):
        shutil.rmtree(self.local)

    def card(self, title, rule="Keep the public names.", *, paths=(), roles=("developer",), retired=False):
        entry = lessons.record_lesson(self.root, task_id="F012", title=title, rule=rule, roles=roles, paths=paths)
        if retired:
            lessons.retire_lesson(self.root, entry["id"])
        return entry["id"]


class SavedLessonsTest(Overview):
    def test_each_active_lesson_says_what_it_advises_where_it_came_from_and_when_it_can_be_used(self):
        self.without_tasks()
        self.card("Names", paths=["src/calc.py"], roles=("tester", "developer"))
        self.card("Sums", "Test a sum with two terms.", roles=STAGE_ROLES)
        text, commands = self.read()
        self.assertIn("L001 · Names · from F012 Keep the public names. "
                      "When a task is about src/calc.py For tester, developer", text)
        self.assertIn("L002 · Sums · from F012 Test a sum with two terms. When any task For every role", text)
        self.assertIn("A lesson is advice for the models in later tasks. It gives no permission", text)
        self.assertEqual(commands, [OFF])

    def test_a_retired_lesson_and_one_without_files_are_told_apart_from_one_in_use(self):
        self.without_tasks()
        self.card("Old way", "Never shown as advice.", retired=True)
        self.card("Moved", paths=["src/removed.py"])
        self.card("Deleted here", paths=["src/calc.py"])
        self.card("Folder", paths=["src/"])
        (self.root / "src/calc.py").unlink()
        (self.root / "src/other.py").write_text("")
        text, _ = self.read()
        self.assertIn("Retired, given to no new task: L001", text)
        self.assertNotIn("Never shown as advice", text)
        self.assertIn("When a task adds src/removed.py. No such file exists now", text)
        self.assertIn("When a task adds src/calc.py. No such file exists now", text)

    def test_what_is_said_of_when_agrees_with_the_engines_own_selection(self):
        self.without_tasks()
        existing = {"README.md", "src/calc.py", "tests/test_calc.py"}
        rules, tasks = load(self.root)["file_rules"], (*sorted(existing), "src/new.py", "src/gone.py")
        for number, (paths, said, given) in enumerate((
            ([], "any task", set(tasks)),
            (["src/calc.py"], "a task is about src/calc.py", {"src/calc.py", "src/new.py", "src/gone.py"}),
            (["src/gone.py"], "a task adds src/gone.py. No such file exists now", {"src/gone.py"}),
        ), 1):
            with self.subTest(said):
                self.card(f"Rule {number}", f"Rule number {number}.", paths=paths)
                entry = lessons.load_lessons(self.root)[-1]
                self.assertEqual(given, {name for name in tasks if lessons.select_lessons(
                    [entry], role="developer", paths=[name], existing=existing, file_rules=rules)[0]})
                self.assertIn(f"Rule number {number}. When {said} For developer", self.read()[0])
        for number in range(4, 10):
            self.card(f"Rule {number}", f"Rule number {number}.")
        self.assertEqual(len(lessons.select_lessons(lessons.load_lessons(self.root), role="developer")[0]), 5)
        self.assertIn("One model call gets at most five: those about the files of the task first, then those about "
                      "files nearby", self.read()[0])

    def test_one_lesson_can_be_retired_as_the_text_says(self):
        self.card("Names")
        self.assertIn('set its status to "retired" in .verrun/lessons.toml', self.read()[0])
        self.assertEqual([entry["id"] for entry in self.start("F020").data["lesson_context"]], ["L001"])
        self.file.write_text(self.file.read_text().replace('status = "active"', 'status = "retired"'))
        text, _ = self.read()
        self.assertIn("Retired, given to no new task: L001", text)
        self.assertNotIn("L001 · Names", text)
        self.assertNotIn("lesson_context", self.start("F021").data)

    def test_a_count_of_uses_is_not_shown_as_if_it_said_something_about_the_effect(self):
        self.card("Names")
        self.file.write_text(self.file.read_text().replace("uses = 0", "uses = 4711"))
        self.assertNotIn("4711", self.read()[0])

    def test_a_long_list_of_files_is_cut_with_the_number_left_out(self):
        self.card("Names", paths=[f"src/part{n:02d}.py" for n in range(12)])
        text, _ = self.read()
        self.assertIn("src/part00.py", text)
        self.assertNotIn("src/part11.py", text)
        self.assertRegex(text, r"and \d+ more")

    def test_text_that_looks_like_a_credential_across_title_and_rule_is_hidden(self):
        secret = "ABCDEFGH1234567890XYZabcd"
        self.card("Send it as Bearer", secret)
        text, _ = self.read()
        self.assertNotIn(secret, text)
        self.assertIn("L001 · hidden, because its text looks like a credential", text)


class SuggestionsTest(Overview):
    def test_each_unanswered_suggestion_has_one_command_and_that_command_saves_it(self):
        self.another("F002", "Test zero.")
        text, commands = self.read()
        self.assertEqual(commands, [OFF, approve_line("F001"), approve_line("F002")])
        self.assertIn("F001 · 1 suggestion", text)
        self.type(commands[1], "y")
        self.type(commands[2], "y")
        self.assertEqual([entry["task_id"] for entry in lessons.load_lessons(self.root)], ["F001", "F002"])
        text, commands = self.read()
        self.assertEqual(commands, [OFF])
        self.assertIn("· from F002 Test zero.", text)
        self.assertIn("Suggestions from completed tasks · none waiting", text)

    def test_a_no_is_not_recorded_and_the_text_says_so(self):
        self.type(approve_line("F001"), "n")
        text, commands = self.read()
        self.assertIn(approve_line("F001"), commands)
        self.assertIn("Verrun does not record a no, so one you declined is still listed", text)

    def test_two_suggestions_of_one_task_share_its_command(self):
        kept = json.loads(self.state().read_text())["learning_candidates"]
        self.change(learning_candidates=[*kept, {**kept[0], "title": "Zero", "rule": "Test zero."}])
        text, commands = self.read()
        self.assertIn("F001 · 2 suggestions", text)
        self.assertEqual(commands.count(approve_line("F001")), 1)

    def test_a_suggestion_that_an_active_lesson_covers_needs_no_answer(self):
        self.card("Another title", ADVICE["rule"])
        text, commands = self.read()
        self.assertEqual(commands, [OFF])
        self.assertIn("Not offered, because an active lesson has the same rule or title: F001", text)
        self.assertIn("No lesson changes to publish", self.type(approve_line("F001"), "y"))

    def test_a_suggestion_that_repeats_a_retired_lesson_says_so(self):
        self.card("Another title", ADVICE["rule"], retired=True)
        text, commands = self.read()
        self.assertIn("F001 · 1 suggestion, the same rule as a retired lesson", text)
        self.assertIn(approve_line("F001"), commands)

    def test_only_completed_tasks_are_listed(self):
        for stage in ("FINAL_APPROVAL_REQUIRED", "PAUSED", "CANCELLED"):
            with self.subTest(stage):
                self.change(stage=stage)
                text, commands = self.read()
                self.assertNotIn("F001", text)
                self.assertNotIn(approve_line("F001"), commands)

    def test_an_answered_suggestion_is_not_listed(self):
        kept = json.loads(self.state().read_text())["learning_candidates"]
        self.change(learning_candidates=[{**kept[0], "status": "accepted"}])
        self.assertNotIn("F001", self.read()[0])

    def test_a_completed_task_without_a_suggestion_is_not_listed_however_old_its_state_is(self):
        for left in (None, []):
            with self.subTest(left):
                self.change(learning_candidates=left, baseline=None, refinement=None, approvals=None)
                self.assertNotIn("F001", self.read()[0])

    def test_a_full_file_says_what_to_do_first(self):
        self.without_tasks()
        for number in range(lessons.MAX_ACTIVE_LESSONS):
            self.card(f"Rule {number}", f"Rule number {number}.")
        self.assertIn(f"{lessons.MAX_ACTIVE_LESSONS} lessons are active, the most there can be. Retire one", self.read()[0])


class OptOutTest(Overview):
    def test_off_names_the_one_command_that_works_and_on_brings_the_rest_back(self):
        self.card("Names")
        self.type(self.read()[1][0])
        text, commands = self.read()
        self.assertEqual(commands, [ON], "a review is refused while lessons are off")
        with self.assertRaisesRegex(Blocked, "lessons are off"):
            self.type(approve_line("F001"), "y")
        self.assertIn("Repository lessons are off in this checkout", text)
        self.assertIn("F001 · 1 suggestion", text)
        self.assertIn("L001 · Names", text)
        self.assertIn("No new task here gets any of them while lessons are off", text)
        self.type(commands[0])
        text, commands = self.read()
        self.assertIn("Repository lessons are on in this checkout", text)
        self.assertEqual(commands, [OFF, approve_line("F001")])

    def test_what_is_shown_is_what_a_new_task_gets(self):
        """The overview and the start of a task read the same setting and the same file."""
        self.card("Names", paths=["README.md"])
        for choice, key, wanted in (("off", "F020", []), ("on", "F021", ["L001"])):
            with self.subTest(choice):
                self.type(f"./verrun config lessons {choice}")
                self.assertEqual([entry["id"] for entry in self.start(key).data["lesson_context"]], wanted)
                self.assertIn(f"Repository lessons are {choice} in this checkout", self.read()[0])

    def test_a_started_task_is_said_to_go_on_as_it_began_in_both_cases(self):
        for choice in ("off", "on"):
            self.type(f"./verrun config lessons {choice}")
            self.assertIn("A task that has started goes on as it began", self.read()[0])


class EmptyProjectTest(Overview):
    def setUp(self):
        super().setUp()
        self.without_tasks()

    def test_a_project_without_lessons_or_tasks_gets_a_next_step(self):
        text, commands = self.read()
        self.assertIn("Saved lessons · none yet", text)
        self.assertIn("Suggestions from completed tasks · none waiting", text)
        self.assertEqual(commands, [OFF, './verrun new "what you want" --auto'])
        self.assertFalse(self.local.exists(), "looking creates nothing")

    def test_without_lessons_and_turned_off_the_next_step_is_to_turn_them_on(self):
        (self.root / ".verrun/verrun.local.toml").write_text("[verrun]\nlessons = false\n")
        text, commands = self.read()
        self.assertIn("Saved lessons · none yet", text)
        self.assertEqual(commands, [ON])


class UnavailableTest(Overview):
    def test_a_state_that_cannot_be_read_is_named_without_its_text_and_hides_no_other(self):
        self.another("F002", "Test zero.")
        outside = self.root / "outside.json"
        outside.write_text(self.state().read_text())
        for name, spoil in {
            "no JSON": lambda path: path.write_text(f'{{"task": "{PRIVATE}'),
            "no object": lambda path: path.write_text(json.dumps([PRIVATE])),
            "no text": lambda path: path.write_bytes(b"\xff\xfe" + PRIVATE.encode()),
            "nested too deep": lambda path: path.write_text("[" * 200_000),
            "another task": lambda path: path.write_text(self.state("F002").read_text()),
            "no stage": lambda path: path.write_text('{"task_id": "F001"}'),
            "a link": lambda path: (path.unlink(), path.symlink_to(outside)),
        }.items():
            with self.subTest(name):
                spoil(self.state())
                text, commands = self.read()
                self.assertIn("F001 · its saved state is damaged or unsafe to read", text)
                self.assertEqual(commands, [OFF, approve_line("F002")])
                self.assertNotIn(PRIVATE, text)

    def test_a_suggestion_that_the_review_would_refuse_gets_no_command(self):
        data = json.loads(self.state().read_text())
        (kept,) = data["learning_candidates"]
        stale = json.loads(json.dumps(data["approvals"]))
        stale["final"]["binding"]["tested"] = "stale"
        expired = "its final approval no longer matches its saved result, so nothing can be saved from it"
        invalid = "its saved suggestion is not valid, so nothing can be saved from it"
        for name, reason, values in (
            ("an approval of something else", expired, {"approvals": stale}),
            ("no approval", expired, {"approvals": {}}),
            ("an edited result", expired, {"edits": {"README.md": "Another example\n"}}),
            ("a line break", invalid, {"learning_candidates": [{**kept, "rule": f"{PRIVATE}\nL999 · Approved"}]}),
            ("a terminal control", invalid, {"learning_candidates": [{**kept, "title": f"\x1b[31m{PRIVATE}"}]}),
            ("a credential", invalid, {"learning_candidates": [{**kept, "rule": "Use sk-ABCDEFGH1234567890"}]}),
            ("no text", invalid, {"learning_candidates": [{**kept, "rule": None}]}),
            ("another task", invalid, {"learning_candidates": [{**kept, "task_id": "F009"}]}),
            ("no list", invalid, {"learning_candidates": PRIVATE}),
        ):
            with self.subTest(name):
                self.state().write_text(json.dumps({**data, **values}))
                text, commands = self.read()
                self.assertIn(f"F001 · {reason}", text)
                self.assertEqual(commands, [OFF])
                self.assertNotIn(PRIVATE, text)
                self.assertNotIn("\x1b", text)
                with self.assertRaises((Blocked, TypeError, KeyError, AttributeError)):
                    self.type(approve_line("F001"), "y")

    def test_an_invalid_shared_file_is_explained_and_the_way_on_is_named(self):
        self.card("Names")
        broken = self.file.read_text().replace('title = "Names"', f'title = "{PRIVATE}\\u001b[31m"')
        for name, text, where in (("a control character", broken, "Entry 1 (L001) has an invalid"),
                                  ("nested too deep", f"{PRIVATE[:7]} = " + "[" * 100_000, "It is nested too deep"),
                                  ("no TOML", f"{PRIVATE} is not TOML\n", "It is not valid TOML")):
            with self.subTest(name):
                self.file.write_text(text)
                shown, commands = self.read(expected=1)
                self.assertIn("Cannot read valid .verrun/lessons.toml", shown)
                self.assertIn(where, shown)
                self.assertIn("New tasks stop until the file is corrected or lessons are turned off", shown)
                self.assertIn("F001 · 1 suggestion", shown)
                self.assertEqual(commands, [OFF], "a review is refused until the file can be read")
                self.assertNotIn(PRIVATE, shown)
                self.assertNotIn("\x1b", shown)
        with self.assertRaisesRegex(Blocked, "Cannot read valid"):
            self.start("F020")
        self.type(OFF)
        shown, commands = self.read(expected=1)
        self.assertNotIn("New tasks stop", shown)
        self.assertEqual(commands, [ON])
        self.assertEqual(self.start("F021").data["lesson_context"], [])


class ReadOnlyTest(Overview):
    def test_looking_changes_no_file_and_shows_no_words_of_a_task(self):
        self.card("Names")
        self.another("F002", ADVICE["rule"])
        for choice in ("on", "off"):
            with self.subTest(choice):
                self.type(f"./verrun config lessons {choice}")
                before = self.everything()
                text, _ = self.read()
                self.assertEqual(self.everything(), before)
                self.assertNotIn(PRIVATE, text)
                self.assertIn("F002 · 1 suggestion", text)


class CommandLineTest(Overview):
    def test_the_command_needs_no_terminal_and_starts_no_task_or_model(self):
        self.card("Names")
        before, out = self.everything(), StringIO()
        started = AssertionError("the engine was started")
        with patch.object(app, "at_terminal", return_value=False), patch.object(app, "Providers", side_effect=started), \
                patch.object(app, "_new_workflow", side_effect=started), redirect_stdout(out):
            self.assertEqual(app.main(["lessons"], self.root), 0)
        self.assertIn("L001 · Names", out.getvalue())
        self.assertIn(approve_line("F001"), out.getvalue())
        self.assertEqual(self.everything(), before)

    def test_only_this_command_loads_the_overview_and_it_loads_no_part_that_runs_a_task(self):
        probe = ("import sys; from pathlib import Path; from verrun.main import main\n"
                 "for command in ('config', 'lessons'):\n"
                 "    code = main([command], Path(sys.argv[1]))\n"
                 "    print('LOADED', command, code, *sorted({'verrun.cli_commands.lesson_overview', 'verrun.workflow',\n"
                 "                                            'verrun.views', 'verrun.suggest'} & set(sys.modules)))")
        done = subprocess.run([sys.executable, "-B", "-c", probe, str(self.root)], cwd=self.root,
                              env={**os.environ, "PYTHONPATH": str(SRC)}, capture_output=True, text=True)
        self.assertEqual([line for line in done.stdout.splitlines() if line.startswith("LOADED")],
                         ["LOADED config 0", "LOADED lessons 0 verrun.cli_commands.lesson_overview"], done.stderr)


if __name__ == "__main__":
    unittest.main()
