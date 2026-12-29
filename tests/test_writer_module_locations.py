"""Module ownership and RED selection in writer maps across flat, nested and non-JVM layouts."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from verrun import writer_locations
from verrun.classification import file_rules
from verrun.core import State
from verrun.quality import red_command
from verrun.workflow import Workflow
from verrun.workflow_context import CONTEXT_LEVEL, PROMPT_CONTEXT

TEST_HEADING = "Test locations (baseline data only, no additional edit permissions)\n"
IMPL_HEADING = "Implementation files (baseline data only, no additional edit permissions)\n"


def jvm_cfg(modules=()):
    modules = list(modules)
    red = {"selector_kind": "jvm_class", "java": 21,
           "argv": ["./gradlew", ":{module}:test" if modules else "test", "--tests", "{suite}"],
           "reports": ("{module}/" if modules else "") + "build/test-results/test/TEST-*.xml"}
    quality = {"build_directories": ["build"], "modules": modules, "red": red,
               **({"module_layout": [{"path": m} for m in modules]} if any("/" in m for m in modules) else {})}
    role = lambda doc: {"provider": "fake", "model": "fake-model", "effort": "high", "instructions": f"agents/{doc}.md"}
    rules = file_rules({"source_extensions": [".kt", ".java"], "documentation_extensions": [".md"],
                        "production_directories": ["src/main", "*/src/main", "*/*/src/main"],
                        "test_directories": ["src/test", "*/src/test", "*/*/src/test"],
                        "documentation_files": ["README.md", "CHANGELOG.md"], "documentation_directories": ["docs"]})
    return {"default_pipeline": "standard", "pipelines": {"standard": {"workflow": "tdd"}}, "providers": {"fake": {}},
            "roles": {"test_writer": role("tester"), "developer": role("developer")}, "verrun": {},
            "quality": quality, "file_rules": rules}


def test_map(cfg, test_files, red_suite=None, manifest=None, paths=(), verification="red"):
    detail = {"test_files": list(test_files), "verification": verification, "red_suite": red_suite, "paths": list(paths)}
    raw = writer_locations.locations(cfg, dict(detail), detail, list(test_files),
                                     {} if manifest is None else manifest, writer_locations.FULL_LIMIT)
    return None if raw is None else json.loads(raw)


def impl_map(cfg, files, manifest=None):
    raw = writer_locations.implementation(cfg, {"implementation_files": list(files)}, list(files),
                                          {} if manifest is None else manifest)
    return None if raw is None else json.loads(raw)


class WriterModuleLocationsTest(unittest.TestCase):
    def test_flat_and_non_jvm_contracts(self):
        flat = jvm_cfg()
        self.assertEqual(test_map(flat, ["src/test/java/demo/WordsTest.java"], "demo.WordsTest"), {
            "targets": [{"file": "src/test/java/demo/WordsTest.java", "baseline": "new"}],
            "selection": {"file": "src/test/java/demo/WordsTest.java", "suite": "demo.WordsTest", "kind": "jvm_class", "java": 21}})
        self.assertEqual(impl_map(flat, ["src/main/java/demo/Words.java"], {"src/main/java/demo/Words.java": {"kind": "F"}}),
                         {"files": [{"file": "src/main/java/demo/Words.java", "baseline": "existing", "kind": "production"}]})
        top = jvm_cfg(["shop-dsl", "billing"])
        self.assertEqual(test_map(top, ["shop-dsl/src/test/kotlin/p/PathTest.kt"], "p.PathTest")["targets"],
                         [{"file": "shop-dsl/src/test/kotlin/p/PathTest.kt", "baseline": "new", "module": "shop-dsl"}])
        self.assertIsNone(test_map(top, ["other/src/test/kotlin/p/PathTest.kt"], "p.PathTest"))
        self.assertEqual([r.get("module") for r in impl_map(top, ["shop-dsl/src/main/kotlin/p/Path.kt", "README.md"])["files"]],
                         ["shop-dsl", None])
        py = {**flat, "quality": {"build_directories": ["build"], "red": {"selector_kind": "python_module"}},
              "file_rules": file_rules({"source_extensions": [".py"], "production_directories": ["src"], "test_directories": ["tests"],
                                        "documentation_extensions": [".md"], "documentation_files": ["README.md"], "documentation_directories": []})}
        self.assertEqual(test_map(py, ["tests/test_pay.py"], "tests.test_pay"), {
            "targets": [{"file": "tests/test_pay.py", "baseline": "new"}],
            "selection": {"file": "tests/test_pay.py", "suite": "tests.test_pay", "kind": "python_module"}})
        self.assertEqual(impl_map(py, ["src/pay.py"]), {"files": [{"file": "src/pay.py", "baseline": "new", "kind": "production"}]})

    def test_parent_child_hyphenated_and_duplicate_names(self):
        hierarchy = jvm_cfg(["areas", "areas/pay"])
        self.assertEqual(test_map(hierarchy, ["areas/pay/src/test/kotlin/p/PayTest.kt"], "p.PayTest")["targets"][0]["module"], "areas/pay")
        self.assertEqual(test_map(hierarchy, ["areas/src/test/java/p/AreasTest.java"], "p.AreasTest")["targets"][0]["module"], "areas")
        self.assertEqual([r["module"] for r in impl_map(hierarchy, ["areas/pay/src/main/kotlin/p/Pay.kt",
                                                                    "areas/src/main/java/p/Areas.java"])["files"]], ["areas/pay", "areas"])
        hyphen = jvm_cfg(["areas/card-pay", "areas/card-pay-api", "order-hub"])
        self.assertEqual(test_map(hyphen, ["areas/card-pay/src/test/kotlin/p/CardTest.kt"], "p.CardTest")["targets"][0]["module"], "areas/card-pay")
        self.assertEqual(test_map(hyphen, ["areas/card-pay-api/src/test/java/p/ApiTest.java"], "p.ApiTest")["targets"][0]["module"], "areas/card-pay-api")
        self.assertIsNone(test_map(hyphen, ["areas/card-pay-v2/src/test/kotlin/p/V2Test.kt"], "p.V2Test"))
        self.assertEqual([r.get("module") for r in impl_map(hyphen, ["order-hub/src/main/kotlin/p/Hub.kt",
                                                                     "areas/card-pay-v2/src/main/kotlin/p/V2.kt"])["files"]], ["order-hub", None])
        same = jvm_cfg(["areas/orders", "services/orders"])
        dup = ["areas/orders/src/test/kotlin/a/OrderTest.kt", "services/orders/src/test/java/s/OrderTest.java"]
        self.assertEqual([r["module"] for r in test_map(same, dup, verification="green")["targets"]], ["areas/orders", "services/orders"])
        self.assertIsNone(test_map(same, dup, "a.OrderTest"))
        distinct = ["areas/orders/src/test/kotlin/a/AreaOrderTest.kt", "services/orders/src/test/java/s/ServiceOrderTest.java"]
        self.assertEqual([r["module"] for r in test_map(same, distinct, "s.ServiceOrderTest")["targets"]], ["services/orders", "areas/orders"])
        self.assertEqual([r["module"] for r in impl_map(same, ["areas/orders/src/main/kotlin/a/Order.kt",
                                                               "services/orders/src/main/java/s/Order.java"])["files"]], ["areas/orders", "services/orders"])

    def test_nested_gradle_prompts_and_red_suite(self):
        cfg = jvm_cfg(["areas/pay", "services/orders"])
        test_file = "areas/pay/src/test/kotlin/com/example/pay/PayTest.kt"
        sibling = "areas/pay/src/test/kotlin/com/example/pay/ReceiptTest.kt"
        other = "services/orders/src/test/java/com/example/orders/OrderTest.java"
        impl_files = ["areas/pay/src/main/kotlin/com/example/pay/PayService.kt",
                      "services/orders/src/main/java/com/example/orders/OrderClient.java", "CHANGELOG.md"]
        self.assertIsNone(test_map(cfg, ["areas/shipping/src/test/kotlin/p/ShipTest.kt"], "p.ShipTest"))
        detail = {"outcome": "ready", "risk": "normal", "pipeline": "standard", "verification": "red",
                  "title": "Validate payment order", "paths": [sibling, other], "test_files": [test_file],
                  "implementation_files": impl_files, "findings": [], "red_suite": "com.example.pay.PayTest"}
        manifest = {sibling: {"kind": "F"}, other: {"kind": "F"}, impl_files[0]: {"kind": "F"}, "CHANGELOG.md": {"kind": "F"}}
        with tempfile.TemporaryDirectory() as tmp, patch("verrun.scope_users.shutil.which", return_value=None):
            root = Path(tmp)
            (root / "tasks/F900").mkdir(parents=True)
            (root / "tasks/F900/SPEC.md").write_text("# F900 · Pay\n\n## Problem\n\nNested Gradle module.\n")
            task = {"id": "F900", "directory": "tasks/F900", "spec": "SPEC.md"}
            state = State(root / ".verrun/local/F900", task)
            state.data.update({"pipeline": "standard", "refinement": detail, PROMPT_CONTEXT: CONTEXT_LEVEL})
            flow = Workflow(root, cfg, task, state, providers=None, quality=None)
            flow.data.update(agents=None, plan=flow.artifact("plan.md", "# Plan\n\n1. Add PayTest.\n"),
                             baseline={"fingerprint": "f" * 64, "manifest": manifest})
            binding = {"task_id": "F900", "baseline_commit": "0" * 40, "source_fingerprint": "f" * 64,
                       "plan_hash": flow.data["plan"]["sha256"], "diff_hash": None}
            tests_prompt = flow.compact_prompt("tests", "test_writer", {**binding, "stage": "tests"}, [test_file], {})
            impl_prompt = flow.compact_prompt("implement", "developer", {**binding, "stage": "implement"}, impl_files, {})
        self.assertEqual(json.loads(tests_prompt.split(TEST_HEADING)[1].splitlines()[0]), {
            "targets": [{"file": test_file, "baseline": "new", "module": "areas/pay", "example": sibling}],
            "selection": {"file": test_file, "suite": "com.example.pay.PayTest", "kind": "jvm_class", "java": 21}})
        self.assertEqual(json.loads(impl_prompt.split(IMPL_HEADING)[1].splitlines()[0]), {"files": [
            {"file": impl_files[0], "baseline": "existing", "kind": "production", "module": "areas/pay"},
            {"file": impl_files[1], "baseline": "new", "kind": "production", "module": "services/orders"},
            {"file": "CHANGELOG.md", "baseline": "existing", "kind": "documentation"}]})
        self.assertEqual(red_command(flow.task, cfg["quality"]["red"], cfg["quality"]),
                         (["./gradlew", ":areas:pay:test", "--tests", "com.example.pay.PayTest"],
                          "areas/pay/build/test-results/test/TEST-*.xml"))


if __name__ == "__main__":
    unittest.main()
