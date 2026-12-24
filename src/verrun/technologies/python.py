"""The proposal for a Python project tested with unittest. Nothing here runs a command or writes a file."""
import ast
import re

from verrun.proposal_common import ROOT_FILES, array, classification, existing, header, starter_documents

__all__ = ["recognise"]
ORDER = 20
STARTER_ORDER = 10

PYTHON_BUILD_FILES = ("pyproject.toml", "setup.py", "setup.cfg", "requirements.txt", "requirements-dev.txt")
STARTER = "Python with unittest"
TEST_COMMAND = "PYTHONPATH=src python3 -m unittest discover -s tests"
# The engine's runner discovers test*.py. Besides test_*.py anywhere, these names count directly in test/ or tests/.
OTHER_TEST_NAME = re.compile(r"tests?/test([A-Z0-9][A-Za-z0-9_]*)?\.py")

# Shown only when there is more than one test file. The proposed argv itself stays serial.
PARALLEL_COMMENT = [
    '# For independent test files, insert "--jobs", "0", before "--discover" to run GREEN in parallel.',
    "# Each distinct test filename can run in a process of its own, up to one per CPU.",
    "# Keep the serial command when tests share a resource such as a database, port or file.",
]
PARALLEL_EVIDENCE = ('GREEN runs the test files one after another: verrun.toml says how to add "--jobs", "0" '
                     "to the UNITTEST argv when the files are independent")

WORDS = '''def word_count(text):
    """The number of words in text, split on white space."""
    return len(text.split())
'''

WORDS_TEST = '''import unittest

from words import word_count


class WordCountTest(unittest.TestCase):
    def test_counts_words_split_on_white_space(self):
        self.assertEqual(word_count("one two  three"), 3)


if __name__ == "__main__":
    unittest.main()
'''


def starter(project, about):
    """A small working project: the files it owns, and every file as text. Nothing is written here."""
    own = ("src/words.py", "tests/test_words.py")
    files = {"src/words.py": WORDS, "tests/test_words.py": WORDS_TEST,
             **starter_documents(project, about, "src/", "tests/", TEST_COMMAND, "build/ and __pycache__/"),
             ".gitignore": "build/\n__pycache__/\n"}
    return own, files


def _uses_unittest(text):
    """Mock helpers work with any test runner. Look for the runner or a test case instead."""
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError):
        return False
    for node in ast.walk(tree):
        if isinstance(node, ast.Import) and any(item.name == "unittest" for item in node.names):
            return True
        if isinstance(node, ast.ImportFrom) and node.module == "unittest" and not node.level:
            if any(item.name in {"TestCase", "IsolatedAsyncioTestCase", "FunctionTestCase"} for item in node.names):
                return True
        if isinstance(node, ast.ClassDef) and any(
                isinstance(base, ast.Attribute) and base.attr == "TestCase"
                and isinstance(base.value, ast.Name) and base.value.id == "unittest" for base in node.bases):
            return True
    return False


def recognise(root, names, read, project, tracked):
    named = [name for name in names if re.search(r"(^|/)test_[^/]*\.py$", name)]
    tests = named + [name for name in names if OTHER_TEST_NAME.fullmatch(name)]  # Keep the existing sample first.
    if not tests:
        return None
    folders = sorted({name.split("/")[0] for name in tests if "/" in name})
    if len(folders) != 1 or any("/" not in name for name in tests):
        return "its Python tests are not in one folder at the top of the repository"
    folder = folders[0]
    found, pytest_seen = None, False
    for name in tests[:20]:  # a sample, read in order: the first file that uses unittest settles it
        text = read(name) or ""
        if _uses_unittest(text):
            found = name
            break
        pytest_seen = pytest_seen or bool(re.search(r"^\s*(import|from)\s+pytest\b", text, re.M))
    if found is None:
        if not named:
            return None
        if pytest_seen:
            return "its tests use pytest and need a pytest configuration"
        return "its Python tests show no unittest runner or test case"
    sources = [name for name in names if name.endswith(".py") and not name.startswith(folder + "/")
               and name not in PYTHON_BUILD_FILES]
    if any("/" not in name for name in sources):
        return "it has Python modules at the top of the repository, outside any folder"
    if any(name.startswith("build/") for name in names):
        return "it keeps files in build/, where the test reports would be written"
    tops = sorted({name.split("/")[0] for name in sources})
    if not tops:
        return "it has Python tests and no Python source folder"
    path, production = ("src", ["src"]) if "src" in tops else (".", tops)
    runner = ["python3", "-B", "{engine_unittest_junit}", "--path", path, "--output"]
    parallel = PARALLEL_COMMENT if len(tests) > 1 else []
    lines = header(project) + [
        "[quality]", 'diff = ["git", "diff", "--check"]', 'build_directories = ["build", "__pycache__"]', "",
        "[quality.red]", f"argv = {array([*runner, 'build/red.xml', '{test_file}'])}", 'reports = "build/red.xml"',
        'failure_types = ["AssertionError"]', 'suite = "the name of the test file without .py"',
        'assertion = "a unittest assert method"', "example = 'self.assertEqual(0, count, \"{marker} reason\")'", "",
        "[[quality.checks]]", 'name = "UNITTEST"', *parallel,
        f"argv = {array([*runner, 'build/tests.xml', '--discover', folder])}",
        'reports = { tests = "build/tests.xml" }', "",
        "[workspace]", f"files = {array(existing(root, (*ROOT_FILES[:1], *PYTHON_BUILD_FILES, *ROOT_FILES[1:])))}",
        f"prefixes = {array([top + '/' for top in dict.fromkeys([*production, folder])])}", "",
        *classification(root, [".py"], production, [folder])]
    counted = (f"1 test file in {folder}/ that import unittest, such as {found}" if len(tests) == 1
               else f"{len(tests)} test files in {folder}/: unittest is used in {found}")
    evidence = [counted,
                f"Python source in {', '.join(top + '/' for top in production)}: imported with --path {path}",
                "the engine's own unittest runner writes the JUnit XML reports to build/, which Git must ignore"]
    if parallel:
        evidence.append(PARALLEL_EVIDENCE)
    return {"shape": "a Python project tested with unittest", "text": "\n".join(lines) + "\n", "evidence": evidence,
            "commands": [" ".join([*runner, "build/tests.xml", "--discover", folder])]}
