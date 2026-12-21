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

    def test_propose_exact_msbuild_inputs_from_project_ancestors(self):
        import tomllib

        (self.root / "README.md").write_text("# Shop\n", encoding="utf-8")
        files = {
            "README.md": "# Shop\n",
            "Shop.sln": "",
            "global.json": "{}",
            "Directory.Build.props": "<Project />",
            "src/Services/Shop/Shop.csproj": PROJECT,
            "src/Services/Shop/Cart.cs": "",
            "src/Services/Billing/Billing.csproj": PROJECT,
            "src/Services/Billing/Invoice.cs": "",
            "tests/Shop.Tests/Shop.Tests.csproj": TEST_PROJECT,
            "tests/Shop.Tests/CartTests.cs": "",
            "tests/Directory.Packages.props": "<Project />",
            "src/Services/Directory.Build.targets": "<Project />",
            "src/Directory.Build.props": "<Project />",
            "src/Other/Directory.Build.targets": "<Project />",
            "src/Services/Shop/Directory.Build.props": "<Project />",
            "src/Services/Shared.props": "<Project />",
            "src/global.json": "{}",
            "src/NuGet.Config": "<configuration />",
            "NuGet.Config": "<configuration />",
        }
        names = list(files)
        tracked = [*names, "src/Directory.Packages.props"]
        expected_files = [
            "README.md", "Shop.sln", "Directory.Build.props", "global.json",
            "src/Directory.Build.props", "src/Services/Directory.Build.targets",
            "tests/Directory.Packages.props",
        ]
        expected_prefixes = ["src/Services/Billing/", "src/Services/Shop/", "tests/Shop.Tests/"]

        workspaces = []
        for inventory, all_paths in ((names, tracked), (names[::-1], tracked[::-1])):
            data = proposal.propose(self.root, inventory, files.get, all_paths)
            self.assertIsInstance(data, dict, data)
            workspaces.append(tomllib.loads(data["text"])["workspace"])

        workspace, reversed_workspace = workspaces
        self.assertEqual(workspace["prefixes"], expected_prefixes)
        self.assertCountEqual(workspace["files"], expected_files,
                              "[F004 regression] expected each eligible ancestor input exactly once")
        self.assertEqual(workspace, reversed_workspace)

    def test_explicit_false_keeps_test_named_helper_in_production(self):
        import tomllib

        helper_source = "tests/ContractTests/Contracts.cs"
        helper = PROJECT.replace(
            "</PropertyGroup>",
            "<IsTestProject> FaLsE </IsTestProject></PropertyGroup>"
            "<PropertyGroup><IsTestProject>false</IsTestProject></PropertyGroup>",
        )
        data = plugin_contract.proposal(self.propose({
            "tests/ContractTests/ContractTests.csproj": helper,
            helper_source: "",
        }))
        self.assertIsInstance(data, dict, f"[F003 regression] expected a VSTest proposal, got {data!r}")

        path = self.root / "verrun.toml"
        path.write_text(data["text"])
        cfg = load_config(path, include_local=False)
        validate_scope(self.root, cfg, {
            "red_suite": "Shop.Tests.CartTests", "red_marker": "[F003 regression]",
            "test_files": ["tests/Shop.Tests/CartTests.cs"],
            "implementation_files": [helper_source], "paths": [], "verification": "red",
        })

        quality = tomllib.loads(data["text"])["quality"]
        command = ["dotnet", "test", "tests/Shop.Tests/Shop.Tests.csproj", "--nologo",
                   "--disable-build-servers", "--results-directory", "reports"]
        red = quality["red"]
        self.assertEqual(red["argv"], [*command, "--logger", "trx;LogFileName=red.trx",
                                      "--filter", "FullyQualifiedName~{suite}"])
        self.assertEqual(red["reports"], "reports/red.trx")
        self.assertEqual(red["report_format"], "trx")
        green, = quality["checks"]
        self.assertEqual(green["argv"], [*command, "--logger", "trx;LogFileName=tests.trx"])
        self.assertEqual(green["reports"], {"tests": "reports/tests.trx"})
        self.assertEqual(green["report_format"], "trx")

    def test_refuse_ambiguous_test_project_declarations(self):
        helper = "src/Contracts/Contracts.csproj"
        condition = "Condition=\"'$(Configuration)' == 'Debug'\""
        false_value = "<IsTestProject>false</IsTestProject>"
        true_value = "<IsTestProject>true</IsTestProject>"
        false_group = f"<PropertyGroup>{false_value}</PropertyGroup>"
        sdk_reference = '<PackageReference Include="Microsoft.NET.Test.Sdk" Version="17.0.0" />'
        cases = (
            ("opposing literals", f"<PropertyGroup>{false_value}{true_value}</PropertyGroup>"),
            ("false with test SDK", f"{false_group}<ItemGroup>{sdk_reference}</ItemGroup>"),
            ("false with conditional test SDK",
             f"{false_group}<ItemGroup {condition}>{sdk_reference}</ItemGroup>"),
            ("conditional property",
             f"<PropertyGroup><IsTestProject {condition}>false</IsTestProject></PropertyGroup>"),
            ("conditional property group", f"<PropertyGroup {condition}>{false_value}</PropertyGroup>"),
            ("conditional branch",
             f"{false_group}<Choose><When {condition}><PropertyGroup>{true_value}</PropertyGroup></When></Choose>"),
            ("nonliteral property", "<PropertyGroup><IsTestProject>$(RunAsTest)</IsTestProject></PropertyGroup>"),
        )
        for case, fragment in cases:
            with self.subTest(case=case):
                result = self.propose({helper: PROJECT.replace("</Project>", f"{fragment}</Project>")})
                self.assertIsInstance(result, str, f"[F003 regression] expected a refusal for {case}")
                self.assertIn(Path(helper).name, result,
                              f"[F003 regression] expected the refusal for {case} to identify {helper}")

    def test_accept_test_name_or_test_sdk_without_explicit_declaration(self):
        named_project = "tests/Shop.Tests/Shop.Tests.csproj"
        sdk_project = "tests/Shop.Tests/ShopChecks.csproj"
        sdk_descriptor = PROJECT.replace(
            "</Project>",
            '<ItemGroup><PackageReference Include="Microsoft.NET.Test.Sdk" Version="17.0.0" /></ItemGroup></Project>',
        )
        for project, descriptor in ((named_project, PROJECT), (sdk_project, sdk_descriptor)):
            with self.subTest(project=project):
                files = {path: content for path, content in BASE.items() if path != named_project}
                files[project] = descriptor
                result = proposal.propose(self.root, list(files), files.get, list(files))
                data = plugin_contract.proposal(result)
                self.assertIsInstance(data, dict, data)
                self.assertTrue(data["commands"][0].startswith(f"dotnet test {project} "))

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
