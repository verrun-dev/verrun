"""Static JVM build descriptors and their declared test report groups."""
from pathlib import PurePosixPath
import re

REPORT_SETUP = "Configure a separate JUnit report group for "
BUILD_METADATA = {"pom.xml", "build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts"}
BUILD_PATHS = BUILD_METADATA | {"gradle/libs.versions.toml"}


def is_build_descriptor(name):
    return name.rsplit("/", 1)[-1] in BUILD_METADATA or name in BUILD_PATHS or name.endswith("/package.json")


def keeps_integration_enabled(check):
    argv = check.get("argv", [])
    if not argv or PurePosixPath(argv[0]).name not in {"mvn", "mvnw"}:
        return False
    return [arg for arg in argv[1:] if arg == "-DskipITs" or arg.startswith("-DskipITs=")] == ["-DskipITs=false"]


def removes_integration_reports(accepted, proposed):
    """Protect accepted integration coverage even when a declaration cannot be found statically."""
    today = {check["name"]: set(check.get("reports", {}).values()) for check in proposed}
    return any(re.search(r"(?:^|/)(?:failsafe-reports|test-results/integrationTest)/", pattern)
               and pattern not in today[check["name"]]
               for check in accepted if check["name"] in today for pattern in check.get("reports", {}).values())


INTEGRATION_SIGNALS = {"Maven Failsafe", "Gradle integrationTest"}


def integration_input(name):
    return (re.search(r"(?:^|/)(?:src/(?:it|integrationTest)/|pom\.xml$|build\.gradle(?:\.kts)?$|"
                  r"settings\.gradle(?:\.kts)?$|gradle/libs\.versions\.toml$)", name)
            or re.search(r"(?:^|/)src/test/.*(?:/IT[^/]*|IT|ITCase)\.(?:java|kt)$", name))


def unit_methods(text, path, owner, suite_name):
    """Identify every test in a sibling unit suite, or return no evidence for an ambiguous declaration."""
    from verrun.technologies._jvm_methods import NON_CODE, declarations
    from verrun.technologies._jvm_test_rules import JUNIT_METHOD

    source = NON_CODE.sub(" ", text)
    if suite_name(PurePosixPath(path).stem, source) != owner:
        return None
    names = declarations(text, owner, surefire=True)
    return names if len(names) == len(JUNIT_METHOD.findall(source)) else None
