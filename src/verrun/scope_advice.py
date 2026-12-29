"""Read-only file group suggestions. No task creation, approval or retry."""
from pathlib import PurePosixPath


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
    return "\n".join(lines)
