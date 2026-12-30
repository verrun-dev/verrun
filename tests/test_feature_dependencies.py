"""Order and source requirements derived from what each part writes. Fixed values: no model, file or Git."""
from pathlib import Path
import subprocess
import sys
import unittest

SRC = str(Path(__file__).resolve().parents[1] / "src")
sys.path.insert(0, SRC)

from verrun import feature_plan
from verrun.features import composer, dependencies


def derive(*parts, existing=()):
    """Each part is (the earlier parts it names, the files it writes)."""
    return dependencies.derive(parts, set(existing))


def edges(links):
    return [(link.dependencies, link.requires_source) for link in links]


def document(*parts, existing=()):
    """The composer's document for parts of (depends_on, implementation files, test files)."""
    return composer._document({"requirements": [{"id": "R1", "text": "Exact sums"}], "parts": [
        {"title": f"Add step {number}", "requirements": ["R1"], "depends_on": needs, "deletes": [],
         "implementation_files": files, "test_files": tests}
        for number, (needs, files, tests) in enumerate(parts, 1)]}, set(existing))


class DependenciesTest(unittest.TestCase):
    def assert_sources_are_whole(self, parts, links):
        """The rule at run time: each required part is still the last writer of every file it wrote."""
        last, written = {}, {}
        for (_, files), link in zip(parts, links, strict=True):
            for source in link.requires_source:
                self.assertEqual({last[path] for path in written[source]}, {source}, link.id)
            self.assertLessEqual({last[path] for path in files if path in last}, set(link.requires_source), link.id)
            self.assertLessEqual(set(link.requires_source), set(link.dependencies), link.id)
            self.assertEqual(bool(link.requires_source), bool(link.dependencies), link.id)
            written[link.id] = files
            last.update(dict.fromkeys(files, link.id))

    def test_a_shared_file_orders_its_writers_and_an_existing_file_is_only_carried(self):
        links = derive(([], ["a", "old"]), ([], ["b"]), ([], ["a", "old", "c"]), existing=["old"])
        self.assertEqual([link.id for link in links], ["F001", "F002", "F003"])
        self.assertEqual(edges(links), [([], []), ([], []), (["F001"], ["F001"])])
        self.assertEqual([link.carries for link in links], [["old"], [], ["a", "old"]])

    def test_a_partly_replaced_part_is_required_through_its_later_writer(self):
        parts = ([], ["a", "b"]), ([], ["a"]), ([1], ["c"])
        links = derive(*parts)
        self.assertEqual(edges(links)[2], (["F001", "F002"], ["F002"]))
        self.assert_sources_are_whole(parts, links)

    def test_a_wholly_replaced_part_is_required_through_its_later_writer(self):
        parts = ([], ["a"]), ([], ["a"]), ([1], ["c"])
        links = derive(*parts)
        self.assertEqual(edges(links)[2], (["F001", "F002"], ["F002"]))
        self.assert_sources_are_whole(parts, links)

    def test_a_later_writer_that_is_replaced_itself_is_followed_to_the_end(self):
        parts = ([], ["a", "b"]), ([], ["a", "c"]), ([], ["c", "d"]), ([1], ["e"])
        links = derive(*parts)
        self.assertEqual(edges(links)[3], (["F001", "F002", "F003"], ["F003"]))
        self.assert_sources_are_whole(parts, links)

    def test_repeated_writes_require_only_the_latest_writer(self):
        parts = [([1] if number else [], ["registry", f"own{number}"]) for number in range(6)]
        links = derive(*parts)
        self.assertEqual([link.requires_source for link in links],
                         [[], ["F001"], ["F002"], ["F003"], ["F004"], ["F005"]])
        self.assertEqual(links[5].dependencies, ["F001", "F005"])
        self.assert_sources_are_whole(parts, links)

    def test_a_file_of_a_partly_replaced_part_cannot_be_taken_over_alone(self):
        with self.assertRaises(ValueError) as refused:
            derive(([], ["a", "b"]), ([], ["a"]), ([], ["b"]))
        self.assertRegex(str(refused.exception), r"^parts\[2\] writes a file last written by F001, but F002 has "
                                                 r"replaced another file of F001 since\. Join ")

    def test_both_ways_out_that_the_refusal_names_work(self):
        for parts in ((([], ["a", "b"]), ([], ["a", "b"])),
                      (([], ["a"]), ([], ["b"]), ([], ["a"]), ([], ["b"]))):
            with self.subTest(parts=parts):
                self.assert_sources_are_whole(parts, derive(*parts))

    def test_an_edge_that_names_no_earlier_part_is_refused(self):
        for needs in ([2], [3], [0], [-1], [99], [1, 2]):
            with self.subTest(needs=needs), self.assertRaisesRegex(
                    ValueError, r"^parts\[1\]\.depends_on must name earlier parts by number, the first part is 1$"):
                derive(([], ["a"]), (needs, ["b"]), ([], ["c"]))
        with self.assertRaisesRegex(ValueError, r"^parts\[0\]\.depends_on"):
            derive(([1], ["a"]))

    def test_the_same_edge_twice_counts_once_and_the_input_is_left_alone(self):
        parts, existing = [([], ["a"]), ([1, 1], ["b"])], {"a"}
        links = dependencies.derive(parts, existing)
        self.assertEqual(edges(links)[1], (["F001"], ["F001"]))
        self.assertEqual((parts, existing), ([([], ["a"]), ([1, 1], ["b"])], {"a"}))

    def test_sixty_files_over_six_modules_become_an_accepted_plan(self):
        modules = ("core", "store", "rates", "report", "api", "web")
        parts = []
        for number, module in enumerate(modules):
            files = [f"{module}/src/part{n}.py" for n in range(6)]
            tests = [f"{module}/tests/test_part{n}.py" for n in range(4)]
            if number:
                files.append("core/src/part0.py")  # every later module registers itself in one file of the first
            parts.append(([1] if number else [], files, tests))
        self.assertEqual(len({path for _, files, tests in parts for path in files + tests}), 60)

        made = document(*parts, existing=["core/src/part1.py"])
        planned = feature_plan.plan(made, {"core/src/part1.py"})
        self.assertEqual([part["id"] for part in planned["parts"]], [f"F{n:03}" for n in range(1, 7)])
        self.assertEqual([part["requires_source"] for part in planned["parts"]],
                         [[], ["F001"], ["F002"], ["F003"], ["F004"], ["F005"]])
        self.assertEqual(made["parts"][0]["carries"], ["core/src/part1.py"])
        self.assertEqual(made["parts"][5]["carries"], ["core/src/part0.py"])

    def test_the_composer_keeps_the_source_of_a_part_with_one_replaced_file(self):
        made = document(([], ["src/a.py", "src/b.py"], ["tests/test_a.py"]), ([], ["src/a.py"], []),
                        ([1], ["src/c.py"], ["tests/test_c.py"]))
        feature_plan.plan(made, set())
        self.assertEqual(made["parts"][2]["requires_source"], ["F002"])

    def test_the_module_loads_nothing_from_the_engine(self):
        code = (f"import runpy, sys; runpy.run_path({dependencies.__file__!r}); "
                "print([name for name in sys.modules if name.startswith('verrun')])")
        done = subprocess.run([sys.executable, "-I", "-B", "-c", code], capture_output=True, text=True, check=True)
        self.assertEqual(done.stdout.strip(), "[]")


if __name__ == "__main__":
    unittest.main()
