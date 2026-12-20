"""Run a synthetic nextest target through the same proposal and evidence paths as a real project."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import initialize, proposal, proposal_runtime
from verrun.core import load_config, selected
from verrun.providers import ProcessResult
from verrun.quality import Quality


CONFIG = '.config/nextest.toml'
PROFILE = 'nextest-version = "0.9.143"\n[profile.default.junit]\npath = "tests.xml"\nreport-skipped = "all"\n'
FILES = {"Cargo.toml": '[package]\nname = "demo"\nversion = "0.1.0"\n', "Cargo.lock": "", CONFIG: PROFILE,
         "src/lib.rs": "pub fn answer() -> i32 { 42 }", "tests/amount.rs": "#[test] fn amount() {}"}


class RustTest(unittest.TestCase):
    def test_exact_target_names_and_assertion_text(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for name, data in FILES.items():
                path = root / name
                path.parent.mkdir(exist_ok=True)
                path.write_text(data)
            names = [name for name in FILES if initialize.readable(name)]
            self.assertFalse(initialize.readable(".config/keys.toml"))
            plan = proposal_runtime.run_proposal(root, names, FILES)
            self.assertIsInstance(plan, dict, plan)
            settings = root / "verrun.toml"
            settings.write_text(plan["text"])
            cfg = load_config(settings, include_local=False)
            self.assertTrue(all(selected(cfg, name) for name in FILES))
            self.assertEqual(set(cfg["quality"]["cache_env"]), {"CARGO_HOME"})
            self.assertEqual(cfg["quality"]["build_directories"], ["target"])
            self.assertTrue(cfg["file_rules"].writable_test("tests/amount.rs"))
            self.assertFalse(cfg["file_rules"].writable_test("src/lib.rs"))

            def run(argv, cwd, evidence, name, *args, red=False):
                self.assertEqual(argv[:3], ["cargo", "nextest", "run"])
                self.assertIn("--locked", argv)
                if red:
                    self.assertEqual(argv[argv.index("--test") + 1], "amount")
                xml = root / "target/nextest/default/tests.xml"
                xml.parent.mkdir(parents=True, exist_ok=True)
                failed = '<failure type="test failure with exit code 101">assertion failed [F001]</failure>' if red else ""
                xml.write_text(f'<testsuite name="demo::{target}" tests="2" failures="{int(red)}" errors="0">'
                               f'<testcase classname="demo::{target}" name="before"/>'
                               f'<testcase classname="demo::{target}" name="after">{failed}</testcase></testsuite>')
                code = 100 if red else 0
                return ProcessResult(argv, code, 0, "", ""), {"gate": name, "exit_code": code}

            task = {"red_suite": "tests/amount.rs", "test_files": ["tests/amount.rs"], "red_marker": "[F001]"}
            quality = Quality(cfg)
            with patch.object(quality, "process", run):
                target = "other"
                self.assertFalse(quality.red(task, root, root / "logs")[0]["passed"])
                target = "amount"
                red = quality.red(task, root, root / "logs")[0]
                self.assertTrue(red["passed"])
                green = quality.check(cfg["quality"]["checks"][0], root, root / "logs", None)
                self.assertTrue(green["passed"])
                self.assertIn((red["red_tests"][0], "passed"), quality.ran[green["gate"]])

    def test_only_exact_project_config_is_read_and_links_are_refused(self):
        for hidden in (".config/keys.toml", ".config/nested/nextest.toml", ".other/nextest.toml"):
            self.assertFalse(initialize.readable(hidden))
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            cfg = root / CONFIG
            cfg.parent.mkdir()
            target = root / "private.toml"
            target.write_text(PROFILE)
            cfg.symlink_to(target)
            self.assertTrue(initialize.readable(CONFIG))
            self.assertIsNone(initialize.text_of(root, CONFIG, 8192))

    def test_unsupported_shapes_explain_the_required_change(self):
        inline = {"Cargo.toml": FILES["Cargo.toml"], "src/main.rs": "#[cfg(test)] mod tests {}"}
        for files, reason in ((inline, "#[cfg(test)]"),
                              ({**FILES, CONFIG: PROFILE.replace('"all"', '"none"')}, "report-skipped"),
                              ({**FILES, CONFIG: PROFILE.replace('tests.xml', '../other.xml')}, "path"),
                              ({**FILES, CONFIG: PROFILE.replace('143', '123')}, "0.9.143"),
                              ({**FILES, CONFIG: PROFILE.replace('tests.xml', '/tmp/redirect.xml')}, "path"),
                              ({**FILES, CONFIG: PROFILE.replace('tests.xml', '*.xml')}, "path"),
                              ({**FILES, CONFIG: PROFILE.replace('tests.xml', '{class}.xml')}, "path"),
                              ({**FILES, CONFIG: PROFILE + "[profile.default]\noverrides = []"}, "unfiltered"),
                              ({**FILES, CONFIG: "malformed =["}, "0.9.143"),
                              ({**FILES, "Cargo.toml": "[workspace]"}, "workspace"),
                              ({**FILES, "target/demo": ""}, "target/")):
            with self.subTest(files=files):
                self.assertIn(reason, proposal.propose(Path("."), list(files), files.get, list(files)))
