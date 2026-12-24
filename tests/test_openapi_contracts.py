"""Synthetic OpenAPI tests through project config, refinement, writers and GREEN."""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.core import Blocked, State, load_config, read_manifest
from verrun.intake import HEADINGS, discovery, validate_refinement, validate_scope
from verrun.rules import validate_scope_request
from verrun.workflow import Rejected, Workflow

PATH = "spec/openapi.yaml"
BEFORE = "      operationId: listWidgets\n"
AFTER = "      operationId: fetchWidgets\n"
PADDING = "SYNTHETIC_DESCRIPTION " + "x" * 156_000
YAML = (
    "openapi: 3.1.0\ninfo: {title: Widgets, version: '1'}\npaths:\n  /widgets/{id}:\n"
    "    get:\n" + BEFORE + "      responses:\n        '200': {description: OK}\n"
    "components:\n  schemas:\n    Widget:\n      type: object\n"
    "      description: |\n        " + PADDING + "\n"
)
CONFIG = """
schema_version = 2
project = "synthetic"
[workspace]
files = ["CHANGELOG.md"]
prefixes = ["spec/", "src/", "tests/"]
[classification]
source_extensions = [".py", ".yaml", ".json"]
production_directories = ["src", "spec"]
test_directories = ["tests"]
documentation_extensions = [".md"]
documentation_files = ["CHANGELOG.md"]
documentation_directories = []
[quality]
diff = ["git", "diff", "--check"]
build_directories = ["build"]
[quality.red]
argv = ["python3", "-B", "{engine_unittest_junit}", "--output", "build/red.xml", "{test_file}"]
reports = "build/red.xml"
failure_types = ["AssertionError"]
selector_kind = "file_path"
[[quality.checks]]
name = "SYNTHETIC"
argv = ["python3", "-B", "{engine_unittest_junit}", "--output", "build/tests.xml", "--discover", "tests"]
reports = {tests = "build/tests.xml"}
"""


class ContractTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        (self.root / "spec").mkdir()
        (self.root / PATH).write_bytes(YAML.encode())
        (self.root / "CHANGELOG.md").write_text("# Changelog\n\n## Unreleased\n")
        self.assertGreaterEqual((self.root / PATH).stat().st_size, 150 * 1024)
        self.settings = self.root / "verrun.toml"

    def config(self, authority=None, *, path=PATH, extra=""):
        entry = f'\n[contracts.openapi]\n"{path}" = "{authority}"\n' if authority else ""
        self.settings.write_text(CONFIG + extra + entry)
        return load_config(self.settings, include_local=False)

    def flow(self, cfg, *, path=PATH, names=None):
        task = {"id": "F001", "kind": "feature", "directory": ".verrun/local/F001",
                "implementation_files": [path], "test_files": [], "verification": "green"}
        directory = self.root / task["directory"]
        directory.mkdir(parents=True, exist_ok=True)
        state = State(directory, task)
        flow = Workflow(self.root, cfg, task, state, None, Mock(spec=["green", "derive"]))
        fingerprint, manifest = read_manifest(self.root, names or [path])
        baseline = {"commit": "synthetic", "fingerprint": fingerprint, "manifest": manifest, "untracked": []}
        flow.data.update(baseline=baseline, policy_hash=flow.policy_hash())
        identity = patch("verrun.workflow.identity", return_value=baseline)
        identity.start()
        self.addCleanup(identity.stop)
        return flow

    def deliver(self, flow, before, after, *, path=PATH, allowed=None):
        binding = {**flow.binding(), "stage": "implement"}
        report = "Synthetic writer report."
        data = {**binding, "verdict": "DELIVERED", "report": report,
                "changes": [{"path": path, "before": before, "after": after}]}
        return flow.check_delivery(data, report, binding, "implement", allowed or [path], {"path": "report.md"})

    def test_discovery_offers_a_bounded_outline_and_explicit_scope_grants_editing(self):
        cfg = self.config("authoritative_editable")
        with patch("verrun.discovery.git_read", return_value=b""):
            paths, evidence = discovery(self.root, cfg, {"id": "F001"}, "Update widgets")
        self.assertIn(PATH, paths)
        self.assertIn("GET", evidence)
        self.assertIn("/widgets/{id}", evidence)
        self.assertIn("Widget", evidence)
        self.assertNotIn("SYNTHETIC_DESCRIPTION", evidence)
        self.assertLess(len(evidence.encode()), 6_000)
        detail = {"paths": [], "test_files": [], "implementation_files": [PATH], "verification": "green",
                  "outcome": "ready", "title": "Update widgets", "risk": "low", "pipeline": cfg["default_pipeline"],
                  "findings": [], "red_suite": None}
        spec = "# F001\n" + "\n".join("## " + heading for heading in HEADINGS)
        refined = validate_refinement(self.root, cfg, {"id": "F001", "kind": "feature"}, detail, spec)
        self.assertEqual(refined["implementation_files"], [PATH, "CHANGELOG.md"])
        for authority in (None, "read_only_input", "derived", "code_authoritative"):
            with self.subTest(authority=authority), self.assertRaises(Blocked):
                validate_scope(self.root, self.config(authority), detail)
        request = [{"path": PATH, "operation": "modify_file", "reason": "Update the operation ID"}]
        self.assertEqual(validate_scope_request(cfg, request, root=self.root), request)

    def test_writer_preserves_bytes_and_models_get_content_bound_outlines(self):
        original = YAML.replace("\n", "\r\n")
        (self.root / PATH).write_bytes(original.encode())
        cfg = self.config("authoritative_editable")
        flow = self.flow(cfg)
        first = self.root / "model-before"
        flow.make_model_snapshot(first)
        before = (first / PATH).read_text()
        self.assertIn("listWidgets", before)
        self.assertIn(r"\r\n", before)
        self.assertNotIn(PADDING[:100], before)
        self.assertLess(len(before), 4_500)

        result = self.deliver(flow, BEFORE.replace("\n", "\r\n"), AFTER.replace("\n", "\r\n"))
        flow.apply(result, tests=False)
        expected = original.replace("listWidgets", "fetchWidgets")
        self.assertEqual(flow.data["edits"][PATH], expected)
        self.assertEqual((self.root / PATH).read_bytes(), original.encode())
        second = self.root / "model-after"
        flow.make_model_snapshot(second, flow.data["edits"])
        after = (second / PATH).read_text()
        self.assertIn("fetchWidgets", after)
        self.assertNotIn("listWidgets", after)
        self.assertNotEqual(before.split("sha256 ")[1][:64], after.split("sha256 ")[1][:64])
        self.assertNotIn(PADDING[:100], flow.diff_text(model=True))

        def green(task, candidate, evidence, baseline, edits):
            self.assertEqual((candidate / PATH).read_bytes(), expected.encode())
            self.assertEqual((baseline / PATH).read_bytes(), original.encode())
            return [{"gate": "SYNTHETIC", "passed": True, "tests": 1, "failures": 0, "errors": 0, "skipped": 0}]

        flow.quality.green.side_effect = green
        with redirect_stdout(StringIO()):
            records = flow.quality_run("green")
        self.assertEqual([(item["passed"], item["tests"]) for item in records], [(True, 1)])

    def test_writer_rejects_out_of_scope_nonunique_missing_and_whole_file_anchors(self):
        flow = self.flow(self.config("authoritative_editable"))
        for before, after in (("", AFTER), ("x" * 5, "a"), ("missing anchor", "replacement"), (YAML, YAML[:-1])):
            with self.subTest(anchor_length=len(before)), self.assertRaises(Rejected):
                self.deliver(flow, before, after)
        with self.assertRaisesRegex(Rejected, "not a file approved"):
            self.deliver(flow, BEFORE, AFTER, allowed=["spec/other.yaml"])
        with self.assertRaisesRegex(Blocked, "approved exact anchors"):
            flow.apply({"changes": [{"path": PATH, "content": YAML.replace(BEFORE, AFTER)}]}, tests=False)
        self.assertFalse(flow.data["edits"])

        tiny_path = "spec/tiny.json"
        tiny = '{"openapi":"3.1.0","info":{"title":"aaa","version":"1"},"paths":{}}'
        (self.root / tiny_path).write_text(tiny)
        small = self.flow(self.config("authoritative_editable", path=tiny_path), path=tiny_path)
        with self.assertRaisesRegex(Rejected, "preserve content"):
            self.deliver(small, tiny, tiny.replace('"aaa"', '"T"'), path=tiny_path)
        with self.assertRaisesRegex(Rejected, "one exact anchor"):
            self.deliver(small, "aa", "b", path=tiny_path)

    def test_green_checks_json_pointer_escapes_arrays_and_reference_cycles(self):
        path = "spec/openapi.json"
        helper = "spec/schema.yaml"
        (self.root / helper).write_text(
            "schemas:\n  'Widget/Spec~one':\n    allOf:\n    - $ref: 'openapi.json#/components/schemas/Widget'\n"
            "  list:\n    - type: object\n      description: SYNTHETIC_LOCAL_SCHEMA\n")
        data = {"openapi": "3.1.0", "info": {"title": "Widgets", "version": "1"},
                "paths": {"/widgets": {"get": {"operationId": "listWidgets"}}},
                "components": {"schemas": {"Widget": {"$ref": "schema.yaml#/schemas/Widget~1Spec~0one"},
                                           "Other": {"$ref": "schema.yaml#/schemas/list/0",
                                                     "description": PADDING}}}}
        raw = json.dumps(data)
        (self.root / path).write_text(raw)
        cfg = self.config("authoritative_editable", path=path)
        flow = self.flow(cfg, path=path, names=[path, helper])
        result = self.deliver(flow, '"title": "Widgets"', '"title": "Widget service"', path=path)
        flow.apply(result, tests=False)
        snapshot = self.root / "json-model"
        flow.make_model_snapshot(snapshot, flow.data["edits"])
        self.assertNotIn("SYNTHETIC_LOCAL_SCHEMA", (snapshot / helper).read_text())
        self.assertIn("Exact operationId", (snapshot / path).read_text())
        with patch("verrun.openapi.MAX_DOCUMENTS", 1), self.assertRaisesRegex(Blocked, "reference document limit"):
            flow.quality_run("green")
        self.assertNotIn(PADDING[:100], flow.diff_text(model=True))
        self.assertIn("Long OpenAPI diff line omitted", flow.diff_text(model=True))
        flow.quality.green.return_value = [{"gate": "SYNTHETIC", "passed": True}]
        with redirect_stdout(StringIO()):
            self.assertTrue(flow.quality_run("green")[0]["passed"])
        scope = {"paths": [], "test_files": [], "implementation_files": [helper], "verification": "green"}
        with self.assertRaisesRegex(Blocked, "reference inputs"):
            validate_scope(self.root, cfg, scope)

    def test_green_refuses_unsafe_refs_and_unsupported_or_invalid_candidates(self):
        folder = self.root / "spec"
        target = folder / "linked-target.yaml"
        target.write_text("Widget: {type: object}\n")
        (folder / "linked.yaml").symlink_to(target)
        (folder / "linked-dir").symlink_to(folder, target_is_directory=True)
        flow = self.flow(self.config("authoritative_editable"),
                         names=[PATH, "spec/linked-target.yaml"])
        for after, message in (
            ("      $ref: 'https://example.invalid/widget.yaml'\n", "Unsafe OpenAPI reference"),
            ("      $ref: '%2E%2E/%2E%2E/outside.yaml'\n", "outside allowed inputs"),
            ("      $ref: 'linked.yaml#/Widget'\n", "outside the source snapshot"),
            ("      $ref: 'linked-dir/../linked-target.yaml#/Widget'\n", "Unsafe OpenAPI reference traversal"),
            ("      $ref: 'linked-target.yaml#/Missing'\n", "Missing OpenAPI reference fragment"),
            ("      $ref: '#Widget'\n", "Unsupported OpenAPI reference fragment"),
            ("      operationId: &alias listWidgets\n", "Unsupported or invalid OpenAPI"),
            (BEFORE + BEFORE, "Unsupported or invalid OpenAPI"),
            ("      operationId: []\n", "Invalid OpenAPI operationId"),
        ):
            with self.subTest(after=after):
                flow.data["edits"] = {}
                flow.apply(self.deliver(flow, BEFORE, after), tests=False)
                with self.assertRaisesRegex(Blocked, message):
                    flow.quality_run("green")
        flow.quality.green.assert_not_called()

        linked = self.flow(flow.cfg, names=[PATH, "spec/linked.yaml"])
        linked.apply(self.deliver(linked, BEFORE, "      $ref: 'linked.yaml#/Widget'\n"), tests=False)
        with self.assertRaisesRegex(Blocked, "Symlink is outside Verrun scope"):
            linked.quality_run("green")
        linked.quality.green.assert_not_called()

    def test_explicit_owner_cannot_override_derived_rule_and_generated_candidate_is_checked(self):
        generated = """
[[quality.derived]]
name = "GEN"
argv = ["python3", "-B", "src/generate.py"]
paths = ["spec/openapi.yaml"]
"""
        with self.assertRaisesRegex(Blocked, "conflicts with a derived rule"):
            self.config("authoritative_editable", extra=generated)
        cfg = self.config("code_authoritative", extra=generated)
        source = "src/generate.py"
        (self.root / "src").mkdir()
        (self.root / source).write_text("# synthetic\n")
        flow = self.flow(cfg, path=source, names=[source, PATH])
        flow.data["edits"][source] = "# changed synthetic source\n"
        flow.quality.derive.return_value = (
            [{"gate": "GEN", "passed": True}], {PATH: ("GEN", YAML.replace("3.1.0", "1.0.0"))}, set())
        with self.assertRaisesRegex(Blocked, "Unsupported OpenAPI version"):
            flow.quality_run("green")
        flow.quality.green.assert_not_called()
        self.assertNotIn(PATH, flow.data["edits"])


if __name__ == "__main__":
    unittest.main()
