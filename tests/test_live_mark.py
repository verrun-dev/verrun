"""F079: a moving mark and counting seconds on the live progress line.

Every stream here is a fake: a StringIO that says it is a terminal, or one that does not. The progress clock is
replaced and no ticker thread is started; every redraw is driven by hand. No model, provider CLI or network is used.
"""
from io import StringIO
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import progress

MARK = "[F079 regression]"
CLEAR = "\r\x1b[K"
MARKED = ("| ", "/ ", "- ", "\\ ")  # the four marks, each followed by its space


class Terminal(StringIO):
    """A fake standard output that records every write."""

    def __init__(self, tty=True):
        super().__init__()
        self.tty = tty
        self.writes = []

    def isatty(self):
        return self.tty

    def write(self, text):
        self.writes.append(text)
        return super().write(text)


def unmarked(line):
    """A live line without the moving mark and its space, when it starts with one."""
    return line[2:] if line[:2] in MARKED else line


def pending(stream):
    """The live line still pending at the end of the output, mark included: after the last newline and clear."""
    return stream.getvalue().rsplit("\n", 1)[-1].rsplit(CLEAR, 1)[-1]


def draws(stream):
    """Every non-empty live line drawn, mark included: the text of each such write after its CLEAR."""
    return [write[len(CLEAR):] for write in stream.writes
            if write.startswith(CLEAR) and write != CLEAR and "\n" not in write]


class LiveMarkTest(unittest.TestCase):
    def setUp(self):
        self.addCleanup(self.settle)
        self.settle()
        environ = patch.dict(os.environ, {"TERM": "xterm-256color"})
        environ.start()
        self.addCleanup(environ.stop)
        os.environ.pop("NO_COLOR", None)
        self.now = [1000.0]
        saved = (progress._clock, progress._start_ticker, progress._tick)

        def restore():
            progress._clock, progress._start_ticker, progress._tick = saved

        self.addCleanup(restore)
        progress._clock = lambda: self.now[0]
        progress._start_ticker = lambda: None
        self.addCleanup(progress.style, progress.style(False))

    def settle(self):
        """Nothing runs, nothing is drawn and no ticker is kept; a clear on a throwaway terminal resets the mark."""
        with progress._lock:
            progress._active.clear()
            progress._drawn = None
            progress._ticker = None
        with patch.dict(os.environ, {"TERM": "xterm-256color"}), patch("sys.stdout", Terminal()), \
                patch("shutil.get_terminal_size", return_value=os.terminal_size((120, 24))):
            os.environ.pop("NO_COLOR", None)
            progress._redraw()

    def screen(self, tty=True, width=120):
        stream = Terminal(tty)
        for patcher in (patch("sys.stdout", stream),
                        patch("shutil.get_terminal_size", return_value=os.terminal_size((width, 24)))):
            patcher.start()
            self.addCleanup(patcher.stop)
        return stream

    def tick(self, seconds=1):
        self.now[0] += seconds
        self.assertTrue(progress._tick(), f"{MARK} a tick redraws the live line on a terminal")

    def test_marks_turn_in_order(self):
        stream = self.screen()
        with progress.track("L") as check:
            self.tick()
            check.note("Working · 15 s", "[L] Working · 15 s")
            self.tick()
            self.tick()
        marks = [line[:2] for line in draws(stream)]
        self.assertEqual(marks, ["| ", "/ ", "- ", "\\ ", "| "],
                         f"{MARK} four redraws show | / - \\ in order and the fifth | again: {draws(stream)!r}")
        self.assertEqual(stream.writes[-1], CLEAR, f"{MARK} the line is cleared when the check ends")

    def test_two_calls_have_one_mark(self):
        stream = self.screen()
        with progress.track("CLAUDE-plan_reviewer", events=True), \
                progress.track("CODEX-security_reviewer", events=True):
            self.tick()
            third = pending(stream)
            self.tick()
            fourth = pending(stream)
        self.assertEqual((third[:2], fourth[:2]), ("- ", "\\ "),
                         f"{MARK} one mark moves one step per redraw, not per call: {third!r}, {fourth!r}")
        parts = third[2:].split(" | ")
        self.assertEqual(len(parts), 2, f"{MARK} both calls are on the one line: {third!r}")
        self.assertTrue(all(part.startswith("[") for part in parts),
                        f"{MARK} only the start of the line has a mark: {third!r}")
        self.assertEqual([part for part in parts if part[:2] in MARKED], [],
                         f"{MARK} no call has a mark of its own: {third!r}")
        self.assertEqual(stream.writes[-1], CLEAR, f"{MARK} the line is cleared when both end")

    def test_the_last_end_clears_without_a_mark(self):
        stream = self.screen()
        with progress.track("L") as check:
            self.tick()
            check.note("Working · 15 s", "[L] Working · 15 s")
        self.assertEqual(stream.writes[-1], CLEAR, f"{MARK} the last end writes CLEAR and no mark after it")
        self.assertEqual(pending(stream), "", f"{MARK} nothing is left after the last end")
        self.assertNotIn("\n", stream.getvalue(), f"{MARK} no progress line is left behind")
        with progress.track("L"):
            restart = pending(stream)
        self.assertEqual(restart[:2], "| ", f"{MARK} the first draw after a clear starts at | again: {restart!r}")
        self.assertEqual(pending(stream), "", f"{MARK} the line is cleared again")

    def test_a_check_counts_from_the_first_tick(self):
        stream = self.screen()
        with progress.track("L"):
            first = unmarked(pending(stream))
            self.tick()
            one = unmarked(pending(stream))
            self.tick()
            two = unmarked(pending(stream))
        self.assertEqual(first, "[L] Working · 0 s", f"{MARK} a check starts as Working · 0 s: {first!r}")
        self.assertEqual(one, "[L] Working · 1 s", f"{MARK} a check reads Working · 1 s after one tick: {one!r}")
        self.assertEqual(two, "[L] Working · 2 s", f"{MARK} a check counts on at every tick: {two!r}")

    def test_a_call_counts_until_its_first_event(self):
        stream = self.screen()
        with progress.track("L", events=True) as shown:
            first = unmarked(pending(stream))
            self.tick()
            one = unmarked(pending(stream))
            shown.event(5, "Read")
            after = unmarked(pending(stream))
        self.assertEqual(first, "[L] Starting · 0s · 0 events", f"{MARK} a call starts as Starting · 0s: {first!r}")
        self.assertEqual(one, "[L] Starting · 1s · 0 events",
                         f"{MARK} a call reads Starting · 1s after one tick: {one!r}")
        self.assertEqual(after, "[L] 5s · Read · 1 events", f"{MARK} an event shows its own text: {after!r}")

    def test_no_color_draws_the_live_line_without_colour(self):
        stream = self.screen()
        os.environ["NO_COLOR"] = "1"
        self.addCleanup(progress.style, progress.style(True))
        text = "[VERRUN] REFINING · synthetic"
        with progress.track("L"):
            self.tick()
            progress.say(text)
        erase = "\r" + " " * 119 + "\r"  # leave the last column free to avoid wrapping
        output = stream.getvalue()
        self.assertIn(erase + "| [L] Working · 0 s", output, f"{MARK} NO_COLOR on a tty draws the live line")
        self.assertNotIn("\x1b", output, f"{MARK} the live line under NO_COLOR has no ANSI codes")
        self.assertIn(erase + text + "\n", stream.writes,
                      f"{MARK} say clears the live line and writes its line with no air and no colour")
        after = stream.writes[stream.writes.index(erase + text + "\n") + 1:]
        self.assertTrue(after and after[0].startswith(erase)
                        and after[0][len(erase):len(erase) + 2] in MARKED
                        and unmarked(after[0][len(erase):]).startswith("[L] Working · 1 s"),
                        f"{MARK} the live line is drawn again after say: {after[:1]!r}")
        self.assertNotIn("\n\n", output, f"{MARK} NO_COLOR adds no air")
        self.assertEqual(stream.writes[-1], erase, f"{MARK} no live line is left behind")

    def test_the_whole_line_with_its_mark_is_cut_to_the_width(self):
        stream = self.screen(width=30)
        with progress.track("GEMINI-code_reviewer", events=True) as shown:
            shown.event(193, "read_file: DONE")
        lines = draws(stream)
        self.assertTrue(lines, f"{MARK} the live line is drawn")
        self.assertEqual([line for line in lines if len(line) > 30], [],
                         f"{MARK} the line, mark included, never wraps: {lines!r}")
        self.assertTrue(lines[0].startswith("| [GEMINI-code_"),
                        f"{MARK} the cut keeps the mark at the start: {lines[0]!r}")
        self.assertEqual(lines[-1], "/ [GEMINI-code_reviewer] 193s · read_file: DONE · 1 events"[:30],
                         f"{MARK} the mark counts toward the width: {lines[-1]!r}")
        self.assertNotIn("\n", stream.getvalue(), f"{MARK} a cut line leaves no newline")

    def test_no_terminal_is_byte_for_byte_today(self):
        expected = "[label] 193s · grep: DONE\n[label] Working · 15 s\n[MODEL] F000 · plan\n"
        for case in ("pipe", "TERM=dumb"):
            with self.subTest(case=case):
                os.environ.pop("NO_COLOR", None)
                os.environ["TERM"] = "xterm-256color"
                stream = self.screen(tty=case != "pipe")
                if case == "TERM=dumb":
                    os.environ["TERM"] = "dumb"
                with progress.track("label", events=True) as shown:
                    shown.event(193, "grep: DONE")
                    self.now[0] += 2
                    self.assertFalse(progress._tick(), f"{MARK} a tick writes nothing without a terminal")
                with progress.track("label") as check:
                    self.now[0] += 1
                    self.assertFalse(progress._tick(), f"{MARK} a check's tick writes nothing without a terminal")
                    check.note("Working · 15 s", "[label] Working · 15 s")
                progress.say("[MODEL] F000 · plan")
                output = stream.getvalue()
                self.assertEqual(output, expected, f"{MARK} output without a terminal is byte for byte today's")
                self.assertEqual([write for write in stream.writes if write.startswith(CLEAR)], [],
                                 f"{MARK} nothing is cleared without a terminal")
                for char in "|/-\\":
                    self.assertNotIn(char, output, f"{MARK} no mark character {char!r} is written")


if __name__ == "__main__":
    unittest.main()
