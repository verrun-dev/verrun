"""Collect every file's diff evidence before scheduling the candidate builds."""


def diff_records(process, command, workspace, evidence, before, edited, *, start=1):
    """Use the caller's permitted runner. A changed file can exit 1 with no diagnostic."""
    for number, name in enumerate(sorted(edited), start=start):
        old = before / name
        target = workspace / name
        deleted = old.is_file() and not target.exists() and edited[name] == ""
        argv = [*command, "--no-index", "--no-ext-diff", "--",
                str(old) if old.exists() else "/dev/null", "/dev/null" if deleted else str(target)]
        result, record = process(argv, workspace, evidence, f"DIFF-{number}")
        record["passed"] = result.code in {0, 1} and not (result.stdout.strip() or result.stderr.strip())
        # Git can combine a change (1) and a whitespace error (2) into exit 3.
        # A fatal process error is not something a code correction can resolve.
        if result.code not in {0, 1, 2, 3}:
            record["environment_failure"] = True
        yield record


def not_run(checks, failed):
    """Keep the failed gate distinct from every required check that did not start."""
    return [{"gate": check["name"], "passed": False, "reason": f"{failed} failed first"} for check in checks]
