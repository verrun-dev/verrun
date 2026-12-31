"""Static Maven frontend discovery, accepted scope and independent report requirements."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import check, initialize, main, verification_coverage
from verrun.core import load_config
from verrun.proposal_runtime import build_metadata_reader
from verrun.providers import ProcessResult
from verrun.technologies import maven


UNIT = "api/target/surefire-reports/TEST-*.xml"
UI_REPORT = "frontend/target/vitest-reports/TEST-frontend.xml"
SOURCES = ["frontend/src/Portal.tsx", "frontend/src/api.ts", "frontend/src/styles.css"]
PARENT = "<groupId>demo</groupId><artifactId>shop</artifactId><version>1</version>"
ROOT = f"""<project xmlns="http://maven.apache.org/POM/4.0.0">{PARENT}<packaging>pom</packaging>
<modules><module>api</module><module>frontend</module></modules>
<properties><java.version>21</java.version></properties></project>"""
API = f"""<project><parent>{PARENT}</parent><artifactId>api</artifactId>
<dependencies><dependency><groupId>demo</groupId><artifactId>frontend</artifactId><version>1</version>
</dependency></dependencies></project>"""


def execution(name, phase, args):
    return f"""<execution><id>{name}</id><phase>{phase}</phase><goals><goal>exec</goal></goals>
      <configuration><commandlineArgs>{args}</commandlineArgs></configuration></execution>"""


TEST = execution("react-vitest", "verify",
                 "run test -- --reporter=junit --outputFile=../vitest-reports/TEST-frontend.xml")
FRONTEND = f"""<project xmlns="http://maven.apache.org/POM/4.0.0">
<parent>{PARENT}</parent><artifactId>frontend</artifactId>
<build><plugins>
  <plugin><groupId>org.apache.maven.plugins</groupId><artifactId>maven-resources-plugin</artifactId>
    <executions><execution><id>stage-ui</id><phase>initialize</phase><goals><goal>copy-resources</goal></goals>
      <configuration><outputDirectory>${{project.build.directory}}</outputDirectory>
        <resources><resource><directory>.</directory><targetPath>ui</targetPath>
          <includes><include>src/**</include><include>openapi/**</include><include>*.json</include>
            <include>index.html</include><include>vite.config.ts</include></includes>
          <excludes><exclude>src/generated/**</exclude></excludes>
        </resource></resources>
      </configuration></execution></executions>
  </plugin>
  <plugin><groupId>org.codehaus.mojo</groupId><artifactId>exec-maven-plugin</artifactId><version>3.6.2</version>
    <configuration><workingDirectory>${{project.build.directory}}/ui</workingDirectory>
      <executable>npm</executable></configuration>
    <executions>
      {execution("install", "generate-resources", "ci --prefer-offline --no-audit --no-fund")}
      {execution("build", "generate-resources", "run build")}
      {TEST}
    </executions>
  </plugin>
</plugins></build></project>"""
PACKAGE = {
    "name": "portal", "private": True, "type": "module",
    "scripts": {"generate": "openapi-typescript openapi/shop.yaml -o src/generated/schema.ts",
                "build": "npm run generate && tsc --noEmit && vite build",
                "test": "vitest run --dir=src --maxWorkers=1"},
    "dependencies": {"react": "^19.2.0", "react-dom": "^19.2.0"},
    "devDependencies": {"typescript": "~5.9.3", "vite": "^7.2.2", "vitest": "^5.1.2"},
}
JVM_XML = ('<testsuite name="demo.ApiTest" tests="1" failures="0" errors="0">'
           '<testcase name="loads"/></testsuite>')
UI_XML = ('<testsuites><testsuite name="src/Portal.test.tsx" tests="1" failures="0" errors="0">'
          '<testcase classname="src/Portal.test.tsx" name="opens"/></testsuite></testsuites>')


class MavenFrontendTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        self.put(".gitignore", "target/\n.verrun/local/\n")
        self.put("README.md", "# Shop\n")
        self.put("AGENTS.md", "# Shop\n")
        self.put("pom.xml", ROOT)
        self.put("api/pom.xml", API)
        self.put("api/src/main/kotlin/demo/Api.kt", "package demo\nclass Api")
        self.put("api/src/test/kotlin/demo/ApiTest.kt", "package demo\nclass ApiTest { @Test fun loads() {} }")
        self.put("frontend/pom.xml", FRONTEND)
        self.put("frontend/package.json", json.dumps(PACKAGE))
        self.put("frontend/package-lock.json", '{"name":"portal","lockfileVersion":3}')
        self.put("frontend/tsconfig.json", "{}")
        self.put("frontend/vite.config.ts", "export default {}")
        self.put("frontend/index.html", '<div id="app"></div>')
        self.put("frontend/src/Portal.tsx", "export const Portal = () => <div />")
        self.put("frontend/src/api.ts", "export const title = 'shop'")
        self.put("frontend/src/styles.css", "div { display: block; }")
        self.put("frontend/src/Portal.test.tsx", 'import {test} from "vitest"; test("opens", () => {})')
        subprocess.run(["git", "add", "-A"], cwd=self.root, check=True)

    def put(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def proposal(self):
        names = initialize.candidates(self.root)
        read = build_metadata_reader(self.root, names)
        result = maven.recognise(self.root, names, read, "shop", initialize.tracked(self.root))
        self.assertIsInstance(result, dict, result)
        self.put(initialize.SHARED, result["text"])
        return load_config(self.root / initialize.SHARED)

    def test_accept_proposal_preserves_jvm_red_and_adds_a_separate_frontend_unit_report(self):
        out, err = StringIO(), StringIO()
        with patch.object(main, "at_terminal", return_value=False), \
                patch.dict("os.environ", {"VERRUN_TECHNOLOGIES": ""}), \
                patch.object(main, "Providers", side_effect=AssertionError("no provider during init")), \
                redirect_stdout(out), redirect_stderr(err):
            code = main.main(["init", "--accept-proposal"], self.root)
        self.assertEqual(code, 0, out.getvalue() + err.getvalue())
        for term in ("React", "TypeScript", "Vitest"):
            self.assertIn(term, out.getvalue())
        settings = load_config(self.root / initialize.SHARED)
        quality = settings["quality"]
        self.assertEqual(quality["runtime_programs"], ["node", "npm"])
        self.assertEqual(quality["red"]["selector_kind"], "jvm_class")
        self.assertEqual(quality["red"]["reports"], "{module}/target/surefire-reports/TEST-*.xml")
        self.assertNotIn("prepare", quality)
        full, = quality["checks"]
        self.assertEqual(full["argv"], ["mvn", "-B", "-ntp", "-Dkotlin.compiler.daemon=false", "clean", "verify"])
        self.assertEqual(full["reports"], {"api": UNIT, "frontend-vitest": UI_REPORT})
        layout = {entry["path"]: entry for entry in quality["module_layout"]}
        self.assertEqual(layout["api"]["depends_on"], ["frontend"])
        self.assertEqual(layout["api"]["unit_reports"], [UNIT])
        self.assertEqual(layout["frontend"]["unit_sources"], ["src"])
        self.assertEqual(layout["frontend"]["unit_reports"], [UI_REPORT])
        self.assertEqual(layout["frontend"]["integration_reports"], [])
        self.assertEqual(settings["classification"]["production_sources"], SOURCES)
        self.assertEqual(settings["classification"]["source_extensions"], [".kt"])
        self.assertFalse(settings["file_rules"].writable_production("frontend/src/Portal.test.tsx"))
        self.assertIn("frontend/", settings["workspace"]["prefixes"])
        self.assertFalse((self.root / "frontend/target").exists())

    def test_missing_report_cannot_be_hidden_by_the_jvm_suite_or_a_zero_exit_code(self):
        cfg = self.proposal()
        local = self.root / ".verrun/local"
        coverage = verification_coverage.repository(self.root, initialize.candidates(self.root))
        self.assertEqual(coverage.required["frontend-vitest"], UI_REPORT)
        self.assertIsNone(coverage.setup_problem(cfg["quality"]["checks"]))
        self.assertIn(UI_REPORT, coverage.setup_problem([{"reports": {"api": UNIT}}]))

        def fake(argv, cwd, **kwargs):
            if argv == ["mvn", "-version"]:
                return ProcessResult(argv, 0, 0.1, "Apache Maven 3", "")
            self.assertEqual(argv, cfg["quality"]["checks"][0]["argv"])
            self.assertNotEqual(cwd, self.root)
            for path, text in ((UNIT.replace("*", "ApiTest"), JVM_XML), (UI_REPORT, xml)):
                if text:
                    (cwd / path).parent.mkdir(parents=True, exist_ok=True)
                    (cwd / path).write_text(text)
            return ProcessResult(argv, 0, 0.1, "", "")

        skipped = UI_XML.replace('name="opens"/>', 'name="opens"><skipped/></testcase>')
        for xml, passed in ((UI_XML, True), (None, False), (skipped, False)):
            with self.subTest(xml=xml), patch("verrun.quality.run_process", side_effect=fake), \
                    patch("verrun.quality.java_runtimes", return_value={21: (Path("/fake"), "21")}), \
                    redirect_stderr(StringIO()):
                result = check.run(self.root, cfg, local, local / "cache", quiet=True)
                self.assertEqual(result["checks"][0]["exit_code"], 0)
                self.assertEqual(result["passed"], passed, result)
                self.assertEqual(result["verification_coverage"]["status"] == "VERIFIED", passed)

    def test_build_without_an_npm_test_execution_stays_read_only(self):
        self.put("frontend/pom.xml", FRONTEND.replace(TEST, ""))
        cfg = self.proposal()
        self.assertEqual(cfg["quality"]["runtime_programs"], ["node", "npm"])
        self.assertEqual(cfg["quality"]["checks"][0]["reports"], {"api": UNIT})
        self.assertNotIn("production_sources", cfg["classification"])

    def test_frontend_evidence_preserves_separate_failsafe_and_surefire_groups(self):
        plugin = """<build><plugins><plugin><artifactId>maven-failsafe-plugin</artifactId>
          <executions><execution><goals><goal>integration-test</goal><goal>verify</goal></goals>
          </execution></executions></plugin></plugins></build>"""
        self.put("api/pom.xml", API.replace("</project>", plugin + "</project>"))
        self.put("api/src/test/kotlin/demo/ApiIT.kt", "package demo\nclass ApiIT")
        cfg = self.proposal()
        it = "api/target/failsafe-reports/TEST-*.xml"
        self.assertEqual(cfg["quality"]["checks"][0]["reports"],
                         {"api-unit": UNIT, "api-integration": it, "frontend-vitest": UI_REPORT})
        coverage = verification_coverage.repository(self.root, initialize.candidates(self.root))
        self.assertIsNone(coverage.setup_problem(cfg["quality"]["checks"]))
        self.assertEqual(set(coverage.required.values()), {UNIT, it, UI_REPORT})

    def test_an_unbound_package_does_not_change_the_maven_proposal(self):
        self.put("frontend/pom.xml", "<project><artifactId>frontend</artifactId></project>")
        cfg = self.proposal()
        self.assertNotIn("runtime_programs", cfg["quality"])
        self.assertEqual(cfg["quality"]["checks"][0]["reports"], {"api": UNIT})
        self.assertNotIn("production_sources", cfg["classification"])

    def test_manifest_and_test_files_must_confirm_the_execution(self):
        for script in ("echo vitest run", "vitest run && echo ok"):
            with self.subTest(script=script):
                scripts = dict(PACKAGE["scripts"], test=script)
                self.put("frontend/package.json", json.dumps(dict(PACKAGE, scripts=scripts)))
                cfg = self.proposal()
                self.assertNotIn("production_sources", cfg["classification"])
                self.assertEqual(cfg["quality"]["checks"][0]["reports"], {"api": UNIT})
        self.put("frontend/package.json", json.dumps(PACKAGE))
        (self.root / "frontend/src/Portal.test.tsx").unlink()
        cfg = self.proposal()
        self.assertNotIn("production_sources", cfg["classification"])
        self.assertEqual(cfg["quality"]["checks"][0]["reports"], {"api": UNIT})

    def test_skipped_or_unsafe_invocations_grant_no_source_access(self):
        for old, new in (("<executable>npm", "<skip>true</skip><executable>npm"),
                         ("<commandlineArgs>run test", "<skip>true</skip><commandlineArgs>run test"),
                         ("<phase>verify</phase>", "<phase>deploy</phase>"),
                         ("../vitest-reports/", "../../vitest-reports/"),
                         ("}/ui</workingDirectory>", "}/../../ui</workingDirectory>"),
                         ("org.codehaus.mojo", "demo")):
            with self.subTest(replacement=new):
                self.put("frontend/pom.xml", FRONTEND.replace(old, new))
                cfg = self.proposal()
                self.assertNotIn("production_sources", cfg["classification"])
                self.assertNotIn(UI_REPORT, cfg["quality"]["checks"][0]["reports"].values())
                coverage = verification_coverage.repository(self.root, initialize.candidates(self.root))
                self.assertNotIn(UI_REPORT, coverage.required.values())

    def test_unrelated_staging_keeps_the_test_obligation_but_grants_no_edits(self):
        self.put("frontend/pom.xml", FRONTEND.replace("<targetPath>ui", "<targetPath>other"))
        cfg = self.proposal()
        self.assertNotIn("production_sources", cfg["classification"])
        self.assertEqual(cfg["quality"]["checks"][0]["reports"]["frontend-vitest"], UI_REPORT)

    def test_only_safe_production_files_are_offered_for_edits(self):
        for name in ("View.spec.ts", "__tests__/View.tsx", "generated/schema.ts", "api.generated.ts",
                     "unsafe path.ts", "token.ts", ".private.ts", "models.d.ts", "fixtures/Fake.ts"):
            self.put("frontend/src/" + name, "export const name = 'sample'")
        cfg = self.proposal()
        self.assertEqual(cfg["classification"]["production_sources"], SOURCES)

    def test_symlink_to_an_existing_source_is_never_offered_as_a_second_editable_file(self):
        (self.root / "frontend/src/Alias.tsx").symlink_to("Portal.tsx")
        cfg = self.proposal()
        self.assertEqual(cfg["classification"]["production_sources"], SOURCES)


if __name__ == "__main__":
    unittest.main()
