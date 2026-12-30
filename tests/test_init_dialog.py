"""What verrun init says around its questions: what each answer does, what Enter means and what comes next.

The tests run init's steps in this process, in temporary Git repositories with synthetic content and with standard
output as a terminal of a fixed width. No build, model, network or provider CLI is started: run= fails when called.
"""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
import tomllib
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))  # verrun, as init_support puts it

from init_support import at_screen, python_repository  # noqa: E402
from verrun import init_display, initialize, onboarding, proposal_runtime, ui  # noqa: E402
from verrun.core import Blocked  # noqa: E402
from verrun.init_dialog import Checks  # noqa: E402
from verrun.initialize import settings_now  # noqa: E402
from verrun.proposal import propose_all  # noqa: E402
from verrun.technologies import discover  # noqa: E402

SAVE = "Save these build checks?"
SETUP = "Continue to setup now?"


def flat(text):
    """The words of a wrapped text in one line, to read them whatever the width."""
    return " ".join(text.split())


def after_last_answer(shown):
    """What was shown after the last typed answer."""
    return shown.rsplit("  > ", 1)[1].partition("\n")[2]


def in_this_process(root, names, tracked):
    """The installed recognisers without the process of their own that init gives them, which takes most of the time
    here. test_proposal.py and the decisions below go through the real one."""
    return propose_all(root, names, lambda name: initialize.text_of(root, name, initialize.LIMITS["document"]), tracked)


class Repository(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name).resolve()
        self.enterContext(patch.object(initialize, "run_proposals", in_this_process))

    def python(self, name="calc", *, readme="# calc\n", agents="# Agents\n"):
        return python_repository(self.folder / name, readme=readme, agents=agents)

    def shared(self, repo):
        return repo / initialize.SHARED

    def empty(self, name="empty", files=None):
        repo = self.folder / name
        repo.mkdir()
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        for path, content in (files or {}).items():
            (repo / path).parent.mkdir(parents=True, exist_ok=True)
            (repo / path).write_text(content)
        return repo

    def files(self, repo):
        return sorted(path.relative_to(repo).as_posix() for path in repo.rglob("*")
                      if path.is_file() and ".git" not in path.relative_to(repo).parts[:1])

    def never(self, *args, **options):
        self.fail(f"init started a command: {args!r}")

    def init(self, repo, answers, **options):
        """init as a terminal runs it, up to the setup question. Returns the exit code, everything shown and the text
        before each question."""
        return at_screen(self.handled(lambda ask: initialize.init(repo, ask=ask, run=self.never, chain=True)),
                         answers, **options)

    def whole(self, repo, answers, **options):
        """init and then the setup question, as main goes from one to the other. The result is the exit code of init
        and whether setup would start."""
        def typed(ask):
            code = initialize.init(repo, ask=ask, run=self.never, chain=True)
            return code, initialize.continue_to_setup(repo, initialize.ENGINE, ask)
        return at_screen(self.handled(typed), answers, **options)

    def handled(self, action):
        """action, where an interrupted question that init leaves to its caller fails the test and not the test run."""
        def run(ask):
            try:
                return action(ask)
            except (KeyboardInterrupt, EOFError) as error:
                self.fail(f"{type(error).__name__} left init without a word about what was saved")
        return run

    def offer(self, repo, answers, **options):
        """The build checks question alone. Returns the decision, everything shown and the text before each question."""
        return at_screen(lambda ask: initialize.offer_checks(repo, ask, print), answers, **options)


class EnterInWordsTest(unittest.TestCase):
    """ui.ask_yes_no with the words a question has for Enter."""

    def test_the_words_stand_beside_the_question_instead_of_yes_or_no(self):
        _, shown, _ = at_screen(lambda ask: ui.ask_yes_no(ask, "Save?", enter="not now"), [("Save?", "")])
        self.assertIn("? Save? [y/N]:  (Enter = not now)  >", shown)
        self.assertNotIn("Enter = No", shown)

    def test_the_words_change_no_answer(self):
        for default in (False, True):
            for answer, expected in (("", default), ("y", True), ("n", False)):
                with self.subTest(default=default, answer=answer):
                    result, _, _ = at_screen(
                        lambda ask: ui.ask_yes_no(ask, "Save?", default=default, enter="not now"), [("Save?", answer)])
                    self.assertIs(result, expected)

    def test_an_answer_that_is_not_understood_repeats_the_same_words(self):
        result, shown, before = at_screen(lambda ask: ui.ask_yes_no(ask, "Save?", enter="not now"),
                                          [("Save?", "hm"), ("Save?", "y")])
        self.assertIs(result, True)
        self.assertEqual(before[1].strip(), "↳ Answer y or n (Enter = not now).")
        self.assertEqual(shown.count("(Enter = not now)  >"), 2)


class ViewFirstTest(unittest.TestCase):
    """ui.ask_yes_no where v shows more about what is asked."""

    def ask(self, answers, **options):
        self.views = 0

        def view():
            self.views += 1
            print("the whole text")

        return at_screen(lambda ask: ui.ask_yes_no(ask, "Save?", enter="not now", view=view, **options), answers)

    def test_v_shows_more_and_the_question_comes_again_without_using_up_an_attempt(self):
        answers = [("Save? [y/N/v]", answer) for answer in ("v", "V", "hm", "view", "hm", "y")]
        result, shown, before = self.ask(answers)
        self.assertIs(result, True)
        self.assertEqual(self.views, 3)
        self.assertEqual(before[1].strip(), "the whole text")
        self.assertIn("Answer y, n or v (Enter = not now).", shown)

    def test_reading_more_is_no_answer(self):
        for last, expected in (("", False), ("n", False), ("y", True)):
            with self.subTest(last=last):
                result, _, _ = self.ask([("Save?", "v"), ("Save?", last)])
                self.assertIs(result, expected)

    def test_v_is_offered_and_understood_only_where_there_is_more_to_show(self):
        result, shown, _ = at_screen(lambda ask: ui.ask_yes_no(ask, "Save?"), [("Save? [y/N]:", "v"), ("Save?", "")])
        self.assertIs(result, False)
        self.assertIn("Answer y or n (Enter = no).", shown)

    def test_going_back_stays_an_answer_beside_it(self):
        result, shown, _ = self.ask([("Save? [y/N/v/b]", "hm"), ("Save?", "b")], allow_back=True)
        self.assertIsNone(result)
        self.assertIn("Answer y, n, v or b (Enter = not now).", shown)


class ChecksAnswersTest(Repository):
    """The build checks question says what y and Enter do, and does it."""

    def test_the_effect_of_each_answer_stands_right_above_the_question(self):
        repo = self.python()
        _, _, before = self.offer(repo, [(SAVE, "")])
        rows = before[0].rstrip().splitlines()[-3:]
        self.assertEqual(rows[:2], [
            "  y or yes  Save in .verrun/verrun.toml for code tasks. No build starts now.",
            "  n, Enter  Not now. Saves a reading-only setup there instead, without build checks."])
        self.assertRegex(rows[2], r"^  v +View the whole file first, \d+ lines\.$")

    def test_a_saved_reading_only_setup_is_said_to_stay_and_stays(self):
        repo = self.python()
        initialize.prepare_settings(repo, initialize.ENGINE, lambda _: None)
        saved = self.shared(repo).read_bytes()
        decision, _, before = self.offer(repo, [(SAVE, "")])
        self.assertFalse(decision)
        self.assertIn("  n, Enter  Not now. Your reading-only setup stays as it is.\n", before[0])
        self.assertEqual(self.shared(repo).read_bytes(), saved)

    def test_only_yes_saves_the_checks_and_nothing_is_there_while_the_question_waits(self):
        for answer, saved in (("", False), ("n", False), ("y", True), ("yes", True)):
            with self.subTest(answer=answer):
                repo = self.python(f"calc-{answer or 'enter'}")

                def look():
                    self.assertFalse(self.shared(repo).exists())
                    self.assertFalse((repo / "build").exists())
                    return answer

                decision, _, _ = self.offer(repo, [(SAVE, look)])
                self.assertIs(bool(decision), saved)
                self.assertEqual(self.shared(repo).exists(), saved)
                self.assertFalse((repo / "build").exists(), "no build was started")

    def test_answers_that_are_not_understood_end_as_not_now(self):
        repo = self.python()
        decision, shown, _ = self.offer(repo, [(SAVE, "ja"), (SAVE, "ok"), (SAVE, "save")])
        self.assertFalse(decision)
        self.assertFalse(self.shared(repo).exists())
        self.assertEqual(shown.count("Answer y, n or v (Enter = not now)."), 2)

    def test_a_no_is_answered_with_what_it_means_for_the_repository(self):
        repo = self.python()
        _, shown, _ = self.offer(repo, [(SAVE, "n")])
        after = flat(after_last_answer(shown))
        self.assertEqual("Build checks left for later. Until they are saved, Verrun can only read this repository "
                         "and draft documents.", after)

    def test_the_rows_keep_to_a_narrow_window(self):
        repo = self.python()
        _, _, before = self.offer(repo, [(SAVE, "")], columns=50)
        start = next(index for index, line in enumerate(before[0].splitlines()) if line.startswith("  y "))
        rows = before[0].rstrip().splitlines()[start:]
        self.assertLessEqual(max(map(len, rows)), 50, rows)
        self.assertIn("Saves a reading-only setup there instead, without build checks.", flat("\n".join(rows)))


class SummaryFirstTest(Repository):
    """At a terminal the question comes after a short summary of the proposal. The whole file is one key away."""

    def proposal(self, repo):
        names = initialize.candidates(repo)
        return initialize.run_proposals(repo, names, initialize.tracked(repo))[0]["text"]

    def as_shown(self, text):
        return "\n".join("    " + line for line in text.splitlines())

    def test_the_file_is_not_printed_before_the_question_and_its_size_and_place_are_named(self):
        repo = self.python()
        text = self.proposal(repo)
        _, _, before = self.offer(repo, [(SAVE, "")])
        self.assertNotIn("schema_version", before[0])
        self.assertNotIn("[[quality.checks]]", before[0])
        size = len(text.splitlines())
        self.assertIn("File          .verrun/verrun.toml  ·  shared through Git\n", before[0])
        self.assertIn(f"View the whole file first, {size} lines.", before[0])
        summary = before[0][before[0].index("Proposed checks"):]
        self.assertLess(len(summary.splitlines()), 24, "the summary and the answers fit in one small window")

    def test_v_shows_exactly_what_a_yes_saves_and_then_asks_again(self):
        repo = self.python()

        def look():
            self.assertFalse(self.shared(repo).exists(), "reading the file is no yes")
            return "y"

        decision, _, before = self.offer(repo, [(SAVE, "v"), (SAVE, look)])
        self.assertTrue(decision)
        self.assertIn(self.as_shown(self.shared(repo).read_text()), before[1])
        self.assertIn("  n, Enter  Not now.", before[1], "the answers are repeated below the long file")

    def test_enter_after_reading_the_file_saves_nothing(self):
        repo = self.python()
        decision, _, _ = self.offer(repo, [(SAVE, "v"), (SAVE, "")])
        self.assertFalse(decision)
        self.assertFalse(self.shared(repo).exists())

    def test_verbose_shows_the_whole_file_at_once(self):
        repo = self.python()
        text = self.proposal(repo)
        _, _, before = at_screen(lambda ask: initialize.offer_checks(repo, ask, print, verbose=True),
                                 [("Save these build checks? [y/N]:", "")])
        self.assertIn(self.as_shown(text), before[0])

    def test_a_yes_in_the_command_and_a_ci_log_show_the_whole_file(self):
        for name, accept, environment, answers in (("flag", True, {}, []),
                                                   ("ci", False, {"CI": "true"}, [("[y/N]:", "")])):
            with self.subTest(name):
                repo = self.python(name)
                text = self.proposal(repo)
                _, shown, _ = at_screen(lambda ask: initialize.offer_checks(repo, ask, print, accept), answers,
                                        environment=environment)
                self.assertIn(self.as_shown(text), shown)

    def test_the_summary_names_every_command_every_copied_path_and_what_counts_as_source(self):
        for module in discover()[1]:
            with self.subTest(module.STARTER):
                repo = self.folder / "-".join(module.STARTER.split()).lower()
                repo.mkdir()
                subprocess.run(["git", "init", "-q", str(repo)], check=True)
                choices = [module.STARTER_SUBJECT, ()] if hasattr(module, "STARTER_SUBJECT") else []
                for path, content in module.starter(repo.name, "", *choices)[1].items():
                    (repo / path).parent.mkdir(parents=True, exist_ok=True)
                    (repo / path).write_text(content)
                _, _, before = self.offer(repo, [(SAVE, "v"), (SAVE, "")])
                shown = flat(before[0])
                data = tomllib.loads(before[1].partition("\n  y or yes  ")[0])
                commands = [value for table in data["quality"].values() for value in found_commands(table)]
                self.assertGreaterEqual(len(commands), 3, "a check, a single test and the diff check at least")
                for argv in commands:
                    self.assertIn(shlex.join(argv), shown)
                for path in (*data["workspace"]["files"], *data["workspace"]["prefixes"],
                             *data["classification"]["production_directories"],
                             *data["classification"]["test_directories"],
                             *data["classification"].get("test_patterns", []),
                             *data["classification"]["documentation_files"]):
                    self.assertIn(path, shown)
                self.assertIn("Files named .env* are never copied.", shown)

    def test_a_long_command_wraps_between_words_in_a_narrow_window(self):
        argv = ["mvn", "-B", "-ntp", "-Dkotlin.compiler.daemon=false", "-Dsurefire.failIfNoSpecifiedTests=false", "clean"]
        _, shown, _ = at_screen(lambda ask: print(init_display.checks("file.toml", {"checks": [{"argv": argv}]})), [],
                                columns=50)
        self.assertIn(shlex.join(argv), flat(shown))
        self.assertLessEqual(max(map(len, shown.splitlines())), 50, shown)


class EndingTest(Repository):
    """The end of init follows the answer: a no is no error, and the next command fits what is saved."""

    def setUp(self):
        super().setUp()
        self.verrun = initialize.command(self.folder)

    def commands(self, text):
        return [line.strip() for line in text.splitlines() if line.startswith(f"    {self.verrun} ")]

    def test_not_now_ends_calmly_with_what_waits_and_how_to_come_back(self):
        for answer in ("", "n"):
            with self.subTest(answer=answer):
                result, shown, _ = self.whole(self.python(f"calc-{answer or 'enter'}"), [(SAVE, answer), (SETUP, answer)])
                end = shown.rpartition(SAVE)[2]
                self.assertEqual(result, (0, False))
                self.assertIn("Documentation and personal settings are ready.", end)
                self.assertIn("It needs the build checks you left for later.", flat(end))
                self.assertIn("✓ Init complete · reading only, build checks left for later\n", end)
                self.assertIn("Run init again when you want to save them.\n", end)
                self.assertEqual(self.commands(end), [f"{self.verrun} init"], "once, after the last answer")
                self.assertIn(".verrun/verrun.toml        ·  reading only · no build checks", end)
                for alarm in ("⚠", "✗", "missing", "incomplete", "Context only", "aborted", "Not accepted"):
                    self.assertNotIn(alarm, end)

    def test_the_way_back_works_and_replaces_the_reading_only_setup(self):
        repo = self.python()
        self.init(repo, [(SAVE, "")])
        self.assertTrue(initialize.context_only(repo))
        code, shown, before = self.init(repo, [(SAVE, "y")])
        self.assertEqual(code, 0)
        self.assertIn("Your reading-only setup stays as it is.", before[0])
        self.assertFalse(initialize.context_only(repo))
        self.assertIn("✓ Init complete · .verrun/verrun.toml written\n", after_last_answer(shown))

    def test_the_reading_only_file_says_what_is_missing_and_blames_no_project(self):
        repo = self.python()
        self.init(repo, [(SAVE, "")])
        saved = self.shared(repo).read_text()
        self.assertIn("# It cannot run a complete task here yet: no build checks are saved. verrun init proposes them.\n",
                      saved)
        self.assertNotIn("not supported", saved)

    def test_one_command_covers_the_checks_and_the_documents_left_for_later(self):
        repo = self.python(readme=None, agents=None)
        result, shown, _ = self.whole(repo, [(SAVE, ""), ("Draft now or write yourself?", ""), (SETUP, "")])
        end = shown.rpartition("Draft now or write yourself?")[2]
        self.assertEqual(result, (0, False), "Enter at every question ends init without setup")
        self.assertTrue(initialize.context_only(repo))
        self.assertEqual(self.commands(end), [f"{self.verrun} init"])
        self.assertIn("Write README.md and AGENTS.md yourself, or run init again for a draft.", flat(end))

    def test_an_unrecognised_build_gets_the_reason_and_not_an_answer_nobody_gave(self):
        repo = self.empty(files={"main.c": "int main(void) { return 0; }\n", "README.md": "# C\n", "AGENTS.md": "# C\n"})
        code, shown, _ = self.init(repo, [])
        self.assertEqual(code, 0)
        self.assertIn("No build and test checks are proposed for this repository: no installed technology", flat(shown))
        self.assertIn("⚠ Context only · build checks missing\n", shown)
        self.assertIn("When the reason given above is solved, run init again to configure checks.", flat(shown))
        self.assertNotIn("for later", shown)

    def test_an_empty_repository_is_told_what_comes_first(self):
        repo = self.empty()
        code, shown, _ = self.init(repo, [("Your choice", ""), ("Draft now or write yourself?", "")])
        self.assertEqual(code, 0)
        self.assertIn("There is nothing to build or test here yet, so no build checks are proposed.", flat(shown))
        self.assertIn("✓ Init complete · reading only, nothing to build yet\n", shown)
        self.assertIn("When you have added code and tests, run init again to configure checks.", flat(shown))
        self.assertNotIn("recognises", shown)
        self.assertNotIn("⚠", shown)

    def test_saved_permissions_promise_no_more_than_that_they_are_configured(self):
        repo = self.python()
        _, shown, _ = self.init(repo, [(SAVE, "y")])
        self.assertIn("Verrun can run complete tasks in this repository once setup has checked your providers and saved "
                      "your consents, and the repository has a first commit to start from.", flat(shown))
        subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(repo), "-c", "user.name=T", "-c", "user.email=t@example.invalid", "-c",
                        "commit.gpgsign=false", "commit", "-q", "-m", "First"], check=True)
        _, shown, _ = self.init(repo, [])
        self.assertIn("once setup has checked your providers and saved your consents.", flat(shown))
        local = repo / onboarding.LOCAL_FILE
        local.write_text("[verrun]\nsubscription_confirmed = true\nclaude_authorized = true\n")
        self.assertFalse(initialize.setup_needed(repo, initialize.ENGINE))
        _, shown, _ = self.init(repo, [])
        self.assertIn("Build checks and permissions are configured.\n", shown, "init has checked no sign-in")
        self.assertNotIn("can run complete tasks", shown)

    def test_everything_after_the_answer_breaks_between_words_in_a_narrow_window(self):
        for answer in ("n", "y"):
            with self.subTest(answer=answer):
                _, shown, _ = self.init(self.python(f"calc-{answer}"), [(SAVE, answer)], columns=50)
                end = after_last_answer(shown)
                wide = [line for line in end.splitlines() if len(line) > 50 and line.strip() != f"{self.verrun} init"]
                self.assertEqual(wide, [])
        self.assertIn("✓ Init complete · .verrun/verrun.toml written\n", end)

    def test_the_closing_status_keeps_its_words_and_its_mark_when_it_is_broken(self):
        _, shown, _ = self.init(self.python(), [(SAVE, "n")], columns=50)
        self.assertIn("✓ Init complete · reading only, build checks left\n  for later\n", shown)

    def test_a_no_to_the_starter_changes_nothing_and_is_no_failure(self):
        repo = self.empty()
        code, shown, _ = self.init(repo, [("Your choice", "1"), ("What should agents know", ""), ("Create these files?", "")])
        end = after_last_answer(shown)
        self.assertEqual(code, 1, "a chained command still stops: nothing is set up")
        self.assertEqual(self.files(repo), [])
        self.assertIn("No starter was written. Nothing in this repository was changed.", flat(end))
        self.assertEqual(self.commands(end), [f"{self.verrun} init"])
        self.assertIn("exit code 1", flat(end), "some terminals mark that exit code as a failure")
        for alarm in ("⚠", "✗", "aborted"):
            self.assertNotIn(alarm, end)

    def test_where_nobody_can_answer_the_advice_is_to_decide_and_not_to_add_files(self):
        lines = []
        with redirect_stdout(StringIO()):
            code = initialize.init(self.python(), ask=None, run=self.never, out=lines.append)
        text = "\n".join(lines)
        self.assertEqual(code, 0)
        self.assertIn("Run init in a terminal to decide on the proposed build checks.", flat(text))
        self.assertNotIn("missing build files", text)
        self.assertTrue(text.endswith(f"Next\n    {self.verrun} setup"), text[-200:])

    def test_an_exit_code_1_for_missing_documents_never_follows_the_word_complete(self):
        """Without a terminal no setup question follows, so the closing line has to fit the exit code itself."""
        for name, documents, code, closing in (
                ("without", {}, 1, "⚠ Init incomplete · documentation still missing"),
                ("with", {"README.md": "# New\n", "AGENTS.md": "# Rules\n"}, 0,
                 "✓ Init complete · reading only, nothing to build yet")):
            with self.subTest(name):
                lines = []
                with redirect_stdout(StringIO()):
                    result = initialize.init(self.empty(name, documents), ask=None, run=self.never, out=lines.append)
                text = "\n".join(lines)
                self.assertEqual(result, code)
                self.assertIn(closing + "\n", text)
                self.assertEqual("Init complete" in text, code == 0)
                self.assertIn("When you have added code and tests, run init again to configure checks.", flat(text))


class SetupQuestionTest(Repository):
    """The last question: what setup does here, what Enter does, and the one command that fits after a no."""

    def state(self, name):
        """A repository as init leaves it. checks: saved, consents missing. ready: both saved. reading: no checks."""
        repo = self.python(name)
        if name != "reading":
            found = initialize.run_proposals(repo, initialize.candidates(repo), initialize.tracked(repo))
            initialize.create_only(self.shared(repo), found[0]["text"].encode())
        with redirect_stdout(StringIO()):
            initialize.prepare_settings(repo, initialize.ENGINE, print)
        if name == "ready":
            (repo / onboarding.LOCAL_FILE).write_text(
                "[verrun]\nsubscription_confirmed = true\nclaude_authorized = true\n")
        return repo

    def ask(self, repo, *answers, **options):
        return at_screen(lambda ask: initialize.continue_to_setup(repo, initialize.ENGINE, ask),
                         [(SETUP, answer) for answer in answers], **options)

    def commands(self, text):
        return [line.strip() for line in text.splitlines() if line.startswith("    ")]

    def test_the_question_says_what_setup_does_here_and_what_enter_does(self):
        for name, about, question in (
                ("checks", "Setup checks sign-in and asks for missing permissions. Enter here only opens setup. "
                           "No model is called.", "? Continue to setup now? [Y/n]:  (Enter = go to setup)  >"),
                ("ready", "Your consents are saved already. Setup can change them, your providers and your models.",
                 "? Continue to setup now? [y/N]:  (Enter = finish)  >"),
                ("reading", "Without build checks, setup only saves a provider, a model and your consents for drafts.",
                 "? Continue to setup now? [y/N]:  (Enter = stop here)  >")):
            with self.subTest(name):
                _, shown, before = self.ask(self.state(name), "n")
                self.assertEqual(flat(before[0]), about)
                self.assertIn(question, shown)

    def test_enter_goes_on_only_where_setup_is_what_comes_next(self):
        for name, goes_on in (("checks", True), ("ready", False), ("reading", False)):
            with self.subTest(name):
                self.assertIs(self.ask(self.state(name), "")[0], goes_on)

    def test_yes_reaches_setup_from_every_state(self):
        for name in ("checks", "ready", "reading"):
            with self.subTest(name):
                self.assertIs(self.ask(self.state(name), "y")[0], True)

    def test_a_no_ends_calmly_with_the_one_command_that_fits(self):
        for name, said, command in (
                ("checks", "Setup left for later. A task needs it first, so init ends with exit code 1.", "setup"),
                ("ready", "Your saved setup is unchanged.", "check"),
                ("reading", "Setup was not started. No task can run here yet, so init ends with exit code 1.", "init")):
            with self.subTest(name):
                repo = self.state(name)
                went_on, shown, _ = self.ask(repo, "n")
                end = after_last_answer(shown)
                self.assertIs(went_on, False)
                self.assertTrue(flat(end).startswith(said), end)
                self.assertEqual(self.commands(end), [f"{initialize.command(repo)} {command}"])
                for alarm in ("⚠", "✗", "incomplete", "aborted"):
                    self.assertNotIn(alarm, end)
                self.assertEqual("exit code 1" in end, initialize.setup_needed(repo, initialize.ENGINE),
                                 "main ends with 1 exactly where a consent is missing")

    def test_saved_consents_without_build_checks_end_well_and_lead_back_to_init(self):
        repo = self.state("reading")
        (repo / onboarding.LOCAL_FILE).write_text(
            "[init]\nprovider = \"codex\"\nmodel = \"m\"\n[verrun]\nsubscription_confirmed = true\n")
        self.assertFalse(initialize.setup_needed(repo, initialize.ENGINE))
        _, shown, _ = self.ask(repo, "")
        self.assertTrue(flat(after_last_answer(shown)).startswith("Your saved setup is unchanged."), shown)
        self.assertEqual(self.commands(after_last_answer(shown)), [f"{initialize.command(repo)} init"])

    def test_ctrl_c_and_ctrl_d_keep_what_init_saved_and_say_so(self):
        for name, command in (("checks", "setup"), ("ready", "check"), ("reading", "init")):
            repo = self.state(name)
            before = {path: (repo / path).read_bytes() for path in self.files(repo)}
            for error in (KeyboardInterrupt, EOFError):
                with self.subTest(name, error=error.__name__):
                    def stopped(ask):
                        with self.assertRaises(SystemExit) as ended:
                            initialize.continue_to_setup(repo, initialize.ENGINE, ask)
                        return ended.exception.code

                    code, shown, _ = at_screen(self.handled(stopped), [(SETUP, error)])
                    self.assertEqual(code, 130, "the shell still sees an interrupted command")
                    self.assertIn("Setup was not started. What init saved is kept.", flat(shown))
                    self.assertEqual(self.commands(shown), [f"{initialize.command(repo)} {command}"])
                    self.assertNotIn("aborted", shown)
                    self.assertEqual({path: (repo / path).read_bytes() for path in self.files(repo)}, before)

    def test_saved_checks_lead_on_to_setup_with_enter(self):
        (code, goes_on), shown, _ = self.whole(self.python(), [(SAVE, "y"), (SETUP, "")])
        self.assertEqual((code, goes_on), (0, True))
        self.assertIn("(Enter = go to setup)", shown)


class ChoiceOfBuildTest(Repository):
    """Where several builds match, the question holds only the ones that can verify the repository."""

    def mixed(self, name="shop", *, app="<project/>", files=None):
        """A Maven module with a Kotlin test, beside Python code with tests of its own."""
        return self.empty(name, {
            "pom.xml": "<project><modules><module>app</module></modules></project>\n", "app/pom.xml": app + "\n",
            "app/src/main/kotlin/Price.kt": "class Price\n", "app/src/test/kotlin/PriceTest.kt": "class PriceTest\n",
            "src/pricing.py": "price = 42\n", "tests/test_pricing.py": "import unittest\n",
            "README.md": "# Shop\n", "AGENTS.md": "# Shop\n", **(files or {})})

    def test_a_build_that_cannot_verify_the_repository_is_named_and_not_offered(self):
        decision, shown, before = self.offer(self.mixed(), [(SAVE, "n")])
        self.assertIs(decision, Checks.LATER)
        self.assertTrue(flat(before[0]).startswith(
            "Not offered: a Python project tested with unittest. It cannot verify the repository, because it leaves out "
            "test reports that another build here requires. Proposed build and test checks · this looks like a Maven "
            "project"),
            before[0])
        self.assertNotIn("Choose a proposal", shown)

    def test_a_yes_saves_the_one_that_can(self):
        repo = self.mixed()
        self.assertIs(self.offer(repo, [(SAVE, "y")])[0], Checks.SAVED)
        self.assertEqual(tomllib.loads(self.shared(repo).read_text())["quality"]["modules"], ["app"])

    def test_the_choice_remains_between_builds_that_all_can(self):
        repo = self.python()
        (repo / "pyproject.toml").write_text('[tool.pytest.ini_options]\ntestpaths = ["tests"]\n')
        decision, shown, before = self.offer(repo, [("Choose a proposal (1-2 or name, Enter to skip):", "2"), (SAVE, "y")])
        self.assertIs(decision, Checks.SAVED)
        self.assertNotIn("Not offered", shown)

    def test_skipping_the_choice_is_the_same_decision_as_not_now_and_gets_the_same_reply(self):
        repo = self.python()
        (repo / "pyproject.toml").write_text('[tool.pytest.ini_options]\ntestpaths = ["tests"]\n')
        replies = []
        for answers in ([("Choose a proposal", "")], [("Choose a proposal", "1"), (SAVE, "")]):
            decision, shown, _ = self.offer(repo, answers)
            self.assertIs(decision, Checks.LATER)
            replies.append(shown.rpartition(": " if len(answers) == 1 else "  > ")[2].strip())
        self.assertEqual(replies[0], replies[1])
        self.assertTrue(replies[0].startswith("Build checks left for later."), replies[0])

    def test_no_question_is_asked_where_none_of_them_can(self):
        failsafe = ("<project><build><plugins><plugin><artifactId>maven-failsafe-plugin</artifactId><configuration>"
                    "<skipITs>true</skipITs></configuration><executions><execution><goals><goal>integration-test</goal>"
                    "<goal>verify</goal></goals></execution></executions></plugin></plugins></build></project>")
        repo = self.mixed(app=failsafe, files={"app/src/test/kotlin/PriceIT.kt": "class PriceIT\n",
                                               "pyproject.toml": '[tool.pytest.ini_options]\ntestpaths = ["tests"]\n'})
        decision, shown, _ = self.offer(repo, [])
        self.assertIs(decision, Checks.NONE)
        self.assertIn("These checks cannot verify the repository.", flat(shown))

    def test_a_yes_in_the_command_still_needs_the_choice_to_be_made_by_hand(self):
        repo = self.mixed()
        with self.assertRaisesRegex(Blocked, "cannot choose between multiple proposals"):
            initialize.offer_checks(repo, None, lambda _: None, accept=True)
        decision, _, _ = at_screen(lambda ask: initialize.offer_checks(repo, ask, print, accept=True),
                                   [("Choose a proposal", "")])
        self.assertIs(decision, Checks.LATER)
        self.assertFalse(self.shared(repo).exists())


class InterruptedTest(Repository):
    """Ctrl-C or Ctrl-D at the build checks question: nothing was saved, and init says so."""

    def test_a_fresh_repository_and_a_reading_only_one_are_left_as_they_were(self):
        for reading_only in (False, True):
            for error in (KeyboardInterrupt, EOFError):
                with self.subTest(reading_only=reading_only, error=error.__name__):
                    repo = self.python(f"calc-{reading_only}-{error.__name__}".lower())
                    if reading_only:
                        with redirect_stdout(StringIO()):
                            initialize.prepare_settings(repo, initialize.ENGINE, print)
                    before = {path: (repo / path).read_bytes() for path in self.files(repo)}
                    code, shown, _ = self.init(repo, [(SAVE, "v"), (SAVE, error)])
                    self.assertEqual(code, 130)
                    self.assertEqual({path: (repo / path).read_bytes() for path in self.files(repo)}, before)
                    self.assertIn("Interrupted. No settings were changed. Run init again to continue.", flat(shown))
                    self.assertIn("✗ Init aborted · nothing saved\n", shown)

    def test_an_unanswered_question_about_the_starter_says_that_none_was_written(self):
        for error in (KeyboardInterrupt, EOFError):
            for answers in ([("Your choice", error)],
                            [("Your choice", "1"), ("What should agents know", ""), ("Create these files?", error)]):
                with self.subTest(error=error.__name__, question=answers[-1][0]):
                    repo = self.empty(f"{error.__name__}-{len(answers)}".lower())
                    code, shown, _ = self.init(repo, answers)
                    self.assertEqual((code, self.files(repo)), (130, []))
                    self.assertIn("Interrupted. No starter was written.\n", shown)

    def test_the_files_of_a_starter_written_just_before_are_mentioned(self):
        repo = self.empty()
        code, shown, _ = self.init(repo, [("Your choice", "1"), ("What should agents know", ""),
                                          ("Create these files?", "y"), (SAVE, KeyboardInterrupt)])
        self.assertEqual(code, 130)
        self.assertIn("Interrupted. The starter files are kept. No settings were changed.", flat(shown))
        self.assertTrue((repo / "README.md").is_file())
        self.assertFalse(self.shared(repo).exists())


class MeanwhileTest(Repository):
    """The shared settings can change while init waits for an answer. What someone else did is never undone."""
    OTHERS = b'schema_version = 2\nproject = "theirs"\n# their own checks\n'

    def reading_only(self, name="calc"):
        repo = self.python(name)
        initialize.prepare_settings(repo, initialize.ENGINE, lambda _: None)
        self.assertTrue(initialize.context_only(repo))
        return repo

    def then(self, answer, action, *arguments):
        """An answer that comes after someone did something else in the repository."""
        def reply():
            action(*arguments)
            return answer
        return reply

    def create(self, repo):
        self.shared(repo).parent.mkdir(exist_ok=True)
        self.shared(repo).write_bytes(self.OTHERS)

    def test_a_file_created_after_the_reader_saw_the_whole_proposal_is_kept(self):
        for answers in (("y",), ("v", "y"), ("n",), ("v", "")):
            with self.subTest(answers=answers):
                repo = self.python("-".join(["calc", *answers]) + ".")
                *first, last = answers
                decision, shown, _ = self.offer(repo, [*((SAVE, answer) for answer in first),
                                                       (SAVE, self.then(last, self.create, repo))])
                self.assertEqual(self.shared(repo).read_bytes(), self.OTHERS)
                self.assertIs(decision, Checks.CHANGED)
                self.assertIn(".verrun/verrun.toml was created while init was running. It is kept as it is now, and the "
                              "proposed build checks were not saved.", flat(after_last_answer(shown)))
                self.assertNotIn("Saved", after_last_answer(shown))

    def test_a_reading_only_file_changed_meanwhile_is_not_upgraded(self):
        for answer in ("y", "n"):
            with self.subTest(answer=answer):
                repo = self.reading_only(f"calc-{answer}")
                decision, shown, _ = self.offer(repo, [(SAVE, "v"), (SAVE, self.then(answer, self.create, repo))])
                self.assertEqual(self.shared(repo).read_bytes(), self.OTHERS)
                self.assertIs(decision, Checks.CHANGED)
                self.assertIn(".verrun/verrun.toml was changed while init was running. It is kept as it is now,",
                              flat(after_last_answer(shown)))

    def test_a_reading_only_file_deleted_meanwhile_is_not_put_back_by_any_answer(self):
        for answer in ("y", "n"):
            with self.subTest(answer=answer):
                repo = self.reading_only(f"calc-{answer}")
                left = [name for name in self.files(repo) if name != initialize.SHARED]
                code, shown, _ = self.init(repo, [(SAVE, self.then(answer, self.shared(repo).unlink))])
                self.assertEqual(self.files(repo), left, "neither the checks nor a new reading-only file is written")
                self.assertEqual(code, 1)
                self.assertIn(".verrun/verrun.toml was deleted while init was running. It is not put back, and the "
                              "proposed build checks were not saved.", flat(after_last_answer(shown)))

    def test_leaving_the_choice_of_a_build_undoes_nothing_either(self):
        for before, action, happened in ((self.python, self.create, "created"),
                                         (self.reading_only, self.create, "changed"),
                                         (self.reading_only, lambda repo: self.shared(repo).unlink(), "deleted")):
            with self.subTest(happened):
                repo = before(happened)
                (repo / "pyproject.toml").write_text('[tool.pytest.ini_options]\ntestpaths = ["tests"]\n')
                code, shown, _ = self.init(repo, [("Choose a proposal", self.then("", action, repo))])
                self.assertEqual(settings_now(self.shared(repo)), None if happened == "deleted" else self.OTHERS)
                self.assertEqual(code, 1)
                self.assertIn(f".verrun/verrun.toml was {happened} while init was running.",
                              flat(shown.partition("Enter to skip):")[2]))

    def test_init_stops_there_with_the_command_that_starts_from_what_is_there_now(self):
        repo = self.python()
        code, shown, _ = self.init(repo, [(SAVE, "v"), (SAVE, self.then("y", self.create, repo))])
        self.assertEqual(code, 1, "the setup question and a chained command wait for a new init")
        self.assertEqual([name for name in self.files(repo) if name.startswith(".verrun/")], [initialize.SHARED],
                         "nothing else is written from a proposal that no longer applies")
        end = after_last_answer(shown)
        self.assertIn("Run init again to start from what is there now.", flat(end))
        self.assertTrue(end.endswith(f"    {initialize.command(repo)} init\n"), end)
        self.assertNotIn("Init complete", end)

    def test_a_yes_in_the_command_replaces_no_file_that_appeared_while_the_proposal_was_made(self):
        for before, happened in ((self.python, "created"), (self.reading_only, "changed")):
            with self.subTest(happened):
                repo = before(happened)
                search = initialize.run_proposals

                def slow(*arguments):
                    found = search(*arguments)
                    self.create(repo)
                    return found

                lines = []
                with patch.object(initialize, "run_proposals", slow):
                    code = initialize.init(repo, ask=None, run=self.never, out=lines.append, accept=True)
                self.assertEqual(self.shared(repo).read_bytes(), self.OTHERS)
                self.assertEqual(code, 1)
                self.assertIn(f".verrun/verrun.toml was {happened} while init was running.", flat("\n".join(lines)))


class DocumentsTest(Repository):
    """The missing documents can wait, and no answer to their question is taken as a yes to a model call."""
    DRAFT = "Draft now or write yourself? [d/W]:"

    def reach(self, answers, **documents):
        """init in a repository with saved checks, so that the documents are its only question."""
        repo = self.python(**{"readme": None, "agents": None, **documents})
        names = initialize.candidates(repo)
        self.shared(repo).parent.mkdir()
        self.shared(repo).write_text(initialize.run_proposals(repo, names, initialize.tracked(repo))[0]["text"])
        code, shown, before = self.init(repo, answers)
        return repo, code, shown, before

    def test_the_question_says_that_it_can_wait_and_what_each_answer_starts(self):
        _, _, shown, before = self.reach([(self.DRAFT, "")])
        self.assertEqual(before[0].rstrip().splitlines()[-3:], [
            "README.md and AGENTS.md are missing. You can add them now or later:",
            "  d         Let a model draft both. You approve the call first, and then the text.",
            "  w, Enter  Write them yourself, now or later. No model is called."])
        self.assertIn("[d/W]:  (Enter = write them yourself)  > \n", shown)
        self.assertNotIn("then run init again", shown)

    def test_one_missing_document_is_named_alone(self):
        _, _, shown, before = self.reach([(self.DRAFT, "w")], readme="# calc\n")
        self.assertIn("AGENTS.md is missing. You can add it now or later:", before[0])
        self.assertIn("  d         Let a model draft it. ", before[0])
        self.assertIn("(Enter = write it yourself)", shown)

    def test_a_yes_is_asked_about_and_never_taken_as_a_draft(self):
        repo, code, shown, before = self.reach([(self.DRAFT, "y"), (self.DRAFT, "y")])
        self.assertEqual(code, 0)
        self.assertIn("Answer d (draft now) or w (write yourself).", before[1])
        self.assertIn("Not understood, so it counts as w: write them yourself, now or later.", flat(shown))
        self.assertFalse((repo / "README.md").exists() or (repo / "AGENTS.md").exists())

    def test_the_end_names_what_is_missing_and_what_is_empty(self):
        for documents, status in (({}, "README.md and AGENTS.md are missing."),
                                  ({"readme": "\n", "agents": "\n"}, "README.md and AGENTS.md are empty."),
                                  ({"readme": "\n"}, "README.md and AGENTS.md are missing or empty.")):
            with self.subTest(status):
                self.setUp()
                _, _, shown, _ = self.reach([(self.DRAFT, "")], **documents)
                self.assertIn(status, flat(after_last_answer(shown)))

    def test_ctrl_c_and_ctrl_d_keep_the_settings_and_say_so(self):
        for error in (KeyboardInterrupt, EOFError):
            with self.subTest(error.__name__):
                self.setUp()
                repo, code, shown, _ = self.reach([(self.DRAFT, error)])
                self.assertEqual(code, 130)
                self.assertIn("Nothing was written to your documents.", shown)
                self.assertIn("settings kept", shown)
                self.assertTrue(self.shared(repo).is_file())


class NarrowTest(Repository):
    """Init breaks its own sentences between words where the window is narrower. Files and commands stay whole."""

    def wide(self, shown, columns, whole=()):
        """The lines that the terminal would break in the middle of a word. whole: what is shown word for word."""
        launcher = initialize.command(self.folder)
        return [line for line in shown.splitlines()
                if len(line.rstrip()) > columns and line.strip() not in whole and launcher not in line]

    def commands_of(self, repo):
        """What Verrun would run in the repository, one command a line, from every proposal for it."""
        found = initialize.run_proposals(repo, initialize.candidates(repo), initialize.tracked(repo))
        return [line for item in found for line in item["commands"]]

    def draft(self, columns, *answers):
        """The offer of a draft, from its question to the last answer. The draft comes from no model."""
        repo = self.python(f"calc-{columns}-{len(answers)}", readme=None, agents=None)
        names = initialize.candidates(repo)
        checks = initialize.run_proposals(repo, names, initialize.tracked(repo))[0]["text"]
        initialize.create_only(self.shared(repo), checks.encode())
        profile = {"provider": "codex", "model": "fake-large", "effort": "high"}
        with patch.object(initialize, "choose", lambda *args, **options: (profile, False)), \
                patch.object(initialize, "draft", lambda *args: {"README.md": "# Calc\n", "AGENTS.md": "# Rules\n"}):
            return at_screen(lambda ask: initialize.offer_documents(
                repo, initialize.ENGINE, {}, initialize.discover(repo), ask, self.never, print,
                SimpleNamespace(markdown=print)),
                list(zip(("Draft now", "Run this model call?", "Save README.md and AGENTS.md"), answers)), columns=columns)

    def test_the_text_a_yes_to_a_model_call_is_about(self):
        for columns in (50, 100):
            with self.subTest(columns=columns):
                _, shown, before = self.draft(columns, "d", "n")
                self.assertEqual(self.wide(shown, min(columns, 84)), [])
                self.assertIn("This uses your Codex subscription quota. Paid overages and extra API spending must be off "
                              "in your account; a sign-in cannot show that. Your yes covers this one call.", flat(before[1]))
                self.assertIn("src/calc/__init__.py, .verrun/verrun.toml (", flat(before[1]))

    def test_what_happened_to_the_draft(self):
        for answer, reply in (("n", "Nothing was written. The draft stays in .verrun/local/init/draft.json; init offers it "
                                    "again while the repository is unchanged."),
                              ("y", "README.md and AGENTS.md added to [workspace].files and "
                                    "[classification].documentation_files.")):
            for columns in (50, 100):
                with self.subTest(answer=answer, columns=columns):
                    self.setUp()
                    _, shown, _ = self.draft(columns, "d", "y", answer)
                    self.assertEqual(self.wide(shown, min(columns, 84)), [])
                    self.assertIn(reply, flat(after_last_answer(shown)))

    def test_the_starter_and_the_overview_after_it(self):
        repo = self.empty()
        _, shown, _ = self.init(repo, [("Your choice", "1"), ("What should agents know about this project?", ""),
                                       ("Create these files?", "y"), (SAVE, "y")], columns=50)
        files = {line.strip() for name in self.files(repo) for line in (repo / name).read_text().splitlines()}
        command = f"  Checks        {self.commands_of(repo)[0]}"
        self.assertIn(command + "\n", shown)
        self.assertEqual(self.wide(shown, 50, files | {command.strip()}), [])
        self.assertIn("Documents README.md (present) · AGENTS.md (present)", flat(shown))

    def test_a_command_to_copy_stays_on_one_line_however_long_the_path_to_verrun_is(self):
        found = initialize.discover(self.python())
        for length in (0, 25, 40, 60, 120):
            for columns in (50, 80, 120):
                launcher = f"/{'x' * length}/verrun"
                with self.subTest(length=length, columns=columns):
                    _, shown, _ = at_screen(lambda ask: print(initialize.terminal_overview(found, launcher, False)), [],
                                            columns=columns)
                    self.assertIn(f"  Details    {launcher} init --verbose", shown)
                    self.assertTrue(flat(shown).endswith("file lists and examples"), shown)

    def test_the_choice_between_builds_and_what_git_does_not_ignore(self):
        repo = self.python()
        (repo / "pyproject.toml").write_text('[tool.pytest.ini_options]\ntestpaths = ["tests"]\n')
        _, shown, _ = self.init(repo, [("Choose a proposal", "2"), (SAVE, "n")], columns=50)
        prompt = "› Choose a proposal (1-2 or name, Enter to skip): 2"  # one column too wide with its typed answer
        self.assertEqual(self.wide(shown, 50, [*self.commands_of(repo), prompt]), [])
        self.assertIn("Git does not ignore build/, .pytest_cache/ here. Add them to .gitignore before the first task.",
                      flat(shown))

    def test_colours_take_no_room_in_a_line(self):
        for answer in ("y", "n"):
            with self.subTest(answer=answer):
                shown = {}
                for colours in (False, True):
                    with patch.object(ui, "enabled", lambda: colours):
                        _, shown[colours], _ = self.whole(self.python(f"{answer}-{colours}/calc"),
                                                          [(SAVE, answer), (SETUP, "n")], columns=50)
                self.assertIn("\x1b[", shown[True])
                self.assertEqual(re.sub(r"\x1b\[[0-9;]*m", "", shown[True]), shown[False])


class DecisionTest(Repository):
    """offer_checks says what became of the proposal. Only a saved one counts as true."""

    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(initialize, "run_proposals", proposal_runtime.run_proposals))

    def decide(self, repo, *answers, **options):
        given = iter(answers)
        with redirect_stdout(StringIO()):
            return initialize.offer_checks(repo, (lambda _: next(given)) if answers else None, lambda _: None, **options)

    def test_every_way_out_has_its_name(self):
        code = self.empty("code", {"main.c": "int main(void) { return 0; }\n"})
        self.assertIs(self.decide(self.python("yes"), "y"), Checks.SAVED)
        self.assertIs(self.decide(self.folder / "yes"), Checks.KEPT)
        self.assertIs(self.decide(self.python("no"), "n"), Checks.LATER)
        self.assertIs(self.decide(self.folder / "no"), Checks.UNASKED)
        self.assertIs(self.decide(code, "y"), Checks.NONE)
        self.assertIs(self.decide(self.empty(files={"README.md": "# Plans\n"}), "y"), Checks.EMPTY)

    def test_only_saved_counts_as_true(self):
        self.assertEqual([item for item in Checks if item], [Checks.SAVED])


def found_commands(value):
    """Every command in a part of [quality]: an argv, wherever it stands, and the diff check itself."""
    if isinstance(value, dict):
        return [value["argv"]] if "argv" in value else [argv for item in value.values() for argv in found_commands(item)]
    if isinstance(value, list) and value and isinstance(value[0], dict):
        return [argv for item in value for argv in found_commands(item)]
    return [value] if value == ["git", "diff", "--check"] else []


if __name__ == "__main__":
    unittest.main()
