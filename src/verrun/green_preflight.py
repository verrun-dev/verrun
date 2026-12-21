"""Collect every file's diff evidence before scheduling the candidate builds."""


def diff_records(process, command, workspace, evidence, before, edited):
    """Use the caller's permitted runner. A changed file can exit 1 with no diagnostic."""
    for number, name in enumerate(sorted(edited), start=1):
        old = before / name
        argv = [*command, "--no-index", "--no-ext-diff", "--",
                str(old) if old.exists() else "/dev/null", str(workspace / name)]
        result, record = process(argv, workspace, evidence, f"DIFF-{number}")
        record["passed"] = result.code in {0, 1} and not (result.stdout.strip() or result.stderr.strip())
        yield record


def not_run(checks, failed):
    """Keep the failed gate distinct from every required check that did not start."""
    return [{"gate": check["name"], "passed": False, "reason": f"{failed} failed first"} for check in checks]
