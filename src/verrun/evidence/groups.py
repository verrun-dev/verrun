"""Stable names shared by test inventories, report files and the checks that read them."""


def report_key(name, label):
    return f"{name}-" + label.replace("/", "-")


def group_conflict(checks):
    """Reject ambiguous names up front, including when the same settings move to a case-insensitive disk.

    The inventory key doubles as an evidence directory. Changing its spelling would invalidate existing
    records, so check the expanded names of all groups before any check can overwrite another's evidence.
    """
    # A failing independent check can be repeated on the original source for diagnosis.
    gates = [(check["name"], check) for check in checks]
    gates.extend((check["name"] + "-BASELINE", check) for check in checks if "needs" not in check)
    owners = dict.fromkeys(("baseline-inventory", "targeted-green", "negative-red"), "Verrun")
    for gate, _ in gates:
        for stream in ("stdout", "stderr"):
            owners[f"{gate}.{stream}.log".casefold()] = f"{gate} log"
    for gate, check in gates:
        name = check["name"]
        for label in check.get("reports", {}):
            group = report_key(gate, label)
            owner = f"{name}/{label}" + (" (baseline)" if gate != name else "")
            for path in (group, group + ".digests.json"):
                key = path.casefold()
                if key in owners:
                    return (f"Conflicting evidence path {path!r} for {owners[key]} and {owner}. "
                            "Rename a report group in [[quality.checks]].")
                owners[key] = owner
    return None
