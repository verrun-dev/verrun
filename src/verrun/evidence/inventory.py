"""Compare logical test method multiplicities without treating a parameter as a method."""
from collections import Counter
from dataclasses import dataclass
import json
import re

from . import CaseId, SuiteEvidence
from ..kernel import Blocked, relative_path, require


IDENTIFIER = re.compile(r"(?!\d)[\w$]+")
_METHOD = re.compile(rf"({IDENTIFIER.pattern})(?:\([^)]*\))?(?:\[.*\])?")


@dataclass(frozen=True, order=True, slots=True)
class MethodId:
    module: str
    owner: str
    method: str


@dataclass(frozen=True, slots=True)
class Reduction:
    identity: MethodId
    baseline: int
    candidate: int


@dataclass(frozen=True, slots=True)
class InventoryDifference:
    missing: tuple[Reduction, ...]
    reduced: tuple[Reduction, ...]


def logical_name(name: str) -> str:
    # Only strip parameter suffixes from identifier-shaped names. Display names
    # containing arbitrary argument text stay exact: changing an object's printed
    # value may appear as a lost method. Use stable labels for preserve runs.
    match = _METHOD.fullmatch(name)
    return match[1] if match else name


def method_id(case: CaseId) -> MethodId:
    # unittest provides an origin independent of subTest's argument and outcome.
    if case.origin:
        file, separator, method = case.origin.partition("::")
        if separator and file and method:
            return MethodId(case.module, file, method)
    owner = case.classname or case.suite
    if case.suite.startswith("@["):
        owner = json.dumps([case.suite, owner], ensure_ascii=False)
    return MethodId(case.module, owner, logical_name(case.name))


class Inventory(Counter[MethodId]):
    """Count logical methods. Keep exact suffixes only for fresh declaration evidence."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.spellings: dict[MethodId, set[str]] = {}
        self.unpassed: set[MethodId] = set()
        self.skipped: Counter[CaseId] = Counter()


def inventory(suites: tuple[SuiteEvidence, ...]) -> Inventory:
    result = Inventory()
    for suite in suites:
        for case in suite.cases:
            identity = case.identity
            method = method_id(identity)
            result[method] += 1
            if case.status != "passed":
                result.unpassed.add(method)
            if case.status == "skipped":
                result.skipped[identity] += 1
            if not identity.origin and method.method != identity.name:
                result.spellings.setdefault(method, set()).add(identity.name)
    return result


def compare(baseline: Counter[MethodId], candidate: Counter[MethodId]) -> InventoryDifference:
    missing, reduced = [], []
    for identity, count in sorted(baseline.items()):
        remaining = candidate.get(identity, 0)
        if remaining < count:
            (missing if remaining == 0 else reduced).append(Reduction(identity, count, remaining))
    return InventoryDifference(tuple(missing), tuple(reduced))


def _location(value):
    keys = {"group", "module", "owner", "method"}
    require(isinstance(value, dict) and value.keys() == keys and all(
        isinstance(text, str) and text == text.strip() and text.isprintable() and (key == "module" or text)
        for key, text in value.items()),
        "A test_moves identity needs exact group, module, owner and method strings")
    if value["module"]:
        require(relative_path(value["module"]).parts, "Invalid test_moves module")
    return value["group"], MethodId(value["module"], value["owner"], value["method"])


def validate_test_moves(moves):
    """One approved origin can split into several new tests. A destination can prove only one move."""
    require(isinstance(moves, list), "test_moves must be a list")
    origins, destinations, checked = set(), set(), []
    for move in moves:
        require(isinstance(move, dict) and move.keys() == {"from", "to"}
                and isinstance(move["to"], list) and move["to"],
                "Each test_moves entry needs one from identity and a non-empty list of to identities")
        origin = _location(move["from"])
        require(origin not in origins, "Repeated test_moves source")
        origins.add(origin)
        targets = tuple(_location(item) for item in move["to"])
        for target in targets:
            require(target not in destinations, "Repeated test_moves destination")
            destinations.add(target)
        checked.append((origin, targets))
    require(origins.isdisjoint(destinations), "A test_moves destination cannot also be a source")
    return tuple(checked)


def reconcile_test_moves(baseline, candidate, moves, *, display=str):
    """Compare full passing inventories. Never transfer credit by simple name or mutate either report."""
    def count(groups, location):
        group, method = location
        methods = groups.get(group, {})
        # A restored baseline contains only passing counts. Fresh inventories
        # additionally remember any failed or skipped invocation of a method.
        return 0 if method in getattr(methods, "unpassed", ()) else methods.get(method, 0)

    def label(location):
        group, identity = location
        return display(f"{group} {identity.module or '<root>'} {identity.owner}.{identity.method}")

    checked = validate_test_moves(moves)
    for origin, targets in checked:
        old = count(baseline, origin)
        require(old > 0, f"MISSING_EVIDENCE: no passing baseline for declared move {label(origin)}")
        require(origin[1] not in candidate.get(origin[0], {}),
                f"MISSING_EVIDENCE: moved method still present at {label(origin)}")
        for target in targets:
            require(target[1] not in baseline.get(target[0], {}),
                    f"MISSING_EVIDENCE: moved method already existed at {label(target)}")
            actual = count(candidate, target)
            require(actual == old, f"MISSING_EVIDENCE: moved but not found with the approved count at "
                    f"{label(target)} (expected {old}, passed {actual}, from {label(origin)})")

    origins = {origin for origin, _ in checked}
    for group, methods in sorted(baseline.items()):
        for method, prior in sorted(methods.items()):
            location = group, method
            if location not in origins:
                current = count(candidate, location)
                if current < prior:
                    raise Blocked("MISSING_EVIDENCE: lost without a declared move at "
                                  f"{label(location)} (expected {prior}, passed {current})")
    return checked
