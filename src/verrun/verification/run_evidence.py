"""Evaluate collected build evidence without launching commands or mutating a task."""
from .. import checkpoints, integration_failure, verification_coverage as coverage
from ..kernel import json_sha, require


def require_baseline(records, inventories, *, integration):
    """Demand the same clean original build before comparison and before compile correction."""
    if integration:
        require(not any(r.get("environment_failure") for r in records),
                "ENVIRONMENT_FAILURE: the baseline integration build environment is unavailable",
                code="environment_failure")
    require(checkpoints.reusable({"records": records}, "green") and
            all(not r.get(k) for r in records for k in ("failures", "errors", "skipped")),
            "Cannot establish baseline test inventory: baseline checks did not pass")
    require(inventories, "No baseline test inventory was reported")


def integration_record(integration, checks, records, evidence, *, task, options, accepted, cases):
    """Report a proven correction target separately from successful integration evidence."""
    status, problem = coverage.task_evidence(integration, checks, records, evidence)
    if status == "MISSING_EVIDENCE" and integration_failure.known_compile_failure(integration, checks, records):
        status = integration_failure.COMPILE_FAILURE
        problem = "Candidate compilation failed before tests ran. A full passing build is still required"
    elif status == "MISSING_EVIDENCE" and any(row.get("test_failure") == integration_failure.TEST_FAILURE
                                              and row.get("tests_baseline") for row in records):
        status = integration_failure.TEST_FAILURE
        problem = "Integration tests ran and failed. A full passing build is still required"
    elif status == "MISSING_EVIDENCE" and accepted:
        unit = integration_failure.known_unit_failure(
            task, options, accepted, integration, checks, records, cases, evidence)
        if unit:
            status = integration_failure.UNIT_FAILURE
            problem = f"Regression in {unit}. A full passing build is still required"
    return {"gate": coverage.INTEGRATION_GATE, "passed": status == "VERIFIED",
            "integration_status": status, "required_reports": sorted(integration.required.values()),
            **({"reason": problem} if problem else {})}


def negative_red_record(accepted, control):
    """The approved tests must fail for the same reasons against the baseline production code."""
    require(not any(r.get("integration_status") == "ENVIRONMENT_FAILURE" for r in control),
            "ENVIRONMENT_FAILURE: Docker or Testcontainers is unavailable during negative RED")
    found = {json_sha(item) for record in control for item in record.get("red_tests", [])}
    require(bool(control) and all(r["passed"] for r in control)
            and found == {json_sha(item) for item in accepted},
            "Negative RED control failed: approved tests no longer fail on baseline production code")
    return {"accepted": len(found), "evidence": "negative-red", "records": control}
