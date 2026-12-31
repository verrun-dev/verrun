"""Reject promises of evidence the workflow cannot collect. A route is never proof of success."""
import re

from .. import feature_evidence
from ..evidence import DEFAULT_FORMAT
from ..intake import production
from ..kernel import Blocked, build_output, derived_owner, relative_path, selected
from ..kernel.config_primitives import module_consumers, module_for
from ..log_safety import diagnostic_line
from ..policy.write_access import test_candidate
from ..quality import module_of, required
from ..scope_mentions import heading_name
from ..verification_coverage import integration_groups


# Existing free-form criteria remain valid. Check explicit citations and narrowly recognisable
# execution promises, without interpreting examples, test assertions or arbitrary shell commands.
_CITATION = re.compile(r"\[(check|test):\s*([^\]\n]*)\]", re.I)
_CRITERION = re.compile(r"\bAC-?\d{1,5}\b", re.I)
_EXTERNAL = re.compile(
    r"\b(?:scratch|ad[ -]?hoc|standalone|out[- ]of[- ]tree|temporary)\s+"
    r"(?:(?:Java|Kotlin|JVM|ABI|consumer|CLI)\s+)?(?:probes?|callers?|scripts?|harness(?:es)?)\b"
    r"|\b(?:temporary|scratch) (?:artifacts?|files?|space) outside (?:the )?(?:tracked diff|workspace|repo\w*|scope)\b"
    r"|\b(?:scratch|temporary)\s+`?[-.\w/]+\.(?:kt|java|py|sh)\b"
    r"|\bmanual(?:ly)? (?:run of (?:the )?)?(?:CLI|command[- ]line|terminal|shell|smoke test)\b"
    r"|\b(?:run|execute|invoke|launch|test|verify) (?:the )?CLI manually\b"
    r"|\bmanually (?:run|execute|invoke|launch)\b", re.I)
_PROBE = re.compile(r"\b[A-Z][A-Za-z0-9_]*Probe\b")
_JAVAP = re.compile(r"\bjavap\b", re.I)
_MENTION = re.compile(
    r"\b(?:do not|never|no|without|does not|must not|document(?:s|ed|ing)?|"
    r"describe(?:s|d)?|explain(?:s|ed)?|source inspection|inspect (?:the )?(?:source|src)|"
    r"docs|README|documentation)\b", re.I)
_RESUMED = re.compile(r"\b(?:then|also|must|require[sd]?|and|plus)\b|\+", re.I)


def _checks(cfg, task):
    return {item["name"]: item for item in cfg.get("quality", {}).get("checks", ())
            if task is None or required(item, task)}


def check_names(cfg, task=None):
    """Before scope selection the conditional checks need an explicit qualification."""
    return ", ".join(name + (" (production only)" if task is None and "when" in item else "")
                     for name, item in _checks(cfg, task).items()) or "none"


def _criteria(spec):
    inside = False
    for line in spec.splitlines():
        if line.startswith("## "):
            inside = heading_name(line) == "acceptance criteria"
        elif inside:
            yield line


def _reported(options, task, path, cited):
    """Require a named report for this source. Prefer explicit mappings to JVM conventions."""
    module = ""
    if options.get("modules"):
        module = module_for(options, path)
        edits = [*(task.get("test_files") or ()), *(task.get("implementation_files") or ())]
        changed = {module_for(options, name) for name in edits}
        if not module or ("" not in changed and module not in module_consumers(options, changed)):
            return False
    reports = {(item["name"], label): pattern for item in cited
               if item.get("report_format", DEFAULT_FORMAT) == DEFAULT_FORMAT
               for label, pattern in item.get("reports", {}).items()
               if module_of(pattern, options["build_directories"]) == module}
    if not reports:
        return False
    rules = [rule for rule in options.get("test_classes", ())
             if path.startswith(rule["root"] + "/") and path.endswith(tuple(rule["suffixes"]))]
    if rules:
        return any(rule.get("module", "") == module and (rule["check"], rule["report"]) in reports for rule in rules)

    patterns = set(reports.values())
    integrations = integration_groups(options, patterns)
    integration = feature_evidence.is_integration_path(path)
    row = next((row for row in options.get("module_layout", ()) if row["path"] == module), None)
    if row:
        if not feature_evidence.JVM_SOURCE.fullmatch(path):
            return False
        # An integration test can also live under a shared unit source root.
        for kind in ("unit", "integration"):
            if any(path.startswith(f"{module}/{root}/") for root in row.get(kind + "_sources", ())):
                if integration or kind == "integration":
                    return not patterns.isdisjoint(row.get("integration_reports", ()))
                if not feature_evidence.UNIT_STEM.fullmatch(path.rsplit("/", 1)[-1].rsplit(".", 1)[0]):
                    return False
                return not (patterns - integrations).isdisjoint(row.get("unit_reports", ()))
        return False

    source = feature_evidence.UNIT.fullmatch(path) or feature_evidence.INTEGRATION_PATH.fullmatch(path)
    if not source or (source[1] or "") != module:
        return False
    if integration:
        return not patterns.isdisjoint(integrations)
    return bool(feature_evidence.UNIT_STEM.fullmatch(source[2])
                and options["red"]["reports"].replace("{module}", module) in patterns - integrations)


_UNROUTED_TEST = "a test outside test_files"


def _issue(line, checks, tests, covered, missing):
    cited = []
    references = {}
    unknown = False
    for kind, value in _CITATION.findall(line):
        name = value.strip().strip("`")
        if kind.lower() == "test":
            references[name] = None
        elif name not in checks:
            unknown = True
        else:
            cited.append(checks[name])

    gaps = [path for path in references if path not in tests and not covered(path, cited)]
    missing.update(dict.fromkeys(gaps))
    if unknown:
        return "an unavailable quality check"
    if gaps:
        return _UNROUTED_TEST
    writable_test = references.keys() & tests  # A read-only reference cannot supply an extra execution.
    for pattern in (_EXTERNAL, _JAVAP, _PROBE):
        for match in pattern.finditer(line):
            prefix = line[:match.start()]
            if mention := _MENTION.search(prefix):
                if not _RESUMED.search(prefix, mention.end()):
                    continue
            if pattern == _EXTERNAL:
                return "a manual or scratch execution"
            if pattern == _JAVAP:
                if not writable_test and not any(item["argv"][0].rsplit("/", 1)[-1] == "javap" for item in cited):
                    return "an unconfigured javap execution"
            if pattern == _PROBE:
                probe = match.group()
                if not (any(path.rsplit("/", 1)[-1].split(".")[0] == probe for path in tests)
                        or any(probe in item["argv"] for item in cited)):
                    return "a probe outside test_files and configured checks"
    return None


def problem(cfg, task, lines, *, baseline=None):
    """Return only controlled diagnostics. Never echo untrusted command text or check arguments."""
    checks = _checks(cfg, task)
    tests = set(task.get("test_files") or ()) - set(task.get("delete_files") or ())

    def covered(path, cited):
        # Only plans have an approved baseline. Its manifest also lists untracked files.
        if (not cited or not baseline or path in (task.get("delete_files") or ())
                or not isinstance(baseline.get("untracked"), list) or path in baseline["untracked"]
                or baseline.get("manifest", {}).get(path, {}).get("kind") not in {"F", "X"}):
            return False
        try:
            relative_path(path)
        except Blocked:
            return False
        return (diagnostic_line(path) == path and selected(cfg, path) and test_candidate(cfg, path)
                and not derived_owner(cfg, path) and not build_output(path, cfg["quality"]["build_directories"])
                and _reported(cfg["quality"], task, path, cited))

    # Collect citation gaps across the draft for the planner's one correction.
    # Keep the original first failure, including when no safe suggestion is possible.
    missing = {}
    only_gaps = True
    reason = None
    body = "\n".join(lines)
    for item in re.split(r"\n(?=[ \t]*(?:\n|[-*+|#]|AC-?\d|\d+[.)]))", body):
        ids = list(dict.fromkeys(ac.upper() for ac in _CRITERION.findall(item)))[:3]
        for line in re.split(r"(?<=[.;!?])\s+|\bbut\s+", item, flags=re.I):
            issue = _issue(line.strip(), checks, tests, covered, missing)
            if issue and issue != _UNROUTED_TEST:
                only_gaps = False
            if issue and not reason:
                where = ", ".join(ids) if ids else "The proposed verification"
                verb = "require" if len(ids) > 1 else "requires"
                reason = f"{where} {verb} {issue}. Keep the required behavior."
                if not baseline:
                    break
        if reason and not baseline:
            break
    if not reason:
        return None

    hints = []
    for path in missing:
        # A valid repository path may still contain punctuation that breaks a citation.
        if not re.fullmatch(r"[\w./-]{1,240}", path):
            continue
        matches = [f"[check: {name}]" for name, check in checks.items() if covered(path, [check])]
        if matches:
            hint = f"[test: {path}] with " + " or ".join(matches) + "."
            if diagnostic_line(hint) == hint and len(hint) <= 480:
                hints.append(hint)
                if len(hints) == 5:
                    break
    if not only_gaps or not hints or len(hints) < len(missing):
        reason += (" Cite an automated test in test_files or an applicable [check: NAME] "
                   f"from quality.checks ({check_names(cfg, task)}). "
                   "Use source inspection only for directly observable facts. If execution is essential "
                   "and no route exists, ask the owner for the missing scope or check.")
    if hints:
        reason += (" Cite each read-only test with a matching check in the same clause. "
                   + " ".join(hints) + " Leave these tests out of plan_files.")
    return reason


def check_refinement(cfg, detail, spec):
    if detail["outcome"] == "ready":
        task = detail
        if any("when" in item for item in cfg.get("quality", {}).get("checks", ())):
            task = dict(detail, production_changed=any(production(cfg, p) for p in detail["implementation_files"]))
        if reason := problem(cfg, task, _criteria(spec)):
            raise Blocked(reason, code="refinement_scope")


# A separate owner-supplied directive. The model cannot declare a mandatory check optional.
_MARKER = re.compile(r"\[\s*external\s*:", re.I)
_EXTERNAL_LINE = re.compile(r"(?:[-*] +)?(AC[1-9][0-9]{0,4}) \[external: ([A-Z][A-Z0-9_-]{0,63})\]")


def _external_lines(cfg, lines):
    result = {}
    configured = {name.upper() for name in _checks(cfg, None)}
    for line in lines:
        if not _MARKER.search(line):
            continue
        match = _EXTERNAL_LINE.fullmatch(line.strip())
        if not match or match[1] in result or match[2] in result.values() or match[2] in configured:
            raise Blocked("Use one unique AC number and external requirement per line. "
                          "Configured checks cannot be external.", code="refinement_scope")
        result[match[1]] = match[2]
    return result


def external_requirements(cfg, request, spec):
    """Compare the authenticated original request with the refined acceptance section."""
    expected = _external_lines(cfg, request.splitlines())
    lines = list(_criteria(spec))
    proposed = _external_lines(cfg, lines)
    identifiers = [match.upper().replace("-", "") for line in lines for match in _CRITERION.findall(line)]
    if expected != proposed or any(identifiers.count(key) != 1 for key in proposed):
        raise Blocked("Keep each owner-declared external criterion exactly once on its own acceptance line.",
                      code="refinement_scope")
    return proposed


def plan_problem(cfg, task, plan, approved, *, baseline=None):
    issue = problem(cfg, task, plan.splitlines(), baseline=baseline)
    if issue or not _MARKER.search(plan):
        return issue
    try:
        declared = _external_lines(cfg, plan.splitlines())
    except Blocked as error:
        return str(error)
    if not declared.items() <= (approved or {}).items():
        return "A plan cannot introduce an external evidence exception outside the approved scope."
    return None
