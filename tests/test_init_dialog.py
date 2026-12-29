"""What verrun init says around its questions: what each answer does, what Enter means and what comes next.

The tests run init's steps in this process, in temporary Git repositories with synthetic content and with standard
output as a terminal of a fixed width. No build, model, network or provider CLI is started: run= fails when called.
"""
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))  # verrun, as init_support puts it

from init_support import at_screen, python_repository  # noqa: E402
from verrun import initialize, ui  # noqa: E402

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


class ChecksAnswersTest(Repository):
    """The build checks question says what y and Enter do, and does it."""

    def test_the_effect_of_each_answer_stands_right_above_the_question(self):
        repo = self.python()
        _, _, before = self.offer(repo, [(SAVE, "")])
        rows = before[0].rstrip().splitlines()[-2:]
        self.assertEqual(rows, [
            "  y         Save them in .verrun/verrun.toml. No build starts now.",
            "  n, Enter  Not now. Saves a reading-only setup there instead, without build checks."])

    def test_a_saved_reading_only_setup_is_said_to_stay_and_stays(self):
        repo = self.python()
        initialize.prepare_settings(repo, initialize.ENGINE, lambda _: None)
        saved = self.shared(repo).read_bytes()
        decision, _, before = self.offer(repo, [(SAVE, "")])
        self.assertFalse(decision)
        self.assertEqual(before[0].rstrip().splitlines()[-1],
                         "  n, Enter  Not now. Your reading-only setup stays as it is.")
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
        self.assertEqual(shown.count("Answer y or n (Enter = not now)."), 2)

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


if __name__ == "__main__":
    unittest.main()
