"""A Gradle build that could not download something stops for the owner; every other failure is for a writer.

The messages are what Gradle 9.5.0 and its wrapper printed against hosts that do not exist, refuse or answer 503,
with the addresses shortened. Gradle itself is never started here: a small script stands in for gradlew.
"""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.quality import Quality
from verrun.build_profiles import gradle_could_not_fetch


def failed(text):
    return f"\nFAILURE: Build failed with an exception.\n\n* What went wrong:\n{text}\n\n* Try:\n> Run with --stacktrace option.\n\nBUILD FAILED in 2s\n"


def unresolved(cause, header="Could not resolve all files for configuration ':compileClasspath'."):
    return failed(f"""Execution failed for task ':compileJava' (registered by plugin class 'org.gradle.api.plugins.JavaBasePlugin').
> {header}
   > Could not resolve com.example:lib:1.0.
     Required by:
         root project 'x'
      > Could not resolve com.example:lib:1.0.
         > Could not get resource 'https://repo.example.invalid/lib-1.0.pom'.
            > Could not GET 'https://repo.example.invalid/lib-1.0.pom'.{cause}""")


UNKNOWN_HOST = "\n               > repo.example.invalid: nodename nor servname provided, or not known"
WRAPPER = """Exception in thread "main" {0}
\tat java.base/sun.nio.ch.NioSocketImpl.connect(NioSocketImpl.java:567)
\tat java.base/java.net.HttpURLConnection.getResponseCode(HttpURLConnection.java:531)
\tat org.gradle.wrapper.Download.download(SourceFile:1)
\tat org.gradle.wrapper.Install.forceFetch(SourceFile)
\tat org.gradle.wrapper.GradleWrapperMain.main(SourceFile:2)
"""
PLUGIN = failed("""Plugin [id: 'com.example.thing', version: '1.0'] was not found in any of the following sources:

- Gradle Core Plugins (plugin is not in 'org.gradle' namespace)
- Included Builds (No included builds contain this plugin)
- Plugin Repositories (could not resolve plugin artifact 'com.example.thing:com.example.thing.gradle.plugin:1.0')
  Searched in the following repositories:
    maven(https://plugins.example.invalid/m2)""")

NOT_FETCHED = {
    "a dependency from an unknown host": unresolved(UNKNOWN_HOST),
    "a dependency from a host that refuses": unresolved(
        "\n               > Connect to 127.0.0.1:9 [/127.0.0.1] failed: Connection refused"),
    "a dependency from a host that answers 503": unresolved(
        " Received status code 503 from server: Service Unavailable"),
    "a dependency from a host that is asked too often": unresolved(
        " Received status code 429 from server: Too Many Requests"),
    "a plugin's own artifact": unresolved(UNKNOWN_HOST, "Could not resolve all artifacts for configuration 'classpath'."),
    "Gradle itself, from an unknown host": WRAPPER.format("java.net.UnknownHostException: services.example.invalid"),
    "Gradle itself, not at its address": WRAPPER.format(
        "java.io.IOException: Server returned HTTP response code: 404 for URL: http://127.0.0.1/none-bin.zip"),
    "a coloured message": unresolved(UNKNOWN_HOST).replace("* What went wrong:", "\x1b[31m* What went wrong:\x1b[39m"),
}
FOR_A_WRITER = {
    "a dependency that does not exist": failed("""Execution failed for task ':compileJava'.
> Could not resolve all files for configuration ':compileClasspath'.
   > Could not find com.example:lib:1.0.
     Searched in the following locations:
       - http://127.0.0.1:8765/com/example/lib/1.0/lib-1.0.pom
     Required by:
         root project 'x'"""),
    # Gradle prints the same words for a plugin that does not exist and for one whose host is down.
    "a plugin that was not found": PLUGIN,
    "a repository that answers 403": unresolved(" Received status code 403 from server: Forbidden"),
    "a host a test could not look up": (
        "ClientTest > fetches() FAILED\n    java.net.UnknownHostException: api.example.test\n"
        "        at java.base/java.net.InetAddress.getAllByName(InetAddress.java:1385)\n"
        + failed("Execution failed for task ':test'.\n> There were failing tests. See the report at: file:///x")),
    "Gradle's message inside the output of a test": (
        "ResolverTest > explains() STANDARD_ERROR\n" + "".join(
            f"    {line}\n" for line in unresolved(UNKNOWN_HOST).splitlines())
        + failed("Execution failed for task ':test'.\n> There were failing tests.")),
    "a task whose own request failed": failed(
        "Execution failed for task ':fetchSchema'.\n> Could not GET 'https://api.example.test/schema.json'."),
    "a program that could not reach a host": (
        'Exception in thread "main" java.net.UnknownHostException: api.example.test\n\tat com.example.App.main(App.java:3)\n'
        + failed("Execution failed for task ':run'.\n> Process finished with non-zero exit value 1")),
    "a compilation error": failed("Execution failed for task ':compileJava'.\n> Compilation failed; see the compiler output."),
}
REPORT = """<testsuite name="T" tests="1" failures="1" errors="0" skipped="0"><testcase classname="T" name="a"><failure message="m" type="AssertionError">m</failure></testcase></testsuite>"""


class GradleEnvironmentTest(unittest.TestCase):
    def run_check(self, output, code=1, report=None, command="gradlew", stream=2):
        with tempfile.TemporaryDirectory() as folder:
            work = Path(folder) / "work"
            evidence = Path(folder) / "evidence"
            (work / "build").mkdir(parents=True)
            evidence.mkdir()
            (work / "message.txt").write_text(output)
            lines = ["#!/bin/sh", f"cat message.txt >&{stream}"]
            if report:
                (work / "report.xml").write_text(report)
                lines.append("mkdir -p build/reports && cp report.xml build/reports/TEST-T.xml")
            script = work / command
            script.write_text("\n".join([*lines, f"exit {code}", ""]))
            script.chmod(0o755)
            cfg = {"quality": {"build_directories": ["build"], "checks": []},
                   "verrun": {"timeout_seconds": 60, "heartbeat_seconds": 60}}
            check = {"name": "GRADLE", "argv": [f"./{command}", "build"], "reports": {"all": "build/reports/TEST-*.xml"}}
            with redirect_stdout(StringIO()):
                return Quality(cfg).check(check, work, evidence, None)

    def test_each_message_is_a_failure_of_the_environment(self):
        for what, output in NOT_FETCHED.items():
            with self.subTest(what):
                self.assertTrue(self.run_check(output).get("environment_failure"))
        self.assertTrue(gradle_could_not_fetch(unresolved(UNKNOWN_HOST), ""), "also on standard output")

    def test_other_failures_stay_failures_for_a_writer(self):
        for what, output in FOR_A_WRITER.items():
            with self.subTest(what):
                record = self.run_check(output)
                self.assertFalse(record["passed"])
                self.assertNotIn("environment_failure", record)

    def test_only_a_failed_gradle_command_that_ran_no_test_is_marked(self):
        output = unresolved(UNKNOWN_HOST)
        self.assertNotIn("environment_failure", self.run_check(output, report=REPORT), "a test ran")
        self.assertNotIn("environment_failure", self.run_check(output, code=0), "the command succeeded")
        self.assertNotIn("environment_failure", self.run_check(output, command="build.sh"), "not Gradle")


if __name__ == "__main__":
    unittest.main()
