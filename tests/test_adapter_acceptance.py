"""Synthetic acceptance contract tests for a technology adapter without live tools or models.

Exercises the public onboarding (VERRUN_TECHNOLOGIES + initialize.init), task workflow,
Quality execution backend, evidence verification, and local Git delivery using only the
Python standard library, temporary Git repositories, and test doubles.
"""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from xml.sax.saxutils import quoteattr

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "src"
TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SOURCE))
sys.path.insert(1, str(TESTS))

import test_verrun as legacy
from verrun import commit, initialize, intake, proposal_runtime, spi
from verrun.build_execution import LocalExecution
from verrun.core import ENGINE, Blocked, State, load_config
from verrun.provider_contract import AgentResult, ProcessResult
from verrun.quality import Quality
from verrun.workflow import Workflow

DEMO_PLUGIN = '''"""Synthetic single-file technology adapter used only for contract tests."""
from verrun.proposal_common import ROOT_FILES, array, classification, existing, header

__all__ = ["recognise"]
ORDER = 95


def recognise(root, names, read, project, tracked):
    if "demo.toml" not in names:
        return None
    argv = ["demo-test"]
    lines = header(project) + [
        "[quality]",
        'diff = ["git", "diff", "--check"]',
        'build_directories = ["build"]',
        "",
        "[quality.red]",
        f"argv = {array([*argv, '{suite}'])}",
        'reports = "build/red/TEST-*.xml"',
        'selector_kind = "file_path"',
        'failure_types = ["AssertionError"]',
        'suite = "the path of the test file"',
        'assertion = "assert"',
        "example = 'assert 1 == 2, \\"{marker}\\"'",
        "",
        "[[quality.checks]]",
        'name = "DEMO"',
        f"argv = {array(argv)}",
        'reports.unit = "build/reports/TEST-*.xml"',
        "",
        "[workspace]",
        f"files = {array(['demo.toml', *existing(root, ROOT_FILES)])}",
        'prefixes = ["src/", "tests/"]',
        "",
        *classification(root, [".demo"], ["src"], ["tests"]),
    ]
    return {
        "shape": "a Demo project",
        "text": "\\n".join(lines) + "\\n",
        "evidence": ["demo.toml"],
        "commands": [" ".join(argv)],
    }
'''

BASE_FILES = {
    "demo.toml": 'name = "demo"\n',
    "README.md": "# Demo\n",
    "AGENTS.md": "# Rules\n\nKeep changes small.\n",
    ".gitignore": "build/\n.verrun/local/\n",
    "src/price.demo": "def price(n): return n\n",
    "tests/price.demo": "def test_price(): assert price(2) == 2\n",
}

NEW_IMPL = "def price(n): return n\ndef vat(n): return n // 4\n"
BROKEN_IMPL = "def price(n): return n\ndef vat(n): return n // 5\n"
NEW_TEST = "def test_vat(): assert vat(100) == 25\n"
RED_NEW_TEST = 'def test_vat(): assert vat(100) == 25, "[F001 regression] vat"\n'


def git(cwd, *args):
    return subprocess.check_output(
        ["git", "-c", "core.fsmonitor=false", *args],
        cwd=cwd,
        text=True,
    ).strip()


def install_demo_plugin(destination):
    """Create a temporary site-packages tree with Verrun and one synthetic technology plugin."""
    installed = Path(destination).resolve() / "site-packages"
    shutil.copytree(SOURCE / "verrun", installed / "verrun", ignore=shutil.ignore_patterns("__pycache__"))
    dist = installed / "demo_tech-1.0.dist-info"
    dist.mkdir(parents=True)
    (dist / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: demo-tech\nVersion: 1.0\n",
        encoding="utf-8",
    )
    (dist / "entry_points.txt").write_text(
        "[verrun.technologies]\ndemo = demo_tech:recognise\n",
        encoding="utf-8",
    )
    (installed / "demo_tech.py").write_text(DEMO_PLUGIN, encoding="utf-8")
    return installed


def init_demo_repo(repo, installed, files=None, *, configure=None):
    """Initialize a Git repo using the public initialize.init entrypoint and demo-tech adapter."""
    repo = Path(repo)
    repo.mkdir(parents=True, exist_ok=True)
    for relative, text in (BASE_FILES if files is None else files).items():
        target = repo / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.name", "Fixture")
    git(repo, "config", "user.email", "fixture@example.invalid")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "base")

    proposal_runtime.metadata.cache_clear()
    try:
        with (
            patch.object(proposal_runtime, "__file__", str(installed / "verrun/proposal_runtime.py")),
            patch.dict(os.environ, {"VERRUN_TECHNOLOGIES": "demo-tech:demo"}),
        ):
            code = initialize.init(repo, ENGINE, accept=True, out=lambda _: None)
    finally:
        proposal_runtime.metadata.cache_clear()
    if code != 0:
        raise AssertionError(f"initialize.init failed with exit code {code}")
    settings = repo / ".verrun/verrun.toml"
    if configure is not None:
        settings.write_text(configure(settings.read_text(encoding="utf-8")), encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "setup")
    return settings


class DemoExecution(LocalExecution):
    """LocalExecution double that interprets synthetic .demo files and writes JUnit XML reports."""

    def __init__(self, scratch_root=None, *, pattern="*.demo", owner=None):
        super().__init__(scratch_root)
        self.pattern = pattern
        self.owner = owner or (lambda path, cwd: path.stem)
        self.commands = []

    def runtime_identity(self, quality, cwd):
        return [{"demo-test": ["synthetic", 1]}, {}]

    def run(self, argv, cwd, *, runner, **options):
        cwd = Path(cwd)
        self.commands.append(list(argv))
        if argv[0] == "git":
            return runner(argv, cwd, **options)
        if argv[0] != "demo-test":
            raise AssertionError(f"Unexpected command in synthetic adapter test: {argv!r}")
        scope = {}
        for source in sorted((cwd / "src").rglob("*.demo")):
            exec(compile(source.read_text(encoding="utf-8"), str(source), "exec"), scope)
        if len(argv) > 1:
            files = [cwd / argv[1]]
            out_dir = cwd / "build/red"
        else:
            files = sorted((cwd / "tests").rglob(self.pattern))
            out_dir = cwd / "build/reports"
        out_dir.mkdir(parents=True, exist_ok=True)
        bad = 0
        for test_path in files:
            local = dict(scope)
            exec(compile(test_path.read_text(encoding="utf-8"), str(test_path), "exec"), local)
            cases = []
            owner = self.owner(test_path, cwd)
            for name, obj in local.items():
                if not (name.startswith("test_") and callable(obj)):
                    continue
                try:
                    obj()
                except AssertionError as error:
                    bad += 1
                    cases.append(
                        f"<testcase classname={quoteattr(owner)} name={quoteattr(name)}>"
                        f"<failure type='AssertionError' message={quoteattr(str(error))}>failed</failure>"
                        f"</testcase>"
                    )
                except Exception as error:
                    bad += 1
                    cases.append(
                        f"<testcase classname={quoteattr(owner)} name={quoteattr(name)}>"
                        f"<error type={quoteattr(type(error).__name__)} message={quoteattr(str(error))}>error</error>"
                        f"</testcase>"
                    )
                else:
                    cases.append(f"<testcase classname={quoteattr(owner)} name={quoteattr(name)}/>")
            xml = (
                f"<testsuite name={quoteattr(test_path.stem)} tests='{len(cases)}' "
                f"failures='{sum('<failure' in c for c in cases)}' "
                f"errors='{sum('<error' in c for c in cases)}'>{''.join(cases)}</testsuite>"
            )
            (out_dir / f"TEST-{test_path.stem}.xml").write_text(xml, encoding="utf-8")
        return ProcessResult(list(argv), int(bool(bad)), 0.01, "", "")


class DemoProviders(legacy.FakeProviders):
    """FakeProviders subclass scripted for synthetic .demo test/implementation edits."""

    def __init__(self, *, test_edits, impl_edits, correct_edits=None, verification="green", red_suite=None,
                 title="Add VAT calculation"):
        super().__init__()
        self.test_edits = dict(test_edits)
        self.impl_edits = dict(impl_edits)
        self.correct_edits = None if correct_edits is None else dict(correct_edits)
        self.verification = verification
        self.red_suite = red_suite
        self.title = title
        self.recorded = []

    def _edits(self, cwd, mapping):
        return [
            {
                "path": path,
                "before": (cwd / path).read_text(encoding="utf-8") if (cwd / path).exists() else "",
                "after": after,
            }
            for path, after in mapping.items()
        ]

    def invoke(self, role, model, prompt, cwd, schema):
        match = re.match(r"Task (\S+) · (\S+) · ", prompt)
        task_id, stage = match.groups()
        self.recorded.append((stage, role, prompt))
        self.calls.append((stage, role, cwd))
        binding = {"task_id": task_id, "stage": stage}
        required = json.loads(schema.read_text(encoding="utf-8"))["required"]

        if stage in {"tests", "implement", "correct"}:
            if stage == "tests":
                mapping = self.test_edits
            elif stage == "implement":
                mapping = self.impl_edits
            else:
                if self.correct_edits is None:
                    raise AssertionError("Unexpected correct stage invocation")
                mapping = self.correct_edits
            result = legacy.sample_result(binding, "DELIVERED", self._edits(cwd, mapping))
        else:
            verdict = "APPROVED" if stage in {"review", "rereview", "final-review"} else "DELIVERED"
            result = legacy.sample_result(binding, verdict, [])
            if stage == "refine":
                result["report"] = "# " + task_id + " · canonical\n\n" + "\n".join(
                    f"## {heading}\n\nSynthetic adapter contract task.\n" for heading in intake.HEADINGS
                )
                result["refinement"] = {
                    "outcome": "ready",
                    "risk": "normal",
                    "pipeline": "standard",
                    "verification": self.verification,
                    "title": self.title,
                    "paths": sorted(p for p in {*self.test_edits, *self.impl_edits} if (cwd / p).exists()),
                    "test_files": sorted(self.test_edits),
                    "implementation_files": sorted(self.impl_edits),
                    "findings": ["Synthetic adapter acceptance contract"],
                    "red_suite": self.red_suite,
                }
            elif stage == "plan":
                result["plan_files"] = [
                    {
                        "path": path,
                        "change": "create" if not (cwd / path).exists() else (
                            "change_tests" if path in self.test_edits else "modify"
                        ),
                    }
                    for path in sorted({*self.test_edits, *self.impl_edits})
                ]

        if "previous_findings" in required:
            result["previous_findings"] = legacy.resolved_findings(prompt)
        if "test_changes_required" in required:
            result["test_changes_required"] = False
        return AgentResult(ProcessResult(["fake"], 0, 0.01, "", ""), result, model["model"], {}, "fake-session")


def run_demo_workflow(repo, installed, *, test_edits, impl_edits, correct_edits=None, pattern="*.demo",
                      owner=None, verification="green", red_suite=None, configure=None, deliver=True):
    """Run one complete synthetic task through initialize.init, Workflow, Quality, and optionally commit.create."""
    settings = init_demo_repo(repo, installed, configure=configure)
    cfg = load_config(settings, include_local=False)
    local = Path(repo) / cfg["verrun"]["local_directory"]
    key, _ = intake.register(repo, cfg, "Add VAT calculation", "feature", "P1", [])
    intake.load_tasks(repo, cfg)
    task = cfg["tasks"][key]
    execution = DemoExecution(local / "scratch", pattern=pattern, owner=owner)
    provider = DemoProviders(
        test_edits=test_edits,
        impl_edits=impl_edits,
        correct_edits=correct_edits,
        verification=verification,
        red_suite=red_suite,
    )
    quality = Quality(cfg, cache=local / "cache", execution=execution)
    flow = Workflow(repo, cfg, task, State(local / key, task), provider, quality)
    flow.refine()
    flow.approve("baseline", lambda *_: True)
    flow.advance()
    assert flow.data["stage"] == "PLAN_APPROVAL_REQUIRED", flow.data["stage"]
    flow.approve("plan", lambda *_: True)
    flow.advance()
    made = None
    if deliver and flow.data["stage"] == "FINAL_APPROVAL_REQUIRED":
        flow.approve("final", lambda *_: True)
        made = commit.create(repo, commit.plan(flow))
    return flow, provider, execution, made


class AdapterAcceptanceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls._tmp.cleanup)
        cls.base = Path(cls._tmp.name).resolve()
        cls.installed = install_demo_plugin(cls.base)

    def _repo(self, name):
        return self.base / name

    def test_adapter_satisfies_execution_backend_contract(self):
        execution = DemoExecution(self.base / "scratch-contract")
        self.assertIsInstance(execution, spi.ExecutionBackend)

    def test_executed_new_test_is_accepted_and_delivered(self):
        repo = self._repo("accepted")
        flow, provider, _, made = run_demo_workflow(
            repo,
            self.installed,
            test_edits={"tests/vat.demo": NEW_TEST},
            impl_edits={"src/price.demo": NEW_IMPL},
        )
        self.assertEqual(flow.data["stage"], "COMPLETED")
        self.assertEqual(made, git(repo, "rev-parse", "verrun/F001"))
        self.assertNotIn("correct", [stage for stage, _, _ in provider.recorded])
        preview = next(g for g in flow.data["gates"] if g["gate"] == "TESTS-BEFORE-IMPLEMENTATION")
        self.assertEqual(preview["outcome"], "failed")
        green = [g for g in flow.data["gates"] if g["gate"] == "DEMO" and g.get("baseline_inventory")]
        self.assertTrue(green)
        self.assertTrue(green[-1]["passed"])
        self.assertEqual(green[-1]["baseline_inventory"]["new_test_methods"], 1)

    def test_directory_adapter_with_exact_paths_proves_both_new_files(self):
        def configure(text):
            return text.replace('selector_kind = "file_path"',
                                'selector_kind = "file_path"\nreport_identity = "classname_path"')

        def check(name, pattern):
            return run_demo_workflow(
                self._repo(name), self.installed,
                test_edits={"tests/pzero.demo": "def test_zero(): assert price(0) == 0\n",
                            "tests/vat.demo": NEW_TEST},
                impl_edits={"src/price.demo": NEW_IMPL}, pattern=pattern,
                owner=lambda path, cwd: path.relative_to(cwd).as_posix(), configure=configure,
            )

        with self.assertRaisesRegex(Blocked, "tests/vat.demo") as failure:
            check("omitted", "p*.demo")
        self.assertEqual(failure.exception.code, "missing_evidence")
        completed, _, _, made = check("both", "*.demo")
        self.assertEqual(completed.data["stage"], "COMPLETED")
        self.assertTrue(made)

    def test_real_test_failure_reaches_correction_with_failure_details_and_recovers(self):
        repo = self._repo("correction")
        flow, provider, _, made = run_demo_workflow(
            repo,
            self.installed,
            test_edits={"tests/vat.demo": NEW_TEST},
            impl_edits={"src/price.demo": BROKEN_IMPL},
            correct_edits={"src/price.demo": NEW_IMPL},
        )
        self.assertEqual(flow.data["stage"], "COMPLETED")
        self.assertEqual(made, git(repo, "rev-parse", "verrun/F001"))
        self.assertEqual(flow.data["corrections"], 1)
        failed_green = next(g for g in flow.data["gates"] if g["gate"] == "DEMO" and not g["passed"])
        self.assertEqual(failed_green["failures"], 1)
        correct_prompts = [prompt for stage, _, prompt in provider.recorded if stage == "correct"]
        self.assertEqual(len(correct_prompts), 1)
        self.assertIn("test_vat", correct_prompts[0])

    def test_omitted_sole_new_test_file_is_stopped_with_missing_evidence(self):
        cases = (
            ("omitted-by-runner", "p*.demo", NEW_TEST),
            ("no-tests-in-file", "*.demo", "helper = 1\n"),
        )
        for label, pattern, test_body in cases:
            with self.subTest(case=label):
                repo = self._repo(label)
                settings = init_demo_repo(repo, self.installed)
                cfg = load_config(settings, include_local=False)
                local = repo / cfg["verrun"]["local_directory"]
                key, _ = intake.register(repo, cfg, "Add VAT calculation", "feature", "P1", [])
                intake.load_tasks(repo, cfg)
                task = cfg["tasks"][key]
                execution = DemoExecution(local / "scratch", pattern=pattern)
                provider = DemoProviders(
                    test_edits={"tests/vat.demo": test_body},
                    impl_edits={"src/price.demo": NEW_IMPL},
                )
                quality = Quality(cfg, cache=local / "cache", execution=execution)
                flow = Workflow(repo, cfg, task, State(local / key, task), provider, quality)
                flow.refine()
                flow.approve("baseline", lambda *_: True)
                flow.advance()
                flow.approve("plan", lambda *_: True)
                with self.assertRaises(Blocked) as ctx:
                    flow.advance()
                self.assertIn("MISSING_EVIDENCE", str(ctx.exception))
                self.assertIn("did not confirm a new test method", str(ctx.exception))
                self.assertNotIn("correct", [stage for stage, _, _ in provider.recorded])
                self.assertNotEqual(flow.data["stage"], "FINAL_APPROVAL_REQUIRED")

    def test_red_route_accepts_marked_failure_and_stops_if_green_omits_it(self):
        repo = self._repo("red-omitted")
        settings = init_demo_repo(
            repo,
            self.installed,
            files={**BASE_FILES, "src/price.demo": "def price(n): return n\ndef vat(n): return 0\n"},
        )
        cfg = load_config(settings, include_local=False)
        local = repo / cfg["verrun"]["local_directory"]
        key, _ = intake.register(repo, cfg, "Add VAT calculation", "feature", "P1", [])
        intake.load_tasks(repo, cfg)
        task = cfg["tasks"][key]
        execution = DemoExecution(
            local / "scratch",
            pattern="p*.demo",
            owner=lambda path, cwd: str(path.relative_to(cwd).with_suffix("")).replace("/", "."),
        )
        provider = DemoProviders(
            test_edits={"tests/vat.demo": RED_NEW_TEST},
            impl_edits={"src/price.demo": NEW_IMPL},
            verification="red",
            red_suite="tests/vat.demo",
        )
        quality = Quality(cfg, cache=local / "cache", execution=execution)
        flow = Workflow(repo, cfg, task, State(local / key, task), provider, quality)
        flow.refine()
        flow.approve("baseline", lambda *_: True)
        flow.advance()
        flow.approve("plan", lambda *_: True)
        with self.assertRaises(Blocked) as ctx:
            flow.advance()
        self.assertEqual(ctx.exception.code, "missing_evidence")
        red_gates = [g for g in flow.data["gates"] if g["gate"] == "TEST-RED"]
        self.assertTrue(red_gates and red_gates[-1]["passed"])
        red_in_green = [g for g in flow.data["gates"] if g["gate"] == "RED-IN-GREEN"]
        self.assertTrue(red_in_green and not red_in_green[-1]["passed"])
        self.assertNotIn("correct", [stage for stage, _, _ in provider.recorded])
        self.assertNotEqual(flow.data["stage"], "FINAL_APPROVAL_REQUIRED")


if __name__ == "__main__":
    unittest.main()
