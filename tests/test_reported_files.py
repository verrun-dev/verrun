"""A passing test in a sibling file cannot prove discovery of an omitted new file."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import green_requirements, quality
from verrun.evidence.inventory import MethodId
from verrun.kernel import Blocked


class ReportedFilesTest(unittest.TestCase):
    def setUp(self):
        self.paths = ["web/src/a.test.ts", "web/src/b.spec.ts"]
        self.task = {"test_files": self.paths + ["tests/helper.ts", "src/old.test.ts"],
                     "red_selector_kind": "file_path"}
        self.manifest = {"src/old.test.ts": {"kind": "F"}, self.paths[0]: {"kind": "M"}}
        self.first = MethodId("web", "src/a.test.ts", "first")
        self.second = MethodId("", "web/src/b.spec.ts", "second")

    def required(self, identity="classname_path"):
        def named(path):
            return path.endswith((".test.ts", ".spec.ts"))
        return green_requirements.reported_files(self.task, self.manifest, identity, named)

    def test_only_new_matching_files_with_path_reporting_are_required(self):
        self.assertEqual(self.required(), self.paths)
        for identity in ("default", "binary_name", None):
            self.assertEqual(self.required(identity), [])

    def test_each_new_file_needs_a_passing_new_method_from_that_file(self):
        for other in (MethodId("wrong", "src/b.spec.ts", "second"),
                      MethodId("web", "src/a.test.ts", "another")):
            sample = {"js": {self.first: 2, other: 1, self.second: 0}}
            with self.subTest(other=other), self.assertRaisesRegex(Blocked, self.paths[1]) as caught:
                quality.new_test_methods(self.task, {}, sample, each=self.required())
            self.assertEqual(caught.exception.code, "missing_evidence")

    def test_old_method_in_another_report_is_not_new(self):
        candidate = {"js": {self.first: 2, self.second: 1}}
        with self.assertRaisesRegex(Blocked, self.paths[1]):
            quality.new_test_methods(self.task, {"old": {self.second: 1}}, candidate, each=self.paths)
        self.assertEqual(quality.new_test_methods(self.task, {}, candidate, each=self.paths), 2)

    def test_replay_requires_the_complete_file_list_from_the_successful_control(self):
        for saved in (None, self.paths[:1], self.paths * 2, self.paths[::-1], "invalid"):
            inventory = {"new_test_methods": 3, "reported_test_files": saved}
            with self.subTest(saved=saved), self.assertRaisesRegex(Blocked, "MISSING_EVIDENCE"):
                green_requirements.require_method_count([{"baseline_inventory": inventory}], each=self.paths)
        inventory = {"new_test_methods": 2, "reported_test_files": self.paths}
        green_requirements.require_method_count([{"baseline_inventory": inventory}], each=self.paths)


class TargetEvidenceTest(unittest.TestCase):
    def test_nextest_maps_top_level_binaries_only_and_preserves_the_module(self):
        files = ["tests/new-price.rs", "tests/common/mod.rs", "module/tests/other.rs", "tests/existing.rs"]
        manifest = {"tests/existing.rs": {"kind": "F"}}
        paths = green_requirements.reported_files({"test_files": files}, manifest, "binary_name", lambda name: True)
        self.assertEqual(paths, ["module/tests/other.rs", "tests/new-price.rs"])
        output = {MethodId("", "tests/new-price.rs", "ok"): 1, MethodId("module", "tests/other.rs", "ok"): 1}
        self.assertEqual(quality.new_test_methods({"test_files": files}, {}, {"x": output}, each=paths), 2)

    def test_existing_files_also_need_a_new_method_within_scope(self):
        for identity, ours, theirs in [("binary_name", "tests/a.rs", "tests/b.rs"),
                                       ("classname_path", "src/a.test.ts", "src/b.test.ts")]:
            task = {"test_files": [ours]}
            sibling = MethodId("", theirs, "new")
            current = MethodId("", ours, "new")
            with self.subTest(identity=identity):
                result = quality.new_test_method_files(task, {}, {"x": {sibling: 1}}, report_identity=identity)
                self.assertEqual(result, (0, []))
                result = quality.new_test_method_files(task, {}, {"x": {sibling: 1, current: 2}}, report_identity=identity)
                self.assertEqual(result, (1, [ours]))

    def test_replay_requires_matching_files_even_when_no_new_file_was_created(self):
        record = {"new_test_methods": 1}
        for files in (None, [], ["tests/b.rs"], ["tests/a.rs", "tests/a.rs"], [{}], "tests/a.rs"):
            record["method_files"] = files
            with self.subTest(files=files), self.assertRaisesRegex(Blocked, "MISSING_EVIDENCE"):
                green_requirements.require_method_count([{"baseline_inventory": record}], scoped_files=["tests/a.rs"])
        record["method_files"] = ["tests/a.rs"]
        green_requirements.require_method_count([{"baseline_inventory": record}], scoped_files=["tests/a.rs"])

    def test_new_files_require_evidence_also_on_red_and_preserve(self):
        from verrun.workflow_verification import Verification
        from verrun.quality import Quality
        from types import SimpleNamespace
        from unittest.mock import Mock
        for route in ("red", "preserve"):
            with self.subTest(route=route):
                flow = Verification()
                flow.task = {"kind": "feature" if route == "red" else "refactor", "verification": route,
                             "test_files": ["tests/a.rs", "tests/b.rs"]}
                flow.cfg = {"quality": {"red": {"report_identity": "binary_name"},
                                        "checks": [{"reports": {"test": "report.xml"}}]},
                            "file_rules": SimpleNamespace(test_patterns=[], writable_test=lambda _: True)}
                flow.quality = Mock(spec=Quality)
                flow.data = {"baseline": {"manifest": {"tests/a.rs": {"kind": "F"}}},
                             "edits": {"tests/b.rs": "#[test] fn b() {}"}}
                flow.tests_before_updates = lambda: flow.data["edits"]
                self.assertEqual(flow.new_method_scope().scope["test_files"], ["tests/b.rs"])
                flow.cfg["quality"]["checks"] = []
                self.assertIsNone(flow.new_method_scope())
