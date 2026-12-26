"""Exercise discovery in two isolated copies of the actual engine package."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


SOURCE = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SOURCE))

from verrun.proposal import propose
from verrun.technologies import discover, maven


RECOGNISERS, STARTERS = discover()
NEXT_ORDER = max(sys.modules[fn.__module__].ORDER for fn in RECOGNISERS) + 2
EXAMPLE = '''__all__ = ["recognise"]
ORDER = __POSITION__

def recognise(root, names, read, project, tracked):
    if "example.build" in names:
        return {"shape": "example", "text": read("example.build"), "evidence": [project], "commands": []}
'''.replace("__POSITION__", str(NEXT_ORDER))

PROBE = """
import json
from pathlib import Path
import sys
from verrun import metrics, proposal
repo = Path(sys.argv[1])
names = sorted(p.name for p in repo.iterdir() if p.is_file())
found = proposal.propose(repo, names, lambda name: (repo / name).read_text(), names)
print(json.dumps([metrics.engine_identity(), found]))
"""


def files(folder):
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


class InstalledTechnologiesTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        self.original = self.root / "installed"
        self.extended = self.root / "extended"
        shutil.copytree(SOURCE / "verrun", self.original / "verrun", ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree(self.original, self.extended)
        self.technologies = self.extended / "verrun/technologies"
        self.example = self.technologies / "example.py"
        self.repo = self.root / "project"
        self.cwd = self.root / "working"
        self.other = self.root / "other"
        for directory in (self.repo, self.cwd, self.other):
            directory.mkdir()
        (self.repo / "example.build").write_text("example settings")

    def probe(self, package):
        env = {"PATH": os.environ["PATH"], "HOME": str(self.root),
               "PYTHONPATH": os.pathsep.join((str(package), str(self.other)))}
        return subprocess.run([sys.executable, "-B", "-P", "-c", PROBE, str(self.repo)],
                              cwd=self.cwd, env=env, capture_output=True, text=True, timeout=30)

    def result(self, package):
        done = self.probe(package)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def test_one_file_enables_the_proposal_in_the_same_project(self):
        self.example.write_text(EXAMPLE)
        _, before = self.result(self.original)
        _, after = self.result(self.extended)
        self.assertEqual(before, "no installed technology recognises this project's build and tests")
        self.assertEqual(after, {"shape": "example", "text": "example settings", "evidence": ["project"], "commands": []})
        self.assertEqual(files(self.extended), {**files(self.original), "verrun/technologies/example.py": EXAMPLE.encode()})

    def test_engine_identity_includes_module_content_and_relative_filename(self):
        self.example.write_text(EXAMPLE)
        first, _ = self.result(self.extended)
        self.example.write_text(EXAMPLE + "\n# revision\n")
        second, _ = self.result(self.extended)
        self.example.rename(self.technologies / "other.py")
        third, _ = self.result(self.extended)
        self.assertEqual(len({first, second, third}), 3)

    def test_engine_identity_covers_other_distributed_python_packages(self):
        before, _ = self.result(self.extended)
        nested = self.extended / "verrun/evidence/inactive.py"
        nested.write_text("# a new reader\n")
        after, _ = self.result(self.extended)
        self.assertNotEqual(before, after)
        nested.write_text("# a revised reader\n")
        self.assertNotEqual(after, self.result(self.extended)[0])

    def test_order_comes_from_modules_and_duplicate_positions_name_both_files(self):
        self.example.write_text(EXAMPLE)
        earlier = self.technologies / "zzz.py"
        earlier.write_text(EXAMPLE.replace(str(NEXT_ORDER), str(NEXT_ORDER - 1)).replace('"example"', '"earlier"'))
        self.assertEqual(self.result(self.extended)[1]["shape"], "earlier")
        earlier.write_text(EXAMPLE)
        failed = self.probe(self.extended)
        self.assertNotEqual(failed.returncode, 0)
        for part in ("example.py", "zzz.py", "ORDER", str(NEXT_ORDER)):
            self.assertIn(part, failed.stderr)

    def test_duplicate_starter_positions_name_both_files(self):
        first = STARTERS[0]
        self.example.write_text(EXAMPLE + """
STARTER = "Example"
STARTER_ORDER = __POSITION__

def starter(project, about):
    return {}, {}
""".replace("__POSITION__", str(first.STARTER_ORDER)))
        done = self.probe(self.extended)
        self.assertNotEqual(done.returncode, 0)
        for part in ("example.py", Path(first.__file__).name, "STARTER_ORDER", str(first.STARTER_ORDER)):
            self.assertIn(part, done.stderr)

    def test_no_technology_is_imported_from_project_cwd_or_pythonpath(self):
        marker = self.root / "imported"
        script = f"from pathlib import Path\nPath({str(marker)!r}).touch()\n"
        for folder in (self.repo, self.cwd, self.other):
            for subdir in ("", "technologies", "verrun/technologies"):
                place = folder / subdir
                place.mkdir(parents=True, exist_ok=True)
                for name in ("maven.py", "example.py", "other.py"):
                    (place / name).write_text(script)
        self.example.write_text(EXAMPLE)
        self.assertEqual(self.result(self.extended)[1]["shape"], "example")
        self.assertFalse(marker.exists())

    def test_a_symlink_cannot_turn_project_code_into_an_installed_module(self):
        target = self.repo / "example.py"
        target.write_text("raise AssertionError('outside file executed')\n")
        self.example.symlink_to(target)
        done = self.probe(self.extended)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("example.py", done.stderr)
        self.assertNotIn("outside file executed", done.stderr)

    def test_family_helpers_are_checked_before_the_first_recogniser_can_import_them(self):
        early = self.technologies / "aaa.py"
        early.write_text("from verrun.technologies._shared import constant\n" + EXAMPLE)
        helper = self.technologies / "_shared.py"
        helper.write_text("constant = 1\n")
        self.assertEqual(self.result(self.extended)[1]["shape"], "example")
        helper.write_text("import subprocess\n")
        self.assertIn("forbidden import subprocess", self.probe(self.extended).stderr)
        helper.unlink()
        target = self.repo / "danger.py"
        target.write_text("raise AssertionError('outside helper executed')\n")
        helper.symlink_to(target)
        done = self.probe(self.extended)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("_shared.py", done.stderr)
        self.assertNotIn("outside helper executed", done.stderr)

    def test_misnamed_recognisers_are_reported_instead_of_silently_disappearing(self):
        (self.technologies / "_accidental.py").write_text(EXAMPLE)
        done = self.probe(self.extended)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("_accidental.py", done.stderr)
        self.assertIn("recognise", done.stderr)

    def test_package_cannot_shadow_a_checked_file(self):
        self.example.write_text(EXAMPLE)
        shadow = self.technologies / "example"
        shadow.mkdir()
        (shadow / "__init__.py").write_text("raise AssertionError('shadow executed')\n")
        done = self.probe(self.extended)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("example.py", done.stderr)
        self.assertNotIn("shadow executed", done.stderr)

    def test_bad_module_is_named_and_forbidden_imports_and_writes_are_rejected(self):
        for bad in (EXAMPLE.replace("def recognise", "def missing"), EXAMPLE.replace(", tracked", ""),
                    EXAMPLE.replace(", tracked", ", tracked=None"), EXAMPLE.replace(f"ORDER = {NEXT_ORDER}", ""),
                    "import subprocess as process", "from importlib import import_module", "import another_package",
                    "from . import maven", "from builtins import __import__ as get", "__import__('sys')",
                    "def hidden():\n    import subprocess", "from pathlib import Path\nPath('x').write_text('x')",
                    "open('x')", "fn = open", "from pathlib import Path\nPath('x').open()",
                    "import os\nos.system('true')", "from os import system",
                    "if False:\n    open = True\nopen('x')"):
            with self.subTest(module=bad):
                self.example.write_text(bad)
                done = self.probe(self.extended)
                self.assertNotEqual(done.returncode, 0, done.stdout)
                self.assertIn("example.py", done.stderr)
                self.assertFalse((self.cwd / "x").exists())

    def test_ordinary_variable_names_open_and_system_are_allowed(self):
        source = '''from types import SimpleNamespace
__all__ = ["recognise"]
ORDER = __POSITION__

def _flag(open=False):
    system = "linux"
    box = SimpleNamespace(open=open, system=system)
    return box.open, box.system

def recognise(root, names, read, project, tracked):
    if "example.build" in names:
        open = True
        enabled, target = _flag(open=open)
        return {"shape": f"example:{enabled}:{target}", "text": read("example.build"),
                "evidence": [project], "commands": []}
'''.replace("__POSITION__", str(NEXT_ORDER))
        self.example.write_text(source)
        self.assertEqual(self.result(self.extended)[1]["shape"], "example:True:linux")

    def test_ambiguous_bindings_and_operation_aliases_are_rejected_without_importing(self):
        from verrun.technologies import check_source

        for source in (
            "from io import open as reader",
            "from os import open as descriptor",
            "from io import *",
            "import io as streams\nreader = streams.open",
            "from pathlib import Path\nreader = Path('sample').open",
            "import os as tools\ncommand = tools.system",
            "from os import remove as discard",
            "from types import SimpleNamespace\nbox = SimpleNamespace()\nreader = box.open",
            "from types import SimpleNamespace\nbox = SimpleNamespace(open=True)\nbox.open()",
            "if False:\n    open = True\nreader = open",
            "reader = open\nopen = True",
            "def callback(open=open):\n    return open",
            "def callback(open=False):\n    return open()",
            "def callback():\n    open = True\nreader = open",
            "class Example:\n    open = True\n    def method(self):\n        return open",
            "open = True\ndel open\nreader = open",
            "open = open",
            "from pathlib import Path\nreader = Path('sample').write_text",
            "from types import SimpleNamespace\nSimpleNamespace = factory\n"
            "box = SimpleNamespace(open=True)\nreader = box.open",
            "from types import SimpleNamespace\nbox = SimpleNamespace(open=True)\n"
            "import io as box\nreader = box.open",
        ):
            with self.subTest(source=source):
                self.example.write_text(source)
                with self.assertRaisesRegex(ValueError, r"example[.]py:.*forbidden"):
                    check_source(self.example)

    def test_nested_helpers_are_all_checked_before_the_first_import(self):
        self.example.write_text("from verrun.technologies._first import LABEL\n" + EXAMPLE)
        first = self.technologies / "_first.py"
        first.write_text("import verrun.technologies._second as second\n"
                         "raise AssertionError('first was loaded')\n")
        second = self.technologies / "_second.py"
        second.write_text("from verrun.technologies._third import LABEL as NAME\n")
        last = self.technologies / "_third.py"
        for code, reason in (("from io import open as reader", "forbidden"),
                             ("from verrun.technologies._first import LABEL", "Circular technology helper import")):
            with self.subTest(code=code):
                last.write_text(code)
                failed = self.probe(self.extended)
                self.assertNotEqual(failed.returncode, 0)
                self.assertIn(reason, failed.stderr)
                self.assertIn("_third", failed.stderr)
                self.assertNotIn("first was loaded", failed.stderr)

    def test_private_helpers_may_import_other_helpers_acyclically(self):
        (self.technologies / "_base_helper.py").write_text("LABEL = 'from-base'\n")
        (self.technologies / "_top_helper.py").write_text(
            "from verrun.technologies._base_helper import LABEL\nVALUE = LABEL + '-via-top'\n")
        self.example.write_text(
            "from verrun.technologies._top_helper import VALUE\n"
            + EXAMPLE.replace('"example"', "VALUE"))
        self.assertEqual(self.result(self.extended)[1]["shape"], "from-base-via-top")

        # Cyclic helper imports are rejected before loading any module.
        (self.technologies / "_base_helper.py").write_text(
            "from verrun.technologies._top_helper import VALUE\nLABEL = VALUE\n")
        cyclic = self.probe(self.extended)
        self.assertNotEqual(cyclic.returncode, 0)
        self.assertIn("Circular technology helper import", cyclic.stderr)

        # A helper may never import a public recogniser.
        (self.technologies / "_base_helper.py").write_text("from verrun.technologies import maven\n")
        public = self.probe(self.extended)
        self.assertNotEqual(public.returncode, 0)
        self.assertIn("_base_helper.py", public.stderr)
        self.assertIn("forbidden import", public.stderr)

    def test_maven_still_wins_in_a_repository_with_both_builds(self):
        paths = {"pom.xml": "<project/>", "src/test/java/Test.java": "class Test {}",
                 "build.gradle": "plugins { id 'java' }", "gradlew": "",
                 "gradle/wrapper/gradle-wrapper.jar": "", "gradle/wrapper/gradle-wrapper.properties": ""}
        for name, text in paths.items():
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        (self.repo / "gradlew").chmod(0o700)
        names = sorted(paths)
        expected = maven.recognise(self.repo, names, paths.get, "project", names)
        self.assertIsInstance(expected, dict)
        self.assertEqual(propose(self.repo, names, paths.get, names), expected)


if __name__ == "__main__":
    unittest.main()
