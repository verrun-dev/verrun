"""init's proposals come from one module per technology, discovered in the installed package.

Every technology module has one public function, recognise(root, names, read, project, tracked), and imports only
the standard library and proposal_common. propose tries them in order: the first dict wins, a sentence becomes part
of the reason, and None adds nothing. No test calls a model or runs a build.
"""
import ast
import inspect
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS / "src"))

from verrun import proposal, proposal_common
from verrun.technologies import gradle as proposal_gradle, maven as proposal_maven, python as proposal_python, pytest as proposal_pytest
from verrun.proposal import propose

MARKER = "[F064] one module per technology:"
PACKAGE = SCRIPTS / "src" / "verrun"
PARAMETERS = ["root", "names", "read", "project", "tracked"]
DENIED = {"importlib", "subprocess", "builtins"}
FALLBACK = ("it is neither a Maven project, a Gradle project with the wrapper, nor a Python project tested with "
            "unittest")
TECHNOLOGY_MODULES = {"technologies/maven.py": proposal_maven, "technologies/python.py": proposal_python,
                      "technologies/gradle.py": proposal_gradle, "technologies/pytest.py": proposal_pytest}


def tree(root, files):
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return root


def proposal_for(root):
    names = sorted(str(path.relative_to(root)) for path in root.rglob("*") if path.is_file())
    return propose(root, names, lambda name: (root / name).read_text(), names)


def imports(path):
    """Every import in a module, also one inside a function, as (level, module, names), and the parsed module."""
    parsed = ast.parse(path.read_text(), filename=str(path))
    found = []
    for node in ast.walk(parsed):
        if isinstance(node, ast.Import):
            found += [(0, alias.name, [alias.name]) for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            found.append((node.level, node.module, [alias.name for alias in node.names]))
    return parsed, found


def standard(module):
    top = module.split(".")[0]
    return top in sys.stdlib_module_names and top not in DENIED


def common(level, module, names):
    if level == 1 and module == "proposal_common":
        return True
    if level == 1 and module is None and set(names) == {"proposal_common"}:
        return True
    return level == 0 and module == "verrun.proposal_common"


def wrong_imports(path, common_allowed):
    parsed, found = imports(path)
    wrong = [(level, module, names) for level, module, names in found
             if not (common_allowed and common(level, module, names))
             and not (level == 0 and module and standard(module))]
    aliased = [(level, module, names) for level, module, names in found if "__import__" in names]
    calls = [node.id for node in ast.walk(parsed)
             if isinstance(node, ast.Name) and node.id in {"__import__", "__builtins__"}]
    qualified = [ast.unparse(node) for node in ast.walk(parsed)
                 if isinstance(node, ast.Attribute) and node.attr == "__import__"]
    return wrong + aliased + calls + qualified


class TechnologyModulesTest(unittest.TestCase):
    def test_technologies_are_maven_python_pytest_gradle_in_that_order(self):
        self.assertIsInstance(proposal.recognisers(), tuple, f"{MARKER} discovery returns a tuple")
        self.assertEqual(proposal.recognisers(),
                         (proposal_maven.recognise, proposal_python.recognise, proposal_pytest.recognise, proposal_gradle.recognise),
                         f"{MARKER} discovery lists Maven, Python, pytest and Gradle, in that order")

    def test_every_recognise_has_the_same_five_parameters(self):
        for module in TECHNOLOGY_MODULES.values():
            with self.subTest(module=module.__name__):
                parameters = inspect.signature(module.recognise).parameters
                self.assertEqual(list(parameters), PARAMETERS,
                                 f"{MARKER} {module.__name__}.recognise takes root, names, read, project, tracked")
                self.assertEqual([name for name, given in parameters.items()
                                  if given.default is not inspect.Parameter.empty], [],
                                 f"{MARKER} {module.__name__}.recognise gives no parameter a default")

    def test_recognise_is_the_only_public_name(self):
        for module in TECHNOLOGY_MODULES.values():
            with self.subTest(module=module.__name__):
                self.assertEqual(module.__all__, ["recognise"],
                                 f"{MARKER} {module.__name__} makes recognise its only public name")
                self.assertTrue(callable(module.recognise), f"{MARKER} {module.__name__}.recognise is a function")

    def test_technology_modules_import_only_the_standard_library_and_proposal_common(self):
        for name in TECHNOLOGY_MODULES:
            with self.subTest(module=name):
                self.assertEqual(wrong_imports(PACKAGE / name, common_allowed=True), [],
                                 f"{MARKER} {name} imports only the standard library and proposal_common, and "
                                 "neither importlib, subprocess, builtins nor __import__ under any name")

    def test_proposal_common_imports_only_the_standard_library(self):
        self.assertTrue(callable(proposal_common.array), f"{MARKER} proposal_common holds the shared helpers")
        self.assertEqual(wrong_imports(PACKAGE / "proposal_common.py", common_allowed=False), [],
                         f"{MARKER} proposal_common imports no technology module, not proposal and nothing by name")

    def test_proposal_scans_no_folder(self):
        _, found = imports(PACKAGE / "proposal.py")
        scanning = [module for level, module, _ in found if level == 0 and module
                    and module.split(".")[0] in {"importlib", "pkgutil", "os", "glob"}]
        self.assertEqual(scanning, [], f"{MARKER} proposal.py delegates discovery and scans no folder")


class ProposeOrderTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name).resolve()

    def run_with(self, *technologies, **given):
        with mock.patch.object(proposal, "recognisers", return_value=technologies):
            return propose(self.folder, ["README.md"], lambda name: "", **given)

    def test_a_dict_first_is_what_propose_returns(self):
        root = self.folder / "my repo!"
        root.mkdir()
        expected = {"shape": "a fake project", "text": "", "evidence": [], "commands": []}
        calls = []
        names = ["README.md", "src/a.py"]
        tracked = ["README.md", "src/a.py", "lib/a.jar"]

        def read(name):
            return ""

        def first(root, names, read, project, tracked):
            calls.append((root, names, read, project, tracked))
            return expected

        def never(root, names, read, project, tracked):
            self.fail(f"{MARKER} nothing after a dict is tried")

        with mock.patch.object(proposal, "recognisers", return_value=(first, never)):
            found = propose(str(root), names, read, tracked)
            self.assertIs(found, expected, f"{MARKER} propose returns the dict of the first technology")
            self.assertEqual(len(calls), 1, f"{MARKER} the first technology is asked once")
            given_root, given_names, given_read, project, given_tracked = calls[0]
            self.assertIsInstance(given_root, Path, f"{MARKER} recognise gets root as a Path")
            self.assertEqual(given_root, root, f"{MARKER} recognise gets the repository's folder")
            self.assertIs(given_names, names, f"{MARKER} recognise gets the names propose got")
            self.assertIs(given_read, read, f"{MARKER} recognise gets the read propose got")
            self.assertEqual(project, "my-repo", f"{MARKER} recognise gets the project named after the folder")
            self.assertIs(given_tracked, tracked, f"{MARKER} recognise gets the tracked propose got")
            calls.clear()
            propose(root, names, read)
            self.assertIsNone(calls[0][4], f"{MARKER} without tracked, recognise gets None")

    def test_a_sentence_lets_the_next_one_be_tried_and_joins_the_reason(self):
        found = self.run_with(lambda *given: "first reason", lambda *given: "second reason")
        self.assertEqual(found, "first reason; second reason",
                         f"{MARKER} each sentence becomes part of the reason, in order")
        expected = {"shape": "a fake project", "text": "", "evidence": [], "commands": []}
        found = self.run_with(lambda *given: "first reason", lambda *given: expected)
        self.assertIs(found, expected, f"{MARKER} after a sentence the next technology can still propose")

    def test_none_adds_nothing_to_the_reason(self):
        self.assertEqual(self.run_with(lambda *given: None, lambda *given: "only reason"), "only reason",
                         f"{MARKER} None adds nothing before a sentence")
        self.assertEqual(self.run_with(lambda *given: "a", lambda *given: None, lambda *given: "b"), "a; b",
                         f"{MARKER} None adds nothing between sentences")
        self.assertEqual(self.run_with(lambda *given: None, lambda *given: None), FALLBACK,
                         f"{MARKER} with no sentence at all the fallback sentence is the reason")


class ProposeExamplesTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name).resolve()
        self.files = {"src/test/java/AppTest.java": "class AppTest {}\n", "src/a/__init__.py": "",
                      "tests/test_a.py": "import unittest\n"}

    def test_maven_wins_over_a_python_unittest_layout(self):
        found = proposal_for(tree(self.folder / "both", {"pom.xml": "<project></project>\n", **self.files}))
        self.assertIsInstance(found, dict, f"{MARKER} a pom.xml beside Python tests still gets a proposal: {found}")
        self.assertEqual(found["shape"], "a Maven project", f"{MARKER} Maven is tried before Python")

    def test_python_unittest_without_a_pom(self):
        found = proposal_for(tree(self.folder / "python", self.files))
        self.assertIsInstance(found, dict, f"{MARKER} a Python unittest layout gets a proposal: {found}")
        self.assertEqual(found["shape"], "a Python project tested with unittest",
                         f"{MARKER} without a pom.xml the Python proposal is made")

    def test_nothing_recognised_gives_the_fallback_sentence(self):
        self.assertEqual(propose(self.folder, [], lambda name: None), FALLBACK,
                         f"{MARKER} a repository that fits none of them gets the fallback sentence")


class TechnologiesDocumentTest(unittest.TestCase):
    def test_document_is_short_and_covers_its_topics(self):
        text = (SCRIPTS / "docs" / "TECHNOLOGIES.md").read_text()
        self.assertLessEqual(len(text.splitlines()), 60, f"{MARKER} docs/TECHNOLOGIES.md has at most 60 lines")
        for word in ("TECHNOLOGIES", "recognise", "proposal_common", "RED", "pytest"):
            with self.subTest(word=word):
                self.assertIn(word, text, f"{MARKER} docs/TECHNOLOGIES.md mentions {word}")

    def test_guide_links_to_it_in_one_line(self):
        lines = (SCRIPTS / "docs" / "guide.md").read_text().splitlines()
        self.assertEqual(len([line for line in lines if "TECHNOLOGIES.md" in line]), 1,
                         f"{MARKER} docs/guide.md links to TECHNOLOGIES.md in one line")


if __name__ == "__main__":
    unittest.main()
