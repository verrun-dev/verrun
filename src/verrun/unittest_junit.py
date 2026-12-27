"""Run unittest tests and write what happened as JUnit XML.

Standard library only, and nothing from the rest of Verrun: this file is started with the Python of the
project under test, in that project's folder, and must work there on its own.

    python3 unittest_junit.py --output build/tests.xml --discover tests
    python3 unittest_junit.py --output build/red.xml --path src tests/test_calc.py
    python3 unittest_junit.py --output build/tests.xml --discover tests --jobs 6

A suite in the report is one test file, named as Python imports it (test_calc, or unit.test_calc below a
--discover folder), so the name is known before the file is written. A test is named Class.method.
Each testcase also has the attribute origin: its test file relative to the folder of the run, then ::Class.method,
also for a subtest. A report merged from processes keeps it.

What a report says:
  failure   an assertion did not hold (the test's failureException), in a test or in one of its subtests
  error     anything else that stopped a test: an exception, a test file that cannot be imported or parsed,
            a failed setUpClass or setUpModule, and a test marked as an expected failure that passed
  skipped   a skipped test, and an expected failure that did fail: it verified nothing
A test with failing subtests is reported once per failing subtest, and once as passed when none failed.
The exit code is 0 only when at least one test ran and none failed, was in error or passed unexpectedly;
1 for failures and errors; 5 when no test ran, which is never a success.

With --jobs N the files below a --discover folder run in processes of their own, N at a time (0: as many as
the machine has processors). The report names the same suites and tests as a run in one process, one file's
tests cannot disturb another file's, and a process that ends without a report is an error of its file.
Nothing but the report is written in the project. A package that chooses its own tests with load_tests is
not split: its folder runs in one process, and the run says so.
"""
import argparse
import inspect
from concurrent.futures import ThreadPoolExecutor
from fnmatch import fnmatch
import os
from queue import SimpleQueue
import re
import subprocess
import sys
import tempfile
import time
import traceback
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

NO_TESTS = 5


def type_name(kind):
    module = kind.__module__
    return kind.__qualname__ if module in {"builtins", "__main__"} else f"{module}.{kind.__qualname__}"


def identity(test):
    """The suite and the name a test is reported under: the module of its file, and Class.method."""
    if isinstance(test, unittest.case._SubTest):
        suite, name = identity(test.test_case)
        return suite, f"{name} {test._subDescription()}"
    method = getattr(test, "_testMethodName", None)
    if type(test).__name__ in {"_FailedTest", "ModuleImportFailure", "LoadTestsFailure"} and method:
        return method, "(the test file could not be loaded)"  # unittest names such a test after the module
    if isinstance(test, unittest.TestCase) and method:
        return type(test).__module__, f"{type(test).__qualname__}.{method}"
    # A failed setUpClass or setUpModule has no test method: "setUpClass (test_calc.CalcTest)".
    described = re.fullmatch(r"(\w+) \(([\w.]+)\)", str(test))
    if described:
        step, owner = described.groups()
        return (owner if step.endswith("Module") else owner.rpartition(".")[0] or owner), f"{step} ({owner})"
    return type_name(type(test)), str(test)


def origin(test, home):
    """Where a test lives: its file relative to home, the folder of the run, then ::Class.method. None when unknown.

    A subtest has the origin of the test method that runs it."""
    if isinstance(test, unittest.case._SubTest):
        test = test.test_case
    method = getattr(test, "_testMethodName", None)
    kind = type(test)
    if (not isinstance(test, unittest.TestCase) or not method
            or kind.__name__ in {"_FailedTest", "ModuleImportFailure", "LoadTestsFailure"}):
        return None
    file = getattr(sys.modules.get(kind.__module__), "__file__", None)
    if not file:
        return None
    try:
        shown = Path(file).resolve().relative_to(home).as_posix()
    except (ValueError, OSError):
        shown = Path(file).as_posix()
    return f"{shown}::{kind.__qualname__}.{method}"


class UnexecutedTest(RuntimeError):
    """The standard test runner returned without executing a test body."""


def unexecuted_test(test):
    """Check only standard dispatch. A custom runner can await or consume the test itself."""
    if not isinstance(test, unittest.TestCase):
        return None
    # A custom run() may dispatch the body on its own. A wrapper calling
    # super().run(result) still has unittest's active outcome at addSuccess.
    if type(test).run is not unittest.TestCase.run and getattr(test, "_outcome", None) is None:
        return None
    for name, hook in ((test._testMethodName, "_callTestMethod"), ("setUp", "_callSetUp"),
                       ("tearDown", "_callTearDown")):
        # Don't invoke descriptors again or look through a synchronous async adapter.
        method = inspect.getattr_static(test, name, None)
        if isinstance(method, (staticmethod, classmethod)):
            method = method.__func__
        coroutine = inspect.iscoroutinefunction(method)
        if not (coroutine or inspect.isgeneratorfunction(method) or inspect.isasyncgenfunction(method)):
            continue
        dispatch = inspect.getattr_static(test, hook, None)
        if dispatch is not getattr(unittest.TestCase, hook):
            if dispatch is not getattr(unittest.IsolatedAsyncioTestCase, hook):
                continue  # custom dispatch can await or consume this method
            if coroutine and hook == "_callTestMethod":
                continue  # isolated dispatch awaits the test but not setUp or tearDown
        if not coroutine:
            return UnexecutedTest(f"unittest does not iterate {name}. Replace yield with assertions or subTest")
        if hook == "_callTestMethod":
            return UnexecutedTest("An async test needs unittest.IsolatedAsyncioTestCase to await its body")
        return UnexecutedTest(f"unittest calls {name} synchronously. Use async{name[0].upper() + name[1:]} "
                              "on unittest.IsolatedAsyncioTestCase")
    return None


class Recorder(unittest.TestResult):
    def __init__(self):
        super().__init__()
        self.cases = []
        self.started = {}
        # Read once: a test may change the folder, and a failure is recorded before it changes back, a pass after.
        self.home = Path.cwd().resolve()

    def startTest(self, test):
        super().startTest(test)
        self.started[id(test)] = time.monotonic()

    def record(self, test, kind, error=None, kind_name=None, message=None):
        suite, name = identity(test)
        began = self.started.get(id(getattr(test, "test_case", test)))
        case = {"suite": suite, "name": name, "kind": kind, "seconds": time.monotonic() - began if began else 0.0}
        if place := origin(test, self.home):
            case["origin"] = place
        if error is not None:
            case.update(type=type_name(error[0]), message=str(error[1]),
                        text="".join(traceback.format_exception(*error)))
        if kind_name is not None:
            case.update(type=kind_name, message=message or "", text=message or "")
        elif message is not None:
            case.update(message=message)
        self.cases.append(case)

    def addSuccess(self, test):
        if error := unexecuted_test(test):
            self.addError(test, (type(error), error, None))
            return
        super().addSuccess(test)
        self.record(test, "passed")

    def addFailure(self, test, err):
        super().addFailure(test, err)
        self.record(test, "failure", err)

    def addError(self, test, err):
        super().addError(test, err)
        self.record(test, "error", err)

    def addSkip(self, test, reason):
        super().addSkip(test, reason)
        self.record(test, "skipped", message=reason)

    def addExpectedFailure(self, test, err):
        super().addExpectedFailure(test, err)
        self.record(test, "skipped", message="expected failure: the test failed as its decorator says it would")

    def addUnexpectedSuccess(self, test):
        super().addUnexpectedSuccess(test)
        self.record(test, "error", kind_name="UnexpectedSuccess",
                    message="unexpected success: the test is marked as an expected failure and passed")

    def addSubTest(self, test, subtest, err):
        super().addSubTest(test, subtest, err)
        if err is not None:
            self.record(subtest, "failure" if issubclass(err[0], test.failureException) else "error", err)


def load(files, discover, pattern, recorder):
    """The tests of the named files, or of a folder. A file that cannot be loaded is an error, never silence."""
    loader, suite = unittest.TestLoader(), unittest.TestSuite()
    if discover:
        suite.addTests(loader.discover(discover, pattern=pattern))
    for name in files:
        path = Path(name)
        try:
            if not path.is_file():
                raise FileNotFoundError(f"No such test file: {name}")
            suite.addTests(unittest.TestLoader().discover(str(path.parent or "."), pattern=path.name))
        except Exception as error:  # a SyntaxError is not an ImportError and would otherwise end the run unrecorded
            recorder.cases.append({"suite": path.stem, "name": path.name, "kind": "error", "seconds": 0.0,
                                   "type": type_name(type(error)), "message": str(error),
                                   "text": "".join(traceback.format_exception(error))})
    return suite


def discovered(folder, pattern):
    """The test files unittest's discovery loads below a folder: the matching modules in it and in its packages."""
    found = []
    for path in sorted(Path(folder).iterdir()):
        if path.is_file() and re.fullmatch(r"[_a-z]\w*\.py", path.name, re.I) and fnmatch(path.name, pattern):
            found.append(path)
        elif path.is_dir() and (path / "__init__.py").is_file():
            found += discovered(path, pattern)
    return found


def chooses_its_own_tests(folder):
    """Whether a package below the folder defines load_tests, and so decides what discovery finds in it."""
    return any(re.search(r"^def load_tests\b", path.read_text(errors="replace"), re.M)
               for path in Path(folder).rglob("__init__.py"))


def cases_of(report):
    """The cases in a report this runner wrote, as the recorder holds them."""
    cases = []
    for suite in ET.parse(report).getroot().iter("testsuite"):
        for element in suite.iter("testcase"):
            case = {"suite": suite.get("name"), "name": element.get("name"), "kind": "passed",
                    "seconds": float(element.get("time", 0))}
            if element.get("origin"):
                case["origin"] = element.get("origin")
            for kind in ("failure", "error", "skipped"):
                found = element.find(kind)
                if found is not None:
                    case.update(kind=kind, message=found.get("message", ""))
                    if kind != "skipped":
                        case.update(type=found.get("type", ""), text=found.text or "")
            cases.append(case)
    return cases


def in_processes(folder, pattern, paths, jobs, parts, terminals=()):
    """Run the test files below a folder in processes of their own, `jobs` at a time, and return every case.

    Each process is this runner on one file name, so a file is loaded and named exactly as in a run in one
    process. Files of the same name in different packages share a process. The largest files start first:
    they tend to take longest, and the run is over when the last one is."""
    sizes = {}
    for path in discovered(folder, pattern):
        sizes[path.name] = sizes.get(path.name, 0) + path.stat().st_size
    names = sorted(sizes)

    available = SimpleQueue()
    for pair in terminals:
        available.put(pair)

    def run(name):
        if not terminals:
            return run_file(name, ())
        pair = available.get()
        try:
            return run_file(name, pair)
        finally:
            available.put(pair)

    def run_file(name, pair):
        part = parts / f"{names.index(name)}.xml"
        terminal = ["--private-tty", *map(str, pair)] if pair else []
        done = subprocess.run(
            [sys.executable, *(["-B"] if sys.dont_write_bytecode else []), os.path.abspath(__file__), "--output",
             str(part), "--discover", folder, "--pattern", name, *terminal,
             *(item for path in paths for item in ("--path", path))],
            pass_fds=pair, capture_output=True, text=True, errors="replace")
        try:
            cases = cases_of(part)
        except (OSError, ET.ParseError):  # it was stopped, or stopped itself, before it could say what happened
            cases = [{"suite": Path(name).stem, "name": "(the test process ended without a report)", "kind": "error",
                      "seconds": 0.0, "type": "ProcessEnded", "message": f"exit code {done.returncode}",
                      "text": (done.stderr or done.stdout)[-4000:]}]
        return cases, done

    order = sorted(names, key=lambda name: (-sizes[name], name))
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        results = dict(zip(order, pool.map(run, order)))
    cases = []
    for name in names:
        found, done = results[name]
        cases += found
        if any(case["kind"] in {"failure", "error"} for case in found):  # what the file printed, kept together
            print(f"--- {name} (exit code {done.returncode})\n{done.stdout}{done.stderr}".rstrip(), file=sys.stderr)
    return cases


NOT_XML = re.compile("[^\t\n\r\x20-퟿-�\U00010000-\U0010ffff]")


def xml_text(value):
    """The text with each character XML 1.0 does not allow written as its Python escape, such as \\x1b."""
    return NOT_XML.sub(lambda found: repr(found.group())[1:-1], str(value))


def document(cases, seconds):
    def counts(items):
        return {"tests": str(len(items)), "failures": str(sum(c["kind"] == "failure" for c in items)),
                "errors": str(sum(c["kind"] == "error" for c in items)),
                "skipped": str(sum(c["kind"] == "skipped" for c in items))}

    root = ET.Element("testsuites", {**counts(cases), "time": f"{seconds:.3f}"})
    for name in dict.fromkeys(case["suite"] for case in cases):
        items = [case for case in cases if case["suite"] == name]
        suite = ET.SubElement(root, "testsuite", {"name": xml_text(name), **counts(items),
                                                  "time": f"{sum(c['seconds'] for c in items):.3f}"})
        for case in items:
            attributes = {"classname": xml_text(name), "name": xml_text(case["name"]), "time": f"{case['seconds']:.3f}"}
            if case.get("origin"):
                attributes["origin"] = xml_text(case["origin"])
            element = ET.SubElement(suite, "testcase", attributes)
            if case["kind"] in {"failure", "error"}:
                ET.SubElement(element, case["kind"], {"type": xml_text(case.get("type", "")),
                                                      "message": xml_text(case.get("message", ""))}
                              ).text = xml_text(case.get("text", ""))
            elif case["kind"] == "skipped":
                ET.SubElement(element, "skipped", {"message": xml_text(case.get("message", ""))})
    return ET.ElementTree(root)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Run unittest tests and write JUnit XML.")
    parser.add_argument("--output", required=True, help="the JUnit XML file to write")
    parser.add_argument("--discover", metavar="DIR", help="run every test file under this folder")
    parser.add_argument("--pattern", default="test*.py", help="the file names --discover looks for")
    parser.add_argument("--path", action="append", default=[], metavar="DIR",
                        help="a folder to import the code under test from; may be given more than once")
    parser.add_argument("--jobs", type=int, default=1, metavar="N",
                        help="with --discover: run the test files in processes of their own, N at a time "
                             "(0: one per processor); default 1, every test in this process")
    parser.add_argument("--private-tty", nargs=2, type=int, action="append", default=[], help=argparse.SUPPRESS)
    parser.add_argument("files", nargs="*", help="test files to run")
    args = parser.parse_args(argv)
    if not args.discover and not args.files:
        parser.error("name test files or give --discover DIR")
    if args.jobs < 0 or (args.jobs != 1 and not args.discover):
        parser.error("--jobs N goes with --discover DIR, and N is 0 or more")
    for folder in reversed(args.path):
        sys.path.insert(0, os.path.abspath(folder))
    recorder, started = Recorder(), time.monotonic()
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    jobs = args.jobs or os.cpu_count() or 1
    if jobs > 1 and chooses_its_own_tests(args.discover):
        print(f"A package below {args.discover} defines load_tests: every test runs in this process.")
        jobs = 1
    if args.private_tty and jobs == 1:
        os.environ["VERRUN_TEST_PTY"] = ",".join(map(str, args.private_tty[0]))
    load(args.files, args.discover if jobs == 1 else None, args.pattern, recorder).run(recorder)
    cases = recorder.cases
    if jobs > 1:
        # The parts are kept out of the project: a test that reads the project's Git status sees no file come and go.
        with tempfile.TemporaryDirectory(prefix="unittest-junit-") as parts:
            cases = in_processes(args.discover, args.pattern, args.path, jobs, Path(parts), args.private_tty) + cases
    temporary = output.with_name(output.name + ".part")
    document(cases, time.monotonic() - started).write(temporary, encoding="utf-8", xml_declaration=True)
    os.replace(temporary, output)
    bad = [case for case in cases if case["kind"] in {"failure", "error"}]
    for case in bad:
        print(f"{case['kind'].upper()}: {case['suite']} · {case['name']}: {case.get('message', '')}".rstrip())
    skipped = sum(case["kind"] == "skipped" for case in cases)
    print(f"Ran {len(cases)} tests: {len(bad)} failed or in error, {skipped} skipped. Report: {output}")
    if not cases:
        print("NO TESTS RAN")
        return NO_TESTS
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
