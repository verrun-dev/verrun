"""A proposed Go build includes every package and records package-qualified output."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import initialize, proposal_runtime
from verrun.core import load_config, selected
from verrun.intake import validate_scope
from verrun.quality import red_command


class PackageTest(unittest.TestCase):
    def proposal(self, files):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = root = Path(folder.name)
        for name, content in files.items():
            path = root / name
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_text(content)
        return proposal_runtime.run_proposal(root, list(files), list(files))

    def test_flat_and_nested_packages(self):
        for prefix in ("", "pkg/cart/"):
            module = "example.org/site/v2"
            source, test = prefix + "calc.go", prefix + "calc_test.go"
            files = {"go.mod": f"module {module}\n", source: "package calc", test: "package calc", "go.sum": ""}
            with self.subTest(prefix=prefix):
                proposal = self.proposal(files)
                self.assertIsInstance(proposal, dict, proposal)
                path = self.root / "verrun.toml"
                path.write_text(proposal["text"])
                cfg = load_config(path, include_local=False)
                self.assertTrue(all(selected(cfg, name) for name in files))
                quality = cfg["quality"]
                self.assertEqual(set(quality["cache_env"]), {"GOCACHE", "GOMODCACHE"})
                self.assertEqual(quality["red"]["source_prefix"], module)
                detail = {"paths": [], "test_files": [test], "implementation_files": [source],
                          "verification": "red", "red_suite": test}
                validate_scope(self.root, cfg, detail)
                for step in (quality["red"], *quality["checks"]):
                    self.assertEqual(step["report_format"], "go_json")
                    self.assertEqual(step["argv"][:3], ["go", "test", "-json"])
                    self.assertIn("-count=1", step["argv"])
                    self.assertEqual(step["report_stdout"], step["reports"] if step is quality["red"]
                                     else step["reports"]["tests"])
                self.assertEqual(red_command(detail, quality["red"])[0][-1], "./...")

    def test_init_accepts_only_explicit_build_paths_and_warns_for_directories(self):
        files = {"go.mod": "module demo\n", "calc.go": "package calc", "calc_test.go": "package calc"}
        proposal = self.proposal(files)
        self.assertIsInstance(proposal, dict)
        output = []
        with patch.object(initialize, "tracked", return_value=list(files)), \
                patch.object(initialize, "ignored", return_value=False) as ignored:
            self.assertTrue(initialize.offer_checks(self.root, None, output.append, accept=True))
        self.assertIn("Git does not ignore build/ here", "\n".join(output))
        ignored.assert_called_once_with(self.root, "build/x")
        self.assertEqual((self.root / ".verrun/verrun.toml").read_text(), proposal["text"])

    def test_unsupported_shapes_give_reasons(self):
        base = {"go.mod": "module demo\n", "calc.go": "", "calc_test.go": ""}
        for additions, reason in (({"go.work": ""}, "workspace"), ({"other/go.mod": ""}, "module"),
                                  ({"go.mod": "module ../escape\n"}, "path"),
                                  ({"build/log.txt": ""}, "build/")):
            with self.subTest(additions=additions):
                self.assertIn(reason, self.proposal({**base, **additions}))

    def test_starter_is_offered_and_self_recognising(self):
        starter, = (x for x in proposal_runtime.starters() if x.module == "verrun.technologies.go")
        own, files = starter.starter("example", "Before editing, read the tests.")
        self.assertIn("go.mod", own)
        self.assertIn("Before editing", files["AGENTS.md"])
        self.assertIsInstance(self.proposal(files), dict)
