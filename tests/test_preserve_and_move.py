"""Step 3: verification = 'preserve', atomic move_block edits, test_updates.phase and single-quoted RED markers."""
from pathlib import Path
import sys
import tempfile
import textwrap
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.core import Blocked, load_config
from verrun.intake import (HEADINGS, MAX_EDIT_CHARS, MOVED_BLOCK, RefusedTestUpdate, apply_edit_contract,
                           validate_edit_changes, validate_refinement, validate_test_updates)
from verrun.rules import Rules, marker_in_message

MARK = "[preserve and move]"
SETTINGS = textwrap.dedent('''\
    schema_version = 2
    project = "demo"

    [quality]
    diff = ["git", "diff", "--check"]
    build_directories = ["build", "__pycache__"]

    [quality.red]
    argv = ["python3", "-B", "{engine_unittest_junit}", "--path", "src", "--output", "build/red.xml", "{test_file}"]
    reports = "build/red.xml"
    failure_types = ["AssertionError"]
    selector_kind = "python_module"

    [[quality.checks]]
    name = "UNITTEST"
    argv = ["python3", "-B", "{engine_unittest_junit}", "--path", "src", "--output", "build/tests.xml", "--discover", "tests"]
    reports = { tests = "build/tests.xml" }

    [workspace]
    files = ["README.md"]
    prefixes = ["src/", "tests/"]

    [classification]
    source_extensions = [".py"]
    production_directories = ["src"]
    test_directories = ["tests"]
    documentation_extensions = [".md"]
    documentation_files = ["README.md"]
    documentation_directories = []
    ''')

SPEC = "# F001 · Move helper\n\n" + "\n\n".join(f"## {heading}\n\nDetails for F001." for heading in HEADINGS) + "\n"
OLD_TEST = "import unittest\n\nclass SampleTest(unittest.TestCase):\n    def test_one(self):\n        self.assertEqual(1, 1)\n"


def make_repo(root):
    (root / "src").mkdir(exist_ok=True)
    (root / "tests").mkdir(exist_ok=True)
    (root / "src/a.py").write_text("VALUE = 1\n")
    (root / "src/b.py").write_text("OTHER = 2\n")
    (root / "tests/test_sample.py").write_text(OLD_TEST)
    (root / "README.md").write_text("# demo\n")
    cfg_path = root / "verrun.toml"
    cfg_path.write_text(SETTINGS)
    return load_config(cfg_path, include_local=False)


def refinement(**overrides):
    base = {
        "outcome": "ready",
        "title": "Move helper module",
        "risk": "normal",
        "pipeline": "standard",
        "verification": "preserve",
        "paths": ["src/a.py"],
        "test_files": [],
        "implementation_files": ["src/a.py", "src/b.py"],
        "findings": [],
        "red_suite": None,
    }
    return {**base, **overrides}


def bare_rules(cfg, task, data):
    rules = Rules.__new__(Rules)
    rules.root = None
    rules.cfg = cfg
    rules.task = task
    rules.data = data
    rules.pipeline = "standard"
    return rules


class PreserveVerificationTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        self.cfg = make_repo(self.root)

    def test_preserve_accepted_for_refactor_with_and_without_characterisation_suite(self):
        task = {"id": "F001", "kind": "refactor"}
        clean = validate_refinement(self.root, self.cfg, task, refinement(), SPEC)
        self.assertEqual(clean["verification"], "preserve", MARK)
        with_tests = validate_refinement(
            self.root, self.cfg, task,
            refinement(test_files=["tests/test_sample.py"], red_suite="tests.test_sample"), SPEC)
        self.assertEqual(with_tests["red_suite"], "tests.test_sample", MARK)
        rules = bare_rules(self.cfg, task, {"refinement": with_tests})
        scope = rules.approved_scope()
        self.assertEqual(scope["characterisation_suite"], "tests.test_sample", MARK)
        self.assertEqual(scope["red_selector"], {"kind": "python_module", "value": "tests.test_sample"}, MARK)

    def test_preserve_refused_for_non_refactor_and_for_test_updates(self):
        for kind in ("feature", "bug", "improvement"):
            with self.subTest(kind=kind), self.assertRaisesRegex(Blocked, "for refactor tasks"):
                validate_refinement(self.root, self.cfg, {"id": "F001", "kind": kind}, refinement(), SPEC)
        update = {"path": "tests/test_sample.py",
                  "before": "        self.assertEqual(1, 1)",
                  "after": "        self.assertEqual(2, 2)",
                  "reason": "Rule changed"}
        with self.assertRaisesRegex(Blocked, "changes no existing test line"):
            validate_refinement(
                self.root, self.cfg, {"id": "F001", "kind": "refactor"},
                refinement(test_files=["tests/test_sample.py"], test_updates=[update]), SPEC)

    def test_preserve_refused_for_invalid_characterisation_suite(self):
        with self.assertRaisesRegex(Blocked, "characterisation suite"):
            validate_refinement(
                self.root, self.cfg, {"id": "F001", "kind": "refactor"},
                refinement(test_files=[], red_suite="tests.test_sample"), SPEC)
        with self.assertRaisesRegex(Blocked, "exactly one approved test file"):
            validate_refinement(
                self.root, self.cfg, {"id": "F001", "kind": "refactor"},
                refinement(test_files=["tests/test_sample.py"], red_suite="tests.test_missing"), SPEC)

    def test_preserve_allows_additive_tests_without_marker_and_blocks_deletions_and_shadowing(self):
        task = {"id": "F001", "kind": "refactor", "verification": "preserve",
                "test_files": ["tests/test_sample.py"]}
        added = OLD_TEST + "\n    def test_two(self):\n        self.assertEqual(2, 2)\n"
        rules = bare_rules(self.cfg, task, {"edits": {}, "approvals": {}, "refinement": refinement(
            test_files=["tests/test_sample.py"])})
        rules.root = self.root
        rules.apply({"changes": [{"path": "tests/test_sample.py", "content": added}]}, tests=True)
        self.assertEqual(rules.data["edits"]["tests/test_sample.py"], added, MARK)

        deleted = OLD_TEST.replace("        self.assertEqual(1, 1)\n", "")
        with self.assertRaisesRegex(Blocked, "only add lines"):
            rules.apply({"changes": [{"path": "tests/test_sample.py", "content": deleted}]}, tests=True)

        shadowed = OLD_TEST + "\n    def test_one(self):\n        self.assertEqual(3, 3)\n"
        with self.assertRaisesRegex(Blocked, "defines test_one again"):
            rules.apply({"changes": [{"path": "tests/test_sample.py", "content": shadowed}]}, tests=True)


class TestUpdatePhaseAndMarkerTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        self.cfg = make_repo(self.root)

    def test_marker_in_message_handles_quotes_escapes_and_comments(self):
        self.assertTrue(marker_in_message('assertEqual(1, 2, "F001 mismatch")', "F001"), MARK)
        self.assertTrue(marker_in_message("expect(1).toBe(2) // wait", "wait") is False, MARK)
        self.assertTrue(marker_in_message("self.assertEqual(1, 2, 'F001 mismatch')", "F001"), MARK)
        self.assertTrue(marker_in_message("self.assertEqual(1, 2, 'it\\'s F001 here')", "F001"), MARK)
        self.assertFalse(marker_in_message("self.assertEqual(1, 2)  # don't break F001 in user's profile", "F001"), MARK)
        self.assertFalse(marker_in_message("assertEquals(1, 2); // can't lose F001 in owner's test", "F001"), MARK)
        self.assertFalse(marker_in_message("self.assertEqual(1, 2)  # 'F001'", "F001"), MARK)

    def test_explicit_phase_validation_and_made_before_red(self):
        update = {
            "path": "tests/test_sample.py",
            "before": "        self.assertEqual(1, 1)",
            "after": "        self.assertEqual(1, 2, '[F001 regression] changed')",
            "reason": "Rule changed",
        }
        validate_test_updates(self.root, ["tests/test_sample.py"], [{**update, "phase": "before_red"}])
        validate_test_updates(self.root, ["tests/test_sample.py"], [{**update, "phase": "before_green"}])
        with self.assertRaisesRegex(Blocked, "before_red or before_green"):
            validate_test_updates(self.root, ["tests/test_sample.py"], [{**update, "phase": "later"}])
        with self.assertRaisesRegex(RefusedTestUpdate, "before_red is only allowed"):
            validate_refinement(
                self.root, self.cfg, {"id": "F001", "kind": "feature"},
                refinement(verification="green", test_files=["tests/test_sample.py"],
                           test_updates=[{**update, "phase": "before_red"}]), SPEC)

        task = {"id": "F001", "verification": "red", "red_marker": "[F001 regression]",
                "red_suite": "tests.test_sample", "red_selector_kind": "python_module",
                "test_files": ["tests/test_sample.py"]}
        rules = bare_rules(self.cfg, task, {"refinement": {"test_updates": []}})
        self.assertTrue(rules.made_before_red({**update, "phase": "before_red"}), MARK)
        self.assertFalse(rules.made_before_red({**update, "phase": "before_green"}), MARK)
        self.assertTrue(rules.made_before_red(update), f"{MARK} single-quoted marker heuristic")

        unmarked = {**update, "after": "        self.assertEqual(1, 2)"}
        with self.assertRaisesRegex(Blocked, "requires \\[F001 regression\\] in a failure message"):
            rules.made_before_red({**unmarked, "phase": "before_red"})
        other_task = {**task, "red_suite": "tests.test_other"}
        with self.assertRaisesRegex(Blocked, "before_red is only allowed"):
            bare_rules(self.cfg, other_task, {}).made_before_red({**update, "phase": "before_red"})


class MoveBlockTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        (self.root / "src").mkdir()
        self.big_body = "".join(f"    total += {i:04d}  # step {i:04d}\n" for i in range(750))
        self.assertGreater(len(self.big_body), MAX_EDIT_CHARS + 4000)
        self.source_text = (
            "def keep():\n    return 1\n\n"
            "def moved_helper(total):\n"
            f"{self.big_body}"
            "    return total\n\n"
            "def tail():\n    return 2\n"
        )
        (self.root / "src/source.py").write_text(self.source_text)
        (self.root / "src/dest.py").write_text("HEADER = True\n\n# insert here\n")
        self.start = "def moved_helper(total):\n"
        self.end = "    return total\n"
        self.moved_block = self.start + self.big_body + self.end

    def move_change(self, **overrides):
        base = {
            "op": "move_block",
            "source_path": "src/source.py",
            "start": self.start,
            "end": self.end,
            "source_after": "from .dest import moved_helper\n",
            "path": "src/dest.py",
            "before": "# insert here\n",
            "after": f"# moved\n{MOVED_BLOCK}",
        }
        return {**base, **overrides}

    def test_moves_large_block_byte_identically_to_existing_and_new_files(self):
        allowed = ["src/source.py", "src/dest.py"]
        changes = [
            {"path": "src/source.py", "before": "def tail():\n    return 2\n",
             "after": "def tail():\n    return moved_helper(2)\n"},
            self.move_change(),
        ]
        result = apply_edit_contract(self.root, {}, changes, allowed)
        by_path = {item["path"]: item["content"] for item in result}
        self.assertIn(self.moved_block, by_path["src/dest.py"], MARK)
        self.assertNotIn(self.moved_block, by_path["src/source.py"], MARK)
        self.assertIn("from .dest import moved_helper\n", by_path["src/source.py"], MARK)
        self.assertIn("return moved_helper(2)\n", by_path["src/source.py"], MARK)
        self.assertEqual(by_path["src/dest.py"], f"HEADER = True\n\n# moved\n{self.moved_block}")

        new_result = apply_edit_contract(
            self.root, {}, [self.move_change(path="src/new_mod.py", before="", after=f'"""Moved."""\n{MOVED_BLOCK}')],
            ["src/source.py", "src/new_mod.py"])
        new_by_path = {item["path"]: item["content"] for item in new_result}
        self.assertEqual(new_by_path["src/new_mod.py"], f'"""Moved."""\n{self.moved_block}', MARK)

    def test_mixed_line_endings_and_unicode_survive_a_large_move_byte_for_byte(self):
        body = ("# blåbær\r\n" + self.big_body.replace("\n", "\r\n") + "# 終わり\n").encode()
        prefix, suffix = b"# keep\r\n", b"# tail\r\n"
        (self.root / "src/source.py").write_bytes(prefix + body + suffix)
        move = self.move_change(start="# blåbær", end="# 終わり\n", source_after="",
                                path="src/new.py", before="", after=MOVED_BLOCK)
        edits = apply_edit_contract(self.root, {}, [move], ["src/source.py", "src/new.py"])
        files = {edit["path"]: edit["content"].encode() for edit in edits}
        self.assertTrue(files["src/new.py"] == body)
        self.assertEqual(files["src/source.py"], prefix + suffix)

    def test_rejects_invalid_and_adversarial_move_blocks(self):
        allowed = ["src/source.py", "src/dest.py"]
        cases = [
            ("source out of scope", self.move_change(source_path="src/other.py"), "not a file approved"),
            ("dest out of scope", self.move_change(path="src/other.py"), "not a file approved"),
            ("same file", self.move_change(path="src/source.py"), "distinct source_path and path"),
            ("missing placeholder", self.move_change(after="# nothing here\n"), "once"),
            ("double placeholder", self.move_change(after=f"{MOVED_BLOCK}\n{MOVED_BLOCK}"), "once"),
            ("empty start", self.move_change(start=""), "non-empty start and end"),
            ("secret in glue", self.move_change(source_after="TOKEN = 'sk-" + "Q" * 16 + "'\n"), "Credential-shaped"),
            ("oversized glue", self.move_change(source_after="x" * (MAX_EDIT_CHARS + 1)), f"limit {MAX_EDIT_CHARS}"),
            ("reversed anchors", self.move_change(start=self.end, end=self.start), "anchor order"),
            ("ambiguous start", self.move_change(start="    return "), "one exact start anchor"),
            ("wrong move keys", {"op": "move_block", "path": "src/dest.py"}, "Use op='move_block'"),
        ]
        for label, change, expected in cases:
            with self.subTest(case=label), self.assertRaisesRegex(Blocked, expected):
                apply_edit_contract(self.root, {}, [change], allowed)

        # Overlapping move_block and regular edit hunk on the source file.
        overlap = [self.move_change(), {"path": "src/source.py", "before": "    total += 0001", "after": "    pass"}]
        with self.assertRaisesRegex(Blocked, "Overlapping edit hunks"):
            apply_edit_contract(self.root, {}, overlap, allowed)

        # Regular hunk with wrong keys keeps the historical error message.
        with self.assertRaisesRegex(Blocked, "Use exactly path, before and after for edits"):
            validate_edit_changes(self.root, {}, [{"path": "src/dest.py", "old": "", "new": "x"}], allowed)


if __name__ == "__main__":
    unittest.main()
