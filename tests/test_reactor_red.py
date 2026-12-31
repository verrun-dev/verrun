"""A class filter belongs to the target. An upstream Surefire failure is never RED."""
from pathlib import Path
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.build_profiles import build_profile, red_dependencies, red_setup_problem
from verrun.core import Blocked
from verrun.providers import ProcessResult
from verrun.quality import Quality
from verrun.technologies import _jvm_workspace, maven
from verrun.verification import single_red
from verrun.workflow_implementation import verify_red
from verrun.workflow_verification import Verification


STRICT = """<build><plugins><plugin><artifactId>maven-surefire-plugin</artifactId>
<configuration><failIfNoTests>true</failIfNoTests></configuration></plugin></plugins></build>"""
EMPTY = ("[ERROR] Failed to execute goal org.apache.maven.plugins:maven-surefire-plugin:3.5.2:test "
         "(default-test) on project lib: No tests were executed!  "
         "(Set -DfailIfNoTests=false to ignore this error.) -> [Help 1]")
LOG = f"""[INFO] lib ........ FAILURE
[INFO] api ........ SKIPPED
{EMPTY}
[ERROR]
[ERROR] After correcting the problems, you can resume the build with the command
[ERROR]   mvn <args> -rf :lib"""
REPORT = "{module}/target/surefire-reports/TEST-*.xml"
RED = ["mvn", "-B", "-ntp", "-pl", "{module}", "-am", "-Dsurefire.failIfNoSpecifiedTests=false",
       "clean", "test", "-Dtest={class}"]


class ReactorTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.modules = ["libs/data", "shared", "app", "other"]
        self.names = set()
        parent = "<groupId>org.example</groupId><artifactId>parent</artifactId><version>1</version>"
        self.pom = f"<project>{parent}<modules>" + "".join(f"<module>{m}</module>" for m in self.modules) + "</modules>"
        self.put("pom.xml", self.pom + STRICT + "</project>")
        for module, artifact, upstream in zip(self.modules, ["lib", "common", "api", "other"],
                                              ["", "lib", "common", ""]):
            dep = (f"<dependencies><dependency><groupId>org.example</groupId><artifactId>{upstream}</artifactId>"
                   "</dependency></dependencies>" if upstream else "")
            self.put(f"{module}/pom.xml", f"<project><parent>{parent}</parent><artifactId>{artifact}</artifactId>"
                     f"{dep}</project>")
            self.put(f"{module}/src/test/kotlin/org/example/{artifact}/ExampleTest.kt",
                     f"package org.example.{artifact}\nclass ExampleTest {{ @Test fun ok() {{}} }}")
        self.check = dict(argv=["mvn", "-B", "-ntp", "clean", "verify"],
                          reports={m: REPORT.format(module=m) for m in self.modules})
        self.options = dict(modules=self.modules, checks=[self.check],
                            red=dict(argv=RED.copy(), reports=REPORT, uses=["maven"]))

    def put(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        self.names.add(name)

    def record(self, out=LOG, err="", tests=0, code=1, gate="MAVEN-RED"):
        command = [arg.replace("{module}", "app").replace("{class}", "TargetTest") for arg in RED]
        record = dict(command=command, gate=gate, tests=tests, passed=False, exit_code=code)
        build_profile(command).after_reports(record, ProcessResult(command, code, 1, out, err))
        return record

    def test_only_one_unambiguous_upstream_error_is_recognised(self):
        def detect(*args, **kwargs):
            return red_setup_problem(self.root, self.names, self.options, self.record(*args, **kwargs))

        self.assertIn("dependency lib", detect())
        self.assertIsNone(detect(tests=1))
        self.assertIsNone(detect(code=0))
        self.assertIsNone(detect(gate="MAVEN"))
        for name in ("api", "unknown", "lib,other", "lib/child"):
            self.assertIsNone(detect(LOG.replace("lib", name)))
        for extra in (EMPTY, "[ERROR] other reason", "[ERROR] src/Foo.kt: (1, 2) Expecting '}'", "unexpected"):
            self.assertIsNone(detect(LOG, extra))
        self.assertIsNone(detect(LOG.replace("No tests were executed!", "There are test failures")))
        self.assertIsNone(detect(LOG.replace("surefire", "failsafe")))
        self.assertIsNone(detect(LOG.replace("-rf :lib", "-rf :other")))

    def test_verified_setup_failure_neither_counts_as_red_nor_calls_a_writer(self):
        flow = Verification()
        flow.cfg = {"quality": self.options}
        flow.task = {"test_files": ["app/src/test/java/TargetTest.java"], "red_suite": "TargetTest"}
        flow.data = {"baseline": {"manifest": {name: {"kind": "F"} for name in self.names}}}
        quality = Mock()
        quality.red.return_value = [self.record()]
        records = flow._run_red(quality, self.root, None, {})
        self.assertFalse(records[0]["passed"])
        self.assertTrue(records[0]["environment_failure"])
        flow.quality_run = Mock(return_value=records)
        flow.retry_tests = Mock()
        with self.assertRaisesRegex(Blocked, "dependency lib.*init --review-checks"):
            verify_red(flow)
        flow.retry_tests.assert_not_called()

    def propose(self):
        data = maven.recognise(self.root, sorted(self.names), lambda name: (self.root / name).read_text(),
                               "demo", self.names)
        self.assertIsInstance(data, dict, data)
        return tomllib.loads(data["text"])["quality"]

    def test_init_preserves_target_selector_and_only_adds_concrete_upstream_classes(self):
        quality = self.propose()
        selector = quality["red"]["argv"][-1]
        self.assertEqual(selector, "-Dtest={class},org.example.common.ExampleTest,org.example.lib.ExampleTest")
        self.assertEqual(quality["red"]["reports"], REPORT)
        self.put("pom.xml", self.pom + "</project>")
        normal = self.propose()
        self.assertEqual(normal["red"]["argv"][-1], "-Dtest={class}")
        self.assertEqual(normal["checks"], quality["checks"])

    def test_companion_pass_is_not_a_control_when_its_module_is_the_target(self):
        flow = Verification()
        options = self.propose()
        flow.cfg = {"quality": options}
        target = "libs/data/src/test/kotlin/org/example/lib/TargetTest.kt"
        suite = "org.example.lib.TargetTest"
        flow.task = dict(test_files=[target], red_suite=suite, red_marker="required", red_selector_kind="jvm_class")
        manifest = {target: {"kind": "F"}}
        flow.data = {"baseline": {"manifest": manifest}}
        quality = Quality(flow.cfg)
        directory = self.root / "evidence"
        directory.mkdir()
        companion = "org.example.lib.ExampleTest"
        passing = companion

        def process(argv, cwd, evidence, name, *args, **kwargs):
            self.assertIn(companion, argv[-1])
            for index, (owner, failure) in enumerate([
                (suite, '<failure message="required" type="java.lang.AssertionError"/>'), (passing, "")
            ]):
                self.put(f"libs/data/target/surefire-reports/TEST-{index}.xml",
                         f'<testsuite name="{owner}" tests="1" failures="{int(bool(failure))}" errors="0" skipped="0">'
                         f'<testcase classname="{owner}" name="case{index}">{failure}</testcase></testsuite>')
            output = "\n".join(options["red"].get("output", ()))
            return ProcessResult(argv, 1, 1, output, ""), dict(gate=name, command=argv, exit_code=1)

        quality.process = process
        blocked, = flow._run_red(quality, self.root, directory, {})
        self.assertFalse(blocked["passed"])
        self.assertNotIn("red_tests", blocked)
        self.assertEqual((blocked["tests"], blocked["companion_tests"]), (1, 1))
        passing = suite
        confirmed, = flow._run_red(quality, self.root, directory, {})
        self.assertTrue(confirmed["passed"])
        self.assertEqual(confirmed["tests"], 2)
        del manifest[target]
        passing = companion
        fresh, = flow._run_red(quality, self.root, directory, {})
        self.assertTrue(fresh["passed"])
        self.assertEqual((fresh["tests"], fresh["failures"]), (1, 1))

    def test_existing_single_test_needs_its_own_pass_even_with_an_extra_class(self):
        name = "lib/src/test/java/demo/TargetTest.java"
        task = dict(test_files=[name], red_suite="demo.TargetTest", test_updates=[dict(path=name)])
        selected = dict(module="lib", suite="demo.TargetTest", name="only")
        other = dict(selected, suite="demo.OtherTest")
        record = dict(tests=2, failures=1, passed=True, failure_details=[dict(type="java.lang.AssertionError")])
        single_red.selected_cases(task, {}, record, [(selected, "failure"), (other, "passed")])
        self.assertFalse(record["passed"])
        self.assertEqual(record["single_assertion"], selected)
        control = dict(tests=2, exit_code=0, failures=0, errors=0, skipped=0)
        cases = single_red.selected_cases(task, {}, control, [(selected, "passed"), (other, "passed")])
        self.assertTrue(single_red.original_passed(selected, [control], cases))
        self.assertFalse(single_red.original_passed(other, [control], cases))

    def dependencies(self, module="app"):
        return red_dependencies(self.root, self.names, self.options, module)

    def test_transitive_strict_dependencies_use_their_own_package_and_artifact(self):
        self.assertEqual(self.dependencies(), {"lib": "libs/data", "common": "shared"})
        self.assertEqual(self.dependencies("shared"), {"lib": "libs/data"})
        self.assertFalse(self.dependencies("libs/data"))
        self.assertFalse(self.dependencies("other"))
        self.assertEqual(self.options["red"]["argv"], RED)

    def test_other_builds_and_owners_selectors_are_untouched(self):
        for selector in ("-Dtest={class},SpecificTest", "-Dtest={suite}", "-Dtest=*", "-Dtest={class}#one"):
            self.options["red"]["argv"][-1] = selector
            self.assertFalse(self.dependencies())
        self.options["red"]["argv"] = RED.copy()
        self.options["red"]["argv"].insert(2, "-Pcustom")
        self.assertFalse(self.dependencies())
        self.options["red"]["argv"] = RED.copy()
        for config in ("", STRICT.replace("true", "false"), STRICT.replace("surefire", "failsafe"),
                       "<!--" + STRICT + "-->", STRICT.replace("true", "$" + "{strict}")):
            self.put("pom.xml", self.pom + config + "</project>")
            self.assertFalse(self.dependencies())

    def test_no_invented_selectors_or_unapproved_builds(self):
        self.check["reports"].pop("shared")
        self.assertIsNone(_jvm_workspace.selector_update(self.options, self.propose()))
        self.names.remove("libs/data/src/test/kotlin/org/example/lib/ExampleTest.kt")
        self.put("libs/data/src/test/kotlin/org/example/lib/OtherTest.kt", "package different\nclass OtherTest {}")
        self.put("libs/data/src/test/kotlin/org/example/lib/Bad,OtherTest.kt", "package org.example.lib")
        self.put("libs/data/src/test/kotlin/org/example/lib/SmokeIT.kt",
                 "package org.example.lib\nclass SmokeIT { @Test fun ok() {} }")
        self.assertEqual(self.propose()["red"]["argv"][-1], "-Dtest={class}")
        self.put("pom.xml", "<project>")
        self.assertFalse(self.dependencies())
