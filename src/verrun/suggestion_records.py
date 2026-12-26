"""Read-only reporting on saved suggestions, independent of search and task execution."""
import json
from pathlib import Path

FOLDER = "suggest"

# Why a recorded suggestion that holds a task's request did not replace its refinement. A reason is shown and
# stored, and is never an approval: the refiner is asked as for any other task.
REUSE_REASONS = {
    "no_analysis": "the suggestion came without a completed low-risk analysis",
    "risk": "its analysis did not rate the risk as low",
    "title": "its title is longer than the 60 characters of a task title",
    "scope": "it does not name exactly one test file and one production file to change",
    "pipeline": "its analysis names a pipeline this project does not configure",
    "conflict": "more than one recorded suggestion holds this request, and they differ",
    "source": "the commit or the source files changed after the suggestion was made",
    "evidence": "its evidence is no longer found in the source",
    "record": "the saved suggestion is incomplete, or is not the answer the controller checked",
    "kind": "the task is not a bug fix or an improvement of the kind the suggestion named",
    "task": "the task has dependencies or was imported, or the project configures no RED test command",
    "specification": "the specification built from it did not pass the controller's checks",
}


def reuse_reason_text(reason):
    """Return the human-readable reason a saved suggestion was not reused."""
    return REUSE_REASONS.get(reason, "the reason is not known to this version")


def saved_calls(local):
    """The calls verrun suggest made, read from the result.json files in its folder: how many, how many failed,
    and the files that could not be read. A link is skipped, and a missing folder gives no calls."""
    found = {"calls": 0, "failed": 0, "unreadable": []}
    home = Path(local) / FOLDER
    if home.is_symlink() or not home.is_dir():
        return found
    for folder in sorted(home.iterdir()):
        path = folder / "result.json"
        if folder.is_symlink() or not folder.is_dir() or path.is_symlink() or not path.is_file():
            continue
        try:
            record = json.loads(path.read_text())
            if not isinstance(record, dict):
                raise ValueError("the file is not a JSON object")
        except (OSError, ValueError, RecursionError):
            found["unreadable"].append(str(path))
            continue
        found["calls"] += 1
        found["failed"] += "failure" in record
    return found
