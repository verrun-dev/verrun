"""The package manager installs the locked dependencies, then Vitest owns RED and GREEN."""
import builtins
from contextlib import redirect_stderr, redirect_stdout
import io
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from textwrap import dedent
import tomllib
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import check, initialize, proposal, proposal_runtime
from verrun import main as app
from verrun import review_checks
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

    def put_project_file(self, root, name, content):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    def staged_vitest_repo(self, *, folder="project", lock="package-lock.json", files=None):
        root = (self.root / folder).resolve()
        root.mkdir()
        initialize.git(root, "init", "-q")
        for name, content in {**self.files, lock: "", **(files or {})}.items():
            self.put_project_file(root, name, content)
        initialize.git(root, "add", "-A")
        return root

    def discover_vitest(self, root, variant="npm"):
        matches = proposal_runtime.run_proposals(root, initialize.candidates(root), initialize.tracked(root))
        self.assertIsInstance(matches, list, matches)
        self.assertEqual(len(matches), 1)
        self.assertTrue(matches[0]["shape"].endswith(f"using {variant} and Vitest"))
        return tomllib.loads(matches[0]["text"])

    OPENAPI_YAML = "# synthetic OpenAPI fixture marker\nopenapi: 3.1.0\n"
    OPENAPI_TEST = dedent('''\
        import { readFileSync } from 'node:fs';
        import { resolve } from 'node:path';
        import { expect, test } from 'vitest';
        test('reads the API specification', () => {
            expect(readFileSync(resolve(process.cwd(), 'openapi.yaml'), 'utf8')).toContain('openapi:');
        });
        ''')

    def openapi_proposal_without_content_reads(self, root):
        payload = {"operation": "proposals", "root": str(root), "names": initialize.candidates(root),
                   "tracked": initialize.tracked(root)}
        output = StringIO()
        with patch("sys.stdin", StringIO(json.dumps(payload))), redirect_stdout(output), \
                patch("io.open", wraps=io.open) as io_open, \
                patch("builtins.open", wraps=builtins.open) as builtin_open, \
                patch("os.open", wraps=os.open) as os_open:
            proposal_runtime.worker()
        for opened in (io_open, builtin_open, os_open):
            for call in opened.call_args_list:
                name = call.args[0] if call.args else call.kwargs.get("file", call.kwargs.get("path"))
                if isinstance(name, (str, bytes, os.PathLike)):
                    self.assertNotEqual(Path(os.fsdecode(name)).name, "openapi.yaml",
                                        "proposal discovery opened the YAML for content")
        matches = json.loads(output.getvalue())
        self.assertIsInstance(matches, list, matches)
        self.assertEqual(len(matches), 1)
        return matches[0]

    def test_large_indexed_openapi_changes_only_vitest_workspace_files_for_each_manager(self):
        fixture = self.OPENAPI_YAML.ljust(142_856) + "\n"
        for variant, lock, manager in (
                ("npm", "package-lock.json", "npm@10.0.0"),
                ("pnpm", "pnpm-lock.yaml", "pnpm@9.0.0"),
                ("Yarn Classic", "yarn.lock", "yarn@1.22.22"),
                ("Yarn Berry", "yarn.lock", "yarn@4.5.0")):
            with self.subTest(variant=variant):
                manifest = json.loads(self.files["package.json"])
                manifest["packageManager"] = manager
                root = self.staged_vitest_repo(folder=variant, lock=lock, files={
                    "package.json": json.dumps(manifest), "src/api.test.tsx": self.OPENAPI_TEST,
                })
                baseline = self.openapi_proposal_without_content_reads(root)
                self.assertTrue(baseline["shape"].endswith(f"using {variant} and Vitest"))
                self.put_project_file(root, "openapi.yaml", fixture)
                initialize.git(root, "add", "--", "openapi.yaml")
                self.assertEqual((root / "openapi.yaml").stat().st_size, 142_857)
                proposed = self.openapi_proposal_without_content_reads(root)
                before = tomllib.loads(baseline["text"])
                after = tomllib.loads(proposed["text"])
                workspace = after["workspace"]["files"]
                self.assertCountEqual(workspace, [*before["workspace"]["files"], "openapi.yaml"],
                                      "[F005 regression] Vitest needs the exact indexed root input once")
                after["workspace"]["files"] = [name for name in workspace if name != "openapi.yaml"]
                self.assertEqual(after, before)
                self.assertEqual(proposed["commands"], baseline["commands"])
                self.assertEqual(proposed["shape"], baseline["shape"])
                evidence = proposed["evidence"]
                self.assertTrue(any("openapi.yaml" in line and "read-only" in line.lower()
                                    and "vitest" in line.lower() for line in evidence), evidence)
                self.assertNotIn(self.OPENAPI_YAML.splitlines()[0], "\n".join(evidence))
                settings = root / "verrun.toml"
                settings.write_text(proposed["text"], encoding="utf-8")
                rules = load_config(settings, include_local=False)["file_rules"]
                self.assertFalse(rules.writable_production("openapi.yaml"))
                self.assertFalse(rules.writable_test("openapi.yaml"))

    def test_vitest_resolves_openapi_from_test_directory_only_at_root(self):
        name = "src/services/chatService.test.ts"
        root = self.staged_vitest_repo(files={"openapi.yaml": self.OPENAPI_YAML, name: ""})
        for function, path, expected in (
                ("resolve", "../../openapi.yaml", True),
                ("path.resolve", "../../openapi.yaml", True),
                ("join", "../../openapi.yaml", True),
                ("path.join", "../../openapi.yaml", True),
                ("resolve", "../openapi.yaml", False),
                ("resolve", "openapi.yaml", False),
                ("resolve", "../../../openapi.yaml", False),
                ("resolve", "/openapi.yaml", False),
                ("resolve", r"..\..\openapi.yaml", False),
                ("resolve", "../../other.yaml", False),
                ("resolveOther", "../../openapi.yaml", False)):
            with self.subTest(function=function, path=path):
                self.put_project_file(root, name, f"readFileSync({function}(__dirname, '{path}'), 'utf8')")
                proposed = self.openapi_proposal_without_content_reads(root)
                files = tomllib.loads(proposed["text"])["workspace"]["files"]
                self.assertEqual("openapi.yaml" in files, expected)

    def test_vitest_omits_ineligible_openapi_inputs(self):
        for case in ("absent", "deleted", "untracked", "indexed symlink", "working-tree symlink",
                     "nonregular", "unreadable", "nested only"):
            with self.subTest(case=case):
                root = self.staged_vitest_repo(folder=case, files={"src/api.test.tsx": self.OPENAPI_TEST})
                api = root / "openapi.yaml"
                if case == "nested only":
                    self.put_project_file(root, "docs/openapi.yaml", self.OPENAPI_YAML)
                    initialize.git(root, "add", "--", "docs/openapi.yaml")
                elif case == "indexed symlink":
                    api.symlink_to("tsconfig.json")
                    initialize.git(root, "-c", "core.symlinks=true", "add", "--", "openapi.yaml")
                elif case != "absent":
                    self.put_project_file(root, "openapi.yaml", self.OPENAPI_YAML)
                    if case != "untracked":
                        initialize.git(root, "add", "--", "openapi.yaml")
                    if case in ("deleted", "working-tree symlink", "nonregular"):
                        api.unlink()
                    if case == "working-tree symlink":
                        api.symlink_to("tsconfig.json")
                    if case == "nonregular":
                        api.mkdir()

                real_stat = Path.stat

                def stat_path(path, *args, **kwargs):
                    if case == "unreadable" and path == api:
                        raise PermissionError("synthetic OpenAPI permission failure")
                    return real_stat(path, *args, **kwargs)

                with patch.object(Path, "stat", autospec=True, side_effect=stat_path):
                    proposed = self.openapi_proposal_without_content_reads(root)
                workspace = tomllib.loads(proposed["text"])["workspace"]["files"]
                self.assertFalse(any(Path(name).name == api.name for name in workspace), workspace)
                self.assertNotIn(api.name, "\n".join(proposed["evidence"]))

    def test_tsconfig_and_non_test_references_do_not_select_openapi(self):
        root = self.staged_vitest_repo(files={
            "openapi.yaml": self.OPENAPI_YAML,
            "tsconfig.json": '{"references": [{"path": "./openapi.yaml"}]}',
        })
        for source in ("", 'export const specPath = "openapi.yaml";\n'):
            with self.subTest(source=source):
                self.put_project_file(root, "src/calc.ts", source)
                proposed = self.openapi_proposal_without_content_reads(root)
                self.assertNotIn("openapi.yaml", tomllib.loads(proposed["text"])["workspace"]["files"])
                self.assertNotIn("openapi.yaml", "\n".join(proposed["evidence"]))

    def test_tracked_tsconfig_references_change_only_workspace_files_for_each_manager(self):
        targets = {"tsconfig.app.json": "{}", "tsconfig.node.json": "{}"}
        for variant, lock, manager in (
                ("npm", "package-lock.json", "npm@10.0.0"),
                ("pnpm", "pnpm-lock.yaml", "pnpm@9.0.0"),
                ("Yarn Classic", "yarn.lock", "yarn@1.22.22"),
                ("Yarn Berry", "yarn.lock", "yarn@4.5.0")):
            with self.subTest(variant=variant):
                manifest = json.loads(self.files["package.json"])
                manifest["packageManager"] = manager
                root = self.staged_vitest_repo(folder=variant, lock=lock, files={
                    **targets, "package.json": json.dumps(manifest), "tsconfig.json": "{}",
                })
                before = self.discover_vitest(root, variant)
                self.put_project_file(root, "tsconfig.json", json.dumps({"references": [
                    {"path": "./tsconfig.app.json"}, {"path": "tsconfig.node.json"},
                ]}))
                initialize.git(root, "add", "--", "tsconfig.json")
                after = self.discover_vitest(root, variant)
                workspace = after["workspace"]["files"]
                self.assertCountEqual(
                    workspace, [*before["workspace"]["files"], *targets],
                    "[F002 regression] discovery adds both canonical tracked configs exactly once")
                after["workspace"]["files"] = [name for name in workspace if name not in targets]
                self.assertEqual(after, before)

    def test_vitest_follows_jsonc_references_and_extends_through_cycles(self):
        root = self.staged_vitest_repo(files={
            "tsconfig.json": """{
                // A solution config
                "references": [
                    {"path": "./tsconfig.app.json"},
                    {"path": "tsconfig.app.json"},
                ],
                "extends": ["./tsconfig.node.json", "tsconfig.base.json",],
            }""",
            "tsconfig.app.json": """{
                /* Inherit compiler settings */
                "extends": "./tsconfig.base.json",
                "compilerOptions": {"paths": {"lib/*": ["./src/*",],},},
            }""",
            "tsconfig.node.json": '{"references": [{"path": "./tsconfig.app.json"}]}',
            "tsconfig.base.json": '{"references": [{"path": "./tsconfig.json"},'
                                  ' {"path": "tsconfig.leaf.json"}]}',
            "tsconfig.leaf.json": "{}",
            "tsconfig.spare.json": "{}",
        })
        workspace = self.discover_vitest(root)["workspace"]["files"]
        self.assertCountEqual(
            [name for name in workspace if name.startswith("tsconfig")],
            ["tsconfig.json", "tsconfig.app.json", "tsconfig.node.json", "tsconfig.base.json", "tsconfig.leaf.json"],
            "[F002 regression] JSONC relationships reach each linked config once through the cycle")
        self.assertEqual(self.discover_vitest(root)["workspace"]["files"], workspace)

    def test_vitest_worker_skips_ineligible_targets_before_open_and_isolates_bad_configs(self):
        limit = initialize.LIMITS["document"]
        deep = '{"nested":' + '[' * 5000 + '0' + ']' * 5000 + '}'
        self.assertLess(len(deep.encode()), limit)
        unreadable = "tsconfig.unreadable.json"
        root = self.staged_vitest_repo(files={
            "tsconfig.absolute.json": "{}",
            "tsconfig.traversal.json": "{}",
            "tsconfig.backslash.json": "{}",
            "tsconfig.unrelated.json": "{}",
            "tsconfig.lookalike.json": "{}",
            "tsconfig.secret.json": "{}",
            "nested/tsconfig.inner.json": "{}",
            "@example/tsconfig.package.json": "{}",
            "openapi.yaml": "{}",
            "tsconfig.malformed.json": '{"extends": "./tsconfig.lookalike.json"',
            unreadable: "{}",
            "tsconfig.oversized.json": "{}" + " " * limit,
            "tsconfig.deep.json": deep,
            "tsconfig.encoding.json": "{}",
            "tsconfig.sibling.json": "{}",
        })
        self.put_project_file(root, "tsconfig.untracked.json", "{}")
        (root / "tsconfig.symlink.json").symlink_to("tsconfig.unrelated.json")
        (root / "tsconfig.encoding.json").write_bytes(b'{"note":"\xff"}')
        paths = [
            "tsconfig.untracked.json", "tsconfig.missing.json", "./tsconfig.symlink.json",
            "nested/tsconfig.inner.json", str(root / "tsconfig.absolute.json"),
            f"../{root.name}/tsconfig.traversal.json", r".\tsconfig.backslash.json",
            "tsconfig.secret.json", "openapi.yaml", "tsconfig.malformed.json", unreadable,
            "tsconfig.oversized.json", "tsconfig.deep.json", "tsconfig.encoding.json", "tsconfig.sibling.json",
        ]
        self.put_project_file(root, "tsconfig.json", json.dumps({
            "references": [None, "tsconfig.unrelated.json", {"path": 7}, {}, *({"path": p} for p in paths)],
            "extends": [None, {"path": "tsconfig.unrelated.json"}, "@example/tsconfig.package.json"],
            "other": {"extends": "tsconfig.lookalike.json", "references": [{"path": "tsconfig.lookalike.json"}]},
        }))
        initialize.git(root, "add", "--", "tsconfig.json", "tsconfig.symlink.json")
        inventory = initialize.tracked(root)
        self.assertIn("tsconfig.untracked.json", inventory)
        self.assertIn("tsconfig.symlink.json", inventory)
        payload = {"operation": "proposals", "root": str(root), "names": initialize.candidates(root),
                   "tracked": inventory}
        opened = []
        real_open = Path.open

        def observe_open(path, *args, **kwargs):
            opened.append(path.name)
            if path == root / unreadable:
                raise PermissionError("synthetic config read failure")
            return real_open(path, *args, **kwargs)

        output = StringIO()
        with patch("sys.stdin", StringIO(json.dumps(payload))), redirect_stdout(output), \
                patch.object(Path, "open", autospec=True, side_effect=observe_open):
            proposal_runtime.worker()
        matches = json.loads(output.getvalue())
        self.assertIsInstance(matches, list, matches)
        self.assertEqual(len(matches), 1)
        workspace = tomllib.loads(matches[0]["text"])["workspace"]["files"]
        for name in ("tsconfig.untracked.json", "tsconfig.missing.json", "tsconfig.symlink.json",
                     "tsconfig.inner.json", "tsconfig.absolute.json", "tsconfig.traversal.json",
                     "tsconfig.backslash.json", r".\tsconfig.backslash.json", "tsconfig.secret.json",
                     "tsconfig.package.json", "tsconfig.unrelated.json", "tsconfig.lookalike.json", "openapi.yaml"):
            self.assertNotIn(name, opened, f"ineligible target was opened: {name}")
        for name in [*paths[:-1], "tsconfig.symlink.json", "tsconfig.inner.json", "tsconfig.absolute.json",
                     "tsconfig.traversal.json", "tsconfig.backslash.json", "tsconfig.package.json",
                     "tsconfig.unrelated.json", "tsconfig.lookalike.json"]:
            self.assertNotIn(name, workspace)
        self.assertIn("tsconfig.sibling.json", workspace,
                      "[F002 regression] unreadable, oversized and malformed configs do not hide a valid sibling")

    def test_untracked_base_tsconfig_keeps_legacy_workspace_entry_without_following_links(self):
        root = self.staged_vitest_repo(files={"tsconfig.app.json": "{}"})
        initialize.git(root, "rm", "--cached", "--", "tsconfig.json")
        self.put_project_file(root, "tsconfig.json", '{"references": [{"path": "./tsconfig.app.json"}]}')
        self.assertIn("tsconfig.json", initialize.candidates(root))
        workspace = self.discover_vitest(root)["workspace"]["files"]
        self.assertIn("tsconfig.json", workspace)
        self.assertNotIn("tsconfig.app.json", workspace)

    def test_init_offer_shows_tracked_tsconfig_references_before_approval(self):
        root = self.staged_vitest_repo(files={
            "tsconfig.json": '{"references": [{"path": "./tsconfig.app.json"}, {"path": "tsconfig.node.json"}]}',
            "tsconfig.app.json": "{}", "tsconfig.node.json": "{}",
        })
        output = []
        self.assertFalse(initialize.offer_checks(root, None, output.append))
        self.assertFalse((root / initialize.SHARED).exists())
        proposed = [dedent(block) for block in output if "\n    [workspace]\n" in block]
        self.assertEqual(len(proposed), 1)
        workspace = tomllib.loads(proposed[0])["workspace"]["files"]
        self.assertCountEqual([name for name in workspace if name.startswith("tsconfig")],
                              ["tsconfig.json", "tsconfig.app.json", "tsconfig.node.json"],
                              "[F002 regression] the init offer shows both tracked TS configs before approval")

    def test_review_checks_previews_tsconfig_workspace_additions_without_writing(self):
        targets = {"tsconfig.app.json": "{}", "tsconfig.node.json": "{}"}
        root = self.staged_vitest_repo(files={**targets, "tsconfig.json": "{}"})
        self.assertTrue(initialize.offer_checks(root, None, lambda _: None, accept=True))
        settings = root / initialize.SHARED
        before = settings.read_bytes()
        workspace = tomllib.loads(before.decode())["workspace"]["files"]
        self.put_project_file(root, "tsconfig.json", json.dumps({"references": [
            {"path": "./tsconfig.app.json"}, {"path": "tsconfig.node.json"},
        ]}))
        initialize.git(root, "add", "--", "tsconfig.json")
        output, errors = StringIO(), StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            code = app.main(["init", "--review-checks", "--json"], root)
        self.assertEqual(code, 0, errors.getvalue())
        self.assertEqual(settings.read_bytes(), before)
        changes = json.loads(output.getvalue())["differences"]
        self.assertEqual([(item["table"], item["key"]) for item in changes], [("workspace", "files")],
                         "[F002 regression] review reports the newly selected workspace files")
        self.assertEqual(changes[0]["accepted"], workspace)
        self.assertCountEqual(changes[0]["today"], [*workspace, *targets])

    def test_init_offers_openapi_evidence_without_writing_on_decline_or_no_answer(self):
        root = self.staged_vitest_repo(files={"src/api.test.tsx": self.OPENAPI_TEST,
                                             "openapi.yaml": self.OPENAPI_YAML})
        settings = root / initialize.SHARED
        for answer in (None, "n"):
            with self.subTest(answer=answer):
                output = []
                at_prompt = []

                def decline(_):
                    self.assertFalse(settings.exists())
                    at_prompt.extend(output)
                    return answer

                ask = None if answer is None else decline
                self.assertFalse(initialize.offer_checks(root, ask, output.append))
                self.assertFalse(settings.exists())
                if ask is not None:
                    self.assertTrue(at_prompt)
                preview = output if ask is None else at_prompt
                proposed = [dedent(block) for block in preview if "\n    [workspace]\n" in block]
                self.assertEqual(len(proposed), 1)
                workspace = tomllib.loads(proposed[0])["workspace"]["files"]
                self.assertIn("openapi.yaml", workspace,
                              "[F005 regression] the initial offer shows the OpenAPI workspace input")
                self.assertTrue(any("because:" in block and "openapi.yaml" in block
                                    and "read-only" in block.lower() and "vitest" in block.lower()
                                    for block in preview), preview)

    def test_accepted_openapi_input_is_copied_byte_for_byte_for_vitest(self):
        root = self.staged_vitest_repo(files={"src/api.test.tsx": self.OPENAPI_TEST,
                                             "openapi.yaml": self.OPENAPI_YAML})
        self.assertTrue(initialize.offer_checks(root, lambda _: "y", lambda _: None))
        cfg = load_config(root / initialize.SHARED)
        local = root / cfg["verrun"]["local_directory"]
        copies = []
        called = []

        def run(argv, cwd, *, label, **kwargs):
            called.append(label)
            self.assertNotEqual(cwd.resolve(), root.resolve())
            if label == "NPM-INSTALL":
                entry = cwd / "node_modules/vitest/vitest.mjs"
                entry.parent.mkdir(parents=True)
                entry.write_text("// runner")
            elif label == "VITEST":
                api = cwd / "openapi.yaml"
                if api.is_file():
                    copies.append(api.read_bytes())
                (cwd / "reports").mkdir()
                (cwd / "reports/junit.xml").write_text(
                    '<testsuite name="src/api.test.tsx" tests="1" failures="0" errors="0">'
                    '<testcase classname="src/api.test.tsx" name="reads the API specification"/></testsuite>')
            return ProcessResult(argv, 0, 0.01, "", "")

        with patch("verrun.quality.run_process", side_effect=run):
            result = check.run(root, cfg, local, local / "cache")
        self.assertTrue(result["passed"], result["stopped"])
        self.assertEqual(called, ["NPM-INSTALL", "VITEST"])
        self.assertEqual(copies, [self.OPENAPI_YAML.encode()],
                         "[F005 regression] accepted Vitest workspace contains the original YAML bytes")
        self.assertEqual(cfg["workspace"]["files"].count("openapi.yaml"), 1)

    def test_review_checks_previews_and_applies_only_the_openapi_workspace_assignment(self):
        root = self.staged_vitest_repo(files={"src/api.test.tsx": self.OPENAPI_TEST})
        self.assertTrue(initialize.offer_checks(root, None, lambda _: None, accept=True))
        settings = root / initialize.SHARED
        before = settings.read_bytes()
        workspace = tomllib.loads(before.decode())["workspace"]["files"]
        self.assertNotIn("openapi.yaml", workspace)
        self.put_project_file(root, "openapi.yaml", self.OPENAPI_YAML)
        initialize.git(root, "add", "--", "openapi.yaml")

        def json_review():
            output, errors = StringIO(), StringIO()
            with redirect_stdout(output), redirect_stderr(errors):
                code = app.main(["init", "--review-checks", "--json"], root)
            self.assertEqual(code, 0, errors.getvalue())
            return json.loads(output.getvalue())["differences"]

        changes = json_review()
        self.assertEqual(settings.read_bytes(), before)
        self.assertEqual([(item["table"], item["key"]) for item in changes], [("workspace", "files")],
                         "[F005 regression] review previews the OpenAPI workspace addition")
        change, = changes
        self.assertEqual(change["accepted"], workspace)
        self.assertCountEqual(change["today"], [*workspace, "openapi.yaml"])
        self.assertTrue(change["writable"])

        for answer in ("n", "y"):
            output = []
            prompts = []

            def confirm(prompt):
                prompts.append(prompt)
                self.assertIn('"openapi.yaml"', "\n".join(output))
                self.assertEqual(settings.read_bytes(), before)
                return answer

            code = review_checks.run(root, initialize.ENGINE, ask=confirm, out=output.append)
            self.assertEqual(code, 0, output)
            self.assertEqual(len(prompts), 1)
            if answer == "n":
                self.assertEqual(settings.read_bytes(), before)

        after = settings.read_bytes()
        self.assertEqual(tomllib.loads(after.decode())["workspace"]["files"], change["today"])
        before_lines = before.splitlines(keepends=True)
        after_lines = after.splitlines(keepends=True)
        assignment = before_lines.index(b"[workspace]\n") + 1
        self.assertTrue(before_lines[assignment].startswith(b"files = "))
        self.assertTrue(after_lines[assignment].startswith(b"files = "))
        after_lines[assignment] = before_lines[assignment]
        self.assertEqual(after_lines, before_lines)
        self.assertEqual(json_review(), [])
        self.assertEqual(settings.read_bytes(), after)

    def test_accepted_tsconfig_references_are_copied_for_vitest_and_remain_unwritable(self):
        targets = {"tsconfig.app.json": '{"include":["src"]}\n',
                   "tsconfig.node.json": '{"include":["vitest.config.ts"]}\n'}
        root = self.staged_vitest_repo(files={**targets,
            "tsconfig.json": '{"references": [{"path": "./tsconfig.app.json"}, {"path": "tsconfig.node.json"}]}',
        })
        self.assertTrue(initialize.offer_checks(root, None, lambda _: None, accept=True))
        cfg = load_config(root / initialize.SHARED)
        rules = cfg["file_rules"]
        for name in targets:
            self.assertFalse(rules.writable_production(name), name)
            self.assertFalse(rules.writable_test(name), name)
        self.assertNotIn("", cfg["workspace"]["prefixes"])
        local = root / cfg["verrun"]["local_directory"]
        copies = {}
        called = []

        def run(argv, cwd, *, label, **kwargs):
            called.append(label)
            self.assertNotEqual(cwd.resolve(), root.resolve())
            if label.endswith("-INSTALL"):
                entry = cwd / "node_modules/vitest/vitest.mjs"
                entry.parent.mkdir(parents=True)
                entry.write_text("// runner")
            else:
                for name in targets:
                    path = cwd / name
                    if path.is_file():
                        copies[name] = path.read_bytes()
                (cwd / "reports").mkdir()
                (cwd / "reports/junit.xml").write_text(
                    '<testsuite name="src/calc.test.ts" tests="1" failures="0" errors="0">'
                    '<testcase classname="src/calc.test.ts" name="add"/></testsuite>')
            return ProcessResult(argv, 0, 0.01, "", "")

        with patch("verrun.quality.run_process", side_effect=run):
            result = check.run(root, cfg, local, local / "cache")
        self.assertTrue(result["passed"], result["stopped"])
        self.assertEqual(called, ["NPM-INSTALL", "VITEST"])
        self.assertEqual(copies, {name: content.encode() for name, content in targets.items()},
                         "[F002 regression] Vitest sees both accepted TS configs in the disposable copy")


if __name__ == "__main__":
    unittest.main()
