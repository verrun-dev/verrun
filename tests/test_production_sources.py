"""An additional production source grants no rights by extension, directory or test name."""
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.classification import file_rules
from verrun.contract.scope import wording
from verrun.core import Blocked
from verrun.intake import production, validate_scope
from verrun.rules import validate_scope_request


SOURCES = ["frontend/src/Portal.tsx", "frontend/src/api.ts", "frontend/src/styles.css"]
BASE = dict(source_extensions=[".kt"], production_directories=["*/src/main"],
            test_directories=["*/src/test", "checks"], documentation_extensions=[".md"],
            documentation_files=[], documentation_directories=[])


def config(paths):
    return {"file_rules": file_rules(dict(BASE, production_sources=paths)),
            "quality": {"modules": ["app", "frontend"], "build_directories": ["target"],
                        "red": {"selector_kind": "jvm_class"},
                        "checks": [{"name": "MAVEN", "reports": {"app-unit": "app/target/TEST-*.xml"}}]},
            "workspace": {"files": [], "prefixes": ["app/", "frontend/"]}}


class ProductionSources(unittest.TestCase):
    def test_exact_path_includes_context_and_production_only(self):
        cfg = config(SOURCES)
        rules = cfg["file_rules"]
        self.assertEqual(rules.source_extensions, (".kt",))
        for path in SOURCES:
            with self.subTest(path=path):
                self.assertTrue(rules.is_source(path))
                self.assertTrue(rules.writable_production(path))
                self.assertTrue(production(cfg, path))
                self.assertFalse(rules.writable_test(path))
        self.assertTrue(rules.writable_test("app/src/test/FooTest.kt"))
        self.assertTrue(rules.writable_production("app/src/main/Foo.kt"))
        for path in ("frontend/src/portal.tsx", "frontend/src/Extra.tsx", "other/src/api.ts",
                     "frontend/src/Portal.test.tsx", "app/src/main/api.ts", "app/src/test/Portal.tsx",
                     "frontend/src/test/Portal.css", "frontend/src/generated/schema.ts"):
            with self.subTest(path=path):
                self.assertFalse(rules.is_source(path))
                self.assertFalse(rules.writable_test(path))
                self.assertFalse(rules.writable_production(path))

    def test_empty_or_absent_list_keeps_the_original_rules(self):
        self.assertEqual(file_rules(BASE), config([])["file_rules"])
        with self.assertRaisesRegex(ValueError, "production_files"):
            file_rules(dict(BASE, production_sources=SOURCES, production_files=[SOURCES[0]]))

    def test_only_literal_nested_sources_outside_tests_and_documents(self):
        for value in (None, SOURCES[0], [""], [None], SOURCES * 2):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "production_sources"):
                config(value)
        for name in ("api.ts", "ui/no_extension", "ui/../api.ts", "ui//api.ts", "/ui/api.ts",
                     "ui/*.ts", "ui/a?.ts", "ui/[a].ts", "ui/.env.ts", "ui/.git/hooks/pre.js",
                     "ui/api\n.ts", "ui/README.md", "ui/src/test/api.ts", "checks/api.ts",
                     "ui/src/api.test.ts", "ui/src/api.spec.tsx", "ui/src/__tests__/api.js",
                     "ui/src/generated/api.ts", "ui/src/api.generated.ts"):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "production_sources"):
                config([name])
        with self.assertRaisesRegex(ValueError, "production_sources"):
            file_rules(dict(BASE, test_patterns=["*Portal.tsx"], production_sources=SOURCES))

    def test_production_change_can_share_scope_with_a_new_jvm_red_test(self):
        cfg = config(SOURCES)
        detail = dict(paths=[], implementation_files=SOURCES, test_files=["app/src/test/kotlin/demo/ApiTest.kt"],
                      red_suite="demo.ApiTest", verification="red")
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for name in SOURCES:
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("source")
            validate_scope(root, cfg, detail)
            request = [dict(path=SOURCES[0], operation="modify_file", reason="Update the view")]
            self.assertEqual(validate_scope_request(cfg, request, root=root), request)
            for name in ("frontend/src/Other.tsx", "app/src/test/ApiTest.ts"):
                with self.subTest(name=name), self.assertRaises(Blocked):
                    validate_scope(root, cfg, dict(detail, implementation_files=[name]))
            for name in (SOURCES[0], "app/src/test/ApiTest.ts"):
                with self.subTest(name=name), self.assertRaises(Blocked):
                    validate_scope(root, cfg, dict(detail, verification="green", test_files=[name]))
            with self.assertRaises(Blocked):
                validate_scope_request(cfg, [dict(request[0], operation="add_tests")], root=root)

    def test_refiner_sees_only_allowed_snapshot_sources_and_the_original_test_scope(self):
        extra = ["other/api.ts", "frontend/target/ui.ts", "frontend/src/model.ts", "frontend/src/sk-123456789abc.ts"]
        cfg = config(SOURCES + extra)
        cfg["quality"]["derived"] = [{"name": "generator", "paths": [extra[2]]}]
        manifest = {path: {"kind": "F"} for path in SOURCES + extra}
        expected = wording(config([]), manifest)
        preview = wording(cfg)
        self.assertIn(", ".join(SOURCES), preview["implementation_scope"])
        manifest[SOURCES[1]]["kind"] = "L"
        del manifest[SOURCES[2]]
        actual = wording(cfg, manifest)
        self.assertEqual(actual["test_scope"], expected["test_scope"])
        self.assertIn(SOURCES[0], actual["implementation_scope"])
        for name in SOURCES[1:] + extra:
            self.assertNotIn(name, actual["implementation_scope"])
        self.assertEqual(wording(cfg, {}), expected)

    def test_long_lists_do_not_imply_permission_to_write_a_whole_directory(self):
        cfg = config([f"frontend/src/view/View{index}.tsx" for index in range(200)])
        text = wording(cfg)["implementation_scope"]
        self.assertIn("[classification].production_sources", text)
        self.assertNotIn("frontend/src", text)


if __name__ == "__main__":
    unittest.main()
