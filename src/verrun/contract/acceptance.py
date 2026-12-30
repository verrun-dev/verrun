"""Reject promises of evidence the workflow cannot collect. A route is never proof of success."""
import re

from ..intake import production
from ..kernel import Blocked
from ..quality import required
from ..scope_mentions import heading_name


# Existing free-form criteria remain valid. Check explicit citations and narrowly recognisable
# execution promises, without interpreting examples, test assertions or arbitrary shell commands.
_CITATION = re.compile(r"\[(check|test):\s*([^\]\n]*)\]", re.I)
_CRITERION = re.compile(r"\bAC-?\d{1,5}\b", re.I)
_EXTERNAL = re.compile(
    r"\b(?:scratch|ad[ -]?hoc|standalone|out[- ]of[- ]tree|temporary)\s+"
    r"(?:(?:Java|Kotlin|JVM|ABI|consumer|CLI)\s+)?(?:probes?|callers?|scripts?|harness(?:es)?)\b"
    r"|\b(?:temporary|scratch) (?:artifacts?|files?|space) outside (?:the )?(?:tracked diff|workspace|repo\w*|scope)\b"
    r"|\bmanual(?:ly)? (?:CLI|command[- ]line|terminal|shell|smoke test)\b"
    r"|\b(?:run|execute|invoke|launch|test|verify) (?:the )?CLI manually\b"
    r"|\bmanually (?:run|execute|invoke|launch)\b", re.I)
_PROBE = re.compile(r"\b[A-Z][A-Za-z0-9_]*Probe\b")
_JAVAP = re.compile(r"\bjavap\b", re.I)
_MENTION = re.compile(
    r"\b(?:do not|never|no|without|does not|must not|document(?:s|ed|ing)?|"
    r"describe(?:s|d)?|explain(?:s|ed)?|source inspection|inspect (?:the )?source)\b", re.I)


def _checks(cfg, task):
    return {item["name"]: item for item in cfg["quality"].get("checks", ())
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


def _issue(line, checks, tests):
    cited = []
    test = False
    for kind, value in _CITATION.findall(line):
        name = value.strip().strip("`")
        if kind.lower() == "test":
            test = True
            if name not in tests:
                return "a test outside test_files"
        elif name not in checks:
            return "an unavailable quality check"
        else:
            cited.append(checks[name])

    for pattern in (_EXTERNAL, _JAVAP, _PROBE):
        for match in pattern.finditer(line):
            prefix = line[:match.start()]
            if mention := _MENTION.search(prefix):
                if not re.search(r"\b(?:then|also|must|require[sd]?|and run)\b", prefix[mention.end():], re.I):
                    continue
            if pattern == _EXTERNAL:
                return "a manual or scratch execution"
            if pattern == _JAVAP:
                if not test and not any(item["argv"][0].rsplit("/", 1)[-1] == "javap" for item in cited):
                    return "an unconfigured javap execution"
            if pattern == _PROBE:
                probe = match.group()
                if not (any(path.rsplit("/", 1)[-1].split(".")[0] == probe for path in tests)
                        or any(probe in item["argv"] for item in cited)):
                    return "a probe outside test_files and configured checks"
    return None


def problem(cfg, task, lines):
    """Return only controlled diagnostics. Never echo untrusted command text or check arguments."""
    checks = _checks(cfg, task)
    tests = set(task.get("test_files") or ()) - set(task.get("delete_files") or ())
    # Join wrapped lines, keeping separate list items and sentences independent.
    body = "\n".join(lines)
    for item in re.split(r"\n(?=\s*(?:[-*+|#]|AC-?\d|\d+[.)]))", body):
        ac = _CRITERION.search(item)
        for line in re.split(r"(?<=[.;!?])\s+|\bbut\s+", item, flags=re.I):
            if not (issue := _issue(line.strip(), checks, tests)):
                continue
            where = ac.group().upper() if ac else "The proposed verification"
            return (f"{where} requires {issue}. Keep the required behavior. Cite an automated test in "
                    f"test_files or an applicable [check: NAME] from quality.checks ({check_names(cfg, task)}). "
                    "Use source inspection only for directly observable facts. If execution is essential "
                    "and no route exists, ask the owner for the missing scope or check.")
    return None


def check_refinement(cfg, detail, spec):
    if detail["outcome"] == "ready":
        task = dict(detail, production_changed=any(production(cfg, p) for p in detail["implementation_files"]))
        if reason := problem(cfg, task, _criteria(spec)):
            raise Blocked(reason, code="refinement_scope")
