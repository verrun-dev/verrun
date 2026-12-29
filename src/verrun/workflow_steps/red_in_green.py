"""What the owner is told when a test that RED accepted does not pass in GREEN. No rule here starts a call or
changes a task.

`missing` tells a skipped test from one that no report has, and from one that ran in another module or file.
`diagnosis` is for a test that still fails while the implementation writer changes nothing and names it. The test
failed before the change, as RED requires, so a wrong test and wrong code look the same to every build. A test writer
that may correct the test here also turns wrong code green, so nobody but the owner settles it.
"""
from pathlib import PurePosixPath
import re

from ..log_safety import redact_history
from ..providers import redact
from ..quality import identity_text, plain

CODE = "test_disputed"
SHOWN = 3  # failures told with their message
KOTLIN_MODULE = re.compile(r"\$[A-Za-z_]\w*$")  # an internal Kotlin method is reported with it, such as $shop_dsl
IDENTIFIER = re.compile(r"[\w$.]+(?=\s*(?:[(\[]|$))")  # a method, maybe after its class and before its arguments


def missing(names, accepted, ran):
    """The tests of a failed RED-IN-GREEN record, each with what the reports say of it.

    ran: the tests of the checks in this GREEN with their status, or None when they are not known."""
    if ran is None:
        return list(names)
    tests = {identity_text(item): item for item in accepted}

    def why(test):
        if (test, "skipped") in ran:
            return "skipped"
        same = [item for item, _ in ran if test and (item["class"], item["name"]) == (test["class"], test["name"])]
        return f"ran only as {identity_text(same[0])}" if same else "in no test report"

    return [f"{name} ({why(tests.get(name))})" for name in names]


def is_accepted(test, failure):
    """Whether a reported failure is this test of the accepted RED. When a report leaves it open, it is not."""
    module, suite, owner, name = (test[key] for key in ("module", "suite", "class", "name"))
    place, reported = plain(failure.get("suite")), plain(failure["test"])
    if plain(failure.get("module")) != module:
        return False
    if reported == name:
        return place == suite and (plain(failure.get("class")) or place) == owner
    # unittest reports the module and Class.method, with the case of a subtest after it. RED keeps the file.
    file = "." + ".".join(PurePosixPath(suite).with_suffix("").parts)
    return reported.split(" ", 1)[0] == f"{owner}.{name}" and file.endswith("." + place)


def red_failures(records, accepted):
    """The failed tests of one run when each of them was accepted in RED and nothing else failed, or nothing."""
    found = {}
    for record in records:
        if record["passed"] or record.get("reason"):
            continue
        failures = record.get("failure_details") or []
        counted = (record.get("failures") or 0) + (record.get("errors") or 0)
        if (not failures or len(failures) != counted or record.get("skipped")
                or not all(any(is_accepted(test, item) for test in accepted) for item in failures)):
            return []
        for item in failures:
            found.setdefault((item.get("module"), item.get("suite"), item["test"]), item)
    return list(found.values())


def written_name(test):
    """A reported test as a person writes it: without its class, its arguments and a Kotlin module."""
    name = " ".join(test.split())
    if found := IDENTIFIER.match(name):
        return KOTLIN_MODULE.sub("", found[0].rpartition(".")[2])
    return KOTLIN_MODULE.sub("", name.split("(", 1)[0]).strip()


def named(report, failures):
    """The failed tests the report names. An ordinary word, such as refuses, counts only as code or with its class."""
    text = " ".join(report.split())

    def says(name):
        return bool(name) and re.search(rf"(?<![\w$]){re.escape(name)}(?![\w$])", text) is not None

    def is_named(item):
        name, owner = written_name(item["test"]), (item.get("class") or item.get("suite") or "").rpartition(".")[2]
        ordinary = name.islower() and name.replace(" ", "").isalpha() and len(name.split()) < 3
        return says(name) and (not ordinary or f"`{name}`" in text or f"{name}(" in text or says(owner))

    return [item for item in failures if is_named(item)]


def one_line(text, limit):
    kept = "".join(c for c in str(text) if c.isprintable() or c.isspace())
    return redact(" ".join(redact_history(kept).split()))[:limit]


def failure_line(item):
    suite, test = item.get("suite"), item["test"]
    name = test if not suite or suite == test else f"{suite} · {test}"
    return one_line(f"{name} ({item.get('type') or item.get('kind', 'failure')}): {item.get('message', '')}", 300)


def diagnosis(data, candidate, report, shown):
    """What the owner is told, or None when the last checks of this candidate or the report give another reason."""
    own = [record for record in data.get("gates") or () if record.get("candidate") == candidate]
    last = [record for record in own if record.get("evidence") == own[-1].get("evidence")]
    failures = red_failures(last, data.get("red_tests") or ())
    pointed = named(report, failures)
    if not pointed:
        return None
    count = len(failures)
    what = "a test" if count == 1 else f"{count} tests"
    which = "the test" if count == 1 else "each of them" if len(pointed) == count else f"{len(pointed)} of them"
    listed = "; ".join(failure_line(item) for item in failures[:SHOWN])
    more = f"; and {count - SHOWN} more" if count > SHOWN else ""
    again = data.get("auto_recheck") or {}
    twice = " A second build of the same candidate failed too." if (
        again.get("outcome") == "failed" and again.get("candidate") == candidate) else ""
    return (f"GREEN still fails on {what} that RED accepted: {listed}{more}.{twice} The implementation writer "
            f"proposed no file changes, and its report names {which}: {shown}. What fails here also failed before the "
            "change, so the builds cannot tell whether the test or the code is wrong. No writer may change an accepted "
            "test to settle that. You decide.")
