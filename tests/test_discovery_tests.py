"""Refinement discovery ranks test files apart, so a test that asserts the request's text gets a place.

Every case runs verrun.discovery.discovery on a scratch Git repository with a src/ and tests/ layout.
A fake rg supplies matching paths so the tests run on machines with or without rg.
"""
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS / "src"))

from verrun.classification import FileRules
from verrun.discovery import discovery

REQUEST = 'Say "budget exceeded for this cart" when the total is too high'
ASSERTING = '        self.assertEqual(msg, "budget exceeded for this cart")'
ZETA = ("import unittest\n\n\nclass Zeta(unittest.TestCase):\n    def test_message(self):\n"
        "        msg = message()\n" + ASSERTING + "\n")
PLAIN = "import unittest\n"
NAMES = ("budget_limits", "cart_api", "cart_items", "cart_store", "cart_total", "cart_view", "exceeded_log",
         "total_rules", "total_view")
SOURCE = {f"src/{name}.py": "def total():\n    return 0\n" for name in NAMES}
# Today's ranking of SOURCE for REQUEST: most request words in the file name, then path.
TODAY = ["src/cart_total.py", "src/budget_limits.py", "src/cart_api.py", "src/cart_items.py", "src/cart_store.py",
         "src/cart_view.py", "src/exceeded_log.py", "src/total_rules.py"]
RULES = FileRules((".py",), (("src",),), (("tests",),), (".md",), (), ())
NO_TEST_DIRECTORIES = FileRules((".py",), (("src",),), (), (".md",), (), ())


def test_paths(paths):
    return [path for path in paths if RULES.category(path) == "test"]


class DiscoveryRanksTests(unittest.TestCase):
    def setUp(self):
        run = subprocess.run
        which = shutil.which
        self.search_inputs = {}

        def search(command, *args, **kwargs):
            if command[0] != "rg":
                return run(command, *args, **kwargs)
            pattern = re.compile(command[command.index("-e") + 1], re.IGNORECASE)
            matches = []
            for name in command[command.index("--") + 1:]:
                path = kwargs["cwd"] / name
                if path.is_symlink() or not path.is_file():
                    continue
                raw = self.search_inputs[path]
                encoding = "utf-16" if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8"
                if pattern.search(raw.decode(encoding, errors="replace")):
                    matches.append(name)
            return subprocess.CompletedProcess(command, 0 if matches else 1, "\n".join(matches), "")

        self.enterContext(patch("verrun.discovery.shutil.which",
                                side_effect=lambda name: "rg" if name == "rg" else which(name)))
        self.enterContext(patch("verrun.discovery.subprocess.run", side_effect=search))

    def scratch(self, files, links=()):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name).resolve()
        for name, text in files.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            self.search_inputs[path] = text if isinstance(text, bytes) else text.encode()
            if isinstance(text, bytes):
                path.write_bytes(text)
            else:
                path.write_text(text)
        for name, target in links:
            os.symlink(target, root / name)
        environment = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        for args in (["-c", "init.defaultBranch=main", "init", "-q"], ["add", "-A"],
                     ["-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                      "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", "commit", "-q", "-m", "fixture"]):
            subprocess.run(["git", *args], cwd=root, env=environment, check=True, capture_output=True, timeout=30)
        return root

    def discover(self, root, request=REQUEST, rules=RULES):
        cfg = {"workspace": {"files": [], "prefixes": ["src/", "tests/"]}, "file_rules": rules}
        return discovery(root, cfg, {"id": "F900"}, request)

    def test_quoted_message_brings_its_test_file_and_line(self):
        root = self.scratch({**SOURCE, "tests/test_zeta.py": ZETA})
        paths, evidence = self.discover(root)
        self.assertIn("tests/test_zeta.py", paths,
                      "[F096 regression] a test asserting the quoted message must be among the eight places")
        number = ZETA.splitlines().index(ASSERTING) + 1
        self.assertIn(f"{number}: {ASSERTING}", evidence,
                      "[F096 regression] the evidence must show the asserting line of the test file")
        self.assertLessEqual(len(paths), 8)

    def test_same_request_gives_same_paths(self):
        root = self.scratch({**SOURCE, "tests/test_a.py": ZETA, "tests/test_b.py": ZETA})
        first, _ = self.discover(root)
        second, _ = self.discover(root)
        self.assertEqual(first, second)

    def test_equal_scores_are_ordered_by_path(self):
        root = self.scratch({**SOURCE, "tests/test_b.py": ZETA, "tests/test_a.py": ZETA})
        paths, _ = self.discover(root)
        self.assertEqual(test_paths(paths), ["tests/test_a.py", "tests/test_b.py"],
                         "[F096 regression] test files with equal scores must both get a place, in path order")

    def test_rare_word_outranks_common_words(self):
        common = "# orbit lantern\n"
        files = {f"src/{name}.py": common for name in ("alpha", "bravo", "charlie", "delta", "echo", "foxtrot")}
        files.update({"tests/test_common.py": common, "tests/test_rare.py": "# quartz\n"})
        root = self.scratch(files)
        paths, _ = self.discover(root, "orbit lantern quartz")
        self.assertEqual(test_paths(paths), ["tests/test_rare.py", "tests/test_common.py"],
                         "[F096 regression] a word in one file must outweigh two words that are in almost every file")

    def test_no_matching_test_file_keeps_today(self):
        root = self.scratch({**SOURCE, "tests/test_plain.py": PLAIN})
        paths, _ = self.discover(root)
        self.assertEqual(paths, TODAY)

    def test_at_most_four_test_files_and_eight_paths(self):
        files = {**SOURCE, **{f"tests/test_cart_total_{n}.py": ZETA for n in range(1, 7)}}
        root = self.scratch(files)
        paths, _ = self.discover(root)
        self.assertEqual(len(paths), 8)
        self.assertLessEqual(len(test_paths(paths)), 4,
                             "[F096 regression] test files take at most four places while production files match")

    def test_project_without_test_directories_keeps_today(self):
        root = self.scratch({**SOURCE, "tests/test_zeta.py": ZETA})
        paths, _ = self.discover(root, rules=NO_TEST_DIRECTORIES)
        self.assertEqual(paths, TODAY)

    def test_missing_search_program_reserves_a_slot_for_the_matching_test(self):
        root = self.scratch({**SOURCE, "tests/test_zeta.py": ZETA})
        real = shutil.which
        with patch("verrun.discovery.shutil.which",
                   side_effect=lambda name, *args, **kwargs: None if name == "rg" else real(name, *args, **kwargs)):
            paths, _ = self.discover(root)
        self.assertEqual(paths, ["tests/test_zeta.py", *TODAY[:7]])

    def test_search_without_matches_keeps_today(self):
        root = self.scratch({**SOURCE, "tests/test_plain.py": PLAIN})
        paths, _ = self.discover(root, "Make the cart quieter")
        self.assertEqual(paths, ["src/cart_api.py", "src/cart_items.py", "src/cart_store.py", "src/cart_total.py",
                                 "src/cart_view.py", "src/budget_limits.py", "src/exceeded_log.py",
                                 "src/total_rules.py"])

    def test_symlinked_test_file_is_skipped(self):
        root = self.scratch({**SOURCE, "tests/test_zeta.py": ZETA}, links=[("tests/test_link.py", "test_zeta.py")])
        paths, _ = self.discover(root)
        self.assertNotIn("tests/test_link.py", paths)
        self.assertIn("tests/test_zeta.py", paths,
                      "[F096 regression] the readable test file still gets its place next to a symlinked one")
        self.assertLessEqual(len(paths), 8)

    def test_test_file_matching_only_by_name_gets_no_place(self):
        root = self.scratch({**SOURCE, "tests/test_cart_total_budget.py": PLAIN, "tests/test_zeta.py": ZETA})
        paths, _ = self.discover(root)
        self.assertNotIn("tests/test_cart_total_budget.py", paths,
                         "[F096 regression] a test file whose text holds no request word takes no place")
        self.assertEqual(paths, ["tests/test_zeta.py", *TODAY[:7]],
                         "[F096 regression] the places no matching test file takes go to production files")

    def test_name_matching_test_file_without_text_match_keeps_production(self):
        root = self.scratch({**SOURCE, "tests/test_cart_total_budget.py": PLAIN})
        paths, _ = self.discover(root)
        self.assertEqual(paths, TODAY,
                         "[F096 regression] with no test text matching, the eight are today's production files")

    def test_fifth_matching_test_file_leaves_its_place_empty(self):
        files = {"src/cart_total.py": "def total():\n    return 0\n"}
        files.update({f"tests/test_{letter}.py": ZETA for letter in "abcde"})
        root = self.scratch(files)
        paths, _ = self.discover(root)
        self.assertEqual(paths, ["tests/test_a.py", "tests/test_b.py", "tests/test_c.py", "tests/test_d.py",
                                 "src/cart_total.py"],
                         "[F096 regression] at most four test files, and no fifth one pads the unused places")

    def test_additional_matching_tests_are_inspection_hints_only(self):
        files = {**SOURCE, **{f"tests/test_{n:02}.py": ZETA for n in range(20)}}
        root = self.scratch(files)
        paths, evidence = self.discover(root)
        self.assertEqual(len(paths), 8)
        self.assertEqual(len(test_paths(paths)), 4)
        self.assertIn("tests/test_04.py", evidence)
        self.assertNotIn("tests/test_04.py", paths)
        self.assertIn("tests/test_15.py", evidence)
        self.assertNotIn("tests/test_16.py", evidence)
        self.assertEqual(evidence.count(ASSERTING), 4)

    def test_missing_search_program_still_exposes_relevant_test_hints(self):
        root = self.scratch({**SOURCE, "tests/test_zeta.py": ZETA, "tests/test_plain.py": PLAIN})
        with patch("verrun.discovery.shutil.which", return_value=None):
            paths, evidence = self.discover(root)
        self.assertEqual(paths, ["tests/test_zeta.py", *TODAY[:7]])
        self.assertIn(ASSERTING, evidence)
        self.assertNotIn("tests/test_plain.py", evidence)

    def test_oversized_search_command_falls_back_to_test_inspection(self):
        root = self.scratch({**SOURCE, "tests/test_zeta.py": ZETA})
        run = subprocess.run

        def limited(command, *args, **kwargs):
            if command[0] == "rg":
                raise OSError("Argument list too long")
            return run(command, *args, **kwargs)

        with patch("verrun.discovery.subprocess.run", side_effect=limited):
            paths, evidence = self.discover(root)
        self.assertEqual(paths, ["tests/test_zeta.py", *TODAY[:7]])
        self.assertIn(ASSERTING, evidence)

    def test_large_search_limits_argv_and_keeps_matches_from_multiple_batches(self):
        root = self.scratch({**SOURCE, "tests/test_a.py": ZETA, "tests/test_z.py": ZETA})
        names = ["tests/test_a.py", *(f"src/{'x' * 104}{i}.py" for i in range(2400)), *SOURCE, "tests/test_z.py"]
        run, batches = subprocess.run, []

        def bounded(command, *args, **kwargs):
            if command[0] != "rg":
                return run(command, *args, **kwargs)
            batches.append(command[command.index("--") + 1:])
            self.assertLess(sum(len(os.fsencode(arg)) + 1 for arg in command), 128 * 1024)
            hits = test_paths(batches[-1])
            return subprocess.CompletedProcess(command, 0 if hits else 1, "\n".join(hits), "")

        with patch("verrun.discovery.enumerate_source", return_value=(names, [])), \
                patch("verrun.discovery.subprocess.run", side_effect=bounded):
            paths, _ = self.discover(root)
        # Two searches, each over every listed file once and in order: the request words, then the names of
        # the files that matched by name.
        self.assertEqual([p for batch in batches for p in batch], names * 2)
        self.assertEqual(paths[:2], ["tests/test_a.py", "tests/test_z.py"])

    def test_listed_file_turned_into_a_pipe_is_not_read(self):
        root = self.scratch({**SOURCE, "tests/test_zeta.py": ZETA, "tests/test_pipe.py": ZETA})
        pipe = root / "tests" / "test_pipe.py"
        real = subprocess.run

        def run(*args, **kwargs):
            result = real(*args, **kwargs)
            command = args[0] if args else kwargs.get("args")
            if isinstance(command, (list, tuple)) and command and command[0] == "rg" and pipe.is_file():
                pipe.unlink()
                os.mkfifo(pipe)
            return result

        target = os.path.realpath(pipe)
        reads = []

        def refused(file):
            if isinstance(file, (str, bytes, os.PathLike)) and os.path.realpath(os.fsdecode(file)) == target:
                reads.append(os.fsdecode(file))
                raise OSError("synthetic: the replaced path is not opened")

        def guard(original):
            def wrapped(self, *args, **kwargs):
                refused(self)
                return original(self, *args, **kwargs)
            return wrapped

        real_open = open

        def guarded_open(file, *args, **kwargs):
            refused(file)
            return real_open(file, *args, **kwargs)

        with patch("verrun.discovery.subprocess.run", side_effect=run), \
                patch.object(Path, "read_text", guard(Path.read_text)), \
                patch.object(Path, "read_bytes", guard(Path.read_bytes)), \
                patch.object(Path, "open", guard(Path.open)), \
                patch("builtins.open", guarded_open):
            paths, _ = self.discover(root)
        self.assertEqual(reads, [], "discovery must not open a listed file that became a pipe")
        self.assertNotIn("tests/test_pipe.py", paths)
        self.assertEqual(test_paths(paths), ["tests/test_zeta.py"],
                         "[F096 regression] the readable matching test file gets its place, the pipe none")

    def test_tests_only_layout_admits_no_test_without_matching_text(self):
        files = {f"tests/test_cart_total_{n}.py": PLAIN for n in range(1, 7)}
        # rg reads UTF-16 with a byte order mark and lists this file; its text read as UTF-8 holds no request word.
        files["tests/test_wide.py"] = ('﻿MESSAGE = "budget exceeded for this cart"\n').encode("utf-16-le")
        root = self.scratch(files)
        paths, _ = self.discover(root)
        for n in range(1, 7):
            self.assertNotIn(f"tests/test_cart_total_{n}.py", paths,
                             "[F096 regression] a test file whose text holds no request word takes no place")
        self.assertLessEqual(len(test_paths(paths)), 4,
                             "[F096 regression] test files take at most four places")


    def test_production_hit_outside_the_context_is_not_read_again(self):
        root = self.scratch(SOURCE)
        omitted = root / "src/total_view.py"
        original = Path.read_text
        reads = []

        def record(path, *args, **kwargs):
            if path == omitted:
                reads.append(path)
            return original(path, *args, **kwargs)

        with patch.object(Path, "read_text", record):
            paths, _ = self.discover(root, rules=NO_TEST_DIRECTORIES)
        self.assertEqual(paths, TODAY)
        self.assertEqual(reads, [])

    def test_equal_weights_in_different_orders_tie_by_path(self):
        root = self.scratch({
            "src/support.py": "# common apple date\n",
            "src/other.py": "# unrelated\n",
            "tests/test_a.py": "# common apple berry\n",
            "tests/test_z.py": "# common cherry date\n",
        })
        # The two tests have the same weights in different orders (frequencies 3, 2, 1 and 3, 1, 2).
        paths, _ = self.discover(root, "common apple berry cherry date")
        self.assertEqual(test_paths(paths), ["tests/test_a.py", "tests/test_z.py"])


if __name__ == "__main__":
    unittest.main()
