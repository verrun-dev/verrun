"""Explain the frontend checks in an accepted JVM configuration without running a build."""
from pathlib import PurePosixPath
from typing import NamedTuple

from verrun.technologies._pom import NpmFrontend, frontend_report


class SetupInfo(NamedTuple):
    tools: dict[str, str]
    message: str
    hint: str


def proposed_programs(value):
    return value == list(NpmFrontend.programs)


def frontend_summary(quality):
    if not set(NpmFrontend.programs).issubset(quality.get("runtime_programs", ())):
        return None
    checks = [check for check in quality.get("checks", ())
              if PurePosixPath(check["argv"][0]).name in {"mvn", "mvnw"} and "verify" in check["argv"][1:]]
    if not checks:
        return None

    modules = sorted({module for check in checks for label, path in check.get("reports", {}).items()
                      if (module := frontend_report(label, path))})
    if modules:
        message = f"Maven verify runs Vitest in {', '.join(modules)}. JVM tests are reported separately."
    else:
        message = "Maven builds the frontend. No separate frontend test report is configured."
    return SetupInfo(dict(NpmFrontend.tools), message, NpmFrontend.hint)
