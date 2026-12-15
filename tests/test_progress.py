"""F009: the progress of a running model call or build check on one terminal line.

Every stream here is a fake: a StringIO that says it is a terminal, or one that does not. Child processes are
short local sys.executable commands with synthetic output. No model, provider CLI or network is used.
"""
from contextlib import ExitStack
import copy
from io import StringIO
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from threading import Barrier, Event, Thread
import time
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from init_support import PROJECT
from test_verrun import CFG, OLD_TEST, PROD_PATH, TEST_PATH, FakeProviders, FakeQuality
from verrun.core import State
from verrun.intake import load_tasks, register
from verrun.providers import ADAPTERS, ProcessFailure, Providers, environment, run_process, run_streaming
from verrun.workflow import Workflow

try:
    from verrun import progress
except ImportError:  # before F009: the tests fail on their marked assertions, not on this import
    progress = None


MARK = "[F009 regression]"
CLEAR = "\r\x1b[K"
TOOL_EVENTS = ('{"event": "step_update", "step_update": {"tool_name": "read_file", "state": "ACTIVE"}}\n'
               '{"event": "step_update", "step_update": {"tool_name": "read_file", "state": "DONE"}}\n'
               '{"event": "step_update", "step_update": {"tool_name": "grep", "state": "DONE"}}\n')
FINAL = '{"type": "result", "result": "synthetic"}\n'
PLAIN = ("[label] 8s · read_file: DONE\n"
         "[label] Alive · 15s (no new tool event)\n"
         "[label] Working · 15 s\n")


def child(pause, stderr=""):
    """A short local command that prints three synthetic tool events, waits, then finishes."""
    return [sys.executable, "-c",
            "import sys, time\n"
            f"sys.stdout.write({TOOL_EVENTS!r})\n"
            "sys.stdout.flush()\n"
            f"time.sleep({pause})\n"
            f"sys.stdout.write({FINAL!r})\n"
            f"sys.stderr.write({stderr!r})\n"]


def current(output):
    """The live line still pending at the end of the output: after the last newline and the last clear."""
    return output.rsplit("\n", 1)[-1].rsplit(CLEAR, 1)[-1]


def permanent(output):
    """Every line that ended in a newline, as it was left on screen."""
    return [piece.rsplit(CLEAR, 1)[-1] for piece in output.split("\n")[:-1]]


class Terminal(StringIO):
    """A fake standard output that records every write and every write that began inside another."""

    def __init__(self, tty=True):
        super().__init__()
        self.tty = tty
        self.writes = []
        self.overlaps = []
        self.inside = 0

    def isatty(self):
        return self.tty

    def write(self, text):
        self.inside += 1
        if self.inside > 1:
            self.overlaps.append(text)
        self.writes.append(text)
        time.sleep(0)  # give another thread the chance to interleave if nothing prevents it
        try:
            return super().write(text)
        finally:
            self.inside -= 1


class ProgressCase(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(progress, f"{MARK} src/verrun/progress.py does not exist")
        self.reset()
        self.addCleanup(self.reset)
        environ = patch.dict(os.environ, {"TERM": "xterm-256color"})
        environ.start()
        self.addCleanup(environ.stop)
        os.environ.pop("NO_COLOR", None)

    def reset(self):
        progress._active.clear()
        progress._drawn = None

    def screen(self, tty=True, width=120):
        stream = Terminal(tty)
        for patcher in (patch("sys.stdout", stream),
                        patch("shutil.get_terminal_size", return_value=os.terminal_size((width, 24)))):
            patcher.start()
            self.addCleanup(patcher.stop)
        return stream

    def emit(self):
        """One tool event and one heartbeat of a model call, then one heartbeat of a build check."""
        with progress.track("label", events=True) as shown:
            shown.event(8, "read_file: DONE")
            shown.note("Alive · 15s", "[label] Alive · 15s (no new tool event)")
        with progress.track("label") as check:
            check.note("Working · 15 s", "[label] Working · 15 s")

    def drawn(self, stream, label):
        return any(write.startswith(CLEAR + f"[{label}]") for write in stream.writes)


class LiveLineTest(ProgressCase):
    def test_one_call_is_rewritten_in_place_on_one_line(self):
        stream = self.screen()
        label = "GEMINI/code_reviewer"
        with progress.track(label, events=True) as shown:
            shown.event(3, "read_file: ACTIVE")
            shown.event(8, "read_file: DONE")
            shown.note("Alive · 23s", f"[{label}] Alive · 23s (no new tool event)")
            alive = current(stream.getvalue())
            shown.event(193, "grep: DONE")
            last = current(stream.getvalue())
        output = stream.getvalue()
        self.assertNotIn("\n", output, f"{MARK} progress leaves no line behind on a terminal")
        self.assertTrue(stream.writes, f"{MARK} the live line is drawn")
        self.assertEqual([write for write in stream.writes if write and not write.startswith(CLEAR)], [],
                         f"{MARK} every update first returns to the start of the line and clears it")
        self.assertNotIn("\x1b", output.replace(CLEAR, ""), f"{MARK} no other escape sequence is written")
        self.assertIn("Alive · 23s", alive, f"{MARK} the heartbeat is shown on the live line")
        for part in (f"[{label}]", "193s", "grep: DONE", "3 events"):
            self.assertIn(part, last, f"{MARK} the last update shows {part!r}: {last!r}")
        self.assertEqual(current(output), "", f"{MARK} the line is cleared when the call ends")

    def test_two_calls_share_the_line_in_start_order(self):
        stream = self.screen()
        first, second = ExitStack(), ExitStack()
        reviewer = first.enter_context(progress.track("CLAUDE/plan_reviewer", events=True))
        security = second.enter_context(progress.track("CODEX/security_reviewer", events=True))
        security.note("Alive · 30s", "[CODEX/security_reviewer] Alive · 30s (no new tool event)")
        reviewer.event(40, "Read")
        both = current(stream.getvalue()).split(" | ")
        self.assertEqual(len(both), 2, f"{MARK} both calls are on one line: {both!r}")
        self.assertTrue(both[0].startswith("[CLAUDE/plan_reviewer] "), f"{MARK} the first call started first")
        self.assertIn("Read", both[0], f"{MARK} the first call shows its latest activity")
        self.assertTrue(both[1].startswith("[CODEX/security_reviewer] "), f"{MARK} the second call follows")
        self.assertIn("Alive · 30s", both[1], f"{MARK} the second call shows its heartbeat")
        first.close()
        alone = current(stream.getvalue())
        self.assertTrue(alone.startswith("[CODEX/security_reviewer] "), f"{MARK} the second call stays: {alone!r}")
        self.assertNotIn("CLAUDE", alone, f"{MARK} the ended call is removed from the line")
        self.assertNotIn(" | ", alone, f"{MARK} one call has no separator")
        second.close()
        output = stream.getvalue()
        self.assertEqual(current(output), "", f"{MARK} the line is cleared when nothing runs")
        self.assertNotIn("\n", output, f"{MARK} no progress line is left behind")

    def test_a_permanent_line_arrives_whole_and_the_live_line_returns(self):
        stream = self.screen()
        text = "[MODEL] F000 · plan · synthetic"
        with progress.track("CODEX/developer", events=True) as shown:
            shown.event(5, "command_execution: started")
            progress.say(text)
            after = current(stream.getvalue())
        output = stream.getvalue()
        self.assertIn(CLEAR + text + "\n", output, f"{MARK} the live line is cleared before a permanent line")
        self.assertEqual(permanent(output), [text], f"{MARK} the permanent line is whole on its own line")
        self.assertTrue(after.startswith("[CODEX/developer] "), f"{MARK} the live line is drawn again: {after!r}")
        self.assertIn("command_execution: started", after, f"{MARK} the redrawn line keeps its activity")
        self.assertEqual(current(output), "", f"{MARK} nothing is left after the call")

    def test_the_line_is_cut_to_the_terminal_width(self):
        stream = self.screen(width=30)
        with progress.track("GEMINI/code_reviewer", events=True) as shown:
            shown.event(193, "read_file: DONE")
            visible = current(stream.getvalue())
        self.assertLessEqual(len(visible), 30, f"{MARK} the live line never wraps: {visible!r}")
        self.assertTrue(visible.startswith("[GEMINI/code_"), f"{MARK} the line is cut, not dropped: {visible!r}")
        self.assertNotIn("\n", stream.getvalue(), f"{MARK} a cut line leaves no newline")

    def test_an_error_leaves_no_live_line(self):
        for error in (RuntimeError("synthetic failure"), KeyboardInterrupt()):
            with self.subTest(error=type(error).__name__):
                stream = self.screen()
                with self.assertRaises(type(error)):
                    with progress.track("CLAUDE/tester", events=True) as shown:
                        shown.event(2, "Read")
                        raise error
                output = stream.getvalue()
                self.assertTrue(self.drawn(stream, "CLAUDE/tester"), f"{MARK} the call was shown while it ran")
                self.assertEqual(current(output), "", f"{MARK} an error removes the live line")
                self.assertNotIn("\n", output, f"{MARK} an error leaves no progress line")

    def test_two_threads_never_interleave_a_write(self):
        stream = self.screen()
        start = Barrier(2)

        def work(label):
            start.wait(timeout=10)
            with progress.track(label, events=True) as shown:
                for second in range(500):
                    shown.event(second, "Read")

        threads = [Thread(target=work, args=(label,)) for label in ("CLAUDE/plan_reviewer", "CODEX/plan_reviewer")]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=60)
        self.assertFalse(any(thread.is_alive() for thread in threads), f"{MARK} both threads finish")
        self.assertEqual(stream.overlaps, [], f"{MARK} one lock guards every write")
        self.assertEqual([write for write in stream.writes if write and not write.startswith(CLEAR)], [],
                         f"{MARK} every write is one whole update")
        self.assertEqual(current(stream.getvalue()), "", f"{MARK} nothing is left when both end")
        self.assertNotIn("\n", stream.getvalue(), f"{MARK} no progress line is left behind")


class PlainOutputTest(ProgressCase):
    def test_a_plain_stream_keeps_todays_lines(self):
        stream = self.screen(tty=False)
        self.emit()
        progress.say("[MODEL] F000 · plan")
        self.assertEqual(stream.getvalue(), PLAIN + "[MODEL] F000 · plan\n",
                         f"{MARK} piped output is byte for byte today's")

    def test_no_color_keeps_todays_lines_on_a_terminal(self):
        stream = self.screen()
        os.environ["NO_COLOR"] = "1"
        self.emit()
        self.assertEqual(stream.getvalue(), PLAIN, f"{MARK} NO_COLOR gives today's lines without escapes")

    def test_a_dumb_terminal_keeps_todays_lines(self):
        stream = self.screen()
        os.environ["TERM"] = "dumb"
        self.emit()
        self.assertEqual(stream.getvalue(), PLAIN, f"{MARK} TERM=dumb gives today's lines without escapes")

    def test_the_choice_is_made_at_each_write(self):
        piped = self.screen(tty=False)
        self.emit()
        self.assertEqual(piped.getvalue(), PLAIN, f"{MARK} a pipe gets today's lines")
        terminal = self.screen()
        self.emit()
        self.assertNotIn("\n", terminal.getvalue(), f"{MARK} a terminal in the same process gets the live line")
        self.assertEqual(current(terminal.getvalue()), "", f"{MARK} and nothing is left behind")


class WiringTest(ProgressCase):
    def setUp(self):
        super().setUp()
        self.scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        self.cwd = Path(self.scratch.name)

    def test_run_streaming_shows_its_progress_on_the_live_line(self):
        stream = self.screen()
        label = "GEMINI/code_reviewer"
        result = run_streaming(child(0.6, "synthetic stderr\n"), self.cwd, label, 20, 0.1, "synthetic prompt",
                               environment(), Event())
        output = stream.getvalue()
        self.assertEqual((result.code, result.stdout, result.stderr), (0, TOOL_EVENTS + FINAL, "synthetic stderr\n"),
                         f"{MARK} the result and the evidence are as before")
        self.assertNotIn("\n", output, f"{MARK} no tool event or heartbeat line is printed on a terminal")
        self.assertTrue(self.drawn(stream, label), f"{MARK} the call is shown on the live line")
        self.assertTrue(any("grep: DONE" in write for write in stream.writes), f"{MARK} tool events are shown")
        self.assertEqual(current(output), "", f"{MARK} no progress line is left behind")

    def test_run_process_shows_its_heartbeat_on_the_live_line(self):
        stream = self.screen()
        result = run_process([sys.executable, "-c", "import time; time.sleep(1.3); print('built')"], self.cwd,
                             label="VERRUN-TESTS", timeout=20, heartbeat=0.4)
        output = stream.getvalue()
        self.assertEqual((result.code, result.stdout, result.stderr), (0, "built\n", ""),
                         f"{MARK} the result is returned as before")
        self.assertNotIn("\n", output, f"{MARK} no Working line is printed on a terminal")
        self.assertTrue(any(write.startswith(CLEAR + "[VERRUN-TESTS]") and "Working" in write
                            for write in stream.writes), f"{MARK} the heartbeat is shown on the live line")
        self.assertEqual(current(output), "", f"{MARK} no progress line is left behind")

    def test_run_process_without_progress_writes_nothing(self):
        stream = self.screen()
        result = run_process([sys.executable, "-c", "import time; time.sleep(1.3); print('quiet')"], self.cwd,
                             label="agy", timeout=20, heartbeat=0.4, progress=False)
        self.assertEqual((result.code, result.stdout), (0, "quiet\n"), f"{MARK} the result is returned as before")
        self.assertEqual(stream.getvalue(), "", f"{MARK} progress=False never registers with the live line")

    def test_a_timed_out_build_check_leaves_no_live_line(self):
        stream = self.screen()
        with self.assertRaises(ProcessFailure) as failure:
            run_process([sys.executable, "-c", "import time; time.sleep(5)"], self.cwd,
                        label="VERRUN-TESTS", timeout=0.5, heartbeat=0.1)
        output = stream.getvalue()
        self.assertEqual(failure.exception.kind, "timeout", f"{MARK} the timeout is reported as before")
        self.assertTrue(self.drawn(stream, "VERRUN-TESTS"), f"{MARK} the check was shown while it ran")
        self.assertNotIn("\n", output, f"{MARK} a timeout leaves no Working line")
        self.assertEqual(current(output), "", f"{MARK} a timeout removes the live line")

    def test_the_lines_printed_during_a_call_stay_whole(self):
        stream = self.screen()

        class Adapter:
            def command(self, executable, arguments, model, schema):
                return child(0.3, "Synthetic tool requires approval\n")

            def prompt(self, prompt):
                return prompt

            def parse(self, result, model):
                return result

        cfg = {"providers": {"fake": {"executable": "fake-cli", "arguments": []}},
               "verrun": {"timeout_seconds": 20, "heartbeat_seconds": 0.1}}
        with patch.dict(ADAPTERS, {"fake": Adapter()}), \
                patch.object(Providers, "ready", return_value="Synthetic sign-in mode"), \
                patch("verrun.providers.executable_for", return_value=sys.executable):
            result = Providers(cfg, subscription=True).invoke("developer", {"provider": "fake", "model": "fake-model"},
                                                               "synthetic prompt", self.cwd, self.cwd / "schema.json")
        output = stream.getvalue()
        lines = ["[FAKE/developer] fake-model · model preset · starting",
                 "[FAKE/developer] Synthetic sign-in mode",
                 "[FAKE/developer] CLI reported permission restrictions; see local stderr evidence"]
        for text in lines:
            self.assertIn(CLEAR + text + "\n", output, f"{MARK} {text!r} goes through the live-line helper")
        self.assertEqual(permanent(output), lines, f"{MARK} only the permanent lines stay, with today's text")
        self.assertEqual(current(output), "", f"{MARK} no progress line is left behind")
        self.assertEqual((result.stdout, result.stderr), (TOOL_EVENTS + FINAL, "Synthetic tool requires approval\n"),
                         f"{MARK} the evidence of the call is unchanged")


class WorkflowLineTest(ProgressCase):
    def setUp(self):
        super().setUp()
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        for path in (PROD_PATH, TEST_PATH):
            (self.root / path).parent.mkdir(parents=True, exist_ok=True)
        (self.root / PROD_PATH).write_text("committed\n")
        (self.root / TEST_PATH).write_text(OLD_TEST)
        (self.root / "AGENTS.md").write_text("fixture\n")
        for args in (("init", "--quiet"), ("add", "."),
                     ("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "fixture")):
            subprocess.check_output(["git", *args], cwd=self.root)
        (self.root / PROD_PATH).write_text("dirty original\n")
        shutil.copytree(PROJECT / ".verrun", self.root / ".verrun",
                        ignore=shutil.ignore_patterns("local", "runs", "verrun.local.toml"))
        self.cfg = copy.deepcopy(CFG)
        register(self.root, self.cfg, "Keep path encoding stable", "bug", "P1", [])
        load_tasks(self.root, self.cfg)
        task = self.cfg["tasks"]["F001"]
        self.flow = Workflow(self.root, self.cfg, task, State(self.root / ".verrun/local/F001", task),
                             FakeProviders(), FakeQuality())

    def test_the_model_lines_of_a_call_stay_whole(self):
        stream = self.screen()
        self.flow.refine()
        output = stream.getvalue()
        lines = permanent(output)
        for start in ("[MODEL] F001 · refine · ", "[MODEL] refine · DELIVERED · "):
            self.assertIn(CLEAR + start, output, f"{MARK} {start!r} goes through the live-line helper")
            self.assertTrue(any(line.startswith(start) for line in lines), f"{MARK} {start!r} is a whole line")
        self.assertEqual(current(output), "", f"{MARK} no progress line is left behind")


if __name__ == "__main__":
    unittest.main()
