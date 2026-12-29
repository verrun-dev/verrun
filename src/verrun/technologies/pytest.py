"""Opt-in proposal for a project whose own pytest runner writes xunit2 XML."""
import ast
import configparser
import re
import tomllib

from verrun.proposal_common import ROOT_FILES, starter_documents
from verrun.technologies._python import auxiliary_tests, imports, parse, test_layout
from verrun.technologies._python_adapter import GREEN_REPORT, RED_REPORT, PythonProject, propose

__all__ = ["recognise"]
ORDER = 25
STARTER_ORDER = 25
STARTER = "Python with pytest"
BUILD_FILES = ("pyproject.toml", "pytest.ini", "setup.cfg", "tox.ini", "setup.py",
               "requirements.txt", "requirements-dev.txt", "pytest.toml")
ALWAYS_SELECTS = ("pytest.toml", "pytest.ini")
INI_SECTIONS = {"pytest.ini": ("pytest",), "setup.cfg": ("tool:pytest", "pytest"), "tox.ini": ("pytest",)}


def starter(project, about):
    files = {
        "pyproject.toml": '[tool.pytest.ini_options]\nminversion = "7.0"\npythonpath = ["src"]\n',
        "src/words.py": "def word_count(text):\n    return len(text.split())\n",
        "tests/test_words.py": '''from words import word_count


def test_counts_words_split_on_whitespace():
    assert word_count("one two  three") == 3
''',
    }
    return tuple(files), {
        **files,
        **starter_documents(project, about, "src/", "tests/", "python3 -m pytest tests",
                            "build/, __pycache__/ and .pytest_cache/"),
        ".gitignore": "build/\n__pycache__/\n.pytest_cache/\n",
    }


def _pytest_code(text):
    """Return "import" for an absolute pytest import, "function" for a synchronous module-level test_ function,
    else None. Only parsed code counts: a docstring, a string or a comment that looks like either does not."""
    if "pytest" not in text and not re.search(r"^def\s+test_", text, re.M):
        return None
    tree = parse(text)
    if tree is None:
        return None
    if "pytest" in text and imports(tree, "pytest"):
        return "import"
    if any(isinstance(node, ast.FunctionDef) and node.name.startswith("test_") for node in tree.body):
        return "function"
    return None


def _settings(names, read):
    """Check the first applicable configuration only, in pytest's own order. Even an empty pytest.toml or
    pytest.ini selects pytest. Return None for conflicting native and INI settings."""
    for name in ("pytest.toml", "pytest.ini", "pyproject.toml", "tox.ini", "setup.cfg"):
        if name not in names:
            continue
        try:
            text = read(name) or ""
            if name == "pytest.toml":
                found = [tomllib.loads(text)["pytest"]]
            elif name == "pyproject.toml":
                tool = tomllib.loads(text)["tool"]["pytest"]
                if not isinstance(tool, dict):
                    continue
                legacy = tool.pop("ini_options", None)
                if tool and legacy:
                    return None
                found = [tool or legacy]
            else:
                parser = configparser.RawConfigParser(strict=False, default_section="")
                parser.read_string(text)
                found = [parser[section] for section in INI_SECTIONS[name] if parser.has_section(section)]
        except (configparser.Error, LookupError, TypeError, ValueError, OSError, RecursionError):
            found = []
        found = [table for table in found if isinstance(table, (dict, configparser.SectionProxy))]
        if found or name in ALWAYS_SELECTS:
            options = found[0] if found else {}
            collection = {"python_files", "python_functions", "python_classes", "testpaths", "addopts"}
            return True, "pythonpath" in options, bool(collection.intersection(options))
    return False, False, False


def recognise(root, names, read, project, tracked):
    tests = [name for name in names if re.search(r"(^|/)(test_[^/]*|[^/]*_test)\.py$", name)]
    if not tests:
        return None
    settings = _settings(names, read)
    if settings is None:
        return "pyproject.toml mixes [tool.pytest] settings with [tool.pytest.ini_options]. Choose one format"
    declared, pythonpath, custom = settings
    tests, source_notes = test_layout(tests, read, tracked, custom_collection=custom)
    if not tests:
        return "the pytest layout is ambiguous. Check test-like filenames under src/ and collection settings"
    functions = False
    if not declared:  # the settings did not choose pytest: sample the tests, and stop at the first import
        for name in tests[:20]:
            found = _pytest_code(read(name) or "")
            if found == "import":
                declared = True
                break
            functions = functions or found == "function"
    if not declared and not functions:
        return None
    folders = sorted({name.split("/")[0] for name in tests if "/" in name})
    if len(folders) != 1 or any("/" not in name for name in tests):
        return "its pytest tests are not in one folder at the top of the repository"
    folder = folders[0]
    sources = [name for name in names if name.endswith(".py") and not name.startswith(folder + "/")
               and name not in BUILD_FILES]
    if not sources or any("/" not in name for name in sources):
        return "its pytest project has no separate Python source folder"
    if any(name.startswith("build/") for name in names):
        return "it keeps files in build/, where the test reports would be written"
    tops = sorted({name.split("/")[0] for name in sources})
    production = ["src"] if "src" in tops else tops
    runner = ["python3", "-B", "-m", "pytest", "-o", "junit_family=xunit2"]
    if "src" in tops and not pythonpath:
        runner += ["-o", "pythonpath=src"]
    reason = "pytest is declared or imported by the project" if declared else "Top-level test functions can run with pytest"
    if note := auxiliary_tests(names, folder, tops):
        return note
    return propose(PythonProject(
        runner="pytest", root=root, name=project, folder=folder, production=production,
        workspace_files=(*ROOT_FILES, *BUILD_FILES), build_directories=("build", "__pycache__", ".pytest_cache"),
        red=[*runner, f"--junitxml={RED_REPORT}", "{test_file}"], green=[*runner, f"--junitxml={GREEN_REPORT}", folder],
        selector_kind="file_path", suite="the exact repository-relative test file",
        assertion="a Python assert statement", example='assert actual == expected, "{marker} reason"',
        evidence=[f"{reason} · {len(tests)} test files in {folder}/",
                  "The project's pytest process writes xunit2 reports; configured plugins remain enabled.",
                  *source_notes]))
