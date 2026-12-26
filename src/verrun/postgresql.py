"""PostgreSQL checks. Static compatibility hints never establish a live server version."""
import re

from .kernel import require
from .evidence import DEFAULT_FORMAT
from .migration_conventions import local_tag


VERSION = re.compile(r"[1-9][0-9]\.(?:0|[1-9][0-9]{0,3})")
MARKER = "VERRUN_POSTGRESQL_SERVER_VERSION_NUM="


def validate(check, options):
    version = check["postgresql_version"]
    require(isinstance(version, str) and VERSION.fullmatch(version),
            "postgresql_version needs the exact major.minor version, for example 14.12")
    require("when" not in check and "needs" not in check
            and ("java" not in check or options.get("require_all_java_versions", True)),
            "A PostgreSQL version check must always run")
    reports = set(check.get("reports", {}).values())
    require(check.get("report_format", DEFAULT_FORMAT) == DEFAULT_FORMAT
            and reports.intersection(options.get("integration_reports", [])),
            "A PostgreSQL check needs a configured XML integration report")


def confirm(record, version, output):
    """Trust only the configured runner's own output from this invocation, never a saved report property."""
    major, minor = map(int, version.split("."))
    expected = MARKER + str(major * 10000 + minor)
    lines = [line.strip() for line in output.splitlines() if line.strip().startswith(MARKER)]
    if lines == [expected]:
        record["postgresql_version"] = version
    elif record["passed"]:
        record.update(passed=False, integration_status="MISSING_EVIDENCE",
                      reason=f"Expected exactly one PostgreSQL {version} assertion from the integration check")


def check_changes(version, proposed, baseline, tokens):
    """Check only new changes. Leave nested boolean expressions to the real migration run."""
    for name, root in proposed.documents.items():
        offset = len(baseline.documents[name]) if name in baseline.documents else 0
        for entry in list(root)[offset:]:
            if local_tag(entry) != "changeSet":
                continue
            for operation in entry:
                tag = local_tag(operation)
                if tag == "preConditions":
                    for child in operation:
                        if local_tag(child) == "dbms":
                            product = child.get("type", "").strip().lower()
                            require(not re.fullmatch("[a-z0-9_]+", product) or product in ("postgresql", "all"),
                                    f"{name} requires {product} on a PostgreSQL {version} target")
                if tag not in ("sql", "sqlFile") or int(version.split(".")[0]) >= 15:
                    continue
                sql = (operation.text or "") if tag == "sql" else proposed.read(proposed.target(name, operation, "path"))
                previous = None
                for match in tokens.finditer(sql):
                    token = match.group().upper()
                    if token.startswith(("--", "/*")):
                        continue
                    require((previous, token) != ("MERGE", "INTO"),
                            f"MERGE INTO in {name} needs PostgreSQL 15 or later, target is PostgreSQL {version}")
                    previous = token
