"""verrun init in an empty repository: a small Python or Maven starter, written only after a yes at a terminal.

init runs in this process with a scripted terminal, in temporary Git repositories with synthetic content. No
model, network or provider CLI is reached: every run gets a run= that fails when it is called. Maven is checked
as text only; mvn and java are never started. One test commits the Python starter and runs a real verrun check.
"""
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from init_support import VERRUN, tools
from verrun import initialize
from verrun.technologies import maven as proposal_maven, python as proposal_python
from verrun.core import VerrunError
from verrun.proposal import propose

MARK = "[F078 regression]"
SETTINGS_QUESTION = "Save these build checks?"
DRAFT_QUESTION = "Draft now or write yourself?"
AGENTS_QUESTION = "What should agents know about this project?"
CONFIRM = "Create these files? [y/N]"
PYTHON_FILES = ("src/words.py", "tests/test_words.py", "AGENTS.md", ".gitignore")
COMMIT_LINE = 'git commit -m "Start the project"'


class Starter(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name).resolve()
        self.env = tools(self.folder / "bin")

    def git(self, repo, *args, check=True):
        return subprocess.run(["git", *args], cwd=repo, env=self.env, capture_output=True, text=True, check=check)

    def repository(self, name="words", files=None, parent=None):
        """A Git repository before its first commit, holding only the given synthetic files."""
        repo = (parent or self.folder) / name
        repo.mkdir(parents=True)
        self.git(repo, "init", "-q", "-b", "main")
        for path, text in (files or {}).items():
            (repo / path).parent.mkdir(parents=True, exist_ok=True)
            (repo / path).write_text(text)
        return repo

    def commit(self, repo, message):
        self.git(repo, "add", "-A")
        self.git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "-c",
                 "commit.gpgsign=false", "commit", "-qm", message)

    def files(self, repo):
        return sorted(path.relative_to(repo).as_posix() for path in repo.rglob("*")
                      if (path.is_file() or path.is_symlink()) and ".git" not in path.relative_to(repo).parts[:1])

    def outside_verrun(self, repo):
        return [name for name in self.files(repo) if not name.startswith(".verrun/")]

    def run_init(self, repo, answers=None, whenever=None):
        """init with a scripted terminal: answers in order, or None for no terminal. An exception class as an
        answer is raised at that question, as Ctrl-C or end of input would. Returns the code, every printed line
        with each question as a line '? question', and the questions asked."""
        events, asked = [], []
        pending = list(answers or [])
        rules = {DRAFT_QUESTION: "", SETTINGS_QUESTION: "n", **(whenever or {})}

        def ask(question):
            asked.append(question)
            events.append(f"? {question}")
            for text, answer in rules.items():
                if text in question:
                    return answer
            if not pending:
                self.fail(f"{MARK} an unexpected question: {question!r}\n" + "\n".join(events))
            answer = pending.pop(0)
            if isinstance(answer, type) and issubclass(answer, BaseException):
                raise answer()
            if callable(answer):  # something happens while the question waits, then the answer is given
                return answer()
            return answer

        def never(*args, **kwargs):
            self.fail(f"{MARK} init ran a command where nothing may be run: {args!r}")

        code = initialize.init(repo, ask=None if answers is None else ask, run=never, out=events.append)
        self.assertEqual(pending, [], f"{MARK} every scripted answer was asked for\n" + "\n".join(events))
        return code, "\n".join(events), asked

    def baseline(self, name, files, answers):
        """The same repository under another parent, with the starter step left out."""
        repo = self.repository(name, files, parent=self.folder / "baseline" / str(len(list(self.folder.glob("baseline/*")))))
        with patch.object(initialize, "starter_wanted", return_value=False):
            _, text, _ = self.run_init(repo, answers)
        return text

    def after_header(self, text):
        lines = text.splitlines()
        start = next(index for index, line in enumerate(lines) if line.startswith("Repository · "))
        rest = lines[start:]
        # The overview names the repository root, which differs between the run and its baseline.
        return ["Repository · <root>" if line.startswith("Repository · ") else line for line in rest]

    def assertEndsLikeToday(self, text, today):
        expected = self.after_header(today)
        actual = self.after_header(text)
        self.assertTrue(expected, f"{MARK} the baseline printed an overview")
        self.assertEqual(actual[-len(expected):], expected,
                         f"{MARK} after the starter step init prints what it prints today\n{text}\n---\n{today}")

    def proposal(self, repo):
        return propose(repo, initialize.candidates(repo),
                       lambda name: initialize.text_of(repo, name, initialize.LIMITS["document"]),
                       initialize.tracked(repo))

    def has_commit(self, repo):
        return self.git(repo, "rev-parse", "--verify", "-q", "HEAD", check=False).returncode == 0


class AcceptanceTest(Starter):
    def test_python_starter_is_written_recognised_and_passes_a_real_check_after_a_commit(self):
        readme = "# Words\n\nA synthetic project.\n"
        repo = self.repository(files={"README.md": readme})
        code, text, asked = self.run_init(repo, ["1", "Small word tools.", "y"], {SETTINGS_QUESTION: "y"})
        self.assertEqual(code, 0, f"{MARK} init completes after the starter\n{text}")
        for name in PYTHON_FILES:
            self.assertTrue((repo / name).is_file(), f"{MARK} {name} is written\n{text}")
        self.assertEqual((repo / "README.md").read_text(), readme, f"{MARK} the existing README.md is kept")
        ignore = (repo / ".gitignore").read_text().splitlines()
        self.assertIn("build/", ignore, f"{MARK} .gitignore holds build/")
        self.assertIn("__pycache__/", ignore, f"{MARK} .gitignore holds __pycache__/")
        agents = (repo / "AGENTS.md").read_text()
        self.assertIn("About this project", agents, f"{MARK} the answer has its part in AGENTS.md")
        self.assertLess(agents.index("About this project"), agents.index("Small word tools."),
                        f"{MARK} the answer stands under About this project\n{agents}")
        self.assertIn("word_count", (repo / "src/words.py").read_text(), f"{MARK} src/words.py has word_count")
        self.assertIn("unittest", (repo / "tests/test_words.py").read_text(), f"{MARK} the test uses unittest")
        found = self.proposal(repo)
        self.assertIsInstance(found, dict, f"{MARK} propose recognises the starter: {found}")
        self.assertEqual(found["shape"], "a Python project tested with unittest", f"{MARK} as a Python project")
        self.assertFalse(self.has_commit(repo), f"{MARK} init commits nothing")
        lines = [line.strip() for line in text.splitlines()]
        self.assertNotIn("git add -A", text)
        self.assertIn("git add --interactive", lines)
        self.assertIn("git diff --cached --name-only", lines)
        self.assertIn(".env", text)
        self.assertLess(lines.index("git add --interactive"), lines.index("git diff --cached --name-only"))
        self.assertLess(lines.index("git diff --cached --name-only"), lines.index(COMMIT_LINE))
        self.assertIn(COMMIT_LINE, lines, f"{MARK} the commit command is shown without a commit\n{text}")
        self.assertIn("before the first task", text, f"{MARK} why the files must be committed")
        status = lines.index("Status")
        self.assertIn("You can check this starter now.", text)
        self.assertLess(lines.index(COMMIT_LINE), status, f"{MARK} status and footer end init\n{text}")
        self.commit(repo, "Start the project")
        done = subprocess.run([str(VERRUN), "check"], cwd=repo, env=self.env, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=300)
        self.assertEqual(done.returncode, 0, f"{MARK} a real verrun check passes\n{done.stdout}{done.stderr}")

    def test_maven_starter_is_recognised_and_names_the_artifact_after_the_folder(self):
        repo = self.repository("My App_2")
        code, text, asked = self.run_init(repo, ["2", "", "y"])
        pom = (repo / "pom.xml").read_text()
        self.assertIn("<maven.compiler.release>21", pom, f"{MARK} Java release 21")
        self.assertIn("5.11.4", pom, f"{MARK} JUnit Jupiter 5.11.4")
        self.assertIn("3.5.3", pom, f"{MARK} Surefire 3.5.3")
        self.assertIn("<artifactId>my-app-2</artifactId>", pom, f"{MARK} the artifactId comes from the folder")
        for name in ("src/main/java/demo/Words.java", "src/test/java/demo/WordsTest.java", "README.md", "AGENTS.md"):
            self.assertTrue((repo / name).is_file(), f"{MARK} {name} is written\n{text}")
        self.assertIn("target/", (repo / ".gitignore").read_text().splitlines(), f"{MARK} .gitignore holds target/")
        self.assertIn("mvn test", (repo / "README.md").read_text(), f"{MARK} README.md names the test command")
        self.assertIn("mvn test", (repo / "AGENTS.md").read_text(), f"{MARK} AGENTS.md names the test command")
        found = self.proposal(repo)
        self.assertIsInstance(found, dict, f"{MARK} propose recognises the Maven starter: {found}")
        self.assertEqual(found["shape"], "a Maven project", f"{MARK} as a Maven project")

    def test_artifact_id_keeps_lower_case_letters_digits_and_dashes(self):
        self.assertEqual(proposal_maven.artifact_id("My App_2"), "my-app-2", f"{MARK} My App_2")
        self.assertEqual(proposal_maven.artifact_id("___"), "project", f"{MARK} nothing left gives project")

    def test_python_readme_names_the_project_and_the_test_command(self):
        repo = self.repository()
        self.run_init(repo, ["1", "", "y"])
        readme = (repo / "README.md").read_text()
        self.assertIn(repo.name, readme, f"{MARK} README.md holds the project name")
        self.assertIn("unittest", readme, f"{MARK} README.md holds the test command")
        self.assertIn("unittest", (repo / "AGENTS.md").read_text(), f"{MARK} AGENTS.md holds the test command")


class QuestionsTest(Starter):
    def test_the_answer_about_agents_is_kept_as_typed_and_left_out_when_empty(self):
        answer = " Uses *tabs*, see `docs`. "
        repo = self.repository("typed")
        self.run_init(repo, ["1", answer, "y"])
        agents = (repo / "AGENTS.md").read_text()
        self.assertIn(answer, agents, f"{MARK} the answer stands as typed\n{agents}")
        headings = [line for line in agents.splitlines() if line.startswith("## ")]
        self.assertEqual(headings[:1], ["## About this project"], f"{MARK} the answer comes first\n{agents}")
        self.assertLess(agents.index("## About this project"), agents.index(answer), f"{MARK} under its heading")
        repo = self.repository("blank")
        self.run_init(repo, ["1", "   ", "y"])
        agents = (repo / "AGENTS.md").read_text()
        self.assertNotIn("About this project", agents, f"{MARK} an empty answer leaves the part out\n{agents}")

    def test_the_agents_question_is_asked_only_when_agents_md_is_missing(self):
        repo = self.repository("missing", {"README.md": "# Words\n"})
        _, text, asked = self.run_init(repo, ["1", "", "n"])
        self.assertTrue(any(AGENTS_QUESTION in question for question in asked), f"{MARK} asked\n{text}")
        agents = "# Agents\n\nSynthetic notes.\n"
        repo = self.repository("present", {"README.md": "# Words\n", "AGENTS.md": agents})
        _, text, asked = self.run_init(repo, ["1", "y"])
        self.assertFalse(any(AGENTS_QUESTION in question for question in asked), f"{MARK} not asked\n{text}")
        self.assertEqual((repo / "AGENTS.md").read_text(), agents, f"{MARK} AGENTS.md is kept")
        self.assertTrue((repo / "src/words.py").is_file(), f"{MARK} the starter is written\n{text}")

    def test_an_answer_not_understood_is_asked_once_more_then_counts_as_enter(self):
        files = {"README.md": "# Words\n"}
        repo = self.repository(files=files)
        before = self.files(repo)
        code, text, asked = self.run_init(repo, ["x", "maybe"])
        self.assertEqual(len(asked), 3, f"{MARK} two choice questions, then init goes on\n{text}")
        self.assertIn(DRAFT_QUESTION, asked[2], f"{MARK} Enter: init goes on as today\n{text}")
        self.assertFalse(any(CONFIRM in question for question in asked), f"{MARK} no confirmation\n{text}")
        self.assertEqual(self.outside_verrun(repo), before, f"{MARK} nothing is written")
        self.assertEndsLikeToday(text, self.baseline(repo.name, files, []))

    def test_the_offer_and_every_file_text_are_shown_before_the_confirmation(self):
        repo = self.repository(files={"README.md": "# Words\n"})
        code, text, asked = self.run_init(repo, ["1", "", "y"])
        lines = text.splitlines()
        choice = next(index for index, line in enumerate(lines) if line.startswith("? "))
        offer = "\n".join(lines[:choice])
        self.assertIn("empty", offer.lower(), f"{MARK} the repository is called empty\n{offer}")
        self.assertRegex(offer, re.compile(rf"^\s*1\W.*{re.escape(proposal_python.STARTER)}", re.M),
                         f"{MARK} 1 is Python with unittest")
        self.assertRegex(offer, re.compile(rf"^\s*2\W.*{re.escape(proposal_maven.STARTER)}", re.M),
                         f"{MARK} 2 is Maven with Java 21")
        self.assertEqual(proposal_python.STARTER, "Python with unittest", f"{MARK} the Python label")
        self.assertEqual(proposal_maven.STARTER, "Maven with Java 21", f"{MARK} the Maven label")
        self.assertRegex(offer, r"(?m)^\s*\d+\W.*Python with pytest")
        self.assertRegex(offer, r"(?m)^\s*\d+\W.*Gradle with Java 17")
        self.assertIn("Enter", offer, f"{MARK} Enter goes on without a starter")
        confirm = next(index for index, line in enumerate(lines) if line.startswith("? ") and CONFIRM in line)
        shown = "\n".join(lines[:confirm])
        for name in PYTHON_FILES:
            self.assertIn((repo / name).read_text().rstrip("\n"), shown, f"{MARK} the full text of {name} is shown")


class ConfirmationTest(Starter):
    def test_only_y_or_yes_writes(self):
        for answer in ("y", "yes"):
            with self.subTest(answer=answer):
                repo = self.repository(f"yes-{answer}", {"README.md": "# Words\n"})
                _, text, _ = self.run_init(repo, ["1", "", answer])
                self.assertTrue((repo / "src/words.py").is_file(), f"{MARK} {answer!r} writes\n{text}")

    def test_any_other_answer_writes_nothing_and_leaves_the_repository_as_it_was(self):
        files = {"README.md": "# Words\n"}
        for answer in ("yep", "n", ""):
            with self.subTest(answer=answer):
                repo = self.repository(parent=self.folder / f"no-{answer or 'enter'}", files=files)
                before = self.files(repo)
                _, text, asked = self.run_init(repo, ["1", "", *([answer] * (3 if answer == "yep" else 1))])
                self.assertTrue(any(CONFIRM in question for question in asked), f"{MARK} confirmation asked")
                self.assertEqual(self.files(repo), before,
                                 f"{MARK} {answer!r} writes nothing, settings included\n{text}")
                self.assertFalse((repo / ".verrun").exists(), f"{MARK} {answer!r} writes no settings\n{text}")
                self.assertEqual((repo / "README.md").read_text(), files["README.md"], f"{MARK} README.md is kept")
                self.assertIn("No starter was written", text, f"{MARK} {answer!r} says nothing was written\n{text}")
                self.assertNotIn(COMMIT_LINE, text, f"{MARK} no commit lines after {answer!r}\n{text}")

    def test_enter_at_the_choice_writes_nothing_and_init_goes_on_as_today(self):
        files = {"README.md": "# Words\n"}
        repo = self.repository(files=files)
        before = self.files(repo)
        _, text, asked = self.run_init(repo, [""])
        self.assertFalse(any(AGENTS_QUESTION in question for question in asked), f"{MARK} no more questions")
        self.assertEqual(self.outside_verrun(repo), before, f"{MARK} Enter writes nothing")
        self.assertEndsLikeToday(text, self.baseline(repo.name, files, []))

    def test_ctrl_c_and_end_of_input_at_any_question_leave_the_repository_as_it_was(self):
        points = {"choice": [], "agents": ["1"], "confirmation": ["1", ""]}
        for where, answers in points.items():
            with self.subTest(stop="Ctrl-C", where=where):
                repo = self.repository(f"interrupt-{where}", {"README.md": "# Words\n"})
                before = self.files(repo)
                code, text, _ = self.run_init(repo, [*answers, KeyboardInterrupt])
                self.assertEqual(code, 130, f"{MARK} Ctrl-C ends init with 130\n{text}")
                self.assertIn("No starter was written", text, f"{MARK} Ctrl-C says nothing was written")
                self.assertEqual(self.files(repo), before, f"{MARK} Ctrl-C at the {where} writes nothing")
                self.assertFalse((repo / ".verrun").exists(), f"{MARK} no settings after Ctrl-C")
            with self.subTest(stop="end of input", where=where):
                repo = self.repository(f"eof-{where}", {"README.md": "# Words\n"})
                before = self.files(repo)
                code, text, _ = self.run_init(repo, [*answers, EOFError])
                self.assertEqual(code, 130, f"{MARK} end of input at the {where} stops init\n{text}")
                self.assertIn("No starter was written", text, f"{MARK} end of input says nothing was written")
                self.assertIn("Init aborted", text)
                self.assertEqual(self.files(repo), before, f"{MARK} end of input at the {where} writes nothing")
                self.assertFalse((repo / ".verrun").exists(), f"{MARK} no settings after end of input")


class WhenOfferedTest(Starter):
    def test_the_allowed_files_still_count_as_empty(self):
        for name in ("LICENSE", "LICENSE.md", ".verrun/notes.md", "AGENTS.md", ".gitignore"):
            with self.subTest(name=name):
                repo = self.repository(parent=self.folder / name.replace("/", "-"), files={name: "Synthetic.\n"})
                _, text, asked = self.run_init(repo, [""])
                self.assertNotIn(DRAFT_QUESTION, asked[0], f"{MARK} the choice comes first with {name}\n{text}")
                self.assertIn(proposal_python.STARTER, text, f"{MARK} the starter is offered with {name}")

    def test_a_repository_with_one_source_file_is_not_offered_the_starter(self):
        repo = self.repository(files={"README.md": "# App\n", "src/app.py": "VALUE = 1\n"})
        _, text, asked = self.run_init(repo, [])
        self.assertNotIn(proposal_python.STARTER, text, f"{MARK} no offer\n{text}")
        self.assertNotIn(proposal_maven.STARTER, text, f"{MARK} no offer\n{text}")
        self.assertFalse(any(CONFIRM in question for question in asked), f"{MARK} no confirmation")
        self.assertFalse((repo / "src/words.py").exists(), f"{MARK} no starter file")

    def test_without_a_terminal_nothing_changes(self):
        repo = self.repository()
        _, text, _ = self.run_init(repo)
        self.assertNotIn(proposal_python.STARTER, text, f"{MARK} no offer without a terminal")
        self.assertNotIn(CONFIRM, text, f"{MARK} no confirmation without a terminal")
        self.assertIn("README.md and AGENTS.md are missing.", text)
        self.assertEqual(self.outside_verrun(repo), [], f"{MARK} no starter file without a terminal")
        self.assertEqual(self.after_header(text), self.after_header(self.baseline(repo.name, {}, None)),
                         f"{MARK} the output is today's")


class ExistingFilesTest(Starter):
    def test_an_existing_readme_and_gitignore_are_kept_and_left_out(self):
        files = {"README.md": "# Mine\n\nWritten by the owner.\n", ".gitignore": "*.log\n"}
        repo = self.repository(files=files)
        _, text, _ = self.run_init(repo, ["1", "", "y"])
        for name, content in files.items():
            self.assertEqual((repo / name).read_text(), content, f"{MARK} {name} is kept as it is")
            self.assertIn(f"{name} exists and is kept", text, f"{MARK} {name} is left out of the list\n{text}")
        self.assertTrue((repo / "src/words.py").is_file(), f"{MARK} the rest of the starter is written")

    def test_a_kept_document_that_is_a_folder_stops_the_starter_before_anything_is_written(self):
        repo = self.repository()
        (repo / "README.md").mkdir()  # a folder where the document should be
        before = self.files(repo)
        with self.assertRaises(VerrunError):  # as init does today for a README.md that is a folder
            self.run_init(repo, ["1"])
        self.assertEqual(self.outside_verrun(repo), [name for name in before if not name.startswith(".verrun/")],
                         f"{MARK} no starter is written")

    def test_an_ignored_starter_file_on_disk_stops_the_starter_and_is_named(self):
        cases = (("1", "src/words.py"), ("1", "tests/test_words.py"), ("2", "pom.xml"),
                 ("2", "src/main/java/demo/Words.java"))
        for choice, name in cases:
            with self.subTest(name=name):
                ignore = f"{name}\n"
                repo = self.repository(parent=self.folder / name.replace("/", "-"),
                                       files={".gitignore": ignore, name: "synthetic\n"})
                before = self.files(repo)
                _, text, asked = self.run_init(repo, [choice])
                self.assertNotIn(DRAFT_QUESTION, asked[0], f"{MARK} the repository still counts as empty\n{text}")
                self.assertIn(name, text, f"{MARK} the message names {name}\n{text}")
                self.assertFalse(any(CONFIRM in question for question in asked), f"{MARK} no confirmation")
                self.assertFalse(any(AGENTS_QUESTION in question for question in asked), f"{MARK} no more questions")
                self.assertEqual(self.outside_verrun(repo), before, f"{MARK} no starter is written")
                self.assertEqual((repo / ".gitignore").read_text(), ignore, f"{MARK} .gitignore is kept")


class WriteSafetyTest(Starter):
    def test_a_parent_symlink_made_while_the_files_are_shown_does_not_redirect_creation(self):
        repo = self.repository(files={"README.md": "# Words\n"})
        outside = self.folder / "outside"
        outside.mkdir()
        before = self.files(repo)

        def redirect():
            (repo / "src").symlink_to(outside, target_is_directory=True)
            return "y"

        try:
            _, text, _ = self.run_init(repo, ["1", "", redirect])
        except (VerrunError, OSError) as error:
            text = f"refused: {error}"
        self.assertEqual(sorted(path.name for path in outside.rglob("*")), [],
                         f"{MARK} nothing is created outside the repository\n{text}")
        left = [name for name in self.files(repo) if name != "src" and not name.startswith(".verrun/")]
        self.assertEqual(left, before, f"{MARK} no starter file is left after the refusal\n{text}")
        self.assertEqual((repo / "README.md").read_text(), "# Words\n", f"{MARK} README.md is kept")

    def test_a_late_starter_file_collision_aborts_and_removes_what_this_run_created(self):
        readme = "# Words\n"
        repo = self.repository(files={"README.md": readme})
        late = "synthetic late file\n"
        real = initialize.create_only

        def racing(path, data, *args, **kwargs):
            target = Path(path)
            if target.as_posix().endswith("tests/test_words.py") and not target.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(late)
            return real(path, data, *args, **kwargs)

        with patch.object(initialize, "create_only", racing):
            try:
                _, text, _ = self.run_init(repo, ["1", "", "y"])
            except VerrunError as error:
                text = f"refused: {error}"
        self.assertEqual((repo / "tests/test_words.py").read_text(), late,
                         f"{MARK} the file that appeared late is kept as it is\n{text}")
        self.assertFalse((repo / "src/words.py").exists(), f"{MARK} the file this run created is removed\n{text}")
        for name in ("AGENTS.md", ".gitignore"):
            self.assertFalse((repo / name).exists(), f"{MARK} {name} is not written after the collision\n{text}")
        self.assertEqual((repo / "README.md").read_text(), readme, f"{MARK} README.md is kept")
        self.assertIn("tests/test_words.py", text, f"{MARK} the colliding file is named\n{text}")
        self.assertNotIn(COMMIT_LINE, text, f"{MARK} no commit lines after an aborted starter\n{text}")

    def test_a_kept_empty_document_is_left_intact_and_no_draft_is_offered(self):
        cases = (("README.md", ["1", "", "y"]), ("AGENTS.md", ["1", "y"]))
        for name, answers in cases:
            with self.subTest(name=name):
                repo = self.repository(parent=self.folder / f"empty-{name}", files={name: ""})
                _, text, asked = self.run_init(repo, answers)
                self.assertTrue((repo / "src/words.py").is_file(), f"{MARK} the starter is written\n{text}")
                self.assertEqual((repo / name).read_bytes(), b"", f"{MARK} the empty {name} is kept intact")
                self.assertIn(f"{name} exists and is kept", text, f"{MARK} {name} is left out of the list\n{text}")
                self.assertFalse(any(DRAFT_QUESTION in question for question in asked),
                                 f"{MARK} no model draft is offered on the starter path\n{text}")
                self.assertNotIn("Verrun replaces an empty file", text,
                                 f"{MARK} the empty {name} is not offered for replacement\n{text}")


class CommitLinesTest(Starter):
    def test_no_commit_lines_when_the_repository_has_a_commit(self):
        repo = self.repository(files={"README.md": "# Words\n"})
        self.commit(repo, "Synthetic start")
        _, text, _ = self.run_init(repo, ["1", "", "y"])
        self.assertTrue((repo / "src/words.py").is_file(), f"{MARK} the starter is written\n{text}")
        self.assertNotIn(COMMIT_LINE, text, f"{MARK} no commit lines when a commit exists\n{text}")

    def test_no_commit_lines_after_declining(self):
        repo = self.repository(files={"README.md": "# Words\n"})
        _, text, _ = self.run_init(repo, ["1", "", "n"])
        self.assertNotIn(COMMIT_LINE, text, f"{MARK} no commit lines when nothing was written\n{text}")
        self.assertNotIn("git add --interactive", text, f"{MARK} no add line when nothing was written\n{text}")


if __name__ == "__main__":
    unittest.main()
