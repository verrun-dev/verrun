"""The terminal and signal state of one conversation cannot spoil the next."""
from contextlib import contextmanager
import os
from pathlib import Path
import select
import signal
import sys
import termios
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import init_support


@contextmanager
def terminal():
    master, slave = init_support.open_terminal()
    try:
        yield master, slave
    finally:
        os.close(slave)
        os.close(master)


class ConversationTest(unittest.TestCase):
    def test_reusing_a_terminal_restores_its_modes_and_discards_unread_input(self):
        with terminal() as (master, slave), patch.dict(os.environ, VERRUN_TEST_PTY=f"{master},{slave}"):
            original = termios.tcgetattr(slave)
            try:
                with terminal() as (_, first):
                    changed = termios.tcgetattr(first)
                    changed[3] &= ~(termios.ECHO | termios.ICANON)
                    termios.tcsetattr(first, termios.TCSANOW, changed)
                    self.assertNotEqual(termios.tcgetattr(first), original)
                    os.write(master, b"old answer\n")
                    self.assertTrue(select.select([first], [], [], 1)[0])
                with terminal() as (leader, second):
                    self.assertEqual(termios.tcgetattr(second), original)
                    self.assertFalse(select.select([leader, second], [], [], 0)[0])
            finally:
                termios.tcsetattr(slave, termios.TCSANOW, original)

    def test_a_background_parent_can_still_interrupt_the_child(self):
        previous = signal.signal(signal.SIGINT, signal.SIG_IGN)
        try:
            command = [sys.executable, "-B", "-c",
                       "import signal; print(signal.getsignal(signal.SIGINT) == signal.default_int_handler)"]
            code, text = init_support.converse(command, Path.cwd(), os.environ.copy(), [])
            self.assertEqual(signal.getsignal(signal.SIGINT), signal.SIG_IGN)
            self.assertEqual((code, text.strip()), (0, "True"))
        finally:
            signal.signal(signal.SIGINT, previous)
