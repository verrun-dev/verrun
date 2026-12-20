"""The package manager installs the locked dependencies, then Vitest owns RED and GREEN."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import check, initialize, proposal, proposal_runtime
from verrun.core import load_config
from verrun.providers import ProcessResult


class JavaScriptProposalsTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.files = {"package.json": '{"devDependencies":{"vitest":"2.1.9"}}',
                      "src/calc.ts": "", "src/calc.test.ts": "", "tests/api.spec.js": "",
                      "vitest.config.ts": "", "tsconfig.json": ""}

    def propose(self, **extra):
        files = {**self.files, **extra}
        return proposal.propose_all(self.root, list(files), files.get, files)

    def test_install_and_selected_red_with_each_package_manager(self):
        for manager, lock, install in (
                ("npm", "package-lock.json", ["npm", "ci"]),
                ("pnpm", "pnpm-lock.yaml", ["pnpm", "install", "--frozen-lockfile"])):
            with self.subTest(manager=manager):
                files = {**self.files, lock: ""}
                for name, text in files.items():
                    path = self.root / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(text)
                result, = proposal_runtime.run_proposals(self.root, list(files), files)
                self.assertIn(manager + " and Vitest", result["shape"])
                settings = self.root / "verrun.toml"
                settings.write_text(result["text"])
                config = load_config(settings, include_local=False)
                quality = config["quality"]
                self.assertEqual(quality["runtime_programs"], ["node", manager])
                prepare, = quality["prepare"]
                self.assertEqual(prepare["argv"], install)
                self.assertEqual(prepare["inputs"], ["package.json", lock])
                self.assertIn("node_modules/", prepare["outputs"])
                self.assertNotIn("reports/", prepare["outputs"])
                if manager == "npm":
                    self.assertEqual(quality["cache_env"]["NPM_CONFIG_CACHE"], "npm")
                if manager == "pnpm":
                    self.assertEqual(quality["cache_env"]["PNPM_STORE_DIR"], "pnpm")
                    self.assertEqual(quality["cache_env"]["COREPACK_HOME"], "corepack")
                    self.assertIn(".pnpm-store/", prepare["outputs"])
                    self.assertIn(".pnpm-store/", quality["build_paths"])
                red = quality["red"]
                self.assertEqual(red["selector_kind"], "file_path")
                self.assertEqual(red["report_identity"], "classname_path")
                green, = quality["checks"]
                for check in (red, green):
                    self.assertEqual(check["argv"][:3], ["node", "node_modules/vitest/vitest.mjs", "run"])
                    self.assertIn("--reporter=junit", check["argv"])
                self.assertIn("{test_file}", red["argv"])
                self.assertNotIn("{test_file}", green["argv"])
                self.assertIn(lock, config["workspace"]["files"])
                self.assertIn("vitest.config.ts", config["workspace"]["files"])
                rules = config["file_rules"]
                self.assertTrue(rules.writable_production("src/calc.ts"))
                self.assertTrue(rules.writable_test("src/calc.test.ts"))
                self.assertTrue(rules.writable_test("tests/api.spec.js"))
                self.assertFalse(rules.writable_production("vitest.config.ts"))

    def test_root_tool_configs_do_not_block_vitest_proposals(self):
        suffixes = ("js", "cjs", "mjs", "ts", "cts", "mts")
        for manager, lock, shape in (("npm", "package-lock.json", "npm"),
                                     ("pnpm", "pnpm-lock.yaml", "pnpm"),
                                     ("yarn", "yarn.lock", "Yarn Classic")):
            files = {lock: "", "vite.config.mts": ""}
            settings = self.root / "verrun.toml"
            for stem in ("eslint.config", "playwright.config"):
                for suffix in suffixes:
                    tool_config = f"{stem}.{suffix}"
                    with self.subTest(manager=manager, tool_config=tool_config):
                        result = self.propose(**files, **{tool_config: ""})
                        self.assertIsInstance(
                            result, list, f"[F001 regression] {tool_config} blocked {manager}: {result}")
                        self.assertEqual(len(result), 1)
                        self.assertTrue(result[0]["shape"].endswith(f"using {shape} and Vitest"))
                        settings.write_text(result[0]["text"])
                        config = load_config(settings, include_local=False)
                        workspace = config["workspace"]["files"]
                        self.assertIn(lock, workspace)
                        self.assertNotIn(tool_config, workspace)
                        rules = config["file_rules"]
                        self.assertEqual(rules.production_directories, (("src",),))
                        self.assertTrue(rules.writable_production("src/calc.ts"))
                        self.assertTrue(rules.writable_test("src/calc.test.ts"))
                        for runner_config in ("vitest.config.ts", "vite.config.mts"):
                            self.assertIn(runner_config, workspace)
                        for path in (tool_config, "vitest.config.ts", "vite.config.mts"):
                            self.assertFalse(rules.writable_production(path), path)
                            self.assertFalse(rules.writable_test(path), path)

            for unknown in ("app.ts", "custom-eslint.config.js", "eslint.config.jsx",
                            "playwright.config.tsx"):
                with self.subTest(manager=manager, unknown=unknown):
                    reason = self.propose(**files, **{"eslint.config.js": "", unknown: ""})
                    self.assertIsInstance(reason, str)
                    self.assertIn("no separate source folder", reason)

            with self.subTest(manager=manager, nested=True):
                nested_configs = {"lint/eslint.config.js": "", "browser/playwright.config.ts": ""}
                result = self.propose(**files, **nested_configs)
                self.assertIsInstance(result, list)
                self.assertEqual(len(result), 1)
                settings.write_text(result[0]["text"])
                rules = load_config(settings, include_local=False)["file_rules"]
                for path in nested_configs:
                    self.assertTrue(rules.writable_production(path), path)

    def test_multiple_locks_require_choice_unless_the_project_declares_a_manager(self):
        locks = {"package-lock.json": "", "pnpm-lock.yaml": "", "yarn.lock": ""}
        items = self.propose(**locks)
        self.assertEqual([item["shape"].split(" using ")[1] for item in items],
                         ["Yarn Classic and Vitest", "npm and Vitest", "pnpm and Vitest"])
        for manager in ("npm", "pnpm", "yarn"):
            self.files["package.json"] = json.dumps({"packageManager": manager + "@9.0.0",
                                                     "dependencies": {"vitest": "2.1.9"}})
            item, = self.propose(**locks)
            self.assertIn("using " + manager, item["shape"].lower())

    def test_install_and_check_use_the_same_disposable_workspace_and_project_cache(self):
        for manager, lock, key in (("npm", "package-lock.json", "NPM_CONFIG_CACHE"),
                                   ("pnpm", "pnpm-lock.yaml", "PNPM_STORE_DIR")):
            root = self.root / manager
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            for name, text in {**self.files, lock: ""}.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text)
            self.assertTrue(initialize.offer_checks(root, None, lambda _: None, accept=True))
            cfg = load_config(root / initialize.SHARED)
            local = root / cfg["verrun"]["local_directory"]
            called = []

            def run(argv, cwd, *, env, label, **kwargs):
                called.append(label)
                self.assertEqual(Path(env[key]), local / "cache" / manager)
                self.assertNotEqual(cwd.resolve(), root.resolve())
                if label.endswith("-INSTALL"):
                    self.assertTrue((cwd / lock).is_file())
                    entry = cwd / "node_modules/vitest/vitest.mjs"
                    entry.parent.mkdir(parents=True)
                    entry.write_text("// runner")
                    if manager == "pnpm":
                        (cwd / ".pnpm-store").mkdir()
                else:
                    self.assertTrue((cwd / argv[1]).is_file())
                    (cwd / "reports").mkdir()
                    (cwd / "reports/junit.xml").write_text(
                        '<testsuite name="src/calc.test.ts" tests="1" failures="0" errors="0">'
                        '<testcase classname="src/calc.test.ts" name="add"/></testsuite>')
                return ProcessResult(argv, 0, 0.01, "", "")

            with patch("verrun.quality.run_process", side_effect=run):
                result = check.run(root, cfg, local, local / "cache")
            self.assertTrue(result["passed"], result["stopped"])
            self.assertEqual(called, [manager.upper() + "-INSTALL", "VITEST"])
            self.assertFalse((root / "node_modules").exists())

    def test_missing_vitest_lock_explains_recovery_without_choosing_a_manager(self):
        reason = self.propose()
        self.assertIsInstance(reason, str)
        for text in ("Vitest", "yarn.lock", "pnpm-lock.yaml", "package-lock.json", "verrun init"):
            self.assertIn(text, reason)
        for manager, lock in (("npm", "package-lock.json"), ("pnpm", "pnpm-lock.yaml"), ("yarn", "yarn.lock")):
            manifest = {"packageManager": manager + "@1.0.0", "devDependencies": {"vitest": "2"}}
            reason = self.propose(**{"package.json": json.dumps(manifest)})
            self.assertIn(lock, reason)
            self.assertIn("verrun init", reason)
        self.assertNotIn("Vitest", self.propose(**{"package.json": "{}"}))

    def test_no_guessing_or_installing_tools_outside_the_lock(self):
        self.assertIsInstance(self.propose(), str)
        for lock in ("package-lock.json", "pnpm-lock.yaml"):
            for manifest in ("{}", '{"scripts":{"test":"npx vitest"}}', "[]", '{"dependencies":'):
                self.assertIsInstance(self.propose(**{lock: "", "package.json": manifest}), str)
            for conflict in ("node_modules/lib/a.js", "reports/junit.xml", "apps/ui/package.json"):
                self.assertIsInstance(self.propose(**{lock: "", conflict: ""}), str)
        self.assertIsInstance(self.propose(**{"pnpm-lock.yaml": "", ".pnpm-store/v3/files/abc": ""}), str)


if __name__ == "__main__":
    unittest.main()
