"""One live terminal line for the progress of running model calls and build checks.

On an interactive terminal the progress of every running call or check is shown on one line that is rewritten in
place. Everywhere else (a pipe, a file, CI, NO_COLOR, TERM=dumb) the plain lines are printed as before. One lock
guards every write. Standard library only.
"""
from contextlib import contextmanager
import os
import re
import shutil
import sys
import threading
import time

CLEAR = "\r\x1b[K"  # return to the start of the line, then erase it: the only escape sequences used

_lock = threading.RLock()
_active = {}  # insertion order is start order
_drawn = None  # the stream the live line is on, or None
_clock = time.monotonic  # the progress clock; tests replace it
TICK_SECONDS = 1.0  # how often the live line is redrawn while something runs
_ticker = None  # the one daemon thread that redraws the live line, or None
_SECONDS = re.compile(r"\b(\d+)( ?s)\b")  # 193s, 23s, 15 s


def interactive(stream):
    """Decided at every write from the stream of that moment."""
    try:
        if stream is None or not stream.isatty():
            return False
    except Exception:
        return False
    return "NO_COLOR" not in os.environ and os.environ.get("TERM") != "dumb"


def _width():
    columns = shutil.get_terminal_size().columns
    return columns if columns > 0 else 80


def _write(stream, text):
    stream.write(text)
    stream.flush()


def _release(stream):
    """Erase a live line that was drawn on a stream that is no longer the output."""
    global _drawn
    if _drawn is not None and _drawn is not stream:
        try:
            _write(_drawn, CLEAR)
        except (OSError, ValueError):
            pass
        _drawn = None


def _redraw():
    """Draw the live line again, or clear it when nothing runs. False if the output is not interactive."""
    global _drawn
    stream = sys.stdout
    _release(stream)
    if not interactive(stream):
        _drawn = None
        return False
    line = " | ".join(item.show() for item in _active.values())[:_width()]
    _write(stream, CLEAR + line)
    _drawn = stream if line else None
    return True


def say(text):
    """Print a permanent line whole; a live line is cleared first and drawn again if something still runs."""
    global _drawn
    with _lock:
        stream = sys.stdout
        _release(stream)
        if not interactive(stream):
            _drawn = None
            print(text, flush=True)
            return
        _write(stream, CLEAR + text + "\n")
        _drawn = None
        if _active:
            _redraw()


def _tick():
    """Redraw the live line once. False, and nothing written, if nothing runs or the output is not interactive."""
    with _lock:
        if not _active or not interactive(sys.stdout):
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
        self.label, self.events, self.count, self.text = label, events, 0, "Starting"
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
