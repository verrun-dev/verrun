"""Read-only ordering of whole file sets. No file access, approvals or task creation."""
from graphlib import CycleError, TopologicalSorter
import re

from .kernel.config_primitives import complete_layout, module_consumers, module_for


class Unclear(ValueError):
    """No ordering can be recommended from the information at hand."""


_NAME = r"[a-z][a-z0-9_-]{0,39}"
_UNIT = re.compile(rf"- unit ({_NAME})(?: after ({_NAME}(?:, *{_NAME})*))?: (.+)")


def parse(spec):
    """Read just the optional unit list in Dependencies. Ignore unrelated specification prose."""
    if not isinstance(spec, str) or len(spec) > 32768:
        return None
    units = {}
    dependencies = False
    for line in spec.splitlines():
        line = line.strip()
        if line.startswith("## "):
            dependencies = line.casefold() == "## dependencies"
        elif dependencies and line.startswith("- unit "):
            match = _UNIT.fullmatch(line)
            if not match or match[1] in units:
                raise Unclear("Use a distinct name and exact paths for each unit")
            files = [s.strip() for s in match[3].split(",")]
            requires = {s.strip() for s in match[2].split(",")} if match[2] else set()
            units[match[1]] = files, requires
    return units or None


def _modules(paths, options):
    if not options.get("modules"):
        return {}
    if not complete_layout(options):
        raise Unclear("Confirm dependencies for every affected module")
    owners = {p: module_for(options, p) for p in paths}
    if not all(owners.values()):
        raise Unclear("Identify which module owns each proposed file")
    return owners


def _prerequisites(units, owners, options):
    """Include indirect consumers even if none of the intermediate module's files change."""
    graph = {name: set(requires) for name, (_, requires) in units.items()}
    if any(not needs <= graph.keys() for needs in graph.values()):
        raise Unclear("Identify the missing prerequisite before splitting")
    by_module = {}
    for name, (files, _) in units.items():
        for path in files:
            if path in owners:
                by_module.setdefault(owners[path], set()).add(name)
    for module, providers in by_module.items():
        consumers = module_consumers(options, {module}) - {module}
        for downstream in consumers & by_module.keys():
            for name in by_module[downstream]:
                graph[name].update(providers - {name})
    return graph


def order(paths, tests, options, limit, units=None, imports=()):
    """Order prerequisites before their consumers. No evidence comes from a shared basename."""
    owners = _modules(paths, options)
    if not units:
        if len(set(owners.values())) < 2:
            raise Unclear("Identify the first independent change, its prerequisites and its tests")
        units = {}
        for path, module in owners.items():
            units.setdefault(module, ([], set()))[0].append(path)
    covered = [path for files, _ in units.values() for path in files]
    if sorted(paths) != sorted(covered) or len(set(covered)) != len(covered):
        raise Unclear("Include every proposed file exactly once")
    for index, (files, _) in enumerate(units.values(), 1):
        if not set(files) - tests:
            raise Unclear("Keep tests with their implementation")
        if len(files) > limit:
            count = len(tests.intersection(files))
            raise Unclear(f"Unit {index} has {len(files)} files including {count} test{'s' if count != 1 else ''}. "
                          f"Aim for at most {limit} per unit. Keep each change together with its tests")
    graph = _prerequisites(units, owners, options)
    unit_for = {path: name for name, (files, _) in units.items() for path in files}
    for user, provider in imports:
        if unit_for[user] != unit_for[provider]:
            graph[unit_for[user]].add(unit_for[provider])
    sorter = TopologicalSorter(graph)
    try:
        sorter.prepare()
    except CycleError:
        raise Unclear("Keep mutually dependent changes together and review the cycle") from None
    parts = []
    while sorter.is_active():
        ready = sorter.get_ready()
        # Keep independent peers together before combining adjacent groups that fit.
        wave = []
        for files in sorted(sorted(units[name][0]) for name in ready):
            if not wave or len(wave[-1]) + len(files) > limit:
                wave.append([])
            wave[-1].extend(files)
        for group in wave:
            if parts and len(parts[-1]) + len(group) <= limit:
                parts[-1].extend(group)
            else:
                parts.append(group)
        sorter.done(*ready)
    return parts


def check_migrations(parts, options, contracts, integration):
    """Do not advise a split that would lose combined review or migration test coverage."""
    locations = tuple(location + "/" for row in options.get("migrations", ()) for location in row["locations"])
    for part in parts:
        for path in part:
            if not path.startswith(locations):
                continue
            if not contracts.issubset(part):
                raise Unclear("Keep the migration and editable API contract together for owner approval")
            candidates = integration.intersection(part)
            if options.get("modules"):
                allowed = module_consumers(options, {module_for(options, path)})
                candidates = {p for p in candidates if module_for(options, p) in allowed}
            if not candidates:
                raise Unclear("Keep each migration with an integration test in its module or a consumer")
