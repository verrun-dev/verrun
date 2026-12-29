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
