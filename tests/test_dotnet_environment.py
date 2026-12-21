"""Recognise failed NuGet restore or SDK selection without treating test output as an outage."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.build_profiles import build_profile
from verrun.providers import ProcessResult
from verrun.quality import Quality


class DotnetEnvironmentTest(unittest.TestCase):
    def test_no_retry_for_restore_and_sdk_errors_before_red(self):
        task = {"test_files": ["tests/SumTests.cs"], "red_suite": "Shop.SumTests"}
        rule = {"argv": ["dotnet", "test", "Tests.csproj"], "reports": "reports/red.trx",
                "report_format": "trx"}
        for message in ("Tests.csproj : error NU1301: Unable to load the service index",
                        "Sdk.targets(4,5): error NETSDK1045: The current SDK does not support the target"):
            with self.subTest(message=message), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                quality = Quality({"quality": {"red": rule, "build_directories": ["reports"]}})
                failed = ProcessResult(rule["argv"], 1, 1, "", message)
                with patch.object(quality, "process", return_value=(failed, {"gate": "TEST-RED", "exit_code": 1})):
                    record, = quality.red(task, root, root)
                self.assertFalse(record["passed"])
                self.assertEqual(record["tests"], 0)
                self.assertTrue(record.get("environment_failure"))

    def test_only_a_failed_dotnet_command_without_test_evidence_can_stop_for_the_environment(self):
        diagnostic = "Tests.csproj : error NU1301: unavailable"
        for program, code, tests, text in (("dotnet", 1, 1, diagnostic), ("dotnet", 0, 0, diagnostic),
                                           ("other", 1, 0, diagnostic), ("dotnet", 1, 0, "error CS1002: ; expected"),
                                           ("dotnet", 1, 0, "warning NU1301: unavailable"),
                                           ("dotnet", 1, 0, "assertion mentions NU1301")):
            with self.subTest(program=program, code=code, tests=tests, text=text):
                record = {"tests": tests}
                build_profile([program]).after_reports(record, ProcessResult([], code, 0, text, ""))
                self.assertNotIn("environment_failure", record)
