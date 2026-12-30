"""Escape repository text in local Markdown reports."""
from .log_safety import printable, redact_saved


def literal(value):
    """Keep a value on one line and inert even when the repository uses Markdown in filenames."""
    text = printable(redact_saved(value))
    fence = "`"
    while fence in text:
        fence += "`"
    return f"{fence} {text} {fence}" if "`" in text else f"`{text}`"
