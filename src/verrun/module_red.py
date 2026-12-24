"""Keep one RED selector and bind every other module to its full-build integration evidence."""
from pathlib import PurePosixPath

from .class_evidence import RequiredClass
from .core import json_sha, require
from .evidence import DEFAULT_FORMAT
from .evidence.groups import report_key
from .quality import module_of, red_file


def integration_test(path):
    # Keep technology code out of startup and the proposal discovery process.
    from .technologies._jvm_coverage import integration_input
    return bool(integration_input(path))


def available(options):
    red = options.get("red", {})
    return (red.get("selector_kind") == "jvm_class" and len(options.get("modules", [])) > 1
            and bool(options.get("integration_reports"))
            and red.get("report_format", DEFAULT_FORMAT) == DEFAULT_FORMAT
            and red.get("report_identity", "default") == "default"
            and red.get("reports", "").startswith("{module}/")
            and any("{module}" in arg for arg in red.get("argv", []))
            and any(token in arg for arg in red["argv"] for token in ("{suite}", "{class}", "{test_file}")))


def report_group(options, module, patterns):
    matches = [report_key(check["name"], label) for check in options["checks"]
               if "when" not in check and check.get("report_format", DEFAULT_FORMAT) == DEFAULT_FORMAT
               for label, pattern in check.get("reports", {}).items()
               if pattern in patterns and module_of(pattern, options["build_directories"]) == module]
    require(len(matches) == 1, f"Cross-module RED needs one mandatory full-build report group for {module}")
    return matches[0]


def primary_group(options, task):
    paths = task.get("test_files") or ()
    if (task.get("verification") != "red" or not available(options)
            or len({path.split("/", 1)[0] for path in paths}) < 2):
        return None
    primary = red_file(paths, task["red_suite"], "jvm_class")
    module = primary.split("/", 1)[0]
    reports = options["integration_reports"]
    unit = options["red"]["reports"].replace("{module}", module)
    require(unit not in reports and not integration_test(primary), "Select a unit test for cross-module RED")
    return report_group(options, module, [unit])


def record_primary(options, task, accepted, cases, inventory):
    """The ordinary RED check searches across reports. Also prove the exact group for this route."""
    if group := primary_group(options, task):
        passed = [item for item, status in cases.get(group, ()) if status == "passed"]
        require(accepted and all(item in passed for item in accepted),
                f"MISSING_EVIDENCE: full build did not confirm the RED tests in {group}")
        inventory["red_group"] = json_sha([group, accepted])


def verify_primary(options, task, accepted, records):
    if group := primary_group(options, task):
        digest = json_sha([group, accepted])
        require(accepted and any(r.get("baseline_inventory", {}).get("red_group") == digest for r in records),
                f"MISSING_EVIDENCE: missing RED confirmation for {group}")


def companions(options, task):
    """Resolve the same identities before approval and when checking a saved GREEN."""
    if not primary_group(options, task):
        return set()
    paths = task["test_files"]
    primary = red_file(paths, task["red_suite"], "jvm_class")
    module = primary.split("/", 1)[0]
    found = {}
    for path in paths:
        if path == primary:
            continue
        file = PurePosixPath(path)
        other = file.parts[0]
        require(other != module and other in options["modules"] and len(file.parts) >= 5
                and file.parts[1] == "src" and file.parts[2] in {"test", "it", "integrationTest"}
                and file.parts[3] in {"java", "kotlin"} and file.suffix in {".java", ".kt"}
                and integration_test(path),
                f"Cross-module RED needs a separate integration test in another module: {path}")
        owner = ".".join(file.with_suffix("").parts[4:])
        group = report_group(options, other, options["integration_reports"])
        item = RequiredClass(path, group, other, owner)
        require(item.identity not in found, f"Ambiguous integration test class {owner} in {other}")
        found[item.identity] = item
    return set(found.values())
