"""Installed Yarn and Vitest proposals and their TypeScript starter."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import check, initialize, plugin_contract, proposal, proposal_runtime, readiness, technologies
from verrun.technologies import yarn
from verrun.core import build_output, load_config
from verrun.providers import ProcessResult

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

    return yarn.recognise(root, names, read, root.name, tracked_set)


class YarnPluginTest(unittest.TestCase):
    def test_starter_discovery_does_not_recommend_a_different_package_manager(self):
        _, files = yarn.starter("shop", "")
        self.assertNotIn("npm test", initialize.commands_in("package.json", files["package.json"]))
        self.assertEqual(initialize.commands_in("package.json", '{"scripts":{"test":"example"}}'), ["npm test"])

    def test_module_passes_technology_ast_and_signature_checks(self):
        path = Path(yarn.__file__)
        technologies.check_source(path)
        technologies.validate_function(yarn, "recognise", technologies.PARAMETERS)
        technologies.validate_function(yarn, "starter", ("project", "about"))
        self.assertEqual(yarn.__all__, ["recognise"], MARK)
        recognisers, starters = technologies.discover()
        self.assertIn(yarn.recognise, recognisers)
        self.assertIn(yarn, starters)
        self.assertTrue(yarn.STARTER.strip(), MARK)

    def test_starter_roundtrips_through_plugin_contract_recognise_and_load_config(self):
        starter, = (item for item in proposal_runtime.starters() if item.module == yarn.__name__)
        own, files = starter.starter("shop-app", "Simple storefront helper.")
        checked_own, checked_files = plugin_contract.validate("starter", [list(own), files])
        self.assertEqual(checked_own, own, MARK)
        self.assertTrue({"package.json", "tsconfig.json", "src/words.test.ts", "src/words.ts"} <= set(own))
        self.assertNotIn("yarn.lock", files, "no fictitious lock that would make the first install fail")
        self.assertEqual(json.loads(files["package.json"])["packageManager"], "yarn@1.22.22")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "shop-app"
            root.mkdir()
            for name, content in checked_files.items():
                target = root / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content, encoding="utf-8")
            names = [name for name in files if initialize.readable(name)]
            validated = proposal_runtime.run_proposal(root, names, list(files))
            self.assertEqual(validated, run_recognise(root))
            self.assertIn("Yarn Classic", validated["shape"], MARK)
            self.assertIn("--pure-lockfile", validated["text"], MARK)
            self.assertIn('build_paths = [".yarn/cache/', validated["text"], MARK)
            self.assertIn('test_patterns = ["*.test.ts"]', validated["text"], MARK)
            cfg_path = root / "verrun.toml"
            cfg_path.write_text(validated["text"], encoding="utf-8")
            cfg = load_config(cfg_path, include_local=False)
            prepare, = cfg["quality"]["prepare"]
            self.assertEqual(prepare["argv"], ["yarn", "install", "--pure-lockfile"], MARK)
            self.assertEqual(prepare["inputs"], ["package.json"])
            self.assertNotIn("YARN_GLOBAL_FOLDER", cfg["quality"]["cache_env"])
            self.assertEqual(cfg["quality"]["red"]["failure_text"], "attribute_or_body", MARK)
            self.assertEqual(cfg["quality"]["red"]["report_identity"], "classname_path", MARK)
            self.assertTrue(cfg["file_rules"].writable_test("src/words.test.ts"), MARK)
            self.assertTrue(cfg["file_rules"].writable_production("src/words.ts"), MARK)
            (root / "yarn.lock").write_text("# yarn lockfile v1\n")
            locked = proposal_runtime.run_proposal(root, names, [*files, "yarn.lock"])
            self.assertIn("--frozen-lockfile", locked["text"])
            self.assertNotIn("--pure-lockfile", locked["text"])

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
            self.assertIn("--immutable", berry["text"])
            self.assertIn('".yarn/releases/"', berry["text"], MARK)
            plugin_contract.validate("proposal", berry)

    def berry_repository(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve()
        subprocess.run(["git", "init", "-q", "-b", "main", str(root)], check=True)
        (root / "src").mkdir()
        (root / "src/lib.ts").write_text("export const x = 1;\n")
        (root / "src/lib.test.ts").write_text("import { it } from 'vitest';\n")
        (root / "package.json").write_text('{"packageManager":"yarn@4.5.0","devDependencies":{"vitest":"2.1.9"}}')
        (root / "yarn.lock").write_text("# lock\n")
        return root

    def test_berry_pnp_outputs_are_root_files_not_ignored_directory_names(self):
        root = self.berry_repository()
        shown = []
        self.assertTrue(initialize.offer_checks(root, None, shown.append, accept=True))
        cfg = load_config(root / initialize.SHARED)
        folders = cfg["quality"]["build_directories"]
        for name in (".pnp.cjs", ".pnp.loader.mjs", ".pnp.data.json"):
            self.assertNotIn(name + "/", "\n".join(shown))
            self.assertTrue(build_output(name, folders))
            self.assertFalse(build_output("src/" + name, folders))
            self.assertFalse(build_output(name + "/file", folders))
        self.assertTrue(build_output(".yarn/cache/generated.zip", folders))
        self.assertIn("YARN_CACHE_FOLDER", cfg["quality"]["cache_env"])

    def test_berry_global_cache_survives_the_change_of_home_between_install_and_vitest(self):
        root = self.berry_repository()
        self.assertTrue(initialize.offer_checks(root, None, lambda _: None, accept=True))
        cfg = load_config(root / initialize.SHARED)
        local = root / cfg["verrun"]["local_directory"]
        cache = local / "cache"
        homes = []

        def run(argv, cwd, *, label, env, **options):
            home = Path(env["HOME"])
            homes.append(home)
            # With the global cache enabled, Berry ignores YARN_CACHE_FOLDER.
            folder = Path(env.get("YARN_GLOBAL_FOLDER", home / ".yarn/berry"))
            package = folder / "cache/vitest.zip"
            if label == "YARN-INSTALL":
                package.parent.mkdir(parents=True)
                package.write_bytes(b"package")
                (cwd / ".pnp.cjs").write_text(str(package))
            else:
                self.assertEqual(label, "VITEST")
                installed = Path((cwd / ".pnp.cjs").read_text())
                self.assertTrue(installed.is_file(), "Plug’n’Play lost the installed Vitest archive")
                self.assertEqual(installed, package)
                self.assertEqual(folder, cache / "yarn-global")
                (cwd / "reports").mkdir()
                (cwd / "reports/junit.xml").write_text(
                    '<testsuite name="src/lib.test.ts" tests="1" failures="0" errors="0">'
                    '<testcase classname="src/lib.test.ts" name="import"/></testsuite>')
            return ProcessResult(argv, 0, 0.01, "", "")

        with patch("verrun.quality.run_process", side_effect=run):
            result = check.run(root, cfg, local, cache)
        self.assertTrue(result["passed"], result)
        self.assertEqual(len(set(homes)), 2)
        self.assertFalse(any(home.exists() for home in homes))

    def test_berry_with_tracked_cache_keeps_global_folder_even_without_yarnrc(self):
        root = self.berry_repository()
        (root / ".yarn/cache").mkdir(parents=True)
        (root / ".yarn/cache/pkg.zip").write_bytes(b"PK")
        self.assertTrue(initialize.offer_checks(root, None, lambda _: None, accept=True))
        quality = load_config(root / initialize.SHARED)["quality"]
        self.assertEqual(quality["cache_env"]["YARN_GLOBAL_FOLDER"], "yarn-global")
        self.assertNotIn("YARN_CACHE_FOLDER", quality["cache_env"])
        self.assertNotIn(".yarn/cache/", quality["prepare"][0]["outputs"])

    def test_berry_install_protects_tracked_inputs_and_declares_only_its_own_outputs(self):
        root = self.berry_repository()
        paths = [".yarn/releases/berry.cjs", ".yarn/patches/pkg.patch", ".yarn/plugins/pkg.cjs"]
        for name in paths:
            (root / name).parent.mkdir(parents=True)
            (root / name).write_text("input")
        self.assertTrue(initialize.offer_checks(root, None, lambda _: None, accept=True))
        cfg = load_config(root / initialize.SHARED)
        quality = cfg["quality"]
        prepare, = quality["prepare"]
        for name in paths:
            self.assertIn(name, prepare["inputs"])
            self.assertIn(str(Path(name).parent) + "/", cfg["workspace"]["prefixes"])
            self.assertFalse(build_output(name, quality["build_directories"]))
        self.assertIn(".yarn/build-state.yml", quality["build_paths"])
        for output in (".yarn/install-state.gz", ".yarn/build-state.yml", ".yarn/unplugged/", ".pnp.cjs",
                       ".pnp.data.json", ".pnp.loader.mjs", "node_modules/"):
            self.assertIn(output, prepare["outputs"])
        for forbidden in (".yarn/", ".yarn/patches/", ".yarn/plugins/", "reports/"):
            self.assertNotIn(forbidden, prepare["outputs"])

    def test_berry_first_install_may_create_parents_of_build_paths_but_not_other_files(self):
        root = self.berry_repository()
        self.assertTrue(initialize.offer_checks(root, None, lambda _: None, accept=True))
        cfg = load_config(root / initialize.SHARED)
        local = root / cfg["verrun"]["local_directory"]
        extra = None

        def run(argv, cwd, *, label, **options):
            if label == "YARN-INSTALL":
                (cwd / ".yarn").mkdir()
                (cwd / ".yarn/install-state.gz").write_bytes(b"install state")
                (cwd / ".yarn/build-state.yml").write_text("built")
                (cwd / ".pnp.cjs").write_text("// generated")
                if extra:
                    (cwd / extra).write_text("unexpected")
            else:
                self.assertEqual(label, "VITEST")
                (cwd / "reports").mkdir()
                (cwd / "reports/junit.xml").write_text(
                    '<testsuite name="src/lib.test.ts" tests="1" failures="0" errors="0">'
                    '<testcase classname="src/lib.test.ts" name="import"/></testsuite>')
            return ProcessResult(argv, 0, 0.01, "", "")

        with patch("verrun.quality.run_process", side_effect=run):
            result = check.run(root, cfg, local, local / "cache")
            self.assertTrue(result["passed"], result["stopped"])
            extra = ".yarn/unapproved.js"
            result = check.run(root, cfg, local, local / "cache")
            self.assertFalse(result["passed"])
            self.assertIn(extra, result["stopped"])

    def test_berry_zero_install_copies_and_protects_versioned_archives(self):
        root = self.berry_repository()
        archive = ".yarn/cache/vitest.zip"
        (root / archive).parent.mkdir(parents=True)
        (root / archive).write_bytes(b"PK\x03\x04\x00")
        (root / ".yarnrc.yml").write_text("enableGlobalCache: false\n")
        (root / ".gitignore").write_text(".yarn/cache/*.zip\n")
        subprocess.run(["git", "add", "-f", archive], cwd=root, check=True)
        (root / ".yarn/cache/local.zip").write_bytes(b"ignored")
        self.assertTrue(initialize.offer_checks(root, None, lambda _: None, accept=True))
        cfg = load_config(root / initialize.SHARED)
        local = root / cfg["verrun"]["local_directory"]

        def install(argv, cwd, *, label, env, **options):
            self.assertEqual(label, "YARN-INSTALL")
            self.assertNotEqual(cwd.resolve(), root)
            self.assertTrue((cwd / archive).is_file(), "versioned archive missing from the workspace")
            self.assertEqual((cwd / archive).read_bytes(), (root / archive).read_bytes())
            self.assertFalse((cwd / ".yarn/cache/local.zip").exists())
            self.assertNotIn("YARN_CACHE_FOLDER", env)
            self.assertEqual(Path(env["YARN_GLOBAL_FOLDER"]), local / "cache/yarn-global")
            (cwd / archive).write_bytes(b"replaced")
            return ProcessResult(argv, 0, 0.01, "", "")

        with patch("verrun.quality.run_process", side_effect=install):
            result = check.run(root, cfg, local, local / "cache")
        self.assertFalse(result["passed"])
        self.assertIn(archive, result["changed_source_files"])
        self.assertEqual((root / archive).read_bytes(), b"PK\x03\x04\x00")

    def test_empty_repository_can_check_the_starter_and_a_later_lock_invalidates_readiness(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            subprocess.run(["git", "init", "-q", "-b", "main", str(root)], check=True)
            answers = iter((yarn.STARTER, "", "y", "y"))
            self.assertEqual(initialize.init(root, ask=lambda _: next(answers), out=lambda _: None,
                                             run=lambda *_: self.fail("Unexpected program")), 0)
            cfg = load_config(root / initialize.SHARED)
            local = root / cfg["verrun"]["local_directory"]
            seen = []

            def command(argv, cwd, *, label, **options):
                self.assertNotEqual(cwd.resolve(), root)
                self.assertFalse((cwd / "yarn.lock").exists())
                seen.append(label)
                if label == "YARN-INSTALL":
                    self.assertEqual(argv, ["yarn", "install", "--pure-lockfile"])
                    (cwd / "node_modules").mkdir()
                else:
                    self.assertEqual(label, "VITEST")
                    self.assertTrue((cwd / "node_modules").is_dir())
                    (cwd / "reports").mkdir()
                    (cwd / "reports/junit.xml").write_text(
                        '<testsuite name="src/words.test.ts" tests="1" failures="0" errors="0">'
                        '<testcase classname="src/words.test.ts" name="counts words"/></testsuite>')
                return ProcessResult(argv, 0, 0.01, "", "")

            with patch("verrun.quality.run_process", side_effect=command):
                first = check.run(root, cfg, local, local / "cache")
                self.assertTrue(first["passed"], first)
                self.assertIsNone(first["readiness"])
                subprocess.run(["git", "add", "-A"], cwd=root, check=True)
                subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                                "-c", "commit.gpgsign=false", "commit", "-qm", "Starter"], cwd=root, check=True)
                self.assertTrue(check.run(root, cfg, local, local / "cache")["passed"])
            self.assertEqual(seen, ["YARN-INSTALL", "VITEST"] * 2)
            self.assertEqual(readiness.read(root, cfg, local)[0], "current")
            (root / "yarn.lock").write_text("# yarn lockfile v1\n")
            self.assertEqual(readiness.read(root, cfg, local)[0], "stale")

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

    def test_only_the_exact_starter_manifest_allows_a_lockless_install(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            _, files = yarn.starter(root.name, "")
            self.assertIsInstance(yarn.recognise(root, list(files), files.get, root.name, None), dict)
            files["package.json"] = files["package.json"].replace("vitest run", "vitest run --coverage")
            self.assertIsNone(yarn.recognise(root, list(files), files.get, root.name, None))
            self.assertIsInstance(proposal.propose(root, [*files, "yarn.lock"], files.get), dict)

    def test_vitest_config_at_the_root_is_part_of_the_build_and_not_source(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            files = {"package.json": '{"packageManager":"yarn@4.5.0","devDependencies":{"vitest":"2.1.9"}}',
                     "src/lib.mts": "", "src/lib.test.mts": "", "vitest.config.ts": ""}
            found = plugin_contract.validate(
                "proposal", proposal.propose(root, list(files), files.get, [*files, "yarn.lock"]))
            self.assertIn("Yarn Berry", found["shape"])
            self.assertIn('"vitest.config.ts"', found["text"])
            self.assertIn('test_patterns = ["*.test.mts"]', found["text"])


if __name__ == "__main__":
    unittest.main()
