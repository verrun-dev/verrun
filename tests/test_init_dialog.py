"""What verrun init says around its questions: what each answer does, what Enter means and what comes next.

The tests run init's steps in this process, in temporary Git repositories with synthetic content and with standard
output as a terminal of a fixed width. No build, model, network or provider CLI is started: run= fails when called.
"""
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import tomllib
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))  # verrun, as init_support puts it

from init_support import at_screen, python_repository  # noqa: E402
from verrun import init_display, initialize, proposal_runtime, ui  # noqa: E402

SAVE = "Save these build checks?"


def flat(text):
    """The words of a wrapped text in one line, to read them whatever the width."""
    return " ".join(text.split())


def after_last_answer(shown):
    """What was shown after the last typed answer."""
    return shown.rsplit("  > ", 1)[1].partition("\n")[2]


class Repository(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name).resolve()

    def python(self, name="calc", *, readme="# calc\n", agents="# Agents\n"):
        return python_repository(self.folder / name, readme=readme, agents=agents)

    def shared(self, repo):
        return repo / initialize.SHARED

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
            "  y         Save them in .verrun/verrun.toml. No build starts now.",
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
        for module in proposal_runtime.starters():
            with self.subTest(module.STARTER):
                repo = self.folder / "-".join(module.STARTER.split()).lower()
                repo.mkdir()
                subprocess.run(["git", "init", "-q", str(repo)], check=True)
                subject = getattr(module, "subject", "")
                for path, content in module.starter(repo.name, "", subject, [])[1].items():
                    (repo / path).parent.mkdir(parents=True, exist_ok=True)
                    (repo / path).write_text(content)
                _, _, before = self.offer(repo, [(SAVE, "v"), (SAVE, "")])
                shown = flat(before[0])
                data = tomllib.loads(before[1].partition("\n  y  ")[0])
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


def found_commands(value):
    """Every command in a part of [quality]: an argv, wherever it stands, and the diff check itself."""
    if isinstance(value, dict):
        return [value["argv"]] if "argv" in value else [argv for item in value.values() for argv in found_commands(item)]
    if isinstance(value, list) and value and isinstance(value[0], dict):
        return [argv for item in value for argv in found_commands(item)]
    return [value] if value == ["git", "diff", "--check"] else []


if __name__ == "__main__":
    unittest.main()
