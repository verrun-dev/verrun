"""When a partial test run can count, from fresh reports through GREEN replay."""
from ..policy import strictness


def allowed(cfg):
    return strictness.resolve(cfg["strictness"]).allow_skipped_tests if "strictness" in cfg else False


def passing_group(counts, *, allow_skipped=False):
    """A group must contain a real passing test even if other tests were skipped."""
    tests, skipped = counts.get("tests"), counts.get("skipped", 0)
    return (type(tests) is int and type(skipped) is int and 0 <= skipped < tests
            and (not skipped or allow_skipped)
            and all(type(counts.get(k, 0)) is int and counts.get(k, 0) == 0 for k in ("failures", "errors")))


def consistent(record, *, allow_skipped=False):
    """Recheck totals against individual groups. A recorded choice alone cannot authorize replay."""
    groups = record.get("reports") or {}
    if not isinstance(groups, dict) or not all(isinstance(group, dict) for group in groups.values()):
        return False
    if not record.get("skipped"):
        return (all(type(record.get(k, 0)) is int and record.get(k, 0) == 0
                    for k in ("failures", "errors", "skipped"))
                and not any(group.get("skipped") for group in groups.values()))
    return (allow_skipped and record.get("skips_allowed") is True and record.get("exit_code") == 0
            and record.get("expected_output", True) is True and bool(groups)
            and all(passing_group(row, allow_skipped=True) for row in (record, *groups.values()))
            and all(sum(group.get(key, 0) for group in groups.values()) == record[key]
                    for key in ("tests", "skipped")))


def summary(counts):
    skipped = counts.get("skipped", 0)
    if type(counts.get("tests")) is int and type(skipped) is int and 0 < skipped <= counts["tests"]:
        return f"{counts['tests'] - skipped} executed · {skipped} skipped"
    return f"{counts.get('tests', 'see evidence')} tests"
