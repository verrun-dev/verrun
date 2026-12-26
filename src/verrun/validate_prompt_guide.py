"""Read-only, bounded validation of the local prompt engineering guide.

Run from a checkout:
    python3 -B src/verrun/validate_prompt_guide.py
    python3 -B src/verrun/validate_prompt_guide.py --root . --guide path/to/guide.md --json

Relative guide paths are relative to --root, not the shell directory. The default
guide is ignored local data and is not required by the test suite or a release.
Exit 0 means the supported automated checks passed, not that all prose is true.
Exit 1 means drift, invalid input, or an automated check that could not complete.
Source is parsed with AST, never imported or executed. No commands, model calls,
network requests, edits, or golden regeneration are performed.
"""
from __future__ import annotations

import argparse
import ast
from dataclasses import asdict, dataclass
import json
from pathlib import Path
import re
from string import Template
import sys
from urllib.parse import unquote, urlsplit

MINIMUM_PYTHON = (3, 11)


def check_python_version(version_info=None):
    """Return an error message when running on an unsupported Python version, else None."""
    current = sys.version_info if version_info is None else version_info
    if tuple(current[:2]) < MINIMUM_PYTHON:
        return (f"validate_prompt_guide requires Python {MINIMUM_PYTHON[0]}.{MINIMUM_PYTHON[1]}+; "
                f"found {current[0]}.{current[1]}.{current[2]}. "
                "Use Homebrew Python (/opt/homebrew/bin/python3) or activate a Python 3.11+ environment.")
    return None


DEFAULT_GUIDE = ".verrun/local/PROMPT-ENGINEERING-GUIDE-RELIABLE-CODING-WORKFLOWS.md"
INTAKE = "src/verrun/intake.py"
NUMBER = r"(?P<value>\d[\d,_]*|five)"
LIMITS = (
    ("refinement_entries", rf"Up to {NUMBER} entries in each refinement list", None),
    ("plan_files", rf"Up to {NUMBER} declared plan files", "MAX_PLAN_FILES"),
    ("edit_hunks", rf"Up to {NUMBER} edit hunks per writer response", "MAX_EDIT_HUNKS"),
    ("edit_chars", rf"A {NUMBER}-character combined", "MAX_EDIT_CHARS"),
    ("new_file_chars", rf"A {NUMBER}-character new-file limit", "MAX_NEW_FILE_CHARS"),
    ("test_updates", rf"Up to {NUMBER} approved existing-test updates", "MAX_TEST_UPDATES"),
    ("test_update_lines", rf"bounded by {NUMBER} lines", "MAX_TEST_UPDATE_LINES"),
    ("test_update_chars", rf"lines and {NUMBER} characters", "MAX_TEST_UPDATE_CHARS"),
)
MANUAL = (
    ("review.roles", "Check role, policy and stage instructions for semantic contradictions."),
    ("review.routing", "Check verification precedence and the task-specific reason for each route."),
    ("review.handoffs", "Trace criteria, contracts, notes and finding IDs through actual downstream prompts."),
    ("review.behavior", "Run appropriate fake-provider and execution tests; static evidence is not runtime proof."),
    ("review.evaluations", "Historical observations and proposed improvements need separate approved evaluations."),
)


@dataclass(frozen=True)
class Check:
    name: str
    status: str
    message: str
    guide_line: int | None = None
    source: str | None = None


def prose(text):
    """Exclude fenced examples while retaining original line numbers."""
    lines, fence, width = [], None, 0
    for line in text.splitlines():
        marker = re.match(r"^\s{0,3}(`{3,}|~{3,})(.*)$", line)
        if fence:
            if marker and marker[1][0] == fence and len(marker[1]) >= width and not marker[2].strip():
                fence = None
            lines.append("")
        elif marker:
            fence, width = marker[1][0], len(marker[1])
            lines.append("")
        else:
            lines.append(line)
    return "\n".join(lines)


def read_tree(root, relative):
    path = (root / relative).resolve()
    if not path.is_relative_to(root):
        raise ValueError(f"Source leaves the repository: {relative}")
    return ast.parse(path.read_text(encoding="utf-8"), filename=relative)


def literal(tree, name):
    """Read a unique module-level literal assignment, including tuple unpacking."""
    found, accepted = [], set()
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets, expression = node.targets, node.value
        elif isinstance(node, ast.AnnAssign):
            targets, expression = [node.target], node.value
        else:
            continue
        for target in targets:
            if isinstance(target, ast.Name) and target.id == name:
                found.append((ast.literal_eval(expression), node.lineno))
                accepted.add(id(target))
            elif isinstance(target, (ast.Tuple, ast.List)):
                names = [item.id if isinstance(item, ast.Name) else None for item in target.elts]
                if name in names:
                    values = ast.literal_eval(expression)
                    if not isinstance(values, (tuple, list)) or len(values) != len(names):
                        raise ValueError(f"Unsupported assignment of {name}")
                    found.append((values[names.index(name)], node.lineno))
                    accepted.update(id(item) for item in target.elts
                                    if isinstance(item, ast.Name) and item.id == name)
    stores = {id(node) for node in ast.walk(tree) if isinstance(node, ast.Name) and node.id == name
              and isinstance(node.ctx, (ast.Store, ast.Del))}
    other_bindings = any(
        (isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name == name)
        or (isinstance(node, ast.alias) and (node.asname or node.name.split(".")[0]) == name)
        or (isinstance(node, ast.ExceptHandler) and node.name == name)
        for node in ast.walk(tree))
    if len(found) != 1 or stores != accepted or other_bindings:
        raise ValueError(f"Expected one literal assignment of {name}")
    return found[0]


def conjuncts(node):
    """Only direct comparisons and AND operands are mandatory guard conditions."""
    if isinstance(node, ast.BoolOp) and isinstance(node.op, ast.And):
        return [part for value in node.values for part in conjuncts(value)]
    return [node]


def refinement_limit(tree):
    """Recognize the documented list bound, refusing unknown validation shapes."""
    functions = [node for node in tree.body
                 if isinstance(node, ast.FunctionDef) and node.name == "validate_refinement"]
    if len(functions) != 1:
        raise ValueError("Expected one validate_refinement function")
    found = []
    for loop in functions[0].body:
        if not isinstance(loop, ast.For) or not isinstance(loop.iter, (ast.Tuple, ast.List)):
            continue
        if tuple(ast.literal_eval(loop.iter)) != ("paths", "test_files", "implementation_files", "findings"):
            continue
        if not isinstance(loop.target, ast.Name) or loop.target.id != "key" or len(loop.body) != 2:
            continue
        assignment, guard = loop.body
        if not (isinstance(assignment, ast.Assign) and len(assignment.targets) == 1
                and isinstance(assignment.targets[0], ast.Name) and assignment.targets[0].id == "values"
                and isinstance(assignment.value, ast.Subscript)
                and isinstance(assignment.value.value, ast.Name) and assignment.value.value.id == "detail"
                and isinstance(assignment.value.slice, ast.Name) and assignment.value.slice.id == "key"
                and isinstance(guard, ast.Expr) and isinstance(guard.value, ast.Call)
                and isinstance(guard.value.func, ast.Name) and guard.value.func.id == "require"
                and len(guard.value.args) >= 1):
            continue
        for node in conjuncts(guard.value.args[0]):
            if (isinstance(node, ast.Compare) and isinstance(node.left, ast.Call)
                    and isinstance(node.left.func, ast.Name) and node.left.func.id == "len"
                    and len(node.left.args) == 1 and isinstance(node.left.args[0], ast.Name)
                    and node.left.args[0].id == "values" and len(node.ops) == 1
                    and isinstance(node.ops[0], ast.LtE)):
                bound = node.comparators[0]
                value = literal(tree, bound.id)[0] if isinstance(bound, ast.Name) else ast.literal_eval(bound)
                found.append((value, node.lineno))
    if len(found) != 1:
        raise ValueError("Cannot identify the refinement list bound unambiguously")
    return found[0]


def compare(name, documented, current, line, source):
    status = "PASS" if documented == current else "DRIFT"
    return Check(name, status, f"Documented {documented!r}; current source {current!r}.", line, source)


def limit_checks(text, tree):
    checks = []
    for name, pattern, symbol in LIMITS:
        matches = list(re.finditer(pattern, text, re.I))
        if len(matches) != 1:
            checks.append(Check(f"limit.{name}", "UNVERIFIED",
                                "Expected one supported limit claim; wording may have changed."))
            continue
        match = matches[0]
        line = text.count("\n", 0, match.start()) + 1
        raw = match["value"].lower()
        try:
            documented = 5 if raw == "five" else int(raw.replace(",", "").replace("_", ""))
            value, source_line = literal(tree, symbol) if symbol else refinement_limit(tree)
            if type(value) is not int or value <= 0:
                raise ValueError("Expected a positive integer limit")
            checks.append(compare(f"limit.{name}", documented, value, line, f"{INTAKE}:{source_line}"))
        except (ValueError, TypeError, SyntaxError) as error:
            checks.append(Check(f"limit.{name}", "UNVERIFIED", str(error), line, INTAKE))
    return checks


def route_checks(text, tree):
    checks = []
    routes = tuple(sorted(set(re.findall(r"^### (RED|GREEN|Preserve):", text, re.M))))
    phases = tuple(sorted(set(re.findall(r"`(before_[a-z]+)`", text))))
    for name, documented, symbol in (("routes", tuple(item.lower() for item in routes), "VERIFICATIONS"),
                                     ("test_update_phases", phases, "PHASES")):
        try:
            current, line = literal(tree, symbol)
            if not isinstance(current, (tuple, list)) or not all(isinstance(item, str) for item in current):
                raise ValueError(f"Unsupported {symbol}")
            checks.append(compare(name, tuple(sorted(documented)), tuple(sorted(current)), None,
                                  f"{INTAKE}:{line}"))
        except (ValueError, TypeError, SyntaxError) as error:
            checks.append(Check(name, "UNVERIFIED", str(error), source=INTAKE))
    return checks


def link_checks(text, guide, root):
    """Check inline file-link targets only, not anchors or remote content."""
    checks = []
    for index, match in enumerate(re.finditer(r"(?<!!)\[[^\]\n]+\]\(([^)\n]+)\)", text), 1):
        line = text.count("\n", 0, match.start()) + 1
        name = f"link.{index}"
        try:
            destination = re.fullmatch(r"""\s*(?:<([^>]+)>|(\S+?))(?:\s+(?:"[^"]*"|'[^']*'))?\s*""",
                                       match[1])
            if not destination:
                checks.append(Check(name, "UNVERIFIED", "Unsupported inline link syntax.", line))
                continue
            target = urlsplit(destination[1] or destination[2])
            if target.scheme or target.netloc or not target.path:
                checks.append(Check(name, "MANUAL", "Remote or fragment-only link not checked.", line))
                continue
            path = (guide.parent / unquote(target.path)).resolve()
            if not path.is_relative_to(root):
                raise ValueError("Local link leaves the repository")
            relative = path.relative_to(root).as_posix()
            checks.append(Check(name, "PASS" if path.is_file() else "ERROR",
                                "File target exists." if path.is_file() else "Missing file target.",
                                line, relative))
        except (OSError, ValueError, RuntimeError) as error:
            checks.append(Check(name, "ERROR", str(error), line))
    if not checks:
        checks.append(Check("links", "UNVERIFIED", "No supported inline source links found."))
    return checks


def template_checks(root):
    try:
        directory = (root / "src/verrun/prompts").resolve()
    except (OSError, RuntimeError) as error:
        return [Check("templates", "ERROR", f"Cannot resolve prompt directory: {error}")]
    if not directory.is_relative_to(root) or not directory.is_dir():
        return [Check("templates", "UNVERIFIED", "Missing or external prompt directory.")]
    checks = []
    for path in sorted(directory.rglob("*.txt")):
        relative = path.relative_to(root).as_posix()
        name = f"template.{path.relative_to(directory).as_posix()}"
        try:
            if not path.resolve().is_relative_to(root):
                raise ValueError("Prompt template leaves the repository")
            template = Template(path.read_text(encoding="utf-8"))
            valid = template.is_valid()
            checks.append(Check(name, "PASS" if valid else "ERROR",
                                "Template syntax valid; caller-supplied values not verified." if valid
                                else "Invalid string.Template placeholder syntax.", source=relative))
        except (OSError, UnicodeError, ValueError, RuntimeError) as error:
            checks.append(Check(name, "ERROR", str(error), source=relative))
    return checks or [Check("templates", "UNVERIFIED", "No prompt templates found.")]


def validate(root, guide):
    checks = []
    try:
        root, guide = Path(root).resolve(), Path(guide).resolve()
        text = prose(guide.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, RuntimeError) as error:
        return [Check("guide", "ERROR", f"Cannot read guide: {error}")]
    numbers = re.findall(r"^## (\d+)\. ", text, re.M)
    structure = (bool(re.search(r"^# Prompt Engineering Guide for Reliable Coding Workflows$", text, re.M))
                 and numbers == [str(number) for number in range(1, 16)]
                 and bool(re.search(r"^## \d+\. Testing strategies$", text, re.M)))
    checks.append(Check("guide.structure", "PASS" if structure else "ERROR",
                        "Expected guide title, ordered sections 1–15 and Testing strategies section."))
    checks += link_checks(text, guide, root)
    try:
        tree = read_tree(root, INTAKE)
    except (OSError, UnicodeError, SyntaxError, ValueError, RuntimeError) as error:
        checks.append(Check("source.intake", "UNVERIFIED", f"Cannot parse current intake source: {error}",
                            source=INTAKE))
    else:
        checks += limit_checks(text, tree)
        checks += route_checks(text, tree)
    checks += template_checks(root)
    checks += [Check(name, "MANUAL", message) for name, message in MANUAL]
    return checks


def main(argv=None):
    if message := check_python_version():
        print(message, file=sys.stderr)
        return 1
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2],
                        help="Checkout to inspect; source files are never imported or executed.")
    parser.add_argument("--guide", type=Path, default=Path(DEFAULT_GUIDE),
                        help="Guide file (relative to --root unless absolute).")
    parser.add_argument("--json", action="store_true", help="Print one machine-readable JSON document.")
    args = parser.parse_args(argv)
    root, guide = args.root, args.root / args.guide
    try:
        root, guide = root.resolve(), guide.resolve()
        checks = validate(root, guide)
    except (OSError, RuntimeError) as error:
        checks = [Check("input", "ERROR", f"Cannot resolve input paths: {error}")]
    counts = {status: sum(check.status == status for check in checks)
              for status in ("PASS", "DRIFT", "ERROR", "UNVERIFIED", "MANUAL")}
    passed = not any(counts[status] for status in ("DRIFT", "ERROR", "UNVERIFIED"))
    scope = ("Bounded static checks only. Historical limits are compared with the current working tree; "
             "drift does not make a historical statement false. Recommendations and semantic behavior "
             "are not automatically verified. No inspected source, commands, model calls or remote links "
             "were executed.")
    if args.json:
        print(json.dumps({"guide": str(guide), "root": str(root), "automated_checks_passed": passed,
                          "scope": scope, "counts": counts, "checks": [asdict(check) for check in checks]},
                         indent=2))
    else:
        print(f"Prompt guide validation: {guide}\n{scope}\n")
        for check in checks:
            where = f" (guide line {check.guide_line})" if check.guide_line else ""
            evidence = f" [{check.source}]" if check.source else ""
            print(f"{check.status}: {check.name}{where}: {check.message}{evidence}")
        print("\n" + ", ".join(f"{count} {status}" for status, count in counts.items()))
        print("Automated checks passed; manual review remains." if passed else
              "Automated checks did not pass; inspect drift, errors and unverified checks.")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
