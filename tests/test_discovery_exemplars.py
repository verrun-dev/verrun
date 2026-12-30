"""Vertical discovery on synthetic, local Git inventories."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.classification import FileRules
from verrun.discovery import discovery
from verrun.layer_examples import LARGEST


RULES = FileRules((".java",), (("src",),), (("tests",),), (".md", ".yaml", ".sql"), (), ())
BASE = "src/main/java/example"
LAYERS = {
    "Controller": f"{BASE}/orders/OrderController.java",
    "Service": f"{BASE}/orders/OrderService.java",
    "Repository": f"{BASE}/orders/OrderRepository.java",
    "Entity/DTO": f"{BASE}/orders/OrderDto.java",
    "Security": f"{BASE}/orders/OrderSecurity.java",
    "OpenAPI": "src/main/resources/orders-openapi.yaml",
    "Migration": "src/main/resources/db/migration/V1__orders.sql",
    "Unit tests": "tests/orders/OrderServiceTest.java",
    "Integration tests": "tests/orders/OrderIntegrationTest.java",
}


class SnapshotIndexTest(unittest.TestCase):
    def index(self, paths, *, extra=(), kind="F"):
        from verrun.discovery import snapshot_index
        cfg = {"file_rules": RULES, "workspace": {"prefixes": ["src/", "tests/"], "files": ["openapi.yaml"]},
               "quality": {"build_directories": []}}
        return snapshot_index(cfg, {"manifest": {p: {"kind": kind} for p in paths}, "untracked": extra})

    def test_small_source_index_is_sorted_and_excludes_documentation(self):
        paths = ["src/Z.java", "src/A.java", "tests/ZTest.java", "readme.md"]
        expected = '{"src":["A.java","Z.java"],"tests":["ZTest.java"]}'
        self.assertEqual(self.index(paths), expected)
        self.assertEqual(self.index(reversed(paths)), expected)

    def test_no_partial_index_or_contract_input_names(self):
        paths = ["src/A.java"]
        for other in ["src/line\nbreak.java", "src/a · b.java", "openapi.yaml"]:
            self.assertIsNone(self.index(paths + [other]))
        for kind in ("L", "M"):
            self.assertIsNone(self.index(paths, kind=kind))
        self.assertIsNone(self.index(paths, extra=paths))
        self.assertIsNone(self.index([f"src/A{i}.java" for i in range(33)]))
        self.assertIsNone(self.index([f"src/{'X' * 60}{i}.java" for i in range(20)]))


class VerticalDiscoveryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def inventory(self, paths):
        for name in paths:
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("synthetic example\n")
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        for args in (["init", "-q"], ["add", "-A"]):
            subprocess.run(["git", *args], cwd=self.root, env=env, check=True, capture_output=True)

    def discover(self, prefixes=("src/", "tests/")):
        from verrun.core import git_read

        def fixture_git_read(root, *args):
            if args[0] in {"log", "diff"}:
                return b""
            return git_read(root, *args)

        cfg = {"workspace": {"files": [], "prefixes": prefixes}, "file_rules": RULES}
        with patch("verrun.discovery.shutil.which", return_value=None), \
                patch("verrun.discovery.git_read", side_effect=fixture_git_read):
            return discovery(self.root, cfg, {"id": "F900"}, "Add order cancellation")

    def test_coherent_tracked_layers_are_untrusted_hints(self):
        distractors = [f"{BASE}/billing/Billing{name}.java" for name in ("Controller", "Service", "Repository")]
        self.inventory([*LAYERS.values(), *distractors])
        paths, evidence = self.discover()
        hints = evidence.split("Vertical examples (untrusted, unapproved)", 1)[1]
        for path in LAYERS.values():
            self.assertIn(path, hints)
        for path in distractors:
            self.assertNotIn(path, hints)
        self.assertNotIn("synthetic example", hints)
        self.assertLessEqual(len(paths), 8)
        self.assertEqual(self.discover(), (paths, evidence))

    def test_two_layers_of_the_feature_name_the_missing_layers(self):
        # The layer a request has to add is the one the project lacks: silence would hide exactly that.
        self.inventory([LAYERS["Controller"], LAYERS["Service"], "src/utility.java"])
        _, evidence = self.discover()
        hints = evidence.split("Vertical examples (untrusted, unapproved)", 1)[1].split("\n\n")[0]
        self.assertIn(f"Controller: {LAYERS['Controller']}", hints)
        self.assertIn(f"Service: {LAYERS['Service']}", hints)
        self.assertIn("No eligible tracked example for: Repository", hints)

    def test_a_role_is_a_word_at_the_end_of_the_name_and_not_its_last_letters(self):
        # OrderAudit ends in the letters "it" and OrderContest in "test": neither is a test.
        self.inventory([*LAYERS.values(), f"{BASE}/orders/OrderAudit.java", f"{BASE}/orders/OrderContest.java"])
        _, evidence = self.discover()
        hints = evidence.split("Vertical examples (untrusted, unapproved)", 1)[1].split("\n\n")[0]
        self.assertIn(f"Integration tests: {LAYERS['Integration tests']}", hints)
        self.assertIn(f"Unit tests: {LAYERS['Unit tests']}", hints)
        self.assertNotIn("OrderAudit", hints)
        self.assertNotIn("OrderContest", hints)

    def test_single_layer_and_nonenterprise_inventory(self):
        self.inventory([LAYERS["Controller"], "src/utility.java"])
        _, evidence = self.discover()
        self.assertNotIn("Vertical examples (untrusted, unapproved)", evidence)

    def test_directory_layers_stay_in_the_feature_module(self):
        paths = [f"orders/src/main/{layer}/Order.java" for layer in ("controllers", "services", "repositories")]
        self.inventory([*paths, "other/src/main/security/OrderSecurity.java"])
        _, evidence = self.discover(prefixes=("orders/", "other/"))
        hints = evidence.split("Vertical examples (untrusted, unapproved)", 1)[1]
        for path in paths:
            self.assertIn(path, hints)
        self.assertNotIn("other/src/main/security/OrderSecurity.java", hints)

    def test_excludes_untracked_unselected_oversized_and_symlinked_examples(self):
        self.inventory([*LAYERS.values(), f"{BASE}/orders/storage/OrderRepository.java"])
        repository = self.root / LAYERS["Repository"]
        repository.unlink()
        repository.symlink_to("OrderService.java")
        (self.root / LAYERS["Entity/DTO"]).write_text("x" * (LARGEST + 1))  # generated or data, no example
        (self.root / BASE / "orders/OrderExtraRepository.java").write_text("untracked")
        _, evidence = self.discover(prefixes=("src/",))
        hints = evidence.split("Vertical examples (untrusted, unapproved)", 1)[1]
        for path in (LAYERS["Repository"], LAYERS["Entity/DTO"], LAYERS["Unit tests"],
                     LAYERS["Integration tests"], "OrderExtraRepository.java"):
            self.assertNotIn(path, hints)


if __name__ == "__main__":
    unittest.main()
