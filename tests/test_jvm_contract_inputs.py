"""Read-only root contracts referenced by the tests of a JVM project."""
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import core, initialize, openapi, proposal_runtime


class ContractInputs(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.git("init", "-q")

    def git(self, *args):
        subprocess.run(["git", "-C", str(self.root), *args], check=True)

    def put(self, name, text=""):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def proposal(self):
        names = initialize.candidates(self.root)
        result = proposal_runtime.run_proposal(self.root, names, initialize.tracked(self.root))
        self.assertIsInstance(result, dict, result)
        return tomllib.loads(result["text"]), result

    def reactor(self, body):
        self.put("pom.xml", "<project><modules><module>app</module></modules></project>")
        self.put("app/pom.xml", "<project/>")
        self.put("app/src/test/kotlin/shop/ContractTest.kt", "class ContractTest { val spec = " + body + " }")
        self.put("openapi.yaml", "openapi: 3.0.0\n")
        self.git("add", "--", "openapi.yaml")

    def test_maven_kotlin_includes_only_the_tracked_root_input_with_no_write_authority(self):
        self.reactor('listOf(Path.of("..", "openapi.yaml"), Path.of("openapi.yaml"))')
        self.put("app/src/test/kotlin/shop/DtoTest.kt", 'val spec = File("../openapi.yaml")')
        self.put("swagger.yaml")
        self.git("add", "--", "swagger.yaml")
        cfg, proposal = self.proposal()
        self.assertEqual(cfg["workspace"]["files"], ["pom.xml", "openapi.yaml"])
        self.assertEqual(cfg["workspace"]["prefixes"], ["app/"])
        self.assertIn("openapi.yaml", " ".join(proposal["evidence"]))
        settings = core.load_config(self.put("verrun.toml", proposal["text"]), include_local=False)
        self.assertEqual(openapi.authority(settings, "openapi.yaml"), "read_only_input")

    def test_file_parent_reference_works_without_a_second_test(self):
        self.reactor('File("../openapi.yaml")')
        self.assertIn("openapi.yaml", self.proposal()[0]["workspace"]["files"])

    def test_gradle_java_checks_index_before_proposing_a_root_contract(self):
        self.put("gradlew").chmod(0o755)
        self.put("gradle/wrapper/gradle-wrapper.jar")
        self.put("gradle/wrapper/gradle-wrapper.properties")
        self.put("build.gradle.kts", "plugins { java }")
        self.put("src/test/java/shop/ApiTest.java", 'class ApiTest { Path spec = Paths.get("openapi.json"); }')
        self.put("openapi.json")
        before, _ = self.proposal()
        self.assertNotIn("openapi.json", before["workspace"]["files"])
        self.git("add", "--", "openapi.json")
        after, _ = self.proposal()
        self.assertEqual(after["workspace"]["files"].pop(), "openapi.json")
        self.assertEqual(before, after)

    def test_six_module_reactor_needs_one_root_contract_only_in_integration_tests(self):
        modules = ["contracts", "model", "pricing", "persistence", "service", "api"]
        declarations = "".join(f"<module>{name}</module>" for name in modules)
        self.put("pom.xml", f"<project><modules>{declarations}</modules></project>")
        plugin = ("<build><plugins><plugin><artifactId>maven-failsafe-plugin</artifactId>"
                  "<executions><execution><goals><goal>integration-test</goal><goal>verify</goal>"
                  "</goals></execution></executions></plugin></plugins></build>")
        for module in modules:
            self.put(f"{module}/pom.xml", f"<project>{plugin if module == 'api' else ''}</project>")
            for number in range(30):
                self.put(f"{module}/src/test/kotlin/demo/Case{number}Test.kt", f"class Case{number}Test")
        self.put("api/src/it/kotlin/demo/ContractIT.kt", 'val spec = Paths.get("..", "openapi.yml")')
        self.put("other/src/test/kotlin/demo/OtherTest.kt", 'val other = File("../swagger.json")')
        self.put("openapi.yml")
        self.put("swagger.json")
        self.git("add", "--", "openapi.yml", "swagger.json")
        cfg, _ = self.proposal()
        self.assertEqual(cfg["quality"]["modules"], modules)
        self.assertEqual(len(cfg["quality"]["checks"][0]["reports"]), 7)
        self.assertEqual(cfg["workspace"]["files"], ["pom.xml", "openapi.yml"])

    def test_module_local_and_commented_paths_do_not_authorize_other_files(self):
        self.reactor('Path.of("openapi.yaml") // File("../openapi.yaml")\n'
                     '/* Paths.get("..", "openapi.yaml") */ val other = File("../../openapi.yaml")')
        self.put("app/openapi.yaml")
        self.assertEqual(self.proposal()[0]["workspace"]["files"], ["pom.xml"])

    def test_symlink_in_worktree_is_not_a_root_input(self):
        self.reactor('File("../openapi.yaml")')
        (self.root / "openapi.yaml").unlink()
        (self.root / "openapi.yaml").symlink_to(self.put("other.yaml"))
        self.assertNotIn("openapi.yaml", self.proposal()[0]["workspace"]["files"])


if __name__ == "__main__":
    unittest.main()
