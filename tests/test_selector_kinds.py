"""What each [quality.red] selector_kind means, pinned through the functions that act on it.

The four kinds are legacy (no selector_kind), jvm_class, python_module and file_path. Every expected text here is
written out, so a change of a prompt wording or of an error message fails a test in this file. No model, network
or provider CLI is used: the one suggest call goes to a recording fake, and Git runs on a temporary folder.
"""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import plugin_contract, suggest, test_selectors
from verrun.core import Blocked, git_environment, load_config, safe_path
from verrun.intake import validate_scope
from verrun.proposal_common import array, classification, header
from verrun.providers import AgentResult, ProcessResult
from verrun.test_selectors import failure_in_file, selected_failure, selector_file
from verrun.workflow_context import PromptContext
from verrun.workflow_verification import Verification

KINDS = ("legacy", "jvm_class", "python_module", "file_path")
FIXTURE = Path(__file__).resolve().parent / "fixtures/python-project"
HINT = "the fully qualified test class"
SUITE_NAME = ("the name the test report gives the suite of the new tests{hint}, never a file path, and the name of "
              "one test file without its extension is one of its dot-separated parts")
# What the refine prompt says red_suite is, and what it is when an approved line change is the RED proof.
REFINE = {
    "legacy": (SUITE_NAME, "the suite of its file"),
    "jvm_class": (SUITE_NAME, "the suite of its file"),
    "python_module": ("the Python test module name (one approved test file, dotted module or unique file stem)",
                      "the suite of its file"),
    "file_path": ("the exact repository-relative path of one approved test file", "the exact path of its file"),
}
SETTINGS = textwrap.dedent('''\
    schema_version = 2
    project = "shop"

    [quality]
    diff = ["git", "diff", "--check"]
    build_directories = ["build"]

    [quality.red]
    argv = ["widget", "test", "{test_file}", "--report", "build/red.xml"]
    reports = "build/red.xml"
    selector_kind = "file_path"
    suite = "the fully qualified test class"

    [[quality.checks]]
    name = "WIDGET"
    argv = ["widget", "test", "--report", "build/tests.xml"]
    reports = { tests = "build/tests.xml" }

    [workspace]
    files = ["widget.build"]
    prefixes = ["src/", "tests/", "spec/"]

    [classification]
    source_extensions = [".kt", ".py", ".go"]
    production_directories = ["src"]
    test_directories = ["tests", "spec"]
    documentation_extensions = [".md"]
    documentation_files = []
    documentation_directories = []
    ''')
KIND_LINE = 'selector_kind = "file_path"\n'
SUITE_LINE = 'suite = "the fully qualified test class"\n'


def settings(kind, suite=True):
    """The synthetic project's settings with one selector kind; legacy is a project that names none."""
    text = SETTINGS.replace(KIND_LINE, "" if kind == "legacy" else f'selector_kind = "{kind}"\n')
    return text if suite else text.replace(SUITE_LINE, "")


def load(text):
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "verrun.toml"
        path.write_text(text)
        return load_config(path, include_local=False)


class ConfigurationTest(unittest.TestCase):
    def test_exactly_the_four_kinds_load_and_a_project_without_one_is_legacy(self):
        for kind in KINDS:
            with self.subTest(kind=kind):
                red = load(settings(kind))["quality"]["red"]
                self.assertEqual(red.get("selector_kind", "legacy"), kind)
        self.assertNotIn("selector_kind", load(settings("legacy"))["quality"]["red"])
        self.assertEqual(load(SETTINGS.replace(KIND_LINE, 'selector_kind = "legacy"\n'))
                         ["quality"]["red"]["selector_kind"], "legacy", "legacy may also be written out")

    def test_another_kind_is_refused_by_name(self):
        for other in ('"go_package"', '"File_Path"', '""', "7", "true"):
            with self.subTest(other=other), self.assertRaises(Blocked) as refused:
                load(SETTINGS.replace(KIND_LINE, f"selector_kind = {other}\n"))
            self.assertEqual(str(refused.exception), "red: invalid selector_kind")


class Refiner(PromptContext):
    """The prompt wording of a workflow that has only its settings and its task."""

    def __init__(self, cfg):
        self.cfg, self.task = cfg, {"id": "F001"}


class RefineWordingTest(unittest.TestCase):
    def test_the_refine_prompt_describes_the_selector_of_each_kind(self):
        for kind in KINDS:
            for suite in (True, False):
                with self.subTest(kind=kind, suite=suite):
                    prompt = Refiner(load(settings(kind, suite))).refine_wording()
                    selector, update = REFINE[kind]
                    selector = selector.replace("{hint}", f" ({HINT})" if suite else "")
                    self.assertIn(f" then red_suite is {selector}. Choose GREEN ", prompt)
                    self.assertIn(f" and let red_suite be {update}: the controller ", prompt)

    def test_only_a_file_path_project_may_have_tests_in_several_top_folders(self):
        for kind in KINDS:
            with self.subTest(kind=kind):
                scope = Refiner(load(settings(kind))).scope_wording()["test_scope"]
                self.assertEqual(", all under one top folder" in scope, kind != "file_path")


class Provider:
    """Records the one prompt of verrun suggest and answers that nothing was found."""

    def __init__(self):
        self.prompts = []

    def ready(self, model, cwd):
        pass

    def invoke(self, role, model, prompt, cwd, schema):
        self.prompts.append(prompt)
        return AgentResult(ProcessResult(["codex", "exec"], 0, 0.0, "", ""),
                           {"report": "Read the code.", "suggestions": []}, model["model"], {}, None)


class SuggestWordingTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve() / "calc"
        shutil.copytree(FIXTURE, self.root, ignore=shutil.ignore_patterns("build", "__pycache__", "local"))
        for arguments in (["init", "-q", "-b", "main"], ["config", "user.name", "Owner"],
                          ["config", "user.email", "owner@example.invalid"], ["config", "gc.auto", "0"],
                          ["add", "-A"], ["commit", "-qm", "calc"]):
            subprocess.check_output(["git", "-c", "core.fsmonitor=false", *arguments], cwd=self.root,
                                    env=git_environment(), stderr=subprocess.STDOUT)

    def selector(self, kind, suite):
        """The selector the suggest prompt names for a project of this kind, with or without [quality.red] suite."""
        cfg = load_config(self.root / ".verrun/verrun.toml", include_local=False)
        red = cfg["quality"]["red"]
        if kind != "legacy":
            red["selector_kind"] = kind
        if not suite:
            del red["suite"]
        provider = Provider()
        with redirect_stdout(StringIO()):
            found = suggest.search(self.root, cfg, safe_path(self.root, cfg["verrun"]["local_directory"]), provider,
                                   None, suggest.arguments(self.root, cfg, None, None))
        self.assertIsNone(found["failure"])
        prompt, = provider.prompts
        return prompt.rpartition(" The RED selector is ")[2].partition("\n")[0]

    def test_the_suggest_prompt_names_the_selector_of_each_kind(self):
        named = "the name of the test file without .py"  # [quality.red] suite of the fixture
        for kind in KINDS:
            path = kind == "file_path"
            with self.subTest(kind=kind):
                self.assertEqual(self.selector(kind, suite=True),
                                 "the repository-relative test file path." if path else f"{named}.")
                self.assertEqual(self.selector(kind, suite=False),
                                 "the repository-relative test file path." if path
                                 else "the configured RED suite name.")


class IntakeTest(unittest.TestCase):
    """validate_scope on a synthetic project: what red_suite must be for each kind, and what it says otherwise."""

    NAMED = "RED requires a named test suite, and test files in one configured module or top folder"
    PATH = "RED requires the path of one approved test file"
    ONE_FILE = "RED needs exactly one approved test file that holds the suite"

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        for name, text in (("src/Calc.kt", "package com.example\n"),
                           ("tests/CalcTest.kt", "package com.example\n\nclass CalcTest\n"),
                           ("tests/test_calc.py", "import unittest\n"),
                           ("spec/test_other.py", "import unittest\n")):
            (self.root / name).parent.mkdir(exist_ok=True)
            (self.root / name).write_text(text)

    def scope(self, kind, suite, tests=("tests/CalcTest.kt",), verification="red"):
        validate_scope(self.root, load(settings(kind)),
                       {"paths": [], "implementation_files": ["src/Calc.kt"], "test_files": list(tests),
                        "verification": verification, "red_suite": suite})

    def refused(self, kind, suite, **more):
        with self.assertRaises(Blocked) as refused:
            self.scope(kind, suite, **more)
        return str(refused.exception)

    def test_a_file_path_selector_is_the_path_of_an_approved_test_file(self):
        both = ("tests/CalcTest.kt", "spec/test_other.py")
        self.scope("file_path", "tests/CalcTest.kt")
        self.scope("file_path", "spec/test_other.py", tests=both)  # several top folders are allowed
        for suite in ("com.example.CalcTest", "CalcTest", "tests/Missing.kt", None, 7):
            with self.subTest(suite=suite):
                self.assertEqual(self.refused("file_path", suite, tests=both), self.PATH)
        self.assertEqual(self.refused("file_path", "CalcTest", verification="preserve"),
                         "A characterisation suite requires the path of one approved test file")

    def test_the_other_kinds_take_a_name_and_tests_in_one_top_folder(self):
        for kind in ("legacy", "jvm_class", "python_module"):
            with self.subTest(kind=kind):
                self.scope(kind, "test_calc", tests=("tests/test_calc.py",))
                for suite in ("tests/test_calc.py", "test-calc", "t", "", None, 7):
                    self.assertEqual(self.refused(kind, suite, tests=("tests/test_calc.py",)), self.NAMED)
                self.assertEqual(self.refused(kind, "test_calc", tests=("tests/test_calc.py", "spec/test_other.py")),
                                 self.NAMED)
                self.assertEqual(self.refused(kind, "t", tests=("tests/test_calc.py",), verification="preserve"),
                                 "A characterisation suite requires a named test suite, and test files in one "
                                 "configured module or top folder")
                self.assertTrue(self.refused(kind, "tests.test_missing", tests=("tests/test_calc.py",))
                                .startswith(f"{self.ONE_FILE} tests.test_missing:"))

    def test_a_python_module_selector_is_the_dotted_module_or_the_file_stem(self):
        self.scope("python_module", "tests.test_calc", tests=("tests/test_calc.py",))
        self.scope("python_module", "test_calc", tests=("tests/test_calc.py",))
        self.assertTrue(self.refused("python_module", "other.test_calc", tests=("tests/test_calc.py",))
                        .startswith(self.ONE_FILE))
        # The last part of a dotted name is enough for the kinds that name a suite.
        self.scope("legacy", "other.test_calc", tests=("tests/test_calc.py",))
        self.scope("jvm_class", "other.test_calc", tests=("tests/test_calc.py",))

    def test_only_a_suite_name_must_be_the_one_the_file_declares(self):
        declared = "com.example.CalcTest"
        for kind in ("legacy", "jvm_class"):
            with self.subTest(kind=kind):
                self.scope(kind, declared)
                self.assertEqual(self.refused(kind, "CalcTest"),
                                 f"RED suite must be the full name of the test suite: {declared}")
                self.assertEqual(self.refused(kind, "other.CalcTest", verification="preserve"),
                                 f"Characterisation suite must be the full name of the test suite: {declared}")
        # A file stem that is no declared name: the package line of the file is not looked at.
        self.scope("python_module", "CalcTest")
        self.scope("python_module", "tests.CalcTest")
        self.scope("file_path", "tests/CalcTest.kt")

    def test_a_line_changed_before_red_is_in_the_file_the_selector_names(self):
        update = {"path": "tests/test_calc.py", "before": "import unittest", "after": "import unittest  # x",
                  "reason": "the requirement", "phase": "before_red"}
        both = ("tests/test_calc.py", "tests/CalcTest.kt")
        message = "tests/test_calc.py: phase before_red is only allowed for the RED test file on verification red"
        for kind, own, other in (("legacy", "test_calc", "com.example.CalcTest"),
                                 ("jvm_class", "test_calc", "com.example.CalcTest"),
                                 ("python_module", "tests.test_calc", "tests.CalcTest"),
                                 ("file_path", "tests/test_calc.py", "tests/CalcTest.kt")):
            with self.subTest(kind=kind):
                detail = {"paths": [], "implementation_files": ["src/Calc.kt"], "test_files": list(both),
                          "verification": "red", "test_updates": [update]}
                cfg = load(settings(kind))
                validate_scope(self.root, cfg, dict(detail, red_suite=own))
                with self.assertRaises(Blocked) as refused:
                    validate_scope(self.root, cfg, dict(detail, red_suite=other))
                self.assertEqual(str(refused.exception), message)


class MatchingTest(unittest.TestCase):
    def test_a_jvm_class_in_a_maven_module(self):
        path, other = "shop/src/test/java/com/example/CalcTest.java", "billing/src/test/java/com/example/CalcTest.java"
        suite = "com.example.CalcTest"
        self.assertTrue(selector_file(suite, path, "jvm_class"))
        self.assertTrue(selector_file("CalcTest", path, "jvm_class"))
        self.assertFalse(selector_file(path, path, "jvm_class"))
        self.assertFalse(selector_file("com.example.OrderTest", path, "jvm_class"))
        failure = {"suite": suite, "class": suite, "module": "shop", "test": "adds"}
        nested = dict(failure, **{"class": f"{suite}$Edge"})
        self.assertTrue(failure_in_file(failure, path, "jvm_class"))
        self.assertTrue(failure_in_file(nested, path, "jvm_class"))
        self.assertFalse(failure_in_file(failure, other, "jvm_class"))
        task = {"test_files": [path, other], "red_suite": suite}
        self.assertFalse(selected_failure(task, failure, "jvm_class"), "two files hold the suite")
        task = {"test_files": [path], "red_suite": suite}
        self.assertTrue(selected_failure(task, failure, "jvm_class"))
        self.assertTrue(selected_failure(task, nested, "jvm_class"))
        self.assertFalse(selected_failure(task, dict(failure, **{"class": "other.CalcTest"}), "jvm_class"),
                         "the class of the report is the whole selector, not only its last part")
        self.assertFalse(selected_failure(task, dict(failure, module="billing"), "jvm_class"))

    def test_legacy_compares_the_reported_suite_with_the_selector(self):
        path, suite = "shop/src/test/kotlin/com/example/CalcTest.kt", "com.example.CalcTest"
        failure = {"suite": suite, "module": "shop", "test": "adds"}
        task = {"test_files": [path], "red_suite": suite}
        self.assertTrue(selector_file(suite, path))
        self.assertTrue(selected_failure(task, failure, "legacy"))
        self.assertFalse(selected_failure(task, dict(failure, suite="CalcTest"), "legacy"))
        self.assertFalse(selected_failure(task, dict(failure, module="billing"), "legacy"))
        self.assertTrue(selected_failure({"red_suite": suite}, {"suite": suite, "test": "adds"}, "legacy"),
                        "a task from before test files were saved, and a report without a module")

    def test_a_file_path_in_a_go_package(self):
        path, other = "internal/cart/cart_test.go", "internal/cart/fee_test.go"
        self.assertTrue(selector_file(path, path, "file_path"))
        self.assertFalse(selector_file("cart_test", path, "file_path"))
        self.assertFalse(selector_file("internal.cart.cart_test", path, "file_path"))
        failure = {"suite": "example.com/shop/internal/cart", "class": "example.com/shop/internal/cart",
                   "origin": f"{path}::TestFee", "test": "TestFee"}
        self.assertTrue(failure_in_file(failure, path, "file_path"))
        self.assertFalse(failure_in_file(failure, other, "file_path"))
        self.assertTrue(failure_in_file({"class": "internal.cart.cart_test.Suite"}, path, "file_path"),
                        "without an origin the dotted path of the file decides")
        self.assertFalse(failure_in_file({"class": "cart_test"}, path, "file_path"))
        task = {"test_files": [path, other], "red_suite": path}
        self.assertTrue(selected_failure(task, failure, "file_path"))
        self.assertFalse(selected_failure(dict(task, red_suite=other), failure, "file_path"))
        self.assertFalse(selected_failure(dict(task, red_suite="cart_test"), failure, "file_path"))
        in_module = dict(failure, module="internal", origin="cart/cart_test.go::TestFee")
        self.assertTrue(selected_failure(task, in_module, "file_path"))
        self.assertFalse(selected_failure(task, dict(in_module, module="cmd"), "file_path"))

    def test_a_python_module(self):
        path = "tests/test_calc.py"
        for selector in ("tests.test_calc", "test_calc"):
            self.assertTrue(selector_file(selector, path, "python_module"))
        for selector in (path, "other.test_calc", "tests.test_calc.CalcTest"):
            self.assertFalse(selector_file(selector, path, "python_module"))
        failure = {"suite": "tests.test_calc.CalcTest", "class": "tests.test_calc.CalcTest", "test": "test_adds"}
        self.assertTrue(failure_in_file(failure, path, "python_module"))
        self.assertTrue(failure_in_file({"suite": "test_calc"}, path, "python_module"))
        self.assertFalse(failure_in_file({"suite": "test_calc"}, path, "file_path"),
                         "only a Python module is also known by its file stem")
        self.assertFalse(failure_in_file({"suite": "tests.test_calculator.CalcTest"}, path, "python_module"))
        task = {"test_files": [path, "tests/test_other.py"], "red_suite": "test_calc"}
        self.assertTrue(selected_failure(task, failure, "python_module"))
        self.assertFalse(selected_failure(dict(task, red_suite="test_other"), failure, "python_module"))


class Candidate(Verification):
    """A task with one test file and no selector of its own: the engine derives the selector from the file."""

    def __init__(self, root, path, kind):
        self.root, self.data = root, {"edits": {}}
        self.task = {"test_files": [path], **({"red_selector_kind": kind} if kind else {})}


class DerivedSelectorTest(unittest.TestCase):
    def test_an_edited_selector_needs_neither_a_scratch_folder_nor_a_write_to_the_worktree(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path = "CalcTest.kt"
            original = "package before\n"
            (root / path).write_text(original)
            flow = Candidate(root, path, "jvm_class")
            flow.data["edits"][path] = "package after\n"
            with patch.object(tempfile, "TemporaryDirectory", side_effect=PermissionError("read only")):
                self.assertEqual(flow.tests_first_suite(), ("after.CalcTest", "file"))
                self.assertEqual(Candidate(root, path, "jvm_class").tests_first_suite(), ("before.CalcTest", "file"))
            self.assertEqual((root / path).read_text(), original)
            (root / "link.kt").symlink_to(path)
            for invalid in ("../escape.kt", "link.kt"):
                unsafe = Candidate(root, invalid, "file_path")
                unsafe.data["edits"][invalid] = ""
                self.assertEqual(unsafe.tests_first_suite(), (None, None))

    def test_the_selector_of_one_test_file_is_its_path_or_its_declared_name_or_its_stem(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "tests").mkdir()
            (root / "tests/CalcTest.kt").write_text("package com.example\n\nclass CalcTest\n")
            (root / "tests/test_calc.py").write_text("import unittest\n")
            for kind in (None, *KINDS):
                with self.subTest(kind=kind):
                    path = kind == "file_path"
                    self.assertEqual(Candidate(root, "tests/CalcTest.kt", kind).tests_first_suite(),
                                     ("tests/CalcTest.kt" if path else "com.example.CalcTest", "file"))
                    self.assertEqual(Candidate(root, "tests/test_calc.py", kind).tests_first_suite(),
                                     ("tests/test_calc.py" if path else "test_calc", "file"))
                    self.assertEqual(Candidate(root, "tests/missing.py", kind).tests_first_suite(), (None, None))


def recognise(root, names, read, project, tracked):
    """A synthetic technology module: all it says about the RED selector is the name of a kind in its settings."""
    if "widget.build" not in names:
        return None
    green = ["widget", "test", "--report", "build/tests.xml"]
    lines = header(project) + [
        "[quality]", 'diff = ["git", "diff", "--check"]', 'build_directories = ["build"]', "",
        "[quality.red]", f"argv = {array(['widget', 'test', '{test_file}', '--report', 'build/red.xml'])}",
        'reports = "build/red.xml"', 'selector_kind = "file_path"',
        'suite = "the repository-relative widget test file"', "",
        "[[quality.checks]]", 'name = "WIDGET"', f"argv = {array(green)}", 'reports = { tests = "build/tests.xml" }',
        "", "[workspace]", 'files = ["widget.build"]', 'prefixes = ["src/", "tests/"]', "",
        *classification(root, [".widget"], ["src"], ["tests"])]
    return {"shape": "a widget project", "text": "\n".join(lines) + "\n",
            "evidence": ["widget.build"], "commands": [" ".join(green)]}


class TechnologyTest(unittest.TestCase):
    def proposal(self):
        with tempfile.TemporaryDirectory() as folder:
            return recognise(Path(folder), ["widget.build"], lambda name: "", "shop", None)

    def test_a_technology_names_a_kind_as_data_and_the_controller_validates_it(self):
        proposal = self.proposal()
        self.assertEqual(plugin_contract.validate("proposal", proposal), proposal)
        red = load(proposal["text"])["quality"]["red"]
        self.assertEqual(red["selector_kind"], "file_path")
        self.assertEqual(test_selectors.suggest_selector(red), "the repository-relative test file path")
        self.assertEqual(test_selectors.refine_selectors(red), REFINE["file_path"])

    def test_a_technology_cannot_name_a_kind_the_engine_does_not_define(self):
        proposal = self.proposal()
        text = proposal["text"].replace('selector_kind = "file_path"', 'selector_kind = "widget_case"')
        self.assertNotEqual(text, proposal["text"])
        with self.assertRaises(Blocked) as refused:
            plugin_contract.validate("proposal", dict(proposal, text=text))
        self.assertEqual(str(refused.exception), "red: invalid selector_kind")


class OneSourceTest(unittest.TestCase):
    def test_the_settings_accept_exactly_the_kinds_test_selectors_defines(self):
        self.assertEqual(tuple(test_selectors.SELECTOR_KINDS), KINDS)
        for kind in test_selectors.SELECTOR_KINDS:
            with self.subTest(kind=kind):
                red = load(SETTINGS.replace(KIND_LINE, f'selector_kind = "{kind}"\n'))["quality"]["red"]
                self.assertIs(test_selectors.selector_kind(red), test_selectors.SELECTOR_KINDS[kind])
        self.assertIs(test_selectors.selector_kind({}), test_selectors.SELECTOR_KINDS["legacy"])

    def test_a_fifth_kind_is_one_entry_for_settings_prompts_and_intake(self):
        """What a maintainer adds in test_selectors.py reaches every module that asks it. The matching of a kind
        is the other half and stays code: without a rule of its own, a name is matched as a suite name is."""
        fifth = test_selectors.SelectorKind("the widget case name", "the case of its file", suggest="a widget case")
        with self.assertRaises(Blocked):
            load(settings("widget_case"))
        with patch.dict(test_selectors.SELECTOR_KINDS, {"widget_case": fifth}):
            cfg = load(settings("widget_case"))
            prompt = Refiner(cfg).refine_wording()
            self.assertIn(" then red_suite is the widget case name. Choose GREEN ", prompt)
            self.assertIn(" and let red_suite be the case of its file: the controller ", prompt)
            self.assertEqual(test_selectors.suggest_selector(cfg["quality"]["red"]), "a widget case")
            with tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                for name in ("src/Calc.kt", "tests/CalcTest.kt"):
                    (root / name).parent.mkdir()
                    (root / name).write_text("package com.example\n")
                detail = {"paths": [], "implementation_files": ["src/Calc.kt"], "test_files": ["tests/CalcTest.kt"],
                          "verification": "red", "red_suite": "CalcTest"}
                validate_scope(root, cfg, detail)  # no declared name is asked for: the entry does not say so
                with self.assertRaisesRegex(Blocked, "RED requires a named test suite"):
                    validate_scope(root, cfg, dict(detail, red_suite="tests/CalcTest.kt"))
                self.assertEqual(Candidate(root, "tests/CalcTest.kt", "widget_case").tests_first_suite(),
                                 ("com.example.CalcTest", "file"))
        with self.assertRaises(Blocked):
            load(settings("widget_case"))


if __name__ == "__main__":
    unittest.main()
