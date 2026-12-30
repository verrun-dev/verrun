"""Pure configuration and engine location primitives."""
from graphlib import CycleError, TopologicalSorter
from pathlib import Path, PurePosixPath
import re

from .errors import Blocked, require
from .fs import environment_path, relative_path


# Files of the running engine a command may be given as one whole argument. The path is filled in when the
# command starts and always leads into the engine that runs the task, never into the repository under test.
ENGINE = Path(__file__).resolve().parents[1]
ENGINE_FILES = {"{engine_unittest_junit}": "unittest_junit.py",
                "{engine_jvm_abi}": "verification/jvm_abi.py"}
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
    if environment_path(name):
        return False
    locations = (location for layout in cfg.get("quality", {}).get("migrations", []) for location in layout["locations"])
    return (name in cfg["workspace"]["files"] or any(name.startswith(p) for p in cfg["workspace"]["prefixes"])
            or any(name.startswith(location + "/") for location in locations))


def module_for(options, path):
    """Longest declared module containing the file. Keep the legacy fallback for unconfigured projects."""
    modules = options.get("modules")
    if not modules:
        return path.partition("/")[0]
    return max((name for name in modules if path.startswith(name + "/")), key=len, default="")


def complete_layout(options):
    """The review editor can extend the plain module list before the graph has been updated."""
    return bool(options.get("module_layout")) and len(options["module_layout"]) == len(options.get("modules", ()))


def module_consumers(options, changed):
    """Include all dependants, including those two or more hops from an edit."""
    if not complete_layout(options):
        return set(options.get("modules", ())).union(changed)
    consumers = {}
    for row in options.get("module_layout", []):
        for dependency in row.get("depends_on", []):
            consumers.setdefault(dependency, set()).add(row["path"])
    affected = set(changed)
    todo = list(affected)
    while todo:
        new = consumers.get(todo.pop(), set()) - affected
        affected.update(new)
        todo.extend(new)
    return affected


def validate_module_layout(options):
    """Compile the optional module table into the same list used by legacy callers."""
    fields = {"unit_sources", "integration_sources", "unit_reports", "integration_reports", "depends_on"}
    layout = options["module_layout"]
    require(isinstance(layout, list) and layout, "module_layout needs a non-empty list of module tables")
    graph = {}
    for row in layout:
        require(isinstance(row, dict) and "path" in row and set(row) <= fields | {"path"},
                "module_layout needs a path and only known settings")
        path = row["path"]
        parts = relative_path(path).parts
        require(parts and all(re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9._-]*", part) for part in parts)
                and path not in graph and not build_output(path, options["build_directories"]),
                f"Invalid or repeated module path: {path!r}")
        for key in sorted(fields):
            values = row.get(key, [])
            require(strings(values) and len(set(values)) == len(values), f"{path}: invalid module {key}")
        graph[path] = row.get("depends_on", [])
    names = options.setdefault("modules", list(graph))
    require(strings(names) and len(names) == len(set(names)) and graph.keys() <= set(names),
            "Each module_layout path must appear once in modules")
    # Legacy additions may describe a new top-level folder only. Nested paths always need a validated row.
    for extra in set(names) - graph.keys():
        require(re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9._-]*", extra)
                and not build_output(extra, options["build_directories"]), f"Invalid module folder: {extra}")
    for path, dependencies in graph.items():
        require(set(dependencies) <= graph.keys(), f"{path}: module dependencies must be declared modules")
    try:
        TopologicalSorter(graph).prepare()
    except CycleError as error:
        raise Blocked("Module dependency cycle: " + " -> ".join(error.args[1])) from None

    reports = {pattern for check in options["checks"] for pattern in check.get("reports", {}).values()}
    used = set()
    for row in layout:
        path = row["path"]
        seen = []
        for kind in ("unit", "integration"):
            for source in row.get(kind + "_sources", []):
                full = path + "/" + source
                require(relative_path(source).parts and not set(source) & set("*?[]")
                        and module_for(options, full + "/file") == path
                        and not build_output(full, options["build_directories"])
                        and not any(full.startswith(other + "/") or other.startswith(full + "/")
                                    for other in seen), f"{path}: invalid or overlapping source root {source}")
                seen.append(full)
            for pattern in row.get(kind + "_reports", []):
                require(pattern in reports and pattern not in used and module_for(options, pattern) == path,
                        f"{path}: report must name a distinct configured group in this module: {pattern}")
                used.add(pattern)


TEST_ROLES = ("Unit tests", "Integration tests")
# Roles a project can give further name endings in [discovery.roles] of .verrun/verrun.toml.
NAMED_ROLES = ("Controller", "Service", "Repository", "Entity/DTO", "Security", *TEST_ROLES)


def project_roles(cfg):
    """The name endings a project adds to the built-in ones: {role: [ending, ...]} from [discovery.roles].

    The table only widens which files are named as unapproved layer examples. It grants nothing, so it is
    read here and not in the approved policy. A table that cannot be read stops with the key at fault.
    """
    table = cfg.get("discovery", {})
    require(isinstance(table, dict) and set(table) <= {"roles"}, "[discovery] in .verrun/verrun.toml holds only roles")
    roles = table.get("roles", {})
    require(isinstance(roles, dict), "[discovery.roles] is a table of role = [name endings]")
    for role, endings in roles.items():
        require(role in NAMED_ROLES, f"[discovery.roles]: unknown role {role!r}. Known: " + ", ".join(NAMED_ROLES))
        require(isinstance(endings, list) and 0 < len(endings) <= 16
                and all(isinstance(ending, str) and re.fullmatch(r"[A-Za-z][A-Za-z0-9]{1,31}", ending)
                        for ending in endings),
                f"[discovery.roles] {role}: list up to 16 name endings of letters and digits, such as UseCase")
    return roles
