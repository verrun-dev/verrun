"""The facets tell what changed in the engine. Together they cover every file an approval is bound to."""
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import __version__, rules
from verrun.invariants import facets


class FacetTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.copy = Path(folder.name).resolve() / "verrun"
        shutil.copytree(rules.CONTROLLER, self.copy, ignore=shutil.ignore_patterns("__pycache__"))
        self.before = facets.facets(self.copy)

    def changed(self, name):
        path = self.copy / name
        original = path.read_bytes()
        path.write_bytes(original + b"\n# probe\n")
        after = facets.facets(self.copy)
        path.write_bytes(original)
        return {key for key in after if after[key] != self.before[key]}

    def test_the_groups_hold_every_bound_file_once(self):
        found = rules.guarded_sources()
        held = [name for names in facets.groups(found).values() for name in names]
        self.assertEqual(sorted(held), sorted(found))

    def test_every_bound_file_changes_exactly_one_code_facet(self):
        found = rules.guarded_sources(self.copy)
        evidence = set(facets.groups(found)["evidence"])
        for name in found:
            with self.subTest(file=name):
                self.assertEqual(self.changed(name), {"evidence" if name in evidence else "security"})

    def test_only_the_release_number_in_the_inert_package_header_is_metadata(self):
        header = self.copy / "__init__.py"
        source = header.read_bytes()
        newer = source.replace(__version__.encode(), b"99.1.2b7")
        self.assertNotEqual(source, newer)
        header.write_bytes(newer)
        self.assertEqual(facets.facets(self.copy), self.before)
        self.assertEqual(rules.approval_entry({}, "owner")["engine"]["version"], __version__)
        for changed in (newer + b"active = True\n", newer.replace(b"Verrun", b"Changed"),
                        newer.replace(b"99.1.2b7", b"development")):
            header.write_bytes(changed)
            self.assertNotEqual(facets.facets(self.copy)["security"], self.before["security"])
        # If the module acquires behavior even a change of version must bind.
        header.write_bytes(source + b"active = __version__\n")
        previous = facets.sources(self.copy)
        header.write_bytes(newer + b"active = __version__\n")
        self.assertNotEqual(facets.sources(self.copy), previous)

    def test_a_prompt_changes_only_the_prompt_facet(self):
        self.assertEqual(self.changed("prompts/refine.txt"), {"prompts"})

    def test_orchestration_and_presentation_change_nothing(self):
        for name in ("workflow.py", "main.py", "views.py", "initialize.py", "progress.py"):
            with self.subTest(file=name):
                self.assertEqual(self.changed(name), set())

    def test_an_unlisted_new_dependency_is_security(self):
        (self.copy / "newcomer.py").write_text("VALUE = 1\n")
        with (self.copy / "core.py").open("a") as stream:
            stream.write("\ndef late():\n    from . import newcomer\n")
        self.assertIn("newcomer.py", facets.groups(facets.sources(self.copy))["support"])
        self.before = facets.facets(self.copy)
        self.assertEqual(self.changed("newcomer.py"), {"security"})

    def test_every_listed_name_matches_a_bound_file(self):
        found = facets.sources()
        for entry in (*facets.EVIDENCE, *facets.CORE):
            with self.subTest(entry=entry):
                self.assertTrue(any(facets._named(name, (entry,)) for name in found))

    def test_engine_id_follows_the_security_facet_only(self):
        name = facets.engine_id(self.copy)
        self.assertRegex(name, r"\A[0-9a-f]{8}\Z")
        with (self.copy / "prompts/refine.txt").open("a") as stream:
            stream.write("changed\n")
        self.assertEqual(facets.engine_id(self.copy), name)
        with (self.copy / "core.py").open("a") as stream:
            stream.write("# changed\n")
        self.assertNotEqual(facets.engine_id(self.copy), name)

    def test_the_facets_import_only_the_kernel(self):
        source = (rules.CONTROLLER / "invariants/facets.py").read_bytes()
        self.assertEqual({parts[0] for parts in facets.internal_imports(source, ("invariants",)) if parts}, {"kernel"})


if __name__ == "__main__":
    unittest.main()
