"""Keep one RED selector and bind every other module to its full-build evidence."""
from pathlib import PurePosixPath

from .class_evidence import RequiredClass
from .core import json_sha, require
from .kernel.config_primitives import complete_layout, module_for
from .evidence import DEFAULT_FORMAT
from .evidence.groups import report_key
from .quality import module_of, red_file


def integration_test(path):
    # Keep technology code out of startup and the proposal discovery process.
    from .technologies._jvm_coverage import integration_input
    return bool(integration_input(path))


def _layout(options, module):
    return next((entry for entry in options.get("module_layout", ()) if entry["path"] == module), None)


def _source(path, module, roots):
    """Class path below a declared source set, without the language folder."""
    file = PurePosixPath(path)
    if file.suffix not in {".java", ".kt"}:
        return None
    for root in roots:
        base = PurePosixPath(module) / root
        if base in file.parents:
            parts = file.relative_to(base).with_suffix("").parts
            if base.name not in {"java", "kotlin"}:
                if len(parts) < 2 or parts[0] not in {"java", "kotlin"}:
                    continue
                parts = parts[1:]
            return ".".join(parts)
    return None


def _module_selector(options):
    red = options.get("red", {})
    return (red.get("selector_kind") == "jvm_class" and len(options.get("modules", [])) > 1
            and (not options.get("module_layout") or complete_layout(options))
            and red.get("report_format", DEFAULT_FORMAT) == DEFAULT_FORMAT
            and red.get("report_identity", "default") == "default"
            and red.get("reports", "").startswith("{module}/")
            and any("{module}" in arg for arg in red.get("argv", []))
            and any(token in arg for arg in red["argv"] for token in ("{suite}", "{class}", "{test_file}")))


def available(options):
    return _module_selector(options) and (bool(options.get("integration_reports"))
                                          or any(e.get("integration_reports") for e in options.get("module_layout", ())))


def report_group(options, module, patterns):
    matches = [report_key(check["name"], label) for check in options["checks"]
               if "when" not in check and check.get("report_format", DEFAULT_FORMAT) == DEFAULT_FORMAT
               for label, pattern in check.get("reports", {}).items()
               if pattern in patterns and module_of(pattern, options["build_directories"]) == module]
    require(len(matches) == 1, f"Cross-module RED needs one mandatory full-build report group for {module}")
    return matches[0]


def late_units(options, task):
    """One RED file plus existing JVM unit files edited exclusively by approved before_green replacements."""
    updates = task.get("test_updates") or ()
    paths = task.get("test_files") or ()
    if (not updates or task.get("verification") != "red" or not _module_selector(options)
            or len({module_for(options, path) for path in paths}) < 2):
        return ()
    primary = red_file(paths, task["red_suite"], "jvm_class")
    found = {}
    for path in paths:
        if path == primary:
            continue
        phases = {item.get("phase") for item in updates if item["path"] == path}
        module = module_for(options, path)
        if phases != {"before_green"} or not module or integration_test(path):
            return ()
        entry = _layout(options, module)
        unit = options["red"]["reports"].replace("{module}", module)
        owner = _source(path, module, entry.get("unit_sources", ()) if entry else ("src/test",))
        if (not owner or (entry and unit not in entry.get("unit_reports", ()))
                or unit in options.get("integration_reports", ())):
            return ()
        item = RequiredClass(path, report_group(options, module, [unit]), module, owner)
        require(item.identity not in found, f"Ambiguous unit test class {owner} in {module}")
        found[item.identity] = item
    return tuple(sorted(found.values()))


def primary_group(options, task):
    paths = task.get("test_files") or ()
    if (task.get("verification") != "red" or not (available(options) or late_units(options, task))
            or len({module_for(options, path) for path in paths}) < 2):
        return None
    primary = red_file(paths, task["red_suite"], "jvm_class")
    module = module_for(options, primary)
    unit = options["red"]["reports"].replace("{module}", module)
    if entry := _layout(options, module):
        require(unit in entry.get("unit_reports", ()) and _source(primary, module, entry.get("unit_sources", ())),
                "Select a unit test for cross-module RED")
    require(module and unit not in options.get("integration_reports", ()) and not integration_test(primary),
            "Select a unit test for cross-module RED")
    return report_group(options, module, [unit])


def record_primary(options, task, accepted, cases, inventory):
    """The ordinary RED check searches across reports. Also prove the exact group for this route."""
    if group := primary_group(options, task):
        passed = [item for item, status in cases.get(group, ()) if status == "passed"]
        require(accepted and all(item in passed for item in accepted),
                f"MISSING_EVIDENCE: full build did not confirm the RED tests in {group}")
        late = late_units(options, task)
        for item in late:
            require(any(status == "passed" and case.get("module") == item.module and case.get("class") == item.owner
                        for case, status in cases.get(item.group, ())),
                    f"MISSING_EVIDENCE: full build did not confirm {item.owner} in {item.group}")
        inventory["red_group"] = json_sha([group, accepted, *late])


def verify_primary(options, task, accepted, records):
    if group := primary_group(options, task):
        digest = json_sha([group, accepted, *late_units(options, task)])
        require(accepted and any(r.get("baseline_inventory", {}).get("red_group") == digest for r in records),
                f"MISSING_EVIDENCE: missing RED confirmation for {group}")


def companions(options, task):
    """Resolve the same identities before approval and when checking a saved GREEN."""
    if not primary_group(options, task) or late_units(options, task):
        return set()
    paths = task["test_files"]
    primary = red_file(paths, task["red_suite"], "jvm_class")
    module = module_for(options, primary)
    found = {}
    for path in paths:
        if path == primary:
            continue
        other = module_for(options, path)
        entry = _layout(options, other)
        if entry:
            owner = _source(path, other, entry.get("integration_sources", ()))
            shared = _source(path, other, entry.get("unit_sources", ()))
            reports = entry.get("integration_reports", ())
        else:
            owner = _source(path, other, ("src/test", "src/it", "src/integrationTest"))
            shared = True
            reports = options.get("integration_reports", ())
        require(other and other != module and owner and (not shared or integration_test(path)),
                f"Cross-module RED needs a separate integration test in another module: {path}")
        group = report_group(options, other, reports)
        item = RequiredClass(path, group, other, owner)
        require(item.identity not in found, f"Ambiguous integration test class {owner} in {other}")
        found[item.identity] = item
    return set(found.values())
