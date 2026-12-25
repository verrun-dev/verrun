"""One live terminal line for the progress of running model calls and build checks.

On a live terminal (a tty, and TERM is not dumb) the progress of every running call or check is shown on one line
that is rewritten in place and starts with one moving mark (| / - \\). With NO_COLOR, spaces erase the line
without ANSI. A pipe, a file or TERM=dumb gets plain lines. One lock guards every write. Standard library only.
"""
from contextlib import contextmanager
import os
import re
import shlex
import shutil
import sys
import threading
import time

from . import terminal_blocks

CLEAR = "\r\x1b[K"  # return to the start of the line, then erase it: the only escape sequences used

_lock = threading.RLock()
_active = {}  # insertion order is start order
_drawn = None  # the stream the live line is on, or None
_clock = time.monotonic  # the progress clock; tests replace it
TICK_SECONDS = 1.0  # how often the live line is redrawn while something runs
_ticker = None  # the one daemon thread that redraws the live line, or None
_SECONDS = re.compile(r"\b(\d+)( ?s)\b")  # 193s, 23s, 15 s
MARKS = "|/-\\"  # the moving mark at the start of the live line, one step per drawn line
_mark = 0  # the index of the next mark; read and changed only under _lock


def interactive(stream):
    """Decided at every write from the stream of that moment."""
    return "NO_COLOR" not in os.environ and live(stream)


def live(stream):
    """Whether the output is a terminal that supports interactive layout."""
    try:
        if stream is None or not stream.isatty():
            return False
    except Exception:
        return False
    return os.environ.get("TERM") != "dumb"


CI_VARIABLES = ("CI", "CONTINUOUS_INTEGRATION", "GITHUB_ACTIONS", "GITLAB_CI", "BUILDKITE", "TF_BUILD", "JENKINS_URL",
                "TEAMCITY_VERSION")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")  # every control character but the tab and the newline


def coloured(stream):
    """Whether the stop block and the status labels get colour: an interactive terminal, and not in CI."""
    return interactive(stream) and not any(os.environ.get(name) for name in CI_VARIABLES)


def printable(text):
    """Text from a model or a file made safe to print. Text with no control character is returned as it is, so an
    engine message keeps its lines; any other is put on one line with the control characters as spaces."""
    if not text or not _CONTROL.search(str(text)):
        return text
    return " ".join(_CONTROL.sub(" ", str(text)).split())


def _width():
    columns = shutil.get_terminal_size().columns
    width = columns if columns > 0 else 80
    # A space in the last column could wrap to the next line when clearing without ANSI.
    return max(1, width - 1) if "NO_COLOR" in os.environ else width


def _clear():
    return "\r" + " " * _width() + "\r" if "NO_COLOR" in os.environ else CLEAR


def _write(stream, text):
    stream.write(text)
    stream.flush()


def _release(stream):
    """Erase a live line that was drawn on a stream that is no longer the output."""
    global _drawn, _mark
    if _drawn is not None and _drawn is not stream:
        try:
            _write(_drawn, _clear())
        except (OSError, ValueError):
            pass
        _drawn = None
        _mark = 0


def _redraw():
    """Draw the live line again with the next mark, or clear it when nothing runs and start the mark over. False if
    the output is not a live terminal."""
    global _drawn, _mark
    stream = sys.stdout
    _release(stream)
    if not live(stream):
        _drawn = None
        _mark = 0
        return False
    body = " | ".join(item.show() for item in _active.values())
    if body:
        line = (MARKS[_mark] + " " + body)[:_width()]
        _mark = (_mark + 1) % len(MARKS)
    else:
        line = ""
        _mark = 0
    _write(stream, _clear() + line)
    _drawn = stream if line else None
    return True


_styled = False  # colour and air are on (set by style()); they apply only where interactive() is true
_state_last = False  # the line say wrote last was a state line "[VERRUN] STAGE · note"
TAG = "\x1b[1;36m"  # bold cyan
RESET = "\x1b[0m"
VERDICT = {"APPROVED": "\x1b[32m", "DELIVERED": "\x1b[32m", "passed": "\x1b[32m",
           "CHANGES_REQUIRED": "\x1b[33m",
           "BLOCKED": "\x1b[31m", "UNVERIFIED": "\x1b[31m", "failed": "\x1b[31m"}
BOLD = "\x1b[1m"
GREEN_BOLD = "\x1b[1;32m"
GREEN, YELLOW, RED = "\x1b[32m", "\x1b[33m", "\x1b[31m"
BOLD_RED, BOLD_YELLOW, BOLD_CYAN = BOLD + RED, BOLD + YELLOW, TAG  # the stop block: STOPPED, PAUSED and YOUR DECISION, NEXT
RED_ENDING = " · the new tests must fail here"  # the RED check's exit line says why it fails, on every output
STAGE = {"BLOCKED": RED, "FAILED": RED, "CANCELLED": RED, "COMPLETED": GREEN, "PAUSED": YELLOW,
         "CHANGES_REQUIRED": YELLOW, "PLAN_APPROVAL_REQUIRED": YELLOW, "FINAL_APPROVAL_REQUIRED": YELLOW}
HEADINGS = ("Scope approval · ", "Plan approval · ", "Final approval · ")
_STATE = re.compile(r"\[VERRUN\] ([A-Z][A-Z_]+) · ")
_EXIT = re.compile(r" Exit (-?\d+) · ")
_TAG = re.compile(r"\[[^\]\n]+\]")
_WORD = re.compile(r"\w+")
# What emphasis() adds on a terminal with colour. Each pattern is matched on a line the engine wrote itself.
_BLOCKING = re.compile(r"^(  - )(blocking)((?: \(security\))?: )(.*)$", re.M)
_REJECTED = "CHANGES_REQUIRED|BLOCKED|UNVERIFIED"
_RESULT = re.compile(rf"^({re.escape(TAG)}\[[^\]\n]+\]{re.escape(RESET)} [^\x1b\n]*? · )\x1b\[3[13]m({_REJECTED}){re.escape(RESET)}")
_ROLE_VERDICT = re.compile(rf"^({re.escape(TAG)}\[[^\]\n]+\]{re.escape(RESET)} )({_REJECTED})(?= · )")
_COUNTED = re.compile(rf"^({re.escape(TAG)}\[VERRUN\]{re.escape(RESET)} )([1-9]\d*)(?= blocking findings?\b)")
_local = threading.local()  # the kind of line the thread is writing, set by emphasis(): reviews print from several


WORDMARK = r"""
__     __        ____
\ \   / /__ _ __|  _ \ _   _ _ __
 \ \ / / _ \ '__| |_) | | | | '_ \
  \ V /  __/ |  |  _ <| |_| | | | |
   \_/ \___|_|  |_| \_\\__,_|_| |_|
""".strip("\n")  # plain ASCII, five lines


def banner(stream):
    """The wordmark and a blank line, in the accent colour only where interactive(stream) says colour is on."""
    return (TAG + WORDMARK + RESET if interactive(stream) else WORDMARK) + "\n\n"


def style(on):
    """Turn colour and air on or off for a run. Returns the previous setting so that a caller can restore it."""
    global _styled, _state_last
    with _lock:
        previous = _styled
        _styled = bool(on)
        _state_last = False
        return previous


@contextmanager
def emphasis(kind):
    """Lines said inside are a review's verdict ("verdict") or its list of findings ("findings"): on a terminal with
    colour a verdict that is not an approval, and each blocking finding, is written bold. Nothing is decided from what
    a line says alone, so a model's report that looks like the list is never marked. The words stay as they are."""
    previous = getattr(_local, "kind", None)
    _local.kind = kind
    try:
        yield
    finally:
        _local.kind = previous


def _bold(word):
    return (BOLD_YELLOW if word == "CHANGES_REQUIRED" else BOLD_RED) + word + RESET


def _emphasise(text, kind):
    """Painted text with what must not be missed in bold. Every bold part ends on the line where it begins."""
    if kind == "findings":
        return _BLOCKING.sub(lambda found: found.group(1) + BOLD_YELLOW + found.group(2) + RESET + found.group(3)
                             + (BOLD + found.group(4) + RESET if found.group(4) else ""), text)
    if kind == "verdict":
        text = _RESULT.sub(lambda found: found.group(1) + _bold(found.group(2)), text, count=1)
        return _ROLE_VERDICT.sub(lambda found: found.group(1) + _bold(found.group(2)), text, count=1)
    # The line that counts a review's findings: the number of blocking ones, when there are any.
    return _COUNTED.sub(lambda found: found.group(1) + BOLD_YELLOW + found.group(2) + RESET, text, count=1)


def paint(text):
    """The first non-empty line of text in colour; leading empty lines are kept as they are.

    An approval heading is bold, 'Approved:' bold green and 'Not approved.' red. A [tag] is bold cyan, followed by the
    colour of a state line's stage, of 'Automatic run finished' or 'stopped', of an exit code, or of a verdict word
    after the first ' · '. Any other text is returned unchanged."""
    first = text.lstrip("\n")
    head, newline, rest = first.partition("\n")
    return text[:len(text) - len(first)] + _paint_line(head) + newline + rest


def _paint_line(head):
    if head.startswith(HEADINGS):
        return BOLD + head + RESET
    for word, colour in (("Approved:", GREEN_BOLD), ("Not approved.", RED)):
        if head.startswith(word):
            return colour + word + RESET + head[len(word):]
    found = _TAG.match(head)
    if not found:
        return head
    painted = TAG + found.group() + RESET
    after = head[found.end():]
    state = _STATE.match(head)
    if state and state.group(1) in STAGE:
        painted += head[found.end():state.start(1)] + STAGE[state.group(1)] + state.group(1) + RESET
        after = head[state.end(1):]
    else:
        for words, colour in ((" Automatic run finished", GREEN), (" Automatic run stopped", RED)):
            if after.startswith(words):
                return painted + " " + colour + words[1:] + RESET + after[len(words):]
        code = _EXIT.match(after)
        if code:
            if head.endswith(RED_ENDING):
                return painted + after
            colour = GREEN if code.group(1) == "0" else RED
            return painted + " " + colour + after[1:code.end(1)] + RESET + after[code.end(1):]
    start = after.find(" · ")
    if start >= 0:
        word = _WORD.match(after, start + 3)
        if word and word.group() in VERDICT:
            return painted + after[:start + 3] + VERDICT[word.group()] + word.group() + RESET + after[word.end():]
    return painted + after


def cut_command(command):
    """A typed command made short, always: an argument over 60 characters becomes the first 59 characters of its
    first line and an ellipsis. A command that cannot be split is cut as a whole to 120 characters and an ellipsis.
    A command with nothing to cut comes back unchanged."""
    try:
        parts = shlex.split(command)
    except ValueError:
        return command if len(command) <= 120 else command[:120] + "…"
    cut = [part if len(part) <= 60 else part.splitlines()[0][:59] + "…" for part in parts]
    return shlex.join(cut) if cut != parts else command


def shorten(command):
    """The typed command for the terminal echo: cut_command on an interactive terminal with style(True),
    otherwise unchanged."""
    if not _styled or not interactive(sys.stdout):
        return command
    return cut_command(command)


def say_panel(text, *, panel, enclosed=False):
    """Keep the single-argument output hook and scope decoration to the calling thread."""
    previous = getattr(_local, "panel", None)
    _local.panel = (panel, enclosed)
    try:
        say(text)
    finally:
        _local.panel = previous


def say(text):
    """Print a permanent line whole; a live line is cleared first and drawn again if something still runs."""
    global _drawn, _state_last, _mark
    text = printable(text)
    with _lock:
        stream = sys.stdout
        _release(stream)
        colour = interactive(stream)
        panel, enclosed = getattr(_local, "panel", None) or (None, False)
        framed = panel and _styled and live(stream) and not any(os.environ.get(k) for k in CI_VARIABLES)
        if not colour and not (_active and live(stream)) and not framed:
            _drawn = None
            _mark = 0
            print(text, flush=True)
            return
        air = ""
        if colour and _styled:
            state = _STATE.match(text) is not None
            air = "\n" if state and not _state_last else ""
            # The last physical line decides: a state line followed by indented detail brings the air back.
            _state_last = _STATE.match(text.rpartition("\n")[2]) is not None
            text = "\n".join(map(paint, text.split("\n"))) if framed else paint(text)
            if coloured(stream):
                text = _emphasise(text, getattr(_local, "kind", None))
        if framed:
            text = "\n" + terminal_blocks.frame(text.lstrip("\n"), _width(), label=panel,
                                                rules_only=not enclosed)
        _write(stream, _clear() + air + text + "\n")
        _drawn = None
        if _active:
            _redraw()
        else:
            _mark = 0


def _tick():
    """Redraw the live line once. False, and nothing written, if nothing runs or the output is not a live terminal."""
    with _lock:
        if not _active or not live(sys.stdout):
            return False
        return _redraw()


def _run():
    global _ticker
    while True:
        time.sleep(TICK_SECONDS)
        with _lock:
            if _ticker is not threading.current_thread():
                return
            if not _active:
                _ticker = None
                return
            try:
                _tick()
            except (OSError, ValueError):
                pass


def _start_ticker():
    """Start the one daemon ticker if none runs. Called under _lock."""
    global _ticker
    if _ticker is None or not _ticker.is_alive():
        _ticker = threading.Thread(target=_run, daemon=True, name="verrun-progress")
        _ticker.start()


class Line:
    """The part of the live line that belongs to one running call or check."""

    def __init__(self, label, events):
        # The seconds count up through _SECONDS from the first tick until the first event or note.
        text = "Starting · 0s" if events else "Working · 0 s"
        self.label, self.events, self.count, self.text = label, events, 0, text
        self.stamp = _clock()

    def show(self):
        text = self.text
        elapsed = int(_clock() - self.stamp)
        if elapsed > 0:
            text = _SECONDS.sub(lambda m: f"{int(m.group(1)) + elapsed}{m.group(2)}", text, count=1)
        text = f"[{self.label}] {text}"
        return f"{text} · {self.count} events" if self.events else text

    def note(self, text, plain):
        """Show text on the live line; on any other output print the plain line as before."""
        with _lock:
            self.text = text
            self.stamp = _clock()
            if not _redraw():
                print(plain, flush=True)

    def event(self, seconds, activity):
        with _lock:
            self.count += 1
            self.note(f"{seconds}s · {activity}", f"[{self.label}] {seconds}s · {activity}")


class Idle:
    """A handle that shows nothing and is never registered."""

    def note(self, text, plain):
        pass

    def event(self, seconds, activity):
        pass


@contextmanager
def track(label, events=False, enabled=True):
    if not enabled:
        yield Idle()
        return
    line = Line(label, events)
    try:
        with _lock:
            _active[line] = line
            _start_ticker()
            _redraw()
        yield line
    finally:
        with _lock:
            _active.pop(line, None)
            try:
                _redraw()
            except (OSError, ValueError):
                pass
