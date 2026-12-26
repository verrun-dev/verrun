"""init's proposals come from one module per technology, discovered in the installed package.

Every technology module has one public function, recognise(root, names, read, project, tracked), and imports only
the standard library, family helpers and proposal_common. propose tries them in order: the first dict wins, a sentence becomes part
of the reason, and None adds nothing. No test calls a model or runs a build.
"""
import ast
import inspect
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS / "src"))

from verrun import initialize, plugin_contract, proposal, proposal_common, proposal_runtime, technologies
from verrun.core import Blocked
from verrun.proposal import propose, propose_all

MARKER = "[F064] one module per technology:"
PACKAGE = SCRIPTS / "src" / "verrun"
PARAMETERS = ["root", "names", "read", "project", "tracked"]
DENIED = {"importlib", "subprocess", "builtins"}
FALLBACK = "no installed technology recognises this project's build and tests"
RECOGNISERS, STARTERS = technologies.discover()
TECHNOLOGY_MODULES = {Path(inspect.getfile(fn)).relative_to(PACKAGE).as_posix(): inspect.getmodule(fn)
                      for fn in RECOGNISERS}


HELPERS = {f"verrun.technologies.{path.stem}": path for path in (PACKAGE / "technologies").glob("_*.py")
           if path.name != "__init__.py"}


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


def wrong_imports(path, common_allowed, helpers=()):
    parsed, found = imports(path)
    wrong = [(level, module, names) for level, module, names in found
             if not (common_allowed and common(level, module, names))
             and not (level == 0 and module and (module in helpers or standard(module)))]
    aliased = [(level, module, names) for level, module, names in found if "__import__" in names]
    calls = [node.id for node in ast.walk(parsed)
             if isinstance(node, ast.Name) and node.id in {"__import__", "__builtins__"}]
    qualified = [ast.unparse(node) for node in ast.walk(parsed)
                 if isinstance(node, ast.Attribute) and node.attr == "__import__"]
    return wrong + aliased + calls + qualified


class TechnologyModulesTest(unittest.TestCase):
    def test_every_module_is_discovered_once_in_order(self):
        self.assertIsInstance(proposal.recognisers(), tuple, f"{MARKER} discovery returns a tuple")
        self.assertEqual(proposal.recognisers(), RECOGNISERS)
        self.assertEqual(set(TECHNOLOGY_MODULES), {path.relative_to(PACKAGE).as_posix()
                         for path in (PACKAGE / "technologies").glob("*.py") if not path.name.startswith("_")})
        order = [module.ORDER for module in TECHNOLOGY_MODULES.values()]
        self.assertEqual(order, sorted(set(order)))
        self.assertEqual(len(order), len(proposal.recognisers()))

    def test_starters_are_discovered_independently_and_recognise_their_generated_projects(self):
        expected = sorted((module for module in TECHNOLOGY_MODULES.values() if hasattr(module, "starter")),
                          key=lambda module: module.STARTER_ORDER)
        self.assertEqual(list(STARTERS), expected)
        self.assertEqual(len({module.STARTER_ORDER for module in expected}), len(expected))
        self.assertEqual([(item.module, item.STARTER, item.subject) for item in proposal_runtime.starters()],
                         [(module.__name__, module.STARTER, getattr(module, "STARTER_SUBJECT", "")) for module in expected])
        for module in STARTERS:
            with self.subTest(module=module.__name__), tempfile.TemporaryDirectory() as folder:
                subject = getattr(module, "STARTER_SUBJECT", None)
                own, files = module.starter("example", "", *([subject] if subject else []),
                                            *([()] if hasattr(module, "STARTER_QUESTIONS") else []))
                plugin_contract.validate("starter", [list(own), files])
                root = tree(Path(folder) / "example", files)
                names = [name for name in files if initialize.readable(name)]
                found = module.recognise(root, names, files.get, "example", list(files))
                proposed = propose_all(root, names, files.get, files)
                if found is None:  # a framework starter: another technology recognises the project, and only one
                    found, = proposed
                self.assertIsInstance(found, dict, str(found))
                self.assertIn(plugin_contract.validate("proposal", found), proposed)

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

    def test_only_recognisers_may_import_private_family_helpers(self):
        for name, path in HELPERS.items():
            with self.subTest(helper=path.name):
                self.assertEqual(wrong_imports(path, common_allowed=True, helpers=set(HELPERS) - {name}), [])
        for name in TECHNOLOGY_MODULES:
            with self.subTest(module=name):
                self.assertEqual(wrong_imports(PACKAGE / name, common_allowed=True, helpers=HELPERS), [],
                                 f"{MARKER} {name} imports only the standard library and checked helpers, and "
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

    def test_all_matches_are_reported_in_discovery_order(self):
        first, second = {"shape": "first"}, {"shape": "second"}
        with mock.patch.object(proposal, "recognisers", return_value=(
                lambda *args: first, lambda *args: "unsupported", lambda *args: second)):
            self.assertEqual(propose_all(self.folder, [], lambda name: None), [first, second])
        self.assertEqual(propose_all(self.folder, [], lambda name: None), FALLBACK)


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

    def test_mock_helpers_do_not_choose_the_runner(self):
        for text in ("from unittest import mock", "import unittest.mock", "from unittest.mock import patch"):
            with self.subTest(text=text):
                files = {"src/a.py": "", "tests/test_a.py": text + "\n\ndef test_a():\n    assert True\n"}
                for config in ({}, {"pytest.ini": "[pytest]\n"}):
                    names = {**files, **config}
                    matches = propose_all(self.folder, list(names), names.get)
                    self.assertEqual([item["shape"] for item in matches], ["a Python project tested with pytest"])
                    self.assertIn("python -m pytest", dict(initialize.suggestions(list(names), names)))
        for text in ("import unittest as ut", "from unittest import mock, TestCase",
                     "import unittest.mock\nclass Tests(unittest.TestCase): pass"):
            files = {"src/a.py": "", "tests/test_a.py": text}
            self.assertIn("with unittest", propose(self.folder, list(files), files.get)["shape"])


class AmbiguousProposalTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = tree(Path(folder.name).resolve(), {
            "src/calc.py": "", "pyproject.toml": '[tool.pytest.ini_options]\npythonpath = ["src"]\n',
            "tests/test_calc.py": "import unittest\nclass TestCalc(unittest.TestCase): pass\n"})
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        self.output = []
        self.shared = self.root / initialize.SHARED

    def test_accept_proposal_cannot_guess_and_displays_both_matches(self):
        with self.assertRaisesRegex(Blocked, "--accept-proposal"):
            initialize.offer_checks(self.root, None, self.output.append, accept=True)
        text = "\n".join(self.output)
        self.assertIn("1. a Python project tested with unittest", text)
        self.assertIn("2. a Python project tested with pytest", text)
        self.assertFalse(self.shared.exists())
        self.assertFalse(initialize.offer_checks(self.root, None, self.output.append))
        self.assertFalse(self.shared.exists())

    def test_only_the_selected_configuration_is_written_and_updated_with_new_documents(self):
        for response in ("", "yes", "0", "3"):
            with self.subTest(response=response):
                self.assertFalse(initialize.offer_checks(self.root, lambda _: response, self.output.append))
                self.assertFalse(self.shared.exists())
        self.assertTrue(initialize.offer_checks(self.root, lambda _: "2", self.output.append, accept=True))
        self.assertEqual(tomllib.loads(self.shared.read_text())["quality"]["checks"][0]["name"], "PYTEST")
        (self.root / "README.md").write_text("# Test\n")
        initialize.include_documents(self.root, ["README.md"], self.output.append)
        data = tomllib.loads(self.shared.read_text())
        self.assertIn("README.md", data["workspace"]["files"])
        self.assertEqual(data["quality"]["checks"][0]["name"], "PYTEST")

    def test_regular_acceptance_requires_selection_and_confirmation(self):
        answers = iter(["2", "n"])
        self.assertFalse(initialize.offer_checks(self.root, lambda _: next(answers), self.output.append))
        self.assertFalse(self.shared.exists())
        answers = iter(["1", "yes"])
        self.assertTrue(initialize.offer_checks(self.root, lambda _: next(answers), self.output.append))
        self.assertEqual(tomllib.loads(self.shared.read_text())["quality"]["checks"][0]["name"], "UNITTEST")

    def test_all_proposals_must_pass_validation_before_any_is_offered(self):
        names = initialize.candidates(self.root)
        first, second = proposal_runtime.run_proposals(self.root, names, names)
        for value in ([], [first, "reason"], [first, {**second, "passed": True}]):
            with self.assertRaises(Blocked):
                plugin_contract.validate("proposals", value)
        self.assertIn("multiple", proposal_runtime.run_proposal(self.root, names, names))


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
