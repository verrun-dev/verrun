"""Resolve a feature or new request before project setup, registration or provider use."""
from pathlib import Path
from stat import S_ISREG
import os
import re

from ..core import Blocked, require
from ..intake import KINDS, title_key
from ..log_safety import diagnostic_line, redact_history

LIMIT = 32768


def read_input(file, limit):
    """Bound the read even for sparse files. Don't follow a final symlink or wait on a pipe."""
    try:
        fd = os.open(file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            require(S_ISREG(os.fstat(fd).st_mode), "Choose a regular file")
            raw = stream.read(limit + 1)
        require(len(raw) <= limit, f"Input exceeds {limit} bytes")
        return raw.decode("utf-8-sig")
    except (OSError, UnicodeError) as exc:
        raise Blocked("Cannot read the specified file. Use a regular UTF-8 file") from exc


def checked(text):
    require(text.strip() and len(text.encode()) <= LIMIT
            and all(c.isprintable() or c in "\n\t\u00a0\u202f" for c in text)
            and redact_history(text) == text and diagnostic_line(text) == " ".join(text.split()),
            "Use a nonempty description up to 32 KB without control characters or credentials")
    return text


def checked_title(value):
    text = " ".join(value.split())
    require(value.isprintable() and 0 < len(text) <= 140 and text == diagnostic_line(value)
            and not re.fullmatch(r"(F\d+|feature-[a-f0-9]{12})", text, re.I)
            and not text.startswith("-") and title_key(text),
            "Use a descriptive name of 1–140 characters without a task ID, control characters or credentials")
    return text


def _markdown_path(word):
    """Accept a bare file name or path, while leaving sentences like 'Edit README.md' alone."""
    return (word.lower().endswith((".md", ".markdown")) and
            (not any(c.isspace() for c in word) or word.startswith(("/", "./", "../")) or os.path.lexists(word)))


def resolve(args, new_request, *, detect_file=True):
    """Single tasks use new, including its consent, duplicate and budget checks. Plans never run new."""
    words = args.words
    if args.command == "feature":
        if getattr(args, "feature_name", None) is not None:
            require(args.resume is None and not args.draft_plan, "Use rename FEATURE_ID NAME for existing features")
            args.feature_name = checked_title(args.feature_name)
        if (detect_file and len(words) == 1 and words[0].lower().endswith(".json") and not args.request_file
                and (not any(c.isspace() for c in words[0]) or Path(words[0]).is_file())):
            require(not args.plan, "Supply only one JSON plan")
            args.plan, words = Path(words[0]), []
        if args.resume is not None or (args.plan and args.auto):
            require(not any((words, args.request_file, args.draft_plan, args.prepare, args.json, args.compose,
                             args.describe, args.depends_on, args.requires_source, args.priority, args.check,
                             args.no_check, args.max_calls, args.ask_at, args.interactive is not None)),
                    "Use --resume FEATURE_ID or --plan PLAN.json --auto without single-task options")
            if args.resume is not None:
                require(not (args.plan or args.kind or args.acceptance is not None),
                        "The saved feature already identifies the plan, kind and acceptance check")
            else:
                args.kind, args.file = args.kind or "feature", args.plan
            return
        if args.plan or args.draft_plan:
            require(not getattr(args, "feature_name", None), "Name a plan when running it with --auto")
            require(not any((words, args.auto, args.compose, args.describe, args.depends_on,
                             args.requires_source, args.priority, args.check, args.no_check, args.max_calls,
                             args.subscription_only, args.authorize_claude, args.interactive is not None)),
                    "Task options cannot be combined with a JSON plan. Preview it before running the queue")
            if args.draft_plan:
                require(args.request_file and args.request_file.suffix.lower() in (".md", ".markdown")
                        and not (args.plan or args.prepare or args.acceptance),
                        "Use --draft-plan PLAN.json with --file REQUEST.md only. Review the draft before preparation")
            else:
                require(not args.request_file, "Choose --plan or --file")
            args.kind, args.file = args.kind or "feature", args.plan or args.request_file
            return
        require(not any((args.prepare, args.json)),
                "Use --plan PLAN.json for a multi-part feature")
        require(len(words) <= 1, "Put the feature description in quotes")
        words = [args.kind or "feature", *words]
        args.command = "new"
    kind = words[0] if words and words[0] in KINDS else None
    titles = words[1:] if kind else words
    if detect_file and args.request_file is None and len(titles) == 1 and _markdown_path(titles[0]):
        args.request_file, titles = Path(titles[0]), []
    if args.request_file is None:
        require(words, "Describe the task or use --file REQUEST.md")
        args.kind, args.description = new_request(words)
        return
    require(not args.describe, "Choose --file or --describe")
    require(args.request_file.suffix.lower() in (".md", ".markdown", ".txt"), "Use a Markdown or text file")
    require(not titles or len(titles) == 1 and titles[0].strip(), "Use at most one quoted title with --file")
    text = read_input(args.request_file, LIMIT).replace("\r\n", "\n").replace("\r", "\n").strip()
    require(text, "The request file is empty")
    args.kind = kind or "feature"
    args.description = checked("\n\n".join([*titles, text]))
