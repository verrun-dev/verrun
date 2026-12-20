"""Read-only hints for refinement from files changed in the same local commits."""
from collections import Counter
from pathlib import PurePosixPath
import subprocess

from .commit import git
from .core import Blocked, derived_owner
from .providers import redact


def hints(root, cfg, baseline, suggestions):
    """Rank test and documentation companions of discovery's candidates, once per file and commit."""
    rules = cfg["file_rules"]
    manifest = baseline["manifest"]  # already limited to the current workspace

    def visible(name):
        return (manifest.get(name, {}).get("kind") in {"F", "X"} and name.isprintable()
                and len(name.encode()) <= 200 and redact(name) == name
                and PurePosixPath(name).name.casefold() != "changelog.md" and not derived_owner(cfg, name))

    sources = {name for name in suggestions if rules.is_source(name) and visible(name)}
    if not sources:
        return ""
    try:
        # Path-limiting git log would also hide the other files in each commit. NULs preserve
        # file boundaries even when a historical name contains a newline. Omit imports and merges.
        log = git(root, "log", "-100", "--min-parents=1", "--no-merges", "--no-renames", "--no-ext-diff",
                  "--no-textconv", "--format=%x00", "--name-only", "-z", "HEAD", "--", local_only=True)
    except (Blocked, OSError, subprocess.SubprocessError):
        return ""

    pairs = Counter()
    for entry in log.stdout.split(b"\0\0\n")[1:]:
        names = set(entry.rstrip(b"\0").decode("utf-8", "surrogateescape").split("\0"))
        matches = sources & names
        if not matches or len(names) > 24:
            continue
        for name in names:
            if visible(name) and (rules.writable_test(name) or rules.writable_documentation(name)):
                pairs.update((name, source) for source in matches if source != name)

    lines, seen = [], set()
    for name, source in sorted(pairs, key=lambda pair: (-pairs[pair], pair)):
        if name not in seen:
            count = pairs[name, source]
            lines.append(f"{name} changed with {source} in {count} commit{'s' if count != 1 else ''}")
            seen.add(name)
            if len(lines) == 6:
                break
    return "\n".join(lines)
