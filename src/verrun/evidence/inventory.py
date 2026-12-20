"""Compare logical test method multiplicities without treating a parameter as a method."""
from collections import Counter
from dataclasses import dataclass
import json
import re

from . import CaseId, SuiteEvidence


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


def method_id(case: CaseId) -> MethodId:
    # unittest provides an origin independent of subTest's argument and outcome.
    if case.origin:
        file, separator, method = case.origin.partition("::")
        if separator and file and method:
            return MethodId(case.module, file, method)
    # Only strip parameter suffixes from an identifier-shaped method. Unknown
    # display names remain exact identities rather than silently merging them.
    match = re.fullmatch(r"([A-Za-z_][\w$]*)(?:\([^)]*\))?(?:\[.*\])?", case.name)
    owner = case.classname or case.suite
    if case.suite.startswith("@["):
        owner = json.dumps([case.suite, owner], ensure_ascii=False)
    return MethodId(case.module, owner, match[1] if match else case.name)


def inventory(suites: tuple[SuiteEvidence, ...]) -> Counter[MethodId]:
    return Counter(method_id(case.identity) for suite in suites for case in suite.cases)


def compare(baseline: Counter[MethodId], candidate: Counter[MethodId]) -> InventoryDifference:
    missing, reduced = [], []
    for identity, count in sorted(baseline.items()):
        remaining = candidate.get(identity, 0)
        if remaining < count:
            (missing if remaining == 0 else reduced).append(Reduction(identity, count, remaining))
    return InventoryDifference(tuple(missing), tuple(reduced))
