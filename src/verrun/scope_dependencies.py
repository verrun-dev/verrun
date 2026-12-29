"""Read-only ordering of whole file sets. No file access, approvals or task creation."""
from graphlib import CycleError, TopologicalSorter
import re

from . import module_red
from .evidence import DEFAULT_FORMAT
from .kernel.config_primitives import complete_layout, module_consumers, module_for
from .quality import module_of
from .verification_coverage import integration_groups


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
    owners = {p: module_for(options, p) for p in sorted(paths)}
    if not all(owners.values()):
        raise Unclear("Identify which module owns each proposed file")
    return owners


def _owner_for_test(options, path):
    return module_for(options, path) if options.get("modules") else ""


def _configured_report_modules(options):
    """Return (has_report_config, unit_modules, integration_modules) from mandatory checks using the default report format."""
    checks = options.get("checks", ())
    explicit_it = set(options.get("integration_reports", ()))
    layout_rows = {row["path"]: row for row in options.get("module_layout", ())}
    has_config = bool(
        checks
        or explicit_it
        or any(row.get("unit_reports") or row.get("integration_reports") for row in layout_rows.values())
    )
    if not has_config:
        return False, set(), set()

    mandatory = {
        pattern
        for check in checks
        if "when" not in check and check.get("report_format", DEFAULT_FORMAT) == DEFAULT_FORMAT
        for pattern in check.get("reports", {}).values()
    }
    active_it = mandatory & integration_groups(options, mandatory)
    active_unit = mandatory - active_it

    modules = set(options.get("modules", ()))
    build_dirs = options.get("build_directories")

    def owner_of(pattern):
        owner = module_of(pattern, build_dirs) if build_dirs else (module_for(options, pattern) if modules else "")
        if modules:
            return owner if owner in modules and module_for(options, pattern) == owner else None
        return "" if owner == "" else None

    unit_mods = set()
    for p in active_unit:
        mod = owner_of(p)
        if mod is None:
            continue
        allowed = layout_rows.get(mod, {}).get("unit_reports")
        if not allowed or p in allowed:
            unit_mods.add(mod)

    it_mods = set()
    for p in active_it:
        mod = owner_of(p)
        if mod is None:
            continue
        allowed = layout_rows.get(mod, {}).get("integration_reports")
        if not allowed or p in allowed:
            it_mods.add(mod)

    return True, unit_mods, it_mods


def _tarjan_sccs(nodes, adj):
    """Deterministic Tarjan strongly connected components over sorted nodes."""
    index = 0
    indices = {}
    lowlink = {}
    on_stack = set()
    stack = []
    sccs = []
    for start in sorted(nodes):
        if start in indices:
            continue
        call_stack = [(start, iter(sorted(adj.get(start, ()))))]
        indices[start] = lowlink[start] = index
        index += 1
        stack.append(start)
        on_stack.add(start)
        while call_stack:
            v, it = call_stack[-1]
            try:
                w = next(it)
            except StopIteration:
                call_stack.pop()
                if call_stack:
                    parent = call_stack[-1][0]
                    if lowlink[v] < lowlink[parent]:
                        lowlink[parent] = lowlink[v]
                if lowlink[v] == indices[v]:
                    comp = []
                    while True:
                        u = stack.pop()
                        on_stack.remove(u)
                        comp.append(u)
                        if u == v:
                            break
                    sccs.append(sorted(comp))
                continue
            if w not in indices:
                indices[w] = lowlink[w] = index
                index += 1
                stack.append(w)
                on_stack.add(w)
                call_stack.append((w, iter(sorted(adj.get(w, ())))))
            elif w in on_stack and indices[w] < lowlink[v]:
                lowlink[v] = indices[w]
    return sorted(sccs)


def _reachable(start, adj):
    seen, stack = set(), [start]
    while stack:
        cur = stack.pop()
        for nxt in adj.get(cur, ()):
            if nxt not in seen:
                seen.add(nxt)
                stack.append(nxt)
    return seen


def _decompose_module(module_files, tests, imports, migration_prefixes=()):
    """Split an oversized module deterministically using real import/relation edges only."""
    ordered = sorted(module_files)
    file_set = set(ordered)
    impl_files = [p for p in ordered if p not in tests]
    test_files = [p for p in ordered if p in tests]
    if not impl_files:
        return [ordered]

    # adj[user] contains provider (provider must come before user)
    adj = {p: set() for p in ordered}
    for user, provider in imports:
        if user in file_set and provider in file_set and user != provider:
            adj[user].add(provider)

    mig_files = [p for p in impl_files if migration_prefixes and p.startswith(migration_prefixes)]
    it_files = [p for p in test_files if module_red.integration_test(p)]
    for t in test_files:
        targets = {p for p in adj.get(t, ()) if p in impl_files}
        if not targets and mig_files and t in it_files:
            targets = set(mig_files)
        if not targets:
            raise Unclear("Identify the first independent change, its prerequisites and its tests")
        # Ensure test never runs before any target it exercises.
        adj[t].update(targets)
        # Co-locate test with the most downstream target(s) using strict reachability so cycles stay intact.
        reach = {p: _reachable(p, adj) for p in targets}
        consumers = sorted(
            p for p in targets
            if not any(p in reach[other] and other not in reach[p] for other in targets if other != p)
        )
        for c in consumers:
            adj[c].add(t)

    # Keep module integration tests together with migrations in the same module.
    for mig in mig_files:
        for it in it_files:
            adj[mig].add(it)
            adj[it].add(mig)

    return _tarjan_sccs(ordered, adj)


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


def _migration_prefixes(options):
    return tuple(location.rstrip("/") + "/" for row in options.get("migrations", ()) for location in row["locations"])


def order(paths, tests, options, limit, units=None, imports=()):
    """Order prerequisites before their consumers. No evidence comes from a shared basename."""
    sorted_paths = sorted(paths)
    owners = _modules(sorted_paths, options)
    mig_prefixes = _migration_prefixes(options)
    if not units:
        if len(set(owners.values())) < 2:
            if not imports or len(sorted_paths) <= limit:
                raise Unclear("Identify the first independent change, its prerequisites and its tests")
            sub_groups = _decompose_module(sorted_paths, tests, imports, mig_prefixes)
            if len(sub_groups) < 2 and all(len(g) <= limit for g in sub_groups):
                raise Unclear("Identify the first independent change, its prerequisites and its tests")
            units = {f"part-{idx}": (g, set()) for idx, g in enumerate(sub_groups, 1)}
        else:
            by_mod = {}
            for path in sorted_paths:
                by_mod.setdefault(owners[path], []).append(path)
            units = {}
            for module in sorted(by_mod):
                mod_files = by_mod[module]
                if len(mod_files) > limit and imports:
                    sub_groups = _decompose_module(mod_files, tests, imports, mig_prefixes)
                    for idx, group in enumerate(sub_groups, 1):
                        units[f"{module}:{idx}"] = (group, set())
                else:
                    units[module] = (mod_files, set())
    covered = [path for files, _ in units.values() for path in files]
    if sorted_paths != sorted(covered) or len(set(covered)) != len(covered):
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
        if user in unit_for and provider in unit_for and unit_for[user] != unit_for[provider]:
            graph[unit_for[user]].add(unit_for[provider])
    sorter = TopologicalSorter(graph)
    try:
        sorter.prepare()
    except CycleError:
        raise Unclear("Keep mutually dependent changes together and review the cycle") from None
    parts = []
    while sorter.is_active():
        ready = sorted(sorter.get_ready())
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


def check_integration_evidence(parts, tests, options, integration=None):
    """Verify mandatory report modules and part ordering for unit and integration tests."""
    if integration is None:
        integration = {p for p in tests if module_red.integration_test(p)}
    else:
        integration = set(integration)
    has_config, unit_mods, it_mods = _configured_report_modules(options)
    modules = options.get("modules")
    part_of = {path: idx for idx, part in enumerate(parts) for path in part}
    if has_config:
        for path in sorted(integration):
            if path not in part_of:
                continue
            if _owner_for_test(options, path) not in it_mods:
                raise Unclear("Configure an integration report group for each module with integration tests")
        for path in sorted(tests - integration):
            if path not in part_of:
                continue
            if _owner_for_test(options, path) not in unit_mods:
                raise Unclear("Configure a unit test report group for each module with unit tests")
    if modules:
        for path in sorted(integration):
            if path not in part_of:
                continue
            mod = module_for(options, path)
            mod_impl = [p for p in part_of if p not in tests and module_for(options, p) == mod]
            if any(part_of[p] > part_of[path] for p in mod_impl):
                raise Unclear("Keep each integration test with or after the module implementation it verifies")


def check_migrations(parts, options, contracts, integration):
    """Do not advise a split that would lose combined review or migration test coverage."""
    has_config, _, it_mods = _configured_report_modules(options)
    locations = _migration_prefixes(options)
    for part in parts:
        for path in part:
            if not path.startswith(locations):
                continue
            if not contracts.issubset(part):
                raise Unclear("Keep the migration and editable API contract together for owner approval")
            candidates = integration.intersection(part)
            if options.get("modules"):
                allowed = module_consumers(options, {module_for(options, path)})
                if has_config:
                    allowed &= it_mods
                candidates = {p for p in candidates if module_for(options, p) in allowed}
            elif has_config and "" not in it_mods:
                candidates = set()
            if not candidates:
                raise Unclear("Keep each migration with an integration test in its module or a consumer")
