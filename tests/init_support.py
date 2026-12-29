"""Test doubles for verrun init: a fake official CLI on PATH and a terminal to answer the real CLI's questions.

The fake `codex` answers the same commands the adapter sends to the real one: --version, --help, login status,
login, debug models --bundled and exec. It never calls a model; it records every command in calls.jsonl next to
itself, so a test can count model calls and sign-in attempts, and read the prompt that would have been sent.
"""
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import pty
import select
import shutil
import signal
import subprocess
import sys
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
VERRUN = ROOT / "verrun"
# A two-module Maven library as a project that uses Verrun: settings, role instructions and policies.
PROJECT = Path(__file__).resolve().parent / "fixtures/maven-project"
sys.path.insert(0, str(ROOT / "src"))  # verrun, as the CLI imports it

from verrun import progress  # noqa: E402

FAKE_CODEX = r'''
import json, sys, pathlib
here = pathlib.Path(__file__).resolve().parent
def setting(name, default):
    path = here / f"codex.{name}"
    return path.read_text().strip() if path.exists() else default
def record(kind, **extra):
    with (here / "calls.jsonl").open("a") as log:
        log.write(json.dumps({"kind": kind, **extra}) + "\n")
args = sys.argv[1:]
if args == ["--version"]:
    print("codex-cli 0.200.0"); sys.exit(0)
if "--help" in args:
    print("--ignore-user-config --sandbox --output-schema --json --ephemeral --model"); sys.exit(0)
if args[-2:] == ["login", "status"]:
    record("status")
    if setting("state", "signed-in") == "signed-in":
        print("Logged in using ChatGPT"); sys.exit(0)
    print("Not logged in"); sys.exit(1)
if args and args[-1] == "login":
    record("login")
    if setting("login", "ok") == "ok":
        (here / "codex.state").write_text("signed-in"); sys.exit(0)
    sys.exit(1)
if args[:3] == ["debug", "models", "--bundled"]:
    print(json.dumps({"models": [{"slug": "fake-large", "supported_reasoning_levels": [{"effort": "medium"}, {"effort": "high"}]},
                                 {"slug": "fake-small", "supported_reasoning_levels": [{"effort": "low"}]}]}))
    sys.exit(0)
if args and args[0] == "exec":
    prompt = sys.stdin.read()
    record("model", prompt=prompt, model=args[args.index("--model") + 1])
    if (here / "codex.hang").exists():  # a call that runs until someone stops it
        import os, time
        # The parent sends SIGINT as soon as the marker exists. Publish the complete PID.
        marker = here / "codex.running.tmp"
        marker.write_text(str(os.getpid()))
        marker.replace(here / "codex.running")
        time.sleep(120)
    race = here / "codex.race"
    if race.exists():  # someone writes the document while the model works
        target = pathlib.Path(race.read_text().strip())
        target.write_text("# Written by a person while the draft was made\n")
    wanted = prompt.split("Documents to write: ", 1)[1].split("\n", 1)[0]
    reply = {"readme": "# Draft README\n\nWhat this project does, from the evidence.\n" if "README.md" in wanted else None,
             "agents": "# Draft AGENTS\n\nRun the tests before you finish.\n" if "AGENTS.md" in wanted else None}
    print(json.dumps({"type": "thread.started", "thread_id": "fake", "model": args[args.index("--model") + 1]}))
    print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": json.dumps(reply)}}))
    print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 1, "output_tokens": 1}}))
    sys.exit(0)
print("unexpected: " + " ".join(args), file=sys.stderr); sys.exit(2)
'''


def tools(folder):
    """A bin folder with the fake codex, Python and Git, and an environment whose PATH has nothing else.
    No real provider CLI can be reached, so no real sign-in or model call can happen."""
    folder.mkdir(parents=True, exist_ok=True)
    codex = folder / "codex"
    codex.write_text(f"#!{sys.executable}\n{FAKE_CODEX}")
    codex.chmod(0o755)
    (folder / "python3").symlink_to(sys.executable)
    # Keep the resolved toolchain Git when macOS restricts xcode-select in the sandbox.
    (folder / "git").symlink_to(shutil.which("git"))
    home = folder.parent / "home"
    home.mkdir(exist_ok=True)
    environment = {"PATH": f"{folder}:/usr/bin:/bin", "HOME": str(home), "LANG": "en_US.UTF-8",
                   "TMPDIR": os.environ.get("TMPDIR", "/tmp"), "GIT_CONFIG_NOSYSTEM": "1"}
    return environment


def calls(folder, kind=None):
    log = folder / "calls.jsonl"
    entries = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
    return [entry for entry in entries if kind is None or entry["kind"] == kind]


def python_repository(path, *, readme=None, agents=None):
    """A small Python project before its first commit: a function, its test and a pyproject.toml."""
    (path / "src/calc").mkdir(parents=True)
    (path / "tests").mkdir()
    (path / "src/calc/__init__.py").write_text("def add(a, b):\n    return a + b\n")
    (path / "tests/test_calc.py").write_text("import unittest\nfrom calc import add\n\n\nclass AddTest(unittest.TestCase):\n"
                                             "    def test_add(self):\n        self.assertEqual(add(1, 2), 3)\n")
    (path / "pyproject.toml").write_text('[project]\nname = "calc"\nversion = "0.1.0"\n')
    (path / ".gitignore").write_text("__pycache__/\n.env\n")
    (path / ".env").write_text("API_TOKEN=do-not-send-this-value\n")
    for name, text in (("README.md", readme), ("AGENTS.md", agents)):
        if text is not None:
            (path / name).write_text(text)
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    return path


_terminal_modes = {}  # one private pair per isolated worker


def open_terminal():
    """Use the private pair of this test process on an isolated Mac, or open a fresh local one."""
    if "VERRUN_TEST_PTY" not in os.environ:
        return pty.openpty()
    import termios
    master, slave = map(int, os.environ["VERRUN_TEST_PTY"].split(","))
    device = os.fstat(slave).st_rdev
    if device not in _terminal_modes:
        _terminal_modes[device] = termios.tcgetattr(slave)
    else:
        termios.tcsetattr(slave, termios.TCSANOW, _terminal_modes[device])
    termios.tcflush(slave, termios.TCIOFLUSH)
    while select.select([master], [], [], 0)[0]:
        os.read(master, 65536)
    return os.dup(master), os.dup(slave)


class Screen(StringIO):
    """Standard output that says it is a terminal, for a command that runs inside the test process."""
    def isatty(self):
        return True


def at_screen(action, answers, *, columns=100, environment=None):
    """Call action(ask) with standard output as a terminal of that width, and answer its questions in order.

    answers: (text the question contains, answer) pairs. An exception class is raised at its question, as Ctrl-C
    or the end of input would be, and a function is called while the question waits and returns the answer.
    Returns what the action returned, everything shown with each answer in its place, and for each question the
    text shown since the answer before it."""
    screen, pending, before, start = Screen(), list(answers), [], 0

    def ask(question):
        nonlocal start
        shown = screen.getvalue()
        before.append(shown[start:])
        if not pending:
            raise AssertionError(f"an unexpected question: {question!r}\n{shown}")
        expected, answer = pending.pop(0)
        if expected not in " ".join(question.split()):
            raise AssertionError(f"expected {expected!r}, but init asked {question!r}\n{shown}")
        screen.write(question)
        start = len(screen.getvalue())
        if isinstance(answer, type) and issubclass(answer, BaseException):
            raise answer
        if callable(answer):
            answer = answer()
        screen.write(answer + "\n")
        start = len(screen.getvalue())
        return answer

    settings = {key: value for key, value in os.environ.items() if key not in progress.CI_VARIABLES}
    settings.update(TERM="xterm", COLUMNS=str(columns), LINES="40", NO_COLOR="1", **(environment or {}))
    with patch.dict(os.environ, settings, clear=True), redirect_stdout(screen):
        result = action(ask)
    if pending:
        raise AssertionError(f"never asked: {pending[0][0]!r}\n{screen.getvalue()}")
    return result, screen.getvalue(), before


INTERRUPT = object()  # as an answer: Ctrl-C at that question instead of a typed line


def question_visible(question, output):
    """Match a complete question even when a long command wraps onto an indented line."""
    current = output.rsplit(b"\x00", 1)[-1]
    return question.encode() in current or question.encode() in current.replace(b"\r\n  ", b" ").replace(b"\n  ", b" ")


def converse(argv, cwd, environment, answers, timeout=60, interrupt_when=None, whenever=()):
    """Run a command on a terminal of its own and answer its questions in order.

    answers: (text the question contains, answer) pairs. Returns the exit code and everything printed.
    A question that is not asked in time fails with the output so far. The answer INTERRUPT sends SIGINT.
    interrupt_when: a file; once it exists the command gets SIGINT, as Ctrl-C gives it. Provider CLIs run in a
    session of their own, so the terminal's Ctrl-C reaches only Verrun, which must stop them itself.
    whenever: (text, answer) pairs for a question that may or may not come, answered each time it does.
    """
    if signal.getsignal(signal.SIGINT) == signal.SIG_IGN:
        # A background shell can leave SIGINT ignored across exec. Reset only in the child.
        reset = ("import os, signal, sys; signal.signal(signal.SIGINT, signal.SIG_DFL); "
                 "os.execvp(sys.argv[1], sys.argv[1:])")
        argv = [sys.executable, "-I", "-S", "-c", reset, *argv]
    leader, follower = open_terminal()
    process = subprocess.Popen(argv, cwd=cwd, env=environment, stdin=follower, stdout=follower, stderr=follower,
                               close_fds=True)
    # Keep the slave open until all output has been read. macOS may discard it on last close.
    output, pending, deadline = b"", list(answers), time.monotonic() + timeout
    try:
        while True:
            if interrupt_when is not None and interrupt_when.exists():
                process.send_signal(signal.SIGINT)
                interrupt_when = None
            for question, answer in whenever:
                if question_visible(question, output):
                    output += b"\x00"
                    os.write(leader, answer.encode() + b"\n")
            if pending and question_visible(pending[0][0], output):
                question, answer = pending.pop(0)
                output += b"\x00"  # each question is answered once, even when the next one repeats its words
                if answer is INTERRUPT:
                    # Python's input() loses a SIGINT that comes after it wrote the question and before it waits for
                    # the answer: about one in a hundred on a busy machine. No one presses Ctrl-C that fast.
                    time.sleep(0.3)
                    process.send_signal(signal.SIGINT)
                else:
                    os.write(leader, answer.encode() + b"\n")
            ready, _, _ = select.select([leader], [], [], 0.2)
            if ready:
                try:
                    chunk = os.read(leader, 65536)
                except OSError:
                    chunk = b""
                if not chunk:
                    break
                output += chunk
            elif process.poll() is not None:
                # A child may have written its last line after select timed out, before poll.
                if not select.select([leader], [], [], 0)[0]:
                    break
            if time.monotonic() > deadline:
                process.kill()
                raise AssertionError("no answer to the questions in time:\n" + output.decode(errors="replace"))
    finally:
        os.close(follower)
        os.close(leader)
    code = process.wait(timeout=30)
    text = output.replace(b"\x00", b"").decode(errors="replace").replace("\r\n", "\n")
    if pending:
        raise AssertionError(f"never asked: {pending[0][0]!r}\n{text}")
    return code, text
