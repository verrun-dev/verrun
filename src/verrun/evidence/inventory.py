"""Compare logical test method multiplicities without treating a parameter as a method."""
from collections import Counter
from dataclasses import dataclass
import json
import re

from . import CaseId, SuiteEvidence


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
    # Only strip parameter suffixes from identifier-shaped names.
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


def inventory(suites: tuple[SuiteEvidence, ...]) -> Inventory:
    result = Inventory()
    for suite in suites:
        for case in suite.cases:
            identity = case.identity
            method = method_id(identity)
            result[method] += 1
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
