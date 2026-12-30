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

from verrun import openapi
from verrun.core import Blocked, State, load_config, read_manifest
from verrun.discovery import discovery
from verrun.intake import HEADINGS, validate_refinement, validate_scope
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


def contract(name, *refs, text=""):
    """A small valid contract. Its description must never reach a model."""
    title = name.capitalize()
    lines = ["openapi: 3.1.0", f"info: {{title: {title}, version: '1'}}", "paths:", f"  /{name}s:", "    get:",
             f"      operationId: list{title}s", "      responses:", "        '200': {description: OK}",
             "components:", "  schemas:", f"    {title}:", "      type: object", "      description: |",
             f"        PRIVATE_{name} {text}"]
    for number, ref in enumerate(refs):
        lines += [f"    Ref{number}:", f"      $ref: '{ref}'"]
    return "\n".join(lines) + "\n"


class SyntheticProject(unittest.TestCase):
    def project(self, files, extra=""):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name).resolve()
        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
        files = {"CHANGELOG.md": "# Changelog\n", "src/app.py": "value = 1\n",
                 "src/settings.yaml": "ORDINARY: true\n", **files}
        for path, text in files.items():
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            (root / path).write_bytes(text if isinstance(text, bytes) else text.encode())
        (root / "verrun.toml").write_text(CONFIG + extra)
        return root, load_config(root / "verrun.toml", include_local=False), set(files)

    def discover(self, root, cfg, request):
        with patch("verrun.discovery.git_read", return_value=b""):
            return discovery(root, cfg, {"id": "F001"}, request)

    def scope(self, path):
        return {"paths": [], "test_files": [], "implementation_files": [path], "verification": "green"}


class LargeProjectTest(SyntheticProject):
    """Many contracts, or a contract in many files: unrelated work goes on, and nothing more is shown or opened."""

    def split(self, parts):
        """One contract whose schemas lie in files of their own, each naming the next."""
        files = {PATH: contract("widget", "parts/p000.yaml#/A")}
        for number in range(parts):
            following = f", b: {{$ref: 'p{number + 1:03}.yaml#/A'}}" if number + 1 < parts else ""
            files[f"spec/parts/p{number:03}.yaml"] = (
                f"A: {{type: object, title: PRIVATE_PART_{number:03}{following}}}\n")
        return files

    def test_unrelated_work_goes_on_with_any_number_of_contracts(self):
        for count in (32, 33, 100):
            with self.subTest(contracts=count):
                contracts = {f"spec/s{n:03}/openapi.yaml": contract(f"thing{n:03}", "../common.yaml#/A")
                             for n in range(count)}
                root, cfg, names = self.project({**contracts, "spec/common.yaml": "A: {title: PRIVATE_COMMON}\n"})
                paths, evidence = self.discover(root, cfg, "Correct a heading in CHANGELOG.md")
                self.assertNotIn("PRIVATE", evidence)
                self.assertEqual(sum(path.endswith("openapi.yaml") for path in paths), 8)
                validate_scope(root, cfg, self.scope("CHANGELOG.md"))
                openapi.mask_snapshot(root, cfg, names)
                shown = {path: (root / path).read_text() for path in names}
                self.assertFalse([path for path, text in shown.items() if "PRIVATE" in text])
                self.assertIn("Local OpenAPI reference input", shown["spec/common.yaml"])
                self.assertIn("listThing000s", shown["spec/s000/openapi.yaml"])
                self.assertEqual(shown["src/settings.yaml"], "ORDINARY: true\n", "the references are known")

    def test_references_beyond_a_limit_hide_every_possible_input_and_stay_closed(self):
        root, cfg, names = self.project(self.split(40))
        last = "spec/parts/p039.yaml"
        paths, evidence = self.discover(root, cfg, "Correct PRIVATE_PART_039 in CHANGELOG.md")
        self.assertNotIn("PRIVATE_PART_039:", evidence)
        self.assertNotIn(last, paths)
        self.assertIn("reference document limit exceeded", evidence)
        validate_scope(root, cfg, self.scope("CHANGELOG.md"))
        for path in (last, "src/settings.yaml", "src/new.yaml"):
            with self.subTest(writer=path), self.assertRaisesRegex(Blocked, "reference document limit"):
                validate_scope(root, cfg, self.scope(path))
        openapi.mask_snapshot(root, cfg, names)
        for path in names - {PATH, "CHANGELOG.md", "src/app.py"}:
            self.assertIn("may be a local OpenAPI reference input", (root / path).read_text(), path)
        self.assertEqual((root / "src/app.py").read_text(), "value = 1\n")

    def test_the_candidate_check_stops_at_a_limit_also_when_the_change_was_not_reached(self):
        # A generated file can lie beyond the limit. Its contract was not read to the end, so nothing is known.
        root, cfg, names = self.project(self.split(40))
        for changed in ("spec/parts/p039.yaml", "src/settings.yaml"):
            with self.subTest(changed=changed), self.assertRaisesRegex(Blocked, "reference document limit"):
                openapi.verify(root, cfg, names, {changed})
        openapi.verify(root, cfg, names, {"CHANGELOG.md", "src/app.py"})

    def test_all_contracts_share_limits_on_number_and_bytes(self):
        files = {f"spec/s{n}/openapi.yaml": contract(f"thing{n}") for n in range(4)}
        root, cfg, names = self.project(files)
        size = sum(len(text.encode()) for text in files.values())
        contracts = openapi.roots(cfg, names)
        with patch("verrun.openapi.MAX_SNAPSHOT_BYTES", size):
            self.assertEqual(openapi.inputs(root, cfg, names, contracts), set())
        for limit, value, message in (("MAX_SNAPSHOT_BYTES", size - 1, "byte limit"), ("MAX_CONTRACTS", 3, "Too many")):
            with self.subTest(limit=limit), patch(f"verrun.openapi.{limit}", value):
                for check in (lambda: openapi.inputs(root, cfg, names, contracts),
                              lambda: openapi.verify(root, cfg, names, {contracts[0]})):
                    with self.assertRaisesRegex(Blocked, message):
                        check()
                hidden, reason = openapi.concealed(root, cfg, names, contracts)
                self.assertEqual(hidden, {"src/settings.yaml"})
                self.assertRegex(reason, message)

    def test_after_a_limit_only_the_selected_contracts_are_read_for_outlines(self):
        wanted = "spec/warehouse/openapi.yaml"
        files = {f"spec/s{n:02}/openapi.yaml": contract(f"thing{n}") for n in range(11)}
        files[wanted] = contract("stock")
        root, cfg, names = self.project(files)
        for limit, message in (("MAX_SNAPSHOT_BYTES", "byte limit"), ("MAX_CONTRACTS", "Too many")):
            with self.subTest(limit=limit), patch(f"verrun.openapi.{limit}", 1):
                with patch("verrun.openapi.read", wraps=openapi.read) as read:
                    paths, evidence = self.discover(root, cfg, "Update the warehouse documentation")
                shown = [path for path in paths if path in files]
                self.assertEqual((shown[0], len(shown)), (wanted, 8))
                # The graph can read the first contract before it hits the byte limit.
                self.assertLessEqual(read.call_count, 1 + len(shown))
                self.assertIn(message, evidence)
                self.assertIn("4 more OpenAPI contracts", evidence)
                self.assertNotIn("The snapshot has an outline at the path of each", evidence)
                self.assertNotIn("PRIVATE", evidence)
        with patch("verrun.openapi.MAX_SNAPSHOT_BYTES", 1):
            openapi.mask_snapshot(root, cfg, names)
            self.assertIn("outline unavailable", (root / wanted).read_text())

    def test_a_large_project_can_declare_its_contracts_and_keeps_their_outlines(self):
        files = {f"spec/api{n:03}.yaml": contract(f"thing{n:03}") for n in range(100)}
        extra = "[contracts.openapi]\n" + "".join(f'"{path}" = "read_only_input"\n' for path in files)
        _, cfg, names = self.project(files, extra)
        self.assertEqual(openapi.roots(cfg, names), sorted(files))
        openapi.OUTLINES.clear()
        outlines = {path: openapi.outline(text.encode(), path) for path, text in files.items()}
        with patch("verrun.openapi.parse", side_effect=AssertionError("read again for the next model call")):
            self.assertEqual({path: openapi.outline(text.encode(), path) for path, text in files.items()}, outlines)

    def test_a_late_contract_is_shown_when_the_request_is_about_it(self):
        def named(n):
            return ["account", "basket", "catalog", "delivery"][n % 4] + f"{n:02}" if n < 39 else "warehouse"
        # Every contract mentions warehouseId, and ten long descriptions hold the other words of the request.
        words = "Add a cancelled status to the response when the partner confirms"
        files = {f"spec/{named(n)}/openapi.yaml": contract(named(n), text="warehouseId " + words * (n % 4 == 0))
                 for n in range(40)}
        wanted = "spec/warehouse/openapi.yaml"
        nearby = {f"spec/{named(n)}/status_text.py": "TEXT = 1\n" for n in range(10)}
        nearby["spec/warehouse/pallet_sorter.py"] = "class PalletSorter: pass\n"
        root, cfg, _ = self.project({**files, **nearby})
        for request in (f"{words} in warehouse", "Fix rounding in PalletSorter"):
            with self.subTest(request=request):
                paths, evidence = self.discover(root, cfg, request)
                shown = [path for path in paths if path in files]
                self.assertEqual((shown[0], len(shown)), (wanted, 8))
                self.assertIn("listWarehouses", evidence)
                self.assertIn("32 more OpenAPI contracts", evidence)
                self.assertNotIn("PRIVATE", evidence)

        # The word stands only in the text of one contract. Ten others are nearest to a file the request names.
        (root / "spec/delivery35/openapi.yaml").write_text(contract("barcode"))
        paths, _ = self.discover(root, cfg, "Return the barcode in the status text")
        self.assertEqual([path for path in paths if path in files][0], "spec/delivery35/openapi.yaml")

    def test_moved_and_linked_contracts_take_no_place_and_open_nothing(self):
        files = {f"spec/s{n:02}/openapi.yaml": contract(f"thing{n:02}") for n in range(12)}
        root, cfg, _ = self.project(files)
        subprocess.run(["git", "add", "."], cwd=root, check=True)
        for n in range(9):
            (root / f"spec/s{n:02}").rename(root / f"spec/t{n:02}")
        (root / "spec/s09/openapi.yaml").unlink()
        (root / "spec/s09/openapi.yaml").symlink_to(root / "spec/s10/openapi.yaml")
        paths, evidence = self.discover(root, cfg, "Correct a heading in CHANGELOG.md")
        shown = [path for path in paths if path.endswith("openapi.yaml")]
        self.assertEqual(shown, ["spec/s10/openapi.yaml", "spec/s11/openapi.yaml",
                                 *(f"spec/t{n:02}/openapi.yaml" for n in range(6))])
        self.assertNotIn("unavailable", evidence)
        for path in ("spec/t00/openapi.yaml", "spec/s09/openapi.yaml", "spec/new/openapi.yaml"):
            with self.subTest(writer=path), self.assertRaises(Blocked):
                validate_scope(root, cfg, self.scope(path))

    def test_up_to_eight_contracts_keep_their_order(self):
        files = {f"spec/{name}/openapi.yaml": contract(name) for name in "hgfedcba"}
        root, cfg, _ = self.project(files)
        paths, evidence = self.discover(root, cfg, "Change the h response")
        self.assertEqual([path for path in paths if path in files], sorted(files))
        self.assertNotIn("more OpenAPI contracts", evidence)


COMMON = "spec/schemas/common.yaml"
UNSUPPORTED = "x-unsupported: &anchor 1\n"  # valid YAML outside the subset that is read


def refers(value, before=""):
    """A contract with one reference, written as value. before stands above it."""
    return ("openapi: 3.1.0\ninfo: {title: Refused, version: '1'}\npaths: {}\n" + before
            + f"components:\n  schemas:\n    Widget:\n      $ref: {value}\n")


class RefusedContractTest(SyntheticProject):
    """A contract refused for its syntax or for one reference gives no access to the files it names."""

    REQUEST = "Describe the title of the common schema in CHANGELOG.md"  # an open schema file would be quoted

    def assert_private(self, files, *private):
        """The private files are hidden and closed. A README task and one on an ordinary YAML file go on."""
        files = {**dict.fromkeys(private, "A: {title: PRIVATE_SCHEMA}\n"), **files}
        root, cfg, names = self.project(files)
        with self.subTest(check="discovery"):
            paths, evidence = self.discover(root, cfg, self.REQUEST)
            self.assertNotIn("PRIVATE_SCHEMA", evidence)
            self.assertTrue(set(paths).isdisjoint(private))
        for path in ("CHANGELOG.md", "src/settings.yaml"):
            with self.subTest(check="unrelated work", path=path):
                validate_scope(root, cfg, self.scope(path))
                openapi.verify(root, cfg, names, {path})
        for path in private:
            with self.subTest(check="scope", path=path), self.assertRaisesRegex(Blocked, "reference inputs are closed"):
                validate_scope(root, cfg, self.scope(path))
            with self.subTest(check="candidate", path=path), self.assertRaises(Blocked):
                openapi.verify(root, cfg, names, {path})
        openapi.mask_snapshot(root, cfg, names)
        with self.subTest(check="snapshot"):
            self.assertFalse([path for path in names if "PRIVATE_SCHEMA" in (root / path).read_text()])
            self.assertEqual((root / "src/settings.yaml").read_text(), "ORDINARY: true\n")

    def test_files_named_by_a_contract_with_unsupported_syntax_are_hidden_and_closed(self):
        for form, text in {
            "syntax elsewhere": refers("'schemas/common.yaml#/A'", UNSUPPORTED),
            "description on two lines": refers('"./schemas/common.yaml#/A"', "x-text: a long\n  text\n"),
            "anchor on the value": refers("&shared schemas/common.yaml#/A"),
            "tag on the value": refers("!!str 'schemas/common.yaml#/A'"),
            "comment before the value": refers("# shared\n        schemas/common.yaml#/A", UNSUPPORTED),
            "after a reference that is a comment": refers("#/A\n      $ref: schemas/common.yaml#/A"),
            "flow mapping": refers("'#/A'", UNSUPPORTED + "x-a: {$ref: schemas/common.yaml#/A, b: 1}\n"),
            "pattern after it": refers("'#/A'", UNSUPPORTED + "x-a: {$ref: 'schemas/common.yaml', b: '^\\d'}\n"),
            "explicit key": refers("'#/A'", "x-a:\n  ? $ref\n  : schemas/common.yaml#/A\n"),
            "UTF-16": refers("'schemas/common.yaml#/A'").encode("utf-16"),
            "Latin-1": refers("'schemas/common.yaml#/A'", "x-text: på\n").encode("latin-1"),
        }.items():
            with self.subTest(form=form):
                self.assert_private({PATH: text}, COMMON)

    def test_files_named_by_a_refused_reference_are_hidden_and_closed(self):
        for form, value in {
            "folded value": ">-\n        schemas/common.yaml#/A",
            "literal value": "|\n        schemas/common.yaml#/A",
            "fragment by name": "'schemas/common.yaml#Widget'",
            "space in the fragment": "'schemas/common.yaml#/My widget'",
            "detour": "'other/../schemas/common.yaml#/A'",
            "other letter case": "'schemas/Common.YAML#/A'",
            "query": "'schemas/common.yaml?raw=1#/A'",
            "unsupported keyword beside it": "'schemas/common.yaml#/A'\n      $id: 'https://example.invalid/a'",
        }.items():
            with self.subTest(form=form):
                self.assert_private({PATH: refers(value)}, COMMON)

    def test_unusual_file_names_and_json_are_read_from_the_text(self):
        for value, path in (("schemas/widgets_{id}.yaml#/A", "spec/schemas/widgets_{id}.yaml"),
                            ("schemas/common.json.yaml#/A", "spec/schemas/common.json.yaml"),
                            ("schemas/my common.yaml#/A", "spec/schemas/my common.yaml"),
                            ("'schemas/my%20common.yaml#/A'", "spec/schemas/my common.yaml"),
                            ("../src/common.v1.yaml # as src/settings.yaml", "src/common.v1.yaml")):
            with self.subTest(value=value):
                self.assert_private({PATH: refers(value, UNSUPPORTED)}, path)
        document = json.dumps({"openapi": "3.1.0", "a": {"$ref": "schemas/common.json"}, "b": "^\\d in src/settings.yaml",
                               "c": {"$ref": "../spec/schemas/other.json#/A"}}, separators=(",", ":"))
        for text in (document[:-1] + ",}", document[:-1].replace("/", "\\/") + ",}"):
            with self.subTest(text=text):
                self.assert_private({"spec/openapi.json": text, "spec/schemas/common.json": '"PRIVATE_SCHEMA"',
                                     "spec/schemas/other.json": '"PRIVATE_SCHEMA"'},
                                    "spec/schemas/common.json", "spec/schemas/other.json")

    def test_a_refused_document_is_followed_through_every_file_it_leads_to(self):
        # The contract can be read. The first file it names cannot, and the next ones form a cycle.
        self.assert_private({PATH: refers("'schemas/a.yaml#/A'"),
                             "spec/schemas/a.yaml": UNSUPPORTED + "A: {title: PRIVATE_SCHEMA, b: {$ref: 'b.yaml#/A'}}\n",
                             "spec/schemas/b.yaml": "A: {title: PRIVATE_SCHEMA, b: {$ref: '../deep/c.yaml#Name'}}\n",
                             "spec/deep/c.yaml": "A: {title: PRIVATE_SCHEMA, b: {$ref: '../schemas/a.yaml#/A'}}\n"},
                            "spec/schemas/a.yaml", "spec/schemas/b.yaml", "spec/deep/c.yaml")

    def test_a_reference_that_names_no_certain_file_closes_every_possible_input(self):
        for form, text in {
            "alias": refers("*shared", "x-shared: &shared schemas/common.yaml#/A\n"),
            "escape": refers('"schemas\\u002fcommon.yaml#/A"', UNSUPPORTED),
            "backslash": refers("schemas\\common.yaml#/A"),
            "absolute path": refers("'/spec/schemas/common.yaml#/A'"),
            "file URL": refers("'file:schemas/common.yaml#/A'"),
            "undecodable name": refers("'schemas/ø.yaml#/A'").encode("latin-1"),
        }.items():
            with self.subTest(form=form):
                root, cfg, names = self.project({PATH: text, COMMON: "A: {title: PRIVATE_SCHEMA}\n"})
                paths, evidence = self.discover(root, cfg, self.REQUEST)
                self.assertNotIn("PRIVATE_SCHEMA", evidence)
                self.assertNotIn(COMMON, paths)
                line = 8 if form in {"alias", "escape"} else 7
                self.assertIn(f"which file a $ref names in {PATH} line {line}. Write a relative path", evidence)
                validate_scope(root, cfg, self.scope("CHANGELOG.md"))
                openapi.verify(root, cfg, names, {"CHANGELOG.md", "src/app.py"})
                for path in (COMMON, "src/settings.yaml", "src/new.yaml"):
                    with self.subTest(path=path), self.assertRaisesRegex(Blocked, f"which file .*contract {PATH}"):
                        validate_scope(root, cfg, self.scope(path))
                with self.assertRaisesRegex(Blocked, "which file"):
                    openapi.verify(root, cfg, names, {COMMON})
                openapi.mask_snapshot(root, cfg, names)
                for path in (COMMON, "src/settings.yaml"):
                    self.assertIn("may be a local OpenAPI reference input", (root / path).read_text())
                self.assertEqual((root / "src/app.py").read_text(), "value = 1\n")

    def test_references_that_lead_out_of_the_project_or_nowhere_close_nothing(self):
        for value in ("'https://example.invalid/spec/schemas/common.yaml#/A'", "'../../schemas/common.yaml#/A'",
                      "'schemas/missing.yaml#/A'", "'schemas/common.txt'", "'schemas/common'", "'#Widget'", "[]", "",
                      "'.shared/common.yaml#/A'"):  # no contract may refer to a hidden folder
            with self.subTest(value=value):
                self.assert_only_the_contract_changes(refers(value))
        # Without quotes the reference is a comment, and what stands below it is not its value.
        for entry in ("/widgets/{id}: {}", "pattern: '^\\d+$'"):
            with self.subTest(entry=entry):
                self.assert_only_the_contract_changes(refers("#/components/schemas/Other\n" + entry))

    def test_the_text_decides_only_in_a_refused_contract(self):
        remark = "# $ref: schemas/common.yaml#/A\n"
        self.assert_only_the_contract_changes(refers("'#/components/schemas/Widget'", remark))
        self.assert_private({PATH: refers("'#/components/schemas/Widget'", UNSUPPORTED + remark)}, COMMON)

    def assert_only_the_contract_changes(self, text):
        root, cfg, names = self.project({PATH: text, **dict.fromkeys((COMMON, "spec/.shared/common.yaml"), "A: {}\n")})
        before = {path: (root / path).read_text() for path in names - {PATH}}
        for path in ("CHANGELOG.md", "src/settings.yaml", COMMON):
            validate_scope(root, cfg, self.scope(path))
        openapi.verify(root, cfg, names, set(before))
        openapi.mask_snapshot(root, cfg, names)
        self.assertEqual({path: (root / path).read_text() for path in before}, before)

    def test_files_found_in_the_text_count_towards_the_limits_of_a_graph(self):
        files = {f"spec/schemas/p{n:02}.yaml": f"{UNSUPPORTED}A: {{$ref: 'p{n + 1:02}.yaml#/A'}}\n" for n in range(40)}
        root, cfg, names = self.project({PATH: refers("'schemas/p00.yaml#/A'"), **files})
        contracts = openapi.roots(cfg, names)
        with self.assertRaisesRegex(Blocked, f"reference document limit exceeded .contract {PATH}"):
            openapi.inputs(root, cfg, names, contracts)
        with patch("verrun.openapi.MAX_DOCUMENTS", 41):
            self.assertEqual(openapi.inputs(root, cfg, names, contracts), set(files))
            with patch("verrun.openapi.MAX_GRAPH_BYTES", 1_000), self.assertRaisesRegex(Blocked, "reference byte limit"):
                openapi.inputs(root, cfg, names, contracts)


if __name__ == "__main__":
    unittest.main()
