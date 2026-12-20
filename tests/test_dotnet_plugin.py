"""Proposal and native TRX ownership, without starting the SDK."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import plugin_contract, proposal
from verrun.core import load_config
from verrun.intake import validate_scope
from verrun.providers import ProcessResult
from verrun.quality import Quality


PROJECT = '<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup><TargetFramework>net9.0</TargetFramework></PropertyGroup></Project>'
TEST_PROJECT = PROJECT.replace('</PropertyGroup>', '<IsTestProject>true</IsTestProject></PropertyGroup>')
BASE = {"Shop.sln": "", "src/Shop/Shop.csproj": PROJECT, "src/Shop/Cart.cs": "",
        "tests/Shop.Tests/Shop.Tests.csproj": TEST_PROJECT, "tests/Shop.Tests/CartTests.cs": ""}


class DotnetTest(unittest.TestCase):
    def propose(self, additions=None):
        files = {**BASE, **(additions or {})}
        return proposal.propose(self.root, list(files), files.get, list(files))

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def test_native_result_belongs_to_selected_class_and_matches_green(self):
        data = plugin_contract.proposal(self.propose())
        self.assertIsInstance(data, dict, data)
        path = self.root / "verrun.toml"
        path.write_text(data["text"])
        cfg = load_config(path, include_local=False)
        q = cfg["quality"]
        self.assertEqual(set(q["cache_env"]), {"NUGET_PACKAGES", "DOTNET_CLI_HOME"})
        task = {"red_suite": "Shop.Tests.CartTests", "red_marker": "[F001]",
                "test_files": ["tests/Shop.Tests/CartTests.cs"], "implementation_files": ["src/Shop/Cart.cs"],
                "paths": [], "verification": "red"}
        validate_scope(self.root, cfg, task)
        quality = Quality(cfg)

        def run(argv, cwd, evidence, name, *args, red=False):
            self.assertEqual(argv[:3], ["dotnet", "test", "tests/Shop.Tests/Shop.Tests.csproj"])
            self.assertIn("--logger", argv)
            self.assertIn("trx;LogFileName=" + ("red.trx" if red else "tests.trx"), argv)
            if red:
                self.assertIn("FullyQualifiedName~Shop.Tests.CartTests", argv)
            msg = "<Output><ErrorInfo><Message>[F001] expected</Message></ErrorInfo></Output>" if red else ""
            report = self.root / ("reports/red.trx" if red else "reports/tests.trx")
            report.parent.mkdir(exist_ok=True)
            report.write_text(
                '<TestRun><Results><UnitTestResult testName="Shop.Tests.CartTests.Old" outcome="Passed"/>'
                f'<UnitTestResult testName="{owner}.New" outcome="{"Failed" if red else "Passed"}">{msg}</UnitTestResult>'
                f'</Results><ResultSummary outcome="{"Failed" if red else "Completed"}">'
                f'<Counters total="2" executed="2" passed="{2-int(red)}" failed="{int(red)}"/>'
                '</ResultSummary></TestRun>')
            return ProcessResult(argv, int(red), 0, "", ""), {"gate": name, "exit_code": int(red)}

        with patch.object(quality, "process", run):
            owner = "Shop.Tests.Other"
            self.assertFalse(quality.red(task, self.root, self.root / "logs")[0]["passed"])
            owner = "Shop.Tests.CartTests"
            red = quality.red(task, self.root, self.root / "logs")[0]
            self.assertTrue(red["passed"])
            green = quality.check(q["checks"][0], self.root, self.root / "logs", None)
            self.assertTrue(green["passed"])
            self.assertIn((red["red_tests"][0], "passed"), quality.ran[green["gate"]])

    def test_refuse_ambiguous_reports_and_unowned_code(self):
        for addition, reason in (({"tests/Other.Tests/Other.csproj": TEST_PROJECT}, "one test project"),
                                 ({"tests/Shop.Tests/Shop.Tests.csproj": TEST_PROJECT.replace("TargetFramework", "TargetFrameworks")},
                                  "multiple target frameworks"),
                                 ({"reports/tests.trx": ""}, "reports/"),
                                 ({"global.json": '{"test":{"runner":"Microsoft.Testing.Platform"}}'}, "VSTest"),
                                 ({"other/Example.cs": ""}, "outside")):
            with self.subTest(reason=reason):
                self.assertIn(reason, self.propose(addition))
