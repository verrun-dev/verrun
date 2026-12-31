"""Limit references to build tools and test frameworks outside technology modules."""
from pathlib import Path
import re
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
PACKAGE = ROOT / "src/verrun"

# One hit per matching line. Lower these limits as decisions leave the controller.
LIMITS = {
    "evidence/__init__.py": 1,  # built-in report reader registration
    "evidence/types.py": 1,  # default report format identifier
    "check.py": 0,
    "classification.py": 1,
    "core.py": 2,
    "initialize.py": 17,  # includes package.json script discovery
    "invariants/facets.py": 1,  # the file name of the bundled report writer, moved from rules.py
    "kernel/config_primitives.py": 2,
    "onboarding.py": 0,
    "proposal_common.py": 0,
    "quality.py": 4,  # legacy XML compatibility only
    "review_checks.py": 1,  # existing package manager install step names
    "rules.py": 0,
    "scope_mentions.py": 1,
    "unittest_junit.py": 7,
    "verification/__init__.py": 3,
    "verification/isolated_profiles.py": 14,
    "workflow.py": 3,
}
# Search for build tools and test frameworks, including executable and configuration names.
# Match node as a quoted executable, leaving AST and XML traversal variables alone.
SIGNAL = re.compile(
    r"maven|(?<![a-z])mvnw?(?![a-z])|pom\.xml|surefire|gradle|pytest|junit|testng|mockito|"
    r"yarn\.lock|\.yarnrc\.yml|['\"]yarn['\"]|"
    r"\b(?:package(?:-lock)?\.json|node\.js)\b|(?<=['\"])node(?=['\"]|\s)|"
    r"(?<![a-z])(?:msbuild|dotnet|nunit|xunit|p?npm|playwright|vitest|jest|mocha|cmake|bazel|cargo|sbt|ant)(?![a-z])",
    re.IGNORECASE)


def new_locations(package):
    for path in sorted(package.rglob("*.py")):
        name = path.relative_to(package)
        if (name.parent == Path("technologies") and name.name != "__init__.py"
                or name in {Path("evidence/junit.py"), Path("build_profiles.py")}):
            continue
        limit = LIMITS.get(name.as_posix(), 0)
        count = 0
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if match := SIGNAL.search(line):
                count += 1
                if count > limit:
                    yield f"{name}:{number} ({match[0]})"


class TechnologyBoundaryTest(unittest.TestCase):
    def test_new_technology_knowledge_belongs_in_technology_modules(self):
        self.assertEqual(list(new_locations(PACKAGE)), [])

    def test_existing_files_also_fail_on_the_first_excess_line(self):
        with tempfile.TemporaryDirectory() as folder:
            package = Path(folder)
            path = package / "core.py"
            path.write_text("mvn test and Maven\ngradle\n")
            self.assertEqual(list(new_locations(package)), [])
            path.write_text(path.read_text() + "pytest\n")
            self.assertEqual(list(new_locations(package)), ["core.py:3 (pytest)"])

    def test_setup_cannot_repeat_frontend_tools(self):
        with tempfile.TemporaryDirectory() as folder:
            package = Path(folder)
            (package / "onboarding.py").write_text('tools = {"node": "Node.js", "npm": "npm"}\n')
            self.assertEqual(list(new_locations(package)), ["onboarding.py:1 (node)"])

    def test_reports_the_new_location_and_allows_only_direct_technology_modules(self):
        with tempfile.TemporaryDirectory() as folder:
            package = Path(folder)
            for name in ("new.py", "nested/new.py", "technologies/example.py", "technologies/__init__.py"):
                path = package / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text('command = "mvn"\n')
            self.assertEqual(list(new_locations(package)),
                             ["nested/new.py:1 (mvn)", "new.py:1 (mvn)", "technologies/__init__.py:1 (mvn)"])

    def test_detects_build_tools_and_test_frameworks(self):
        for example in ('["mvn", "verify"]', 'uses_gradle', 'pytest', 'JUnit', 'pom.xml', 'MSBuild', 'yarn.lock',
                        '"node"', "'node --version'", 'Node.js', '"npm"', 'NPM-INSTALL', 'PNPM-INSTALL',
                        'package.json', 'package-lock.json', 'playwright'):
            with self.subTest(example=example):
                self.assertRegex(example, SIGNAL)
        for example in ('python3', 'test_one.py', 'import unittest', 'from unittest.mock import patch',
                        'for node in ast.walk(tree):', 'node.tag', 'node.json', 'OpenAPI traversal node limit exceeded'):
            with self.subTest(example=example):
                self.assertNotRegex(example, SIGNAL)


if __name__ == "__main__":
    unittest.main()
