"""Pure configuration and engine location primitives."""
from pathlib import Path, PurePosixPath


# Files of the running engine a command may be given as one whole argument. The path is filled in when the
# command starts and always leads into the engine that runs the task, never into the repository under test.
ENGINE = Path(__file__).resolve().parents[1]
ENGINE_FILES = {"{engine_unittest_junit}": "unittest_junit.py"}
BUILD_TOOLS = {"maven": "mvn"}
INTERRUPTED = {"BLOCKED", "FAILED", "PAUSED", "CANCELLED"}


def build_entry(name, folders):
    """The entry of the build output list that holds this path, or None. A plain name is a folder at any depth;
    an entry with a / is a path from the repository root: a folder when it ends in /, else one file.
    A single file at the root uses ./ to distinguish it from a folder name."""
    parts = set(PurePosixPath(name).parts)
    for folder in folders:
        if "/" in folder:
            if (name == folder.removeprefix("./").removesuffix("/")
                    or (folder.endswith("/") and name.startswith(folder))):
                return folder
        elif folder in parts:
            return folder
    return None


def build_output(name, folders):
    """Whether a path is inside one of the folders the project lets its checks write in."""
    return build_entry(name, folders) is not None


def strings(value):
    return isinstance(value, list) and all(isinstance(item, str) and item for item in value)


def check_programs(quality):
    """The programs the configured commands start by name: what doctor looks for on this machine."""
    commands = [*quality["checks"], quality["red"], *quality.get("prepare", [])]
    named = [item["argv"][0] for item in commands if "/" not in item["argv"][0]]
    # A derived command is a program of this machine too, unless it is a script of the repository.
    derived = [item["argv"][0] for item in quality.get("derived", []) if "/" not in item["argv"][0]]
    return list(dict.fromkeys(named + derived + [BUILD_TOOLS[tool] for item in commands for tool in item.get("uses", [])]
                              + list(quality.get("runtime_programs", []))))


def derived_owner(cfg, path):
    """The name of the [[quality.derived]] entry whose paths hold this file, or None."""
    if isinstance(path, str):
        for entry in cfg["quality"].get("derived", []):
            if any(path == own or (own.endswith("/") and path.startswith(own)) for own in entry["paths"]):
                return entry["name"]
    return None


def selected(cfg, name):
    locations = (location for layout in cfg.get("quality", {}).get("migrations", []) for location in layout["locations"])
    return (name in cfg["workspace"]["files"] or any(name.startswith(p) for p in cfg["workspace"]["prefixes"])
            or any(name.startswith(location + "/") for location in locations))
