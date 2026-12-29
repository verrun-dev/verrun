"""Dependency advice is deterministic, bounded and never grants write scope."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import scope_dependencies as split


def layout(edges):
    return dict(modules=list(edges), module_layout=[
        dict(path=path, depends_on=deps) for path, deps in edges.items()
    ])


class DependencyOrderTest(unittest.TestCase):
    def test_transitive_dependencies_through_untouched_module_and_nested_ownership(self):
        cfg = layout({"a": ["bridge"], "bridge": ["z/core"], "z": [], "z/core": ["z"]})
        files = [f"{m}/src/{kind}/{name}" for m in ("a", "z", "z/core")
                 for kind, name in (("main", "Order.java"), ("test", "OrderTest.kt"))]
        for paths in (files, files[::-1]):
            parts = split.order(paths, set(files[1::2]), cfg, 2)
            self.assertEqual(parts, [files[2:4], files[4:], files[:2]])

    def test_module_order_beats_lexical_order_even_with_explicit_units(self):
        cfg = layout({"a": ["z"], "z": []})
        files = ["a/A.java", "z/A.java"]
        units = split.parse("## Dependencies\n- unit api: a/A.java\n- unit core: z/A.java")
        self.assertEqual(split.order(files, set(), cfg, 1, units), [[files[1]], [files[0]]])

    def test_order_new_units_and_keep_tests_with_their_implementation(self):
        lines = ["- unit api after ports, rules: A.kt, ApiIT.java",
                 "- unit ports after rules: M.kt, MTest.kt",
                 "- unit rules: Z.java, ZTest.kt, TestSupport.kt"]
        expected = [["TestSupport.kt", "Z.java", "ZTest.kt"], ["M.kt", "MTest.kt"], ["A.kt", "ApiIT.java"]]
        files = sum(expected, [])
        for sequence in (lines, lines[::-1]):
            units = split.parse("## Dependencies\n" + "\n".join(sequence) + "\n## Out of scope\nNone")
            self.assertEqual(split.order(files[::-1], {"ZTest.kt", "TestSupport.kt", "MTest.kt", "ApiIT.java"},
                                         {}, 3, units), expected)

    def test_no_guess_for_missing_module_or_missing_dependency(self):
        files = ["a/A.kt", "z/B.kt"]
        for cfg in ({}, {"modules": ["a", "z"]}, layout({"a": [], "other": []})):
            with self.assertRaises(split.Unclear):
                split.order(files, set(), cfg, 14)
        for dependency in ("unknown", "a", "b"):
            units = split.parse(f"## Dependencies\n- unit a after {dependency}: a/A.kt\n- unit b after a: z/B.kt")
            with self.assertRaises(split.Unclear):
                split.order(files, set(), {}, 14, units)

    def test_incomplete_oversize_test_only_or_duplicate_unit_cannot_be_displayed(self):
        files = ["A.kt", "B.kt", "BTest.kt"]
        for proposal in ("- unit a: A.kt", "- unit a: A.kt, B.kt\n- unit b: BTest.kt",
                         "- unit a: A.kt, B.kt, BTest.kt", "- unit a: A.kt\n- unit a: B.kt, BTest.kt",
                         "- unit a: A.kt\n- unit b: A.kt, B.kt, BTest.kt", "- unit x invalid: A.kt"):
            with self.subTest(proposal=proposal), self.assertRaises(split.Unclear):
                split.order(files, {"BTest.kt"}, {}, 2, split.parse("## Dependencies\n" + proposal))

    def test_oversized_unit_reports_its_position_and_includes_tests_in_the_limit(self):
        first = ["Source.java"]
        second = ["Other.java", "OtherTest.java", "MoreTest.java"]
        units = {"first": (first, set()), "second": (second, {"first"})}
        with self.assertRaisesRegex(split.Unclear, "Unit 2 has 3 files including 2 tests.*at most 2") as error:
            split.order(first + second, set(second[1:]), {}, 2, units)
        self.assertNotIn("Other", str(error.exception))

    def test_no_prose_as_advice(self):
        for spec in ("## Problem\n- unit a: X.java", "## Dependencies\nA depends on B.", ""):
            self.assertIsNone(split.parse(spec))

    def test_import_between_existing_java_and_kotlin_overrides_file_order(self):
        from verrun.technologies import _jvm_split
        sources = {
            "a/Controller.java": "package api;\nimport billing.Amount;\nclass Controller {}",
            "z/Amount.kt": "package billing\ndata class Amount(val price: Int)",
            "b/Amount.kt": "package other\nclass Amount",
        }
        units = split.parse("## Dependencies\n- unit api: a/Controller.java, b/Amount.kt\n- unit money: z/Amount.kt")
        edges = _jvm_split.imports(sources)
        self.assertEqual(edges, {("a/Controller.java", "z/Amount.kt")})
        self.assertEqual(split.order(list(sources), set(), {}, 2, units, edges)[0], ["z/Amount.kt"])
        sources["b/Amount.kt"] = "package billing\nclass Amount"
        with self.assertRaises(_jvm_split.AmbiguousImport):
            _jvm_split.imports(sources)

    def test_naked_mentions_and_missing_files_are_never_imports(self):
        from verrun.technologies import _jvm_split
        self.assertEqual(_jvm_split.imports({"Api.java": "package api;\n// import billing.Amount;\nAmount amount;",
                                             "Amount.kt": "package billing\nclass Amount", "New.kt": None}), set())

    def test_adjacent_dependency_layers_fit_in_two_reviewable_parts(self):
        modules = ["money", "rules", "invoice", "web"]
        cfg = layout({name: modules[max(0, i - 1):i] for i, name in enumerate(modules)})
        files = [f"{module}/src/F{i}.kt" for module in modules for i in range(7)]
        self.assertEqual(split.order(files[::-1], set(), cfg, 14), [files[:14], files[14:]])

    def test_crlf_and_aliases_keep_the_same_qualified_import_edge(self):
        from verrun.technologies import _jvm_split
        sources = {"a.kt": "package api\r\nimport billing.Amount as Price\r\nclass Controller\r\n",
                   "b.java": "package billing;\r\npublic record Amount(int value) {}\r\n"}
        self.assertEqual(_jvm_split.imports(sources), {("a.kt", "b.java")})
