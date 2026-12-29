"""Read-only file group suggestions. No task creation, approval or retry."""
from pathlib import PurePosixPath
import re


FILE_LIST_LIMIT = 16
SCOPE_REVIEW_FILES = 15
OVER_LIMIT = "Scope exceeds the file limit"
# Leave a place for the changelog a subsequent refinement may add.
PART_SIZE = SCOPE_REVIEW_FILES - 1


def file_groups(implementation, tests):
    """Keep adjacent paths together and match common test names to their source when unambiguous."""
    count = (len(implementation) + len(tests) + PART_SIZE - 1) // PART_SIZE
    groups = [[] for _ in range(count)]
    sources = {}
    for index, path in enumerate(sorted(implementation)):
        part = index * count // len(implementation)
        groups[part].append(path)
        stem = PurePosixPath(path).stem.casefold()
        sources[stem] = part if stem not in sources else None

    unmatched = []
    for path in sorted(tests):
        stem = PurePosixPath(path).stem.casefold().removeprefix("test_")
        stem = stem.removesuffix("tests").removesuffix("test").rstrip("_")
        part = sources.get(stem)
        if part is not None and len(groups[part]) < PART_SIZE:
            groups[part].append(path)
        else:
            unmatched.append(path)
    for path in unmatched:
        min(groups, key=len).append(path)
    return groups


def suggestion(implementation, tests, *, parts=None):
    """An owner must check dependencies and preserve the original review requirements in each part."""
    ordered = parts is not None
    if parts is None:
        lines = ["Suggested split by filename only. No tasks created."]
        parts = file_groups(implementation, tests)
    else:
        lines = ["Suggested dependency order (unverified). No tasks created."]
    for i, files in enumerate(parts, 1):
        needs_source = "" if any(path in implementation for path in files) else ", needs an implementation file"
        lines.append(f"  Part {i} ({len(files)} files{needs_source}) · " + ", ".join(files))
    lines.append("Check dependencies and order. Specify the implementation and required tests per part. "
                 "Keep the original risk review. Approve each part separately and recheck the baseline after integration")
    if ordered:
        lines.append("For a part that needs an earlier change in the source, use --requires-source ID")
    return "\n".join(lines)


def retry_feedback(runs, *, fresh=True):
    """Pass only the engine's own counts on an explicit retry, never paths or provider text."""
    if not runs or runs[-1].get("stage") != "refine":
        return None
    count = r"(?:implementation|test)_files has [0-9]{1,6}"
    template = rf"{count}(?:, {count})?\. Maximum {FILE_LIST_LIMIT} files per list\."
    if not fresh:
        # The prompt is part of the cache key. Replay its original input, not the new refusal.
        previous = runs[-1].get("scope_feedback")
        return previous if isinstance(previous, str) and re.fullmatch(template, previous) else None
    failure = runs[-1].get("failure")
    if isinstance(failure, str) and (match := re.match(rf"{re.escape(OVER_LIMIT)}\. ({template})", failure)):
        return match[1]
    return None


def question(text):
    """Show a short, plain question from Uncertainties without embedding paths or control sequences."""
    for line in text.splitlines():
        match = re.match(r"^(?:[-*] +)?([\w][\w ,'’()-]{1,238}\?)", line.strip())
        if match:
            return match[1]
    return None


def clarification(text):
    """Summarise a refiner's prose-only split. Never treat the proposed titles as commands or files."""
    counts = re.findall(r"\b([0-9]{1,4}) (implementation|test) files\b", text, re.I)
    if not counts or not any(int(n) > FILE_LIST_LIMIT for n, _ in counts):
        return None
    sizes = ", ".join(f"{n} {kind.lower()} files" for n, kind in counts[:2])
    titles = re.findall(r"^[ \t]*[0-9]{1,2}\. +([A-Za-z][A-Za-z0-9 -]{1,79})(?=:|$)", text, re.M)
    steps = " → ".join(titles[:8]) + ". " if titles else ""
    return (f"Refiner proposal (unverified) · {sizes}. {steps}No tasks created. "
            "For a part that needs an earlier change in the source, use --requires-source ID")
