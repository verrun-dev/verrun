"""Synthetic branch, local Git and metadata checks. No build process, provider or network."""
from pathlib import Path
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from verrun import commit, verification_coverage
from verrun.cli_commands import feature
from verrun.core import Blocked, load_config
from verrun.features import scaffold
from verrun.technologies import _pom

MODULE = "httpkt-core"
REQUEST = {"system": "maven", "module": MODULE}
JUNIT = ("<dependency><groupId>org.junit.jupiter</groupId><artifactId>junit-jupiter</artifactId>"
         "<version>5.10.1</version><scope>test</scope></dependency>")
CHILD = ("<project><modelVersion>4.0.0</modelVersion><parent><groupId>example.shop</groupId>"
         "<artifactId>shop-client-parent</artifactId><version>1.0.0-SNAPSHOT</version></parent>"
         "<artifactId>{}</artifactId></project>")


class ScaffoldTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
                                     HOME=str(self.tmp)))
        self.root = self.tmp / "clone"
        shutil.copytree(Path(__file__).parent / "fixtures/maven-project", self.root)
        self.pom = self.root / "pom.xml"
        self.settings = self.root / ".verrun/verrun.toml"
        self.pom.write_text(self.pom.read_text().replace("</project>",
                            f"<dependencies>{JUNIT}</dependencies>\n</project>"))
        for name in ("shop-dsl", "shop-functions"):
            path = self.root / name / "pom.xml"
            path.parent.mkdir(exist_ok=True)
            path.write_text(CHILD.format(name))
        self.git("init", "-q", "--template=", "-b", "verrun/batch/" + "b" * 32)
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.org")
        self.save()

    def git(self, *args):
        return commit.text(self.root, *args, local_only=True)

    def save(self):
        self.git("add", "-A")
        self.git("commit", "-qm", "Fixture")

    def snapshot(self):
        return (self.git("rev-parse", "HEAD"), self.git("status", "--porcelain"),
                self.pom.read_bytes(), self.settings.read_bytes())

    def test_cli_previews_both_shapes_and_only_prepares_in_a_separate_managed_clone(self):
        from contextlib import redirect_stdout
        from io import StringIO
        from verrun import main as app

        launch = app.main
        (self.root / "CHANGELOG.md").write_text("# Changelog\n")
        self.save()
        before = self.snapshot()
        part = {"id": "F001", "title": "Log requests", "dependencies": [], "requires_source": [],
                "requirements": ["R1"], "implementation_files": [MODULE + "/src/main/java/shop/Log.java"],
                "test_files": [MODULE + "/src/test/java/shop/LogTest.java"]}
        file = self.tmp / "plan.json"
        doc = {"version": 1, "requirements": ["R1"], "parts": [part], "scaffold": REQUEST}
        for form in (doc, {**doc, "parts": [{"kind": "scaffold", **REQUEST}, part]}):
            if form is not doc:
                del form["scaffold"]
            file.write_text(json.dumps(form))
            with redirect_stdout(StringIO()) as captured:
                self.assertEqual(launch(["feature", "--plan", str(file), "--json"], self.root), 0)
            result = json.loads(captured.getvalue())
            self.assertEqual(result["scaffold"], REQUEST)
            self.assertEqual(len(result["scaffold_files"]), 5)
            self.assertEqual(self.snapshot(), before)
        with self.assertRaisesRegex(Blocked, "--auto"):
            launch(["feature", str(file), "--prepare", str(self.tmp / "other")], self.root)
        with patch.object(app, "at_terminal", return_value=True), patch.object(app.ui, "in_ci", return_value=False), \
                patch.object(app, "terminal_answer", return_value="yes") as ask, \
                patch.object(app, "main", return_value=2) as command, redirect_stdout(StringIO()):
            self.assertEqual(launch(["feature", "--plan", str(file), "--auto"], self.root), 2)
        ask.assert_called_once()
        self.assertIn("CHANGELOG.md", ask.call_args.args[0])
        for path in result["scaffold_files"]:
            self.assertIn(path, ask.call_args.args[0])
        clone = command.call_args.args[1]
        base = commit.text(clone, "rev-parse", "HEAD", local_only=True)
        order = json.loads((clone / ".verrun/local/batch/order.json").read_text())
        self.assertEqual(order["start"], base)
        self.assertNotEqual(base, before[0])
        self.assertEqual(order["parts"][0]["test_files"], part["test_files"])
        self.assertEqual(order["parts"][0]["implementation_files"], result["parts"][0]["implementation_files"])
        self.assertEqual(self.snapshot(), before)
        self.assertFalse((self.root / MODULE).exists())

    def test_preview_and_commit_only_the_listed_files_and_verify_the_first_plan_part(self):
        before = self.snapshot()
        old = load_config(self.settings)["quality"]["checks"]
        paths = scaffold.validate(self.root, REQUEST)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(len(paths), 5)
        sha = scaffold.prepare(self.root, REQUEST)
        self.assertEqual(self.git("show", "-s", "--format=%an <%ae>", sha), "Fixture <fixture@example.org>")
        self.assertIn("Co-Authored-By: Verified Run <noreply@verrun.dev>", self.git("show", "-s", "--format=%B", sha))
        self.assertEqual(self.git("rev-parse", "HEAD"), sha)
        self.assertEqual(self.git("rev-parse", "HEAD^"), before[0])
        self.assertEqual(set(paths), set(self.git("diff", "--name-only", "HEAD^", "HEAD").splitlines()))
        self.assertEqual(self.git("status", "--porcelain"), "")
        cfg = load_config(self.settings)
        self.assertEqual(_pom.project_metadata(self.pom.read_text()).modules[-1], MODULE)
        self.assertEqual(cfg["quality"]["modules"][-1], MODULE)
        checks = cfg["quality"]["checks"]
        self.assertEqual(checks[1], old[1], "consumer check preserved")
        for check in (checks[0], checks[2]):
            self.assertEqual(check["reports"][MODULE], MODULE + "/" + _pom.SUREFIRE)
        resource = f"META-INF/{MODULE}.properties"
        code = (self.root / next(p for p in paths if p.endswith(".java"))).read_text()
        self.assertIn(f'getResourceAsStream("/{resource}")', code)
        self.assertIn(f'assertEquals("example.shop:{MODULE}"', code)
        self.assertEqual((self.root / MODULE / "src/main/resources" / resource).read_text(),
                         f"module=example.shop:{MODULE}\n")
        found = verification_coverage.repository(self.root, commit.tree(self.root, sha))
        self.assertIsNone(found.setup_problem(checks))
        self.assertIn(MODULE + "/" + _pom.SUREFIRE, found.required.values())
        file = self.tmp / "plan.json"
        part = {"id": "F001", "title": "Log requests", "dependencies": [], "requires_source": [],
                "requirements": ["R1"], "implementation_files": [MODULE + "/src/main/java/shop/Log.java"],
                "test_files": [MODULE + "/src/test/java/shop/LogTest.java"]}
        file.write_text(json.dumps({"version": 1, "requirements": ["R1"], "parts": [part]}))
        self.assertEqual(feature.proposal(self.root, cfg, file, sha)["parts"][0]["test_files"], part["test_files"])
        self.refused()

    def refused(self, request=REQUEST):
        before = self.snapshot()
        with self.assertRaises(Blocked):
            scaffold.prepare(self.root, request)
        self.assertEqual(self.snapshot(), before)

    def test_reject_paths_options_conflicts_and_unknown_inputs_before_writing(self):
        for name in ["../escape", "/tmp/wrong", "abc/child", ".git", ".verrun", "--help", "shop-dsl", "target",
                     "shop-client-parent", "module\nvalue", "bad<module>", None, ["abc"]]:
            with self.subTest(name=name):
                self.refused(dict(REQUEST, module=name))
        self.refused(dict(REQUEST, system="gradle"))
        self.refused(dict(REQUEST, extra="tweak"))
        self.assertFalse((self.tmp / "escape").exists())

    def test_no_follow_on_an_ignored_symlink_or_a_tracked_input_link(self):
        external = self.tmp / "elsewhere"
        external.mkdir()
        path = self.root / MODULE
        path.symlink_to(external, target_is_directory=True)
        (self.root / ".git/info").mkdir(exist_ok=True)
        (self.root / ".git/info/exclude").write_text(MODULE + "\n")
        self.refused()
        self.assertEqual(list(external.iterdir()), [])
        path.unlink()
        child = self.root / "shop-dsl/pom.xml"
        child.unlink()
        child.symlink_to(self.pom)
        self.save()
        self.refused()

    def test_dirty_and_non_private_clones_are_untouched(self):
        stray = self.root / "local.txt"
        stray.write_text("mine")
        self.refused()
        self.assertEqual(stray.read_text(), "mine")
        stray.unlink()
        self.git("remote", "add", "origin", str(self.tmp))
        self.refused()

    def test_refusal_before_checkout_on_an_unexpected_branch_or_git_transform(self):
        self.git("branch", "-m", "main")
        self.refused()
        self.git("branch", "-m", "verrun/batch/" + "a" * 32)
        (self.root / ".gitattributes").write_text(f"{MODULE}/** filter=custom\n")
        self.save()
        self.refused()
        self.assertFalse((self.root / MODULE).exists())

    def test_failed_ref_update_keeps_the_original_checkout(self):
        before = self.snapshot()
        original = commit.text

        def refuse(root, *args, **kwargs):
            if "update-ref" in args:
                raise Blocked("unexpected movement")
            return original(root, *args, **kwargs)

        with patch.object(commit, "text", side_effect=refuse):
            self.refused()
        self.assertEqual(self.snapshot(), before)
        self.assertFalse((self.root / MODULE).exists())

    def test_unresolved_coordinates_and_ambiguous_xml_are_refused(self):
        text = self.pom.read_text()
        for replacement in (text.replace("1.0.0-SNAPSHOT", "${revision}"),
                            text.replace("</project>", "<modules/></project>"),
                            text.replace("</project>", "<profiles><profile><modules/></profile></profiles></project>"),
                            "<!DOCTYPE project>" + text, text.replace(JUNIT, "")):
            self.pom.write_text(replacement)
            self.save()
            self.refused()
            self.assertFalse((self.root / MODULE).exists())

    def test_kotlin_managed_dependencies_dotted_reports_and_layout(self):
        build = ("<build><testSourceDirectory>src/test/kotlin</testSourceDirectory><plugins><plugin>"
                 "<groupId>org.jetbrains.kotlin</groupId><artifactId>kotlin-maven-plugin</artifactId>"
                 "</plugin></plugins></build>")
        stdlib = ("<dependency><groupId>org.jetbrains.kotlin</groupId><artifactId>kotlin-stdlib</artifactId>"
                  "<version>2.1.10</version></dependency>")
        self.pom.write_text(self.pom.read_text().replace(f"<dependencies>{JUNIT}</dependencies>",
                            f"<dependencyManagement><dependencies>{JUNIT}{stdlib}</dependencies></dependencyManagement>{build}"))
        modules = ("shop-dsl", "shop-functions")
        reports = [f'{m} = "{m}/{_pom.SUREFIRE}"' for m in modules]
        text = self.settings.read_text().replace("reports = { " + ", ".join(reports) + " }",
                                                 "\n".join("reports." + item for item in reports))
        self.settings.write_text(text + "".join(f'\n[[quality.module_layout]]\npath = "{m}"\n' for m in modules))
        self.save()
        scaffold.prepare(self.root, REQUEST)
        cfg = load_config(self.settings)
        self.assertEqual(cfg["quality"]["module_layout"][-1]["unit_reports"], [MODULE + "/" + _pom.SUREFIRE])
        child = (self.root / MODULE / "pom.xml").read_text()
        self.assertIn("kotlin-stdlib", child)
        self.assertIn("junit-jupiter", child)
        tests = list((self.root / MODULE / "src/test/kotlin").rglob("ModuleContractTest.kt"))
        self.assertEqual(len(tests), 1)
        self.assertIn("getResourceAsStream", tests[0].read_text())
