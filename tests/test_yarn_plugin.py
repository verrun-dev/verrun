"""Tests for the staged Yarn + Vitest technology module (src/verrun/yarn_plugin.py)."""
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import plugin_contract, technologies, yarn_plugin
from verrun.core import load_config

MARK = "[yarn plugin]"


def run_recognise(root, tracked=None):
    names = sorted(
        path.relative_to(root).as_posix()
        for path in root.rglob("*")
        if path.is_file() and ".git" not in path.parts
    )
    tracked_set = set(names) if tracked is None else set(tracked)

    def read(name):
        file = root / name
        return file.read_text(encoding="utf-8") if file.is_file() else None

    return yarn_plugin.recognise(root, names, read, root.name, tracked_set)


class YarnPluginTest(unittest.TestCase):
    def test_module_passes_technology_ast_and_signature_checks(self):
        path = Path(yarn_plugin.__file__)
        technologies.check_source(path)
        technologies.validate_function(yarn_plugin, "recognise", technologies.PARAMETERS)
        technologies.validate_function(yarn_plugin, "starter", ("project", "about"))
        self.assertEqual(yarn_plugin.__all__, ["recognise"], MARK)
        self.assertIsInstance(yarn_plugin.ORDER, int, MARK)
        self.assertIsInstance(yarn_plugin.STARTER_ORDER, int, MARK)
        self.assertTrue(yarn_plugin.STARTER.strip(), MARK)

    def test_starter_roundtrips_through_plugin_contract_recognise_and_load_config(self):
        own, files = yarn_plugin.starter("ShopApp", "Simple storefront helper.")
        checked_own, checked_files = plugin_contract.validate("starter", [list(own), files])
        self.assertEqual(tuple(checked_own), own, MARK)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "shop-app"
            root.mkdir()
            for name, content in checked_files.items():
                target = root / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content, encoding="utf-8")
            proposal = run_recognise(root)
            self.assertIsInstance(proposal, dict, f"{MARK} {proposal}")
            validated = plugin_contract.validate("proposal", proposal)
            self.assertIn("Yarn Berry", validated["shape"], MARK)
            self.assertIn("--immutable", validated["text"], MARK)
            self.assertIn('build_paths = [".yarn/cache/', validated["text"], MARK)
            self.assertIn('test_patterns = ["*.test.ts"]', validated["text"], MARK)
            cfg_path = root / "verrun.toml"
            cfg_path.write_text(validated["text"], encoding="utf-8")
            cfg = load_config(cfg_path, include_local=False)
            self.assertEqual(cfg["quality"]["prepare"][0]["argv"], ["yarn", "install", "--immutable"], MARK)
            self.assertEqual(cfg["quality"]["red"]["failure_text"], "attribute_or_body", MARK)
            self.assertEqual(cfg["quality"]["red"]["report_identity"], "classname_path", MARK)
            self.assertTrue(cfg["file_rules"].writable_test("src/words.test.ts"), MARK)
            self.assertTrue(cfg["file_rules"].writable_production("src/words.ts"), MARK)

    def test_recognises_yarn_classic_and_berry_with_tracked_releases(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "classic"
            (root / "src").mkdir(parents=True)
            (root / "tests").mkdir(parents=True)
            (root / "package.json").write_text('{"devDependencies": {"vitest": "^2.0.0"}}\n')
            (root / "yarn.lock").write_text("# yarn lockfile v1\n")
            (root / "src/math.ts").write_text("export const one = 1;\n")
            (root / "tests/math.spec.ts").write_text("import { it } from 'vitest';\n")
            proposal = run_recognise(root)
            validated = plugin_contract.validate("proposal", proposal)
            self.assertIn("Yarn Classic", validated["shape"], MARK)
            self.assertIn("--frozen-lockfile", validated["text"], MARK)
            self.assertIn('test_directories = ["tests"]', validated["text"], MARK)

            (root / ".yarn/releases").mkdir(parents=True)
            (root / ".yarn/releases/yarn-4.5.0.cjs").write_text("// release\n")
            berry = run_recognise(root)
            self.assertIn("Yarn Berry", berry["shape"], MARK)
            self.assertIn('".yarn/releases/"', berry["text"], MARK)
            plugin_contract.validate("proposal", berry)

    def test_returns_none_without_yarn_lock_and_explains_missing_vitest(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "npm-app"
            (root / "src").mkdir(parents=True)
            (root / "package.json").write_text('{"devDependencies": {"jest": "^29.0.0"}}\n')
            (root / "src/index.ts").write_text("export const x = 1;\n")
            self.assertIsNone(run_recognise(root), MARK)
            (root / "yarn.lock").write_text("# yarn lockfile v1\n")
            self.assertIsInstance(run_recognise(root), str, MARK)
            self.assertIn("Vitest", run_recognise(root), MARK)


if __name__ == "__main__":
    unittest.main()
