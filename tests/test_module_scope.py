"""A build file grants no adjacent paths and no automatic approval."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.classification import file_rules
from verrun.core import Blocked
from verrun.intake import production, validate_scope
from verrun.rules import Rules, validate_scope_request
from verrun.scope_mentions import writable_as
from verrun.workflow_steps.build_scope import candidates

MOVED = "package store\n\nclass Old {\n    @Test\n    fun price() { assertEquals(42, Price().net()) }\n}\n"


class ModuleScope(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.cfg = {"quality": {"modules": ["app/api", "lib"], "build_directories": ["build"],
                                "red": {"selector_kind": "jvm_class"}},
                    "file_rules": file_rules(dict(source_extensions=[".kt", ".java"],
                                                  production_directories=["app/api/src/main"],
                                                  test_directories=["app/api/src/test", "app/risk/src/test"],
                                                  documentation_extensions=[".md"], documentation_files=[],
                                                  documentation_directories=[])),
                    "workspace": {"files": ["pom.xml"], "prefixes": ["app/", "lib/"]}}
        self.detail = {"paths": [], "test_files": [], "implementation_files": [], "verification": "green"}

    def write(self, name, text="original"):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def test_scope_does_not_give_access_to_siblings_or_other_modules(self):
        for name in ("app/api/build.xml", "lib/random.kt", "lib/other/pom.xml", "app/risk/build.gradle",
                     "app/api/wrapper/gradle-wrapper.jar", "lib/pom.xml", "settings.gradle"):
            if name != "lib/pom.xml":
                self.write(name)
            with self.subTest(name=name), self.assertRaises(Blocked):
                validate_scope(self.root, self.cfg, {**self.detail, "implementation_files": [name]})

    def test_build_files_are_human_only_even_if_scope_was_previously_auto_approved(self):
        for name in ("pom.xml", "app/api/build.gradle.kts", "app/api/settings.gradle", "lib/gradle/libs.versions.toml"):
            self.write(name)
            flow = Rules()
            flow.cfg = self.cfg
            detail = {**self.detail, "implementation_files": [name]}
            flow.data = {"refinement": detail, "stage": "REFINED", "approvals": {"baseline": {"actor": "AUTO", "binding": {}}}}
            flow.approval_value = lambda kind: {}
            with self.subTest(name=name):
                self.assertFalse(flow.has_approval("baseline"))
                with self.assertRaisesRegex(Blocked, "person.*build"):
                    flow.approve("baseline", lambda *args: True, actor="AUTO")
                self.assertTrue(production(self.cfg, name))
                validate_scope(self.root, self.cfg, detail)

    def test_new_and_additional_scope_share_the_build_file_rules(self):
        allowed = {"pom.xml", "app/api/build.gradle.kts", "app/api/settings.gradle", "lib/gradle/libs.versions.toml"}
        refused = {"app/api/gradle.properties", "lib/other/pom.xml", "app/risk/pom.xml", "lib/build/pom.xml"}
        missing = "lib/pom.xml"
        for name in sorted(allowed | refused):
            self.write(name)
        manifest = {name: {"kind": "F"} for name in allowed | refused}
        manifest[missing] = {"kind": "M"}
        self.assertEqual(set(candidates(self.cfg, manifest)), allowed)
        for name in sorted(allowed | refused | {missing}):
            entry = {"path": name, "operation": "modify_file", "reason": "Wire the shared module"}
            detail = {**self.detail, "implementation_files": [name]}
            with self.subTest(name=name):
                if name in allowed:
                    self.assertEqual(writable_as(self.cfg, name), "build")
                    validate_scope(self.root, self.cfg, detail)
                    self.assertEqual(validate_scope_request(self.cfg, [entry], root=self.root), [entry])
                    with self.assertRaises(Blocked):
                        validate_scope_request(self.cfg, [entry])
                else:
                    with self.assertRaises(Blocked):
                        validate_scope(self.root, self.cfg, detail)
                    with self.assertRaises(Blocked):
                        validate_scope_request(self.cfg, [entry], root=self.root)
                with self.assertRaises(Blocked):
                    validate_scope_request(self.cfg, [dict(entry, operation="create_file")], root=self.root)

    def test_linked_build_file_is_never_granted_as_additional_scope(self):
        name = "lib/pom.xml"
        self.write("pom.xml")
        (self.root / "lib").mkdir()
        (self.root / name).symlink_to("../pom.xml")
        entry = {"path": name, "operation": "modify_file", "reason": "Update parent"}
        with self.assertRaises(Blocked):
            validate_scope_request(self.cfg, [entry], root=self.root)

    def test_nested_module_not_a_sibling(self):
        validate_scope(self.root, self.cfg, {**self.detail, "test_files": ["app/api/src/test/T.kt"]})
        with self.assertRaisesRegex(Blocked, "configured module"):
            validate_scope(self.root, self.cfg, {**self.detail, "test_files": ["app/risk/src/test/T.kt"]})

    def test_existing_java_and_kotlin_test_bodies_cannot_be_short_circuited(self):
        for ext, signature in ((".kt", "fun old()"), (".java", "void old()")):
            name = "app/api/src/test/Old" + ext
            original = "class Old {\n    @Test " + signature + " {\n        check(true);\n    }\n}\n"
            self.write(name, original)
            flow = Rules()
            flow.root, flow.cfg = self.root, self.cfg
            flow.task = {**self.detail, "test_files": [name]}
            flow.data = {"edits": {}, "approvals": {}}
            change = {"path": name, "content": original.replace("        check", "        return;\n        check")}
            with self.subTest(name=name), self.assertRaisesRegex(Blocked, "Existing JVM"):
                flow.apply({"changes": [change]}, tests=True)
            self.assertEqual(flow.data["edits"], {})

    def relocation(self):
        old, new = "app/api/src/test/store/Old.kt", "lib/src/test/store/New.kt"
        self.write(old, MOVED)
        subprocess.run(["git", "init", "-q", "--template=", str(self.root)], check=True)
        self.cfg["file_rules"] = file_rules(dict(source_extensions=[".kt"],
            production_directories=["app/api/src/main"], test_directories=["app/api/src/test", "lib/src/test"],
            documentation_extensions=[".md"], documentation_files=[], documentation_directories=[]))
        self.cfg["quality"]["checks"] = [{"name": "ALL", "reports": {
            "old": "app/api/build/test/*.xml", "new": "lib/build/test/*.xml"}}]
        previous = dict(module="app/api", owner="store.Old", group="ALL-old", method="price")
        target = dict(module="lib", owner="store.New", group="ALL-new", method="price")
        return dict(self.detail, verification="preserve", test_files=[old, new], delete_files=[old],
                    test_moves=[{"from": previous, "to": [target]}])

    def test_out_of_scope_or_unaccounted_test_deletion_is_rejected(self):
        base = self.relocation()
        original, dest = base["test_files"]
        for override in (dict(verification="green"), dict(delete_files=["pom.xml"]), dict(delete_files=[dest]),
                         dict(delete_files=[original, original]), dict(test_moves=[]), dict(delete_files=[]),
                         dict(test_files=[original]), dict(test_moves=42)):
            with self.subTest(override=override), self.assertRaises(Blocked):
                validate_scope(self.root, self.cfg, {**base, **override})
        for override in (dict(module="app/api"), dict(owner="store.Unknown"), dict(group="ALL-old")):
            detail = self.relocation()
            detail["test_moves"][0]["to"][0].update(override)
            with self.subTest(override=override), self.assertRaises(Blocked):
                validate_scope(self.root, self.cfg, detail)

    def test_approval_binds_both_the_deletion_and_all_targets(self):
        flow = Rules()
        flow.cfg = self.cfg
        detail = self.relocation()
        validate_scope(self.root, self.cfg, detail)
        flow.data = {"refinement": detail}
        approval = flow.approved_scope()
        self.assertEqual(approval["delete_files"], detail["delete_files"])
        self.assertEqual(approval["test_moves"], detail["test_moves"])
        detail["test_moves"][0]["to"][0]["method"] = "other"
        self.assertNotEqual(flow.approved_scope(), approval)

    def test_empty_is_never_an_implicit_deletion(self):
        from verrun.rules import validate_result
        from verrun.providers import BINDING_FIELDS
        detail = self.relocation()
        old, new = detail["test_files"]
        binding = dict.fromkeys(BINDING_FIELDS, "value")
        change = {"path": old, "content": ""}
        data = dict(binding, report="move", verdict="DELIVERED", changes=[change])
        with self.assertRaises(Blocked):
            validate_result(data, binding, "test", [old])
        with self.assertRaises(Blocked):
            validate_result(data, binding, "test", [old, new], delete_files=[new])
        validate_result(data, binding, "test", [old, new], delete_files=[old])
        change["content"] = "replacement"
        with self.assertRaises(Blocked):
            validate_result(data, binding, "test", [old, new], delete_files=[old])
        self.assertEqual((self.root / old).read_text(), MOVED)
