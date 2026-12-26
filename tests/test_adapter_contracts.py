"""The public adapter contracts match the calls the engine makes, without any live providers."""
import inspect
from pathlib import Path
import subprocess
import sys
import tempfile
from typing import get_args
import unittest
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from verrun import evidence, providers, spi, technologies
from verrun.build_execution import IsolatedExecution, LocalExecution
from verrun.provider_contract import AgentResult, ProcessResult


class AdapterContractsTest(unittest.TestCase):
    def test_spi_import_does_not_load_report_readers_or_transports(self):
        probe = """
import sys
sys.path.insert(0, sys.argv[1])
import verrun.spi
for name in sorted(sys.modules):
    if (name.startswith("verrun.evidence.") and name != "verrun.evidence.types"
            or name.startswith(("verrun.provider_adapters", "verrun.providers", "verrun.build_execution"))):
        print(name)
"""
        loaded = subprocess.check_output([sys.executable, "-IB", "-c", probe, str(ROOT / "src")], text=True)
        self.assertEqual(loaded, "")

    def test_reader_alias_and_parser_selection_still_resolve_to_the_original_class(self):
        from verrun.evidence import XmlReader
        from verrun.evidence.junit import DEFAULT_FORMAT, JUnitParser
        self.assertIs(spi.CaseId, evidence.CaseId)
        self.assertEqual(DEFAULT_FORMAT, evidence.DEFAULT_FORMAT)
        self.assertIs(XmlReader, JUnitParser)
        self.assertIsInstance(evidence.parser_for(), XmlReader)
        with self.assertRaises(evidence.InvalidEvidence):
            evidence.parser_for("unknown")

    def assert_call(self, contract, adapter, method, *args, **kwargs):
        # runtime_checkable checks names only. Bind both signatures to the caller's arguments.
        inspect.signature(getattr(contract, method)).bind(adapter, *args, **kwargs)
        inspect.signature(getattr(adapter, method)).bind(*args, **kwargs)

    def test_registered_provider_preflight_is_independent_of_transport(self):
        for name, adapter in providers.ADAPTERS.items():
            with self.subTest(provider=name):
                self.assertIsInstance(adapter, spi.ProviderTransportAdapter)
                self.assert_call(spi.ProviderTransportAdapter, adapter, "check", "target", ROOT, {"model": "fake"})
                self.assert_call(spi.ProviderTransportAdapter, adapter, "sign_in", "target", ROOT)

    def test_cli_adapters_translate_synthetic_commands_and_process_results(self):
        schema = Path(self.enterContext(tempfile.TemporaryDirectory())) / "schema.json"
        schema.write_text("{}")
        result = ProcessResult(["fake"], 0, 0, "{}", "")
        for name in ("codex", "claude", "gemini"):
            with self.subTest(provider=name):
                adapter = providers.ADAPTERS[name]
                self.assertIsInstance(adapter, spi.CliTransportAdapter)
                args = ("fake", [], {"model": "example"}, schema)
                self.assert_call(spi.CliTransportAdapter, adapter, "command", *args)
                self.assertEqual(adapter.command(*args)[0], "fake")
                self.assert_call(spi.CliTransportAdapter, adapter, "prompt", "hello")
                self.assertIn("hello", adapter.prompt("hello"))
                self.assert_call(spi.CliTransportAdapter, adapter, "parse", result, "example")
                parsed = adapter.parse(result, "example")
                self.assertIsInstance(parsed, AgentResult)
                self.assertIs(parsed.process, result)

    def test_http_invocation_uses_injected_transport_instead_of_cli(self):
        transport = Mock(return_value={"model": "example", "choices": [
            {"finish_reason": "stop", "message": {"role": "assistant", "content": '{"ok":true}'}}]})
        adapter = providers.LocalHttpProvider(transport)
        self.assertIsInstance(adapter, spi.HttpTransportAdapter)
        self.assertNotIsInstance(adapter, spi.CliTransportAdapter)
        schema = Path(self.enterContext(tempfile.TemporaryDirectory())) / "schema.json"
        schema.write_text('{"type":"object","properties":{"ok":{"type":"boolean"}},"required":["ok"]}')
        args = ("http://127.0.0.1:1234", "example", "hello", schema.parent, schema, 60, None)
        self.assert_call(spi.HttpTransportAdapter, adapter, "invoke", *args)
        self.assertEqual(adapter.invoke(*args).data, {"ok": True})
        transport.assert_called_once()

    def test_backends_share_execution_operations_without_requiring_a_host_sandbox(self):
        def shape(operation):
            return [(p.name, p.kind) for p in inspect.signature(operation).parameters.values()]

        backend = LocalExecution(self.enterContext(tempfile.TemporaryDirectory()))
        self.assertIsInstance(backend, spi.ExecutionBackend)
        for cls in (LocalExecution, IsolatedExecution):
            with self.subTest(backend=cls.__name__):
                for method in ("run", "scratch", "runtime_identity"):
                    self.assertEqual(shape(getattr(spi.ExecutionBackend, method)), shape(getattr(cls, method)))
        runner = Mock(return_value="ran")
        with backend.scratch("check-") as path:
            self.assertEqual(backend.run(["fake"], path, runner=runner, option=True), "ran")
            runner.assert_called_once_with(["fake"], path, option=True)
        self.assertFalse(path.exists())

    def test_discovered_recognisers_and_starters_have_supported_call_shapes(self):
        recognisers, starters = technologies.discover()
        self.assertTrue(recognisers and starters)
        args = (ROOT, (), lambda name: None, "example", ())
        inspect.signature(spi.TechnologyRecogniser.__call__).bind(None, *args)
        for recognise in recognisers:
            inspect.signature(recognise).bind(*args)
        arities = {len(get_args(spec)[0]) for spec in get_args(spi.StarterProvider)}
        self.assertEqual(arities, {2, 3, 4})
        for module in starters:
            with self.subTest(starter=module.__name__):
                self.assertIn(len(inspect.signature(module.starter).parameters), arities)


if __name__ == "__main__":
    unittest.main()
