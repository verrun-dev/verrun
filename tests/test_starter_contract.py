"""Check the first working copy of every starter without invoking Git or a build tool."""
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import initialize, plugin_contract, technologies
from verrun.core import build_folder_problem, load_config, selected


class StarterContractTest(unittest.TestCase):
    def test_first_workspace_contains_build_inputs_and_writable_source_and_tests(self):
        _, starters = technologies.discover()
        self.assertTrue(starters, "No starter modules discovered")
        for module in starters:
            with self.subTest(module=module.__name__), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                owned, files = module.starter("example", "")
                plugin_contract.starter([list(owned), files])
                for name, text in files.items():
                    path = root / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(text, encoding="utf-8")
                names = sorted(name for name in files if initialize.readable(name))
                proposal = module.recognise(root, names, files.get, "example", sorted(files))
                self.assertIsInstance(proposal, dict, f"recognise() returned {proposal!r} for its own starter")
                settings = root / "verrun.toml"
                settings.write_text(proposal["text"], encoding="utf-8")
                cfg = load_config(settings, include_local=False)

                workspace = {name for name in files if selected(cfg, name)}
                self.assertFalse(set(owned) - workspace, "[workspace] omits starter files")
                self.assertIsNone(build_folder_problem(workspace, cfg["quality"]["build_directories"]))
                for step in cfg["quality"].get("prepare", []):
                    self.assertFalse(set(step.get("inputs", [])) - workspace,
                                     f"{step['name']} requires missing inputs on the first build")
                rules = cfg["file_rules"]
                self.assertTrue(any(rules.writable_production(name) for name in owned),
                                f"[classification] gives no writable production code in {owned}")
                self.assertTrue(any(rules.writable_test(name) for name in owned),
                                f"[classification] gives no writable test in {owned}")


if __name__ == "__main__":
    unittest.main()
