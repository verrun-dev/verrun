"""The VerRun wordmark at the top of verrun init and verrun setup, through the real CLI as a person would use it.

It is shown first and once when standard output is a terminal, and never with --json, never when standard output
is redirected and never by another command. Every provider is the fake codex from init_support on a PATH without
real CLIs: no test signs in anywhere or calls a model. The repositories are temporary folders outside this checkout.
"""
import os
from pathlib import Path
import pty
import re
import subprocess
import tempfile
import unittest

import init_support as support
from init_support import VERRUN, calls, python_repository, tools
from verrun import onboarding, progress

ESCAPE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
DECLINE = [("Write this to .verrun/verrun.toml?", "n")]  # init's build proposal, where it makes one
SETUP = [("Model: ", "2"), ("Use your existing subscriptions", "y"), (f"Write {onboarding.LOCAL_FILE}?", "y")]


def converse(argv, cwd, environment, answers):
    return support.converse(argv, cwd, environment, answers, 90, whenever=DECLINE)


def art():
    """The wordmark's non-blank lines without their surrounding blanks: how a test finds it in any output."""
    return [line.strip() for line in progress.WORDMARK.splitlines() if line.strip()]


def plain(text):
    return ESCAPE.sub("", text)


class WordmarkTextTest(unittest.TestCase):
    def test_the_wordmark_is_plain_ascii_of_at_most_six_lines_and_sixty_columns(self):
        mark = progress.WORDMARK
        self.assertIsInstance(mark, str)
        lines = mark.strip("\n").split("\n")
        self.assertTrue(mark.strip(), "the wordmark is not empty")
        self.assertLessEqual(len(lines), 6, "at most six lines")
        for line in lines:
            self.assertLessEqual(len(line), 60, f"at most 60 characters wide: {line!r}")
            self.assertTrue(all(32 <= ord(character) <= 126 for character in line), f"printable ASCII only: {line!r}")
        self.assertNotIn("\x1b", mark, "the wordmark itself has no escape codes")

    def test_the_wordmark_is_drawn_as_intended(self):
        # Backslashes are easily doubled or lost in source text, and that skews the letters.
        self.assertEqual(progress.WORDMARK.split("\n")[1:3], [
            "\\ \\   / /__ _ __|  _ \\ _   _ _ __", " \\ \\ / / _ \\ '__| |_) | | | | '_ \\"])


class Repositories(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name).resolve()
        self.bin = self.folder / "bin"
        self.env = tools(self.bin)

    def tearDown(self):
        self.assertEqual(calls(self.bin, "model"), [], "no model is called")

    def ready(self):
        """A repository with both documents: init asks no provider anything and can go on to setup."""
        return python_repository(self.folder / "calc", readme="# calc\n", agents="# Agents\n")

    def verrun(self, repo, *argv):
        done = subprocess.run([str(VERRUN), *argv], cwd=repo, env=self.env, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=120)
        return done.returncode, done.stdout, done.stderr

    def assertShownFirstOnce(self, out):
        text = plain(out)
        lines = art()
        self.assertTrue(text.lstrip().startswith(lines[0]), "the wordmark comes first:\n" + text[:400])
        for line in lines:
            self.assertIn(line, text, "the whole wordmark is shown")
        self.assertEqual(text.count(max(lines, key=len)), 1, "the wordmark is shown once:\n" + text)

    def assertNotShown(self, out):
        self.assertNotIn(max(art(), key=len), plain(out), "no wordmark here:\n" + out[:400])


class ShownTest(Repositories):
    def test_init_in_a_terminal_shows_the_wordmark_first_and_once(self):
        repo = self.ready()
        code, out = converse([str(VERRUN), "init"], repo, self.env, [("Continue to setup now?", "n")])
        self.assertEqual(code, 1, out)
        self.assertShownFirstOnce(out)
        self.assertIn(f"Verrun init · {repo.name}", out)
        self.assertLess(plain(out).index(max(art(), key=len)), plain(out).index("Verrun init ·"))

    def test_init_that_goes_on_to_setup_shows_the_wordmark_only_once(self):
        repo = self.ready()
        code, out = converse([str(VERRUN), "init"], repo, self.env, [("Continue to setup now? [Y/n]", ""), *SETUP])
        self.assertEqual(code, 0, out)
        self.assertIn(f"Verrun setup · {repo.name}", out, "init went on to setup")
        self.assertShownFirstOnce(out)
        rest = plain(out)
        for line in art():
            rest = rest.replace(line, "", 1)
        self.assertNotIn("VerRun", rest, "the name in all other text stays Verrun")

    def test_setup_in_a_terminal_shows_the_wordmark_first_and_once(self):
        repo = self.ready()
        self.verrun(repo, "init")
        code, out = converse([str(VERRUN), "setup"], repo, self.env, SETUP)
        self.assertEqual(code, 0, out)
        self.assertShownFirstOnce(out)
        self.assertIn(f"Verrun setup · {repo.name}", out)

    def test_no_colour_shows_a_plain_wordmark_without_escape_codes(self):
        for name, value in (("NO_COLOR", "1"), ("TERM", "dumb")):
            with self.subTest(**{name: value}):
                # A repository of its own: one that is set up already is asked other questions.
                repo = python_repository(self.folder / name / "calc", readme="# calc\n", agents="# Agents\n")
                self.verrun(repo, "init")
                code, out = converse([str(VERRUN), "setup"], repo, {**self.env, name: value}, SETUP)
                self.assertEqual(code, 0, out)
                self.assertShownFirstOnce(out)
                self.assertNotIn("\x1b[", out, "no escape codes without colour")


class NotShownTest(Repositories):
    def test_redirected_output_has_no_wordmark(self):
        repo = self.ready()
        for argv in (("init",), ("setup",)):
            with self.subTest(argv=argv):
                code, out, err = self.verrun(repo, *argv)
                self.assertIn(f"Verrun {argv[0]} · {repo.name}", out, out + err)
                self.assertNotShown(out + err)

    def test_setup_into_a_file_has_no_wordmark_even_with_a_terminal_on_standard_input(self):
        repo = self.ready()
        self.verrun(repo, "init")
        target = self.folder / "out.txt"
        leader, follower = pty.openpty()
        try:
            with target.open("w") as stream:
                subprocess.run([str(VERRUN), "setup"], cwd=repo, env=self.env, stdin=follower, stdout=stream,
                               stderr=subprocess.PIPE, timeout=120)
        finally:
            os.close(leader)
            os.close(follower)
        out = target.read_text()
        self.assertIn(f"Verrun setup · {repo.name}", out)
        self.assertNotShown(out)

    def test_json_has_no_wordmark(self):
        repo = self.ready()
        self.verrun(repo, "init")
        code, out = converse([str(VERRUN), "doctor", "--json"], repo, self.env, [])
        self.assertIn("{", out, out)
        self.assertNotShown(out)
        code, out = converse([str(VERRUN), "init", "--json"], repo, self.env, [])
        self.assertNotShown(out)

    def test_other_commands_in_a_terminal_have_no_wordmark(self):
        repo = self.ready()
        self.verrun(repo, "init")
        for argv in (("doctor",), ("status",)):
            with self.subTest(argv=argv):
                code, out = converse([str(VERRUN), *argv], repo, self.env, [])
                self.assertNotIn("Traceback", out)
                self.assertNotShown(out)


if __name__ == "__main__":
    unittest.main()
