"""Ctrl-D at a question: the command stops with one line and exit status 130, and the question counts as unanswered.

No model, network or provider CLI is involved. run is given a main that raises at once; init and setup get a
question function that raises EOFError, as input() does at the end of input, and stubs that record any model call.
The repositories are temporary folders.
"""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from init_support import PROJECT, ROOT, python_repository
from verrun import initialize, main, onboarding
from verrun.core import load_config

LINE = "[VERRUN] No answer was given, so the command stopped."
DRAFT_QUESTION = "Draft now or write yourself?"


def machine():
    """Only codex installed and signed in, every display tool present: no sign-in and no install is offered."""
    return {"python": "3.13.0", "required": {"git": "/usr/bin/git"},
            "providers": {"codex": {"ok": True, "version": "1.0.0", "path": "/bin/codex",
                                    "sign_in": {"state": "signed in", "detail": "fake"}},
                          "claude": {"ok": False, "detail": "Executable not found: claude"},
                          "gemini": {"ok": False, "detail": "Executable not found: agy"}},
            "build": {"mvn": "/bin/mvn", "java": {"21": "openjdk 21", "11": "openjdk 11"}},
            "recommended": {"glow": "/bin/glow", "delta": "/bin/delta", "bat": "/bin/bat", "rg": "/bin/rg"},
            "install_hint": None, "local_configuration": True, "pipelines": ["fast", "standard"],
            "subscription_confirmed": False, "claude_authorized": False, "display_problems": [],
            "credential_names_excluded": [], "auth_checked": True, "used": ["claude", "codex", "gemini"]}


class Folder(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name).resolve()


class RunEndOfInput(Folder):
    def stopped(self, error):
        """run with a main that raises error. Returns the exit code, standard error and an exception that escaped."""
        def raising(*args, **kwargs):
            raise error

        code, escaped, stderr = None, None, StringIO()
        with patch.object(main, "main", raising), patch.object(main, "use", lambda *args: None), \
                patch.dict(os.environ), redirect_stderr(stderr), redirect_stdout(StringIO()):
            os.environ.pop("VERRUN_STARTED_AS", None)
            try:
                main.run()
            except SystemExit as done:
                code = done.code
            except BaseException as other:  # noqa: B036 - recorded so the assertion below reports it
                escaped = other
        return code, stderr.getvalue(), escaped

    def test_end_of_input_stops_with_130_and_one_line(self):
        code, stderr, escaped = self.stopped(EOFError())
        self.assertIsNone(escaped, "[F057 regression] EOFError passes through run instead of stopping the command: "
                          + repr(escaped))
        self.assertEqual(130, code, "[F057 regression] Ctrl-D at a question exits with 130, as Ctrl-C does")
        self.assertIn("\n" + LINE + "\n", stderr,
                      "[F057 regression] a new line, then the one line on standard error: " + repr(stderr))
        self.assertNotIn("Traceback", stderr, "[F057 regression] no traceback is printed")

    def test_end_of_input_prints_no_traceback_in_a_process_of_its_own(self):
        script = ("import sys\n"
                  f"sys.path.insert(0, {str(ROOT / 'src')!r})\n"
                  "from verrun import main\n"
                  "def ended(*args, **kwargs):\n"
                  "    raise EOFError\n"
                  "main.main = ended\n"
                  "main.run()\n")
        environment = {name: value for name, value in os.environ.items() if name != "VERRUN_STARTED_AS"}
        done = subprocess.run([sys.executable, "-I", "-c", script], cwd=self.folder, env=environment,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
        self.assertEqual(130, done.returncode,
                         "[F057 regression] the command exits with 130 at the end of input: " + done.stderr[-600:])
        self.assertNotIn("Traceback", done.stderr, "[F057 regression] no traceback: " + done.stderr[-600:])
        self.assertNotIn("EOFError", done.stderr, "[F057 regression] the error itself is not shown")
        self.assertIn("\n" + LINE, done.stderr, "[F057 regression] the one line on standard error")

    def test_keyboard_interrupt_keeps_its_own_line_and_status(self):
        code, stderr, escaped = self.stopped(KeyboardInterrupt())
        self.assertIsNone(escaped, "Ctrl-C is handled by run")
        self.assertEqual(130, code, "Ctrl-C still exits with 130")
        self.assertIn("\n[VERRUN] Interrupted.\n", stderr, "Ctrl-C keeps its own line")
        self.assertNotIn(LINE, stderr, "the end-of-input line belongs to Ctrl-D only")


class InitEndOfInput(Folder):
    def test_end_of_input_at_the_draft_question_calls_no_model_and_writes_no_document(self):
        repo = python_repository(self.folder / "calc")
        asked, reached = [], []

        def ask(question):
            asked.append(question)
            if DRAFT_QUESTION in question:
                raise EOFError
            return "n"  # the proposed build checks are declined

        def choose(*args, **kwargs):
            reached.append("choose")
            return None, False

        def draft(*args, **kwargs):
            reached.append("draft")
            return {}

        def invoke(*args, **kwargs):
            reached.append("invoke")
            raise AssertionError("no model may be called")

        with patch.object(initialize, "choose", choose), patch.object(initialize, "draft", draft), \
                patch.object(initialize.Providers, "invoke", invoke), redirect_stdout(StringIO()):
            try:
                initialize.init(repo, ask=ask)
            except EOFError:
                pass  # init may leave the unanswered question to run
        self.assertTrue([question for question in asked if DRAFT_QUESTION in question],
                        "the draft question was asked: " + repr(asked))
        self.assertEqual([], reached, "no provider is chosen and no model is called after Ctrl-D")
        self.assertFalse((repo / "README.md").exists(), "README.md is not created")
        self.assertFalse((repo / "AGENTS.md").exists(), "AGENTS.md is not created")
        self.assertFalse((repo / initialize.DRAFT).exists(), "no draft is saved")


class SetupEndOfInput(Folder):
    def test_command_marks_interrupt_and_eof_visibly_before_the_next_command(self):
        repo = self.folder / "shop"
        shutil.copytree(PROJECT, repo)
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        for error in (EOFError, KeyboardInterrupt):
            output = StringIO()
            with self.subTest(error=error), patch.object(main, "at_terminal", return_value=True), \
                    patch.object(main, "setup", side_effect=error), redirect_stdout(output):
                self.assertEqual(main.main(["setup"], repo), 130)
                self.assertIn("✗ Setup aborted", output.getvalue())
                self.assertTrue(output.getvalue().endswith("─\n\n"))
                self.assertNotIn("\x1b", output.getvalue())

    def test_end_of_input_at_a_consent_question_saves_no_consent(self):
        repo = self.folder / "shop"
        shutil.copytree(PROJECT, repo)
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        local = repo / onboarding.LOCAL_FILE
        local.write_text('# mine\n[display]\ndiff_viewer = "manual"\n')
        before = local.read_bytes()
        cfg = load_config(repo / ".verrun/verrun.toml")
        asked, said, ran = [], [], []

        def ask(question):
            asked.append(question)
            raise EOFError

        with patch.object(onboarding, "survey", return_value=machine()):
            try:
                onboarding.setup(repo, cfg, ask=ask, run=lambda *args, **kwargs: ran.append(args),
                                 which=lambda name: None, out=said.append)
            except EOFError:
                pass  # setup may leave the unanswered question to run
        self.assertTrue(asked, "setup asked a consent question: " + "\n".join(map(str, said))[-600:])
        self.assertEqual(before, local.read_bytes(), "no consent is saved after Ctrl-D")
        self.assertEqual([], ran, "nothing is run after Ctrl-D")


if __name__ == "__main__":
    unittest.main()
