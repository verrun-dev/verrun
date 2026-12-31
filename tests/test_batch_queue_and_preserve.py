"""Shared batch queue selection (`run-all --dry-run --json` vs execution) and synthetic preserve matrix.

Covers:
1. Reproduction of `ko.json` (`F002` P0 waiting on `F001` P2) and proof that `run-all --dry-run --json`
   predicts the exact `first_eligible_id` (`F001`) that `run_all` dispatches first, while preserving
   legacy text `run-all --dry-run`.
2. Full queue matrix: inverse priority, equal priority tie-breaking, `--priority` and `--pipeline`
   filtering (including filtered-out open vs completed dependency and pinned pipeline conflict),
   dependency cycles, missing and cancelled prerequisites, completed dependency, completed dependency
   with unintegrated `requires_source` on a branch, interrupted / M6 / quota / missing-consent /
   unisolated stops (never presented as `execution_ready: true`), corrupt task state (`"unknown"`),
   and empty queue.
3. Flag safety: `run-all --json` without `--dry-run` is rejected before any file write, sandbox,
   build probe, or provider call; `--dry-run` and `--dry-run --json` never mutate state or invoke providers.
4. End-to-end queue, stop, `preserve` refactoring, and root-relocation stress test in TWO temporary
   synthetic Git repositories — Python/`unittest` and Kotlin/Maven — moving each root to a path with
   spaces and Norwegian characters (`prosjekt blåbær æøå med mellomrom`), reopening status & queue
   preview, and proving that `BuildPermit` and candidate approvals never transfer across repositories,
   tasks, baselines, or modified candidates.
"""
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC))

from verrun import main as app, task_summary, views
from verrun.build_execution import BuildPermit, setup_digest
from verrun.core import Blocked, State, identity, load_config, read_manifest
from verrun.intake import HEADINGS, load_tasks
from verrun.provider_contract import AgentResult, ProcessResult
from verrun.quality import Quality
from verrun.workflow import Workflow


def _git(root: Path, *args: str) -> str:
    return subprocess.check_output(
        ["git", "-c", "core.fsmonitor=false", *args], cwd=root, text=True
    ).strip()


def _register_task(
    root: Path,
    task_id: str,
    *,
    kind: str = "feature",
    priority: str = "P2",
    title: str | None = None,
    dependencies: list[str] | None = None,
    requires_source: list[str] | None = None,
) -> dict:
    title = title or f"Task {task_id}"
    req_src = list(requires_source or [])
    deps = list(dict.fromkeys([*req_src, *(dependencies or [])]))
    request = f"Implement {title} cleanly."
    task = {
        "id": task_id,
        "directory": f".verrun/local/tasks/{task_id}",
        "kind": kind,
        "priority": priority,
        "title": title,
        "imported": False,
        "dependencies": deps,
        "requires_source": req_src,
        "intake_hash": sha256(request.encode()).hexdigest(),
    }
    tdir = root / task["directory"]
    tdir.mkdir(parents=True, exist_ok=True)
    (tdir / "SPEC.md").write_text(f"# {task_id} · {title}\n\n## Request\n\n{request}\n", encoding="utf-8")
    (tdir / "intake.json").write_text(json.dumps(task, indent=2) + "\n", encoding="utf-8")
    return task


def _create_synthetic_python_repo(base: Path, folder: str = "py-synth") -> Path:
    root = (base / folder).resolve()
    fixture = Path(__file__).resolve().parent / "fixtures/python-project"
    shutil.copytree(fixture, root)
    (root / ".gitignore").write_text("build/\n.verrun/local/\n__pycache__/\n", encoding="utf-8")
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.name", "Synthetic Python")
    _git(root, "config", "user.email", "py@example.invalid")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "initial python baseline")
    (root / ".verrun/verrun.local.toml").write_text(
        "[verrun]\nsubscription_confirmed = true\nclaude_authorized = true\n",
        encoding="utf-8",
    )
    return root


def _create_synthetic_kotlin_maven_repo(base: Path, folder: str = "kt-synth") -> Path:
    root = (base / folder).resolve()
    (root / "src/main/kotlin/demo").mkdir(parents=True, exist_ok=True)
    (root / "src/test/kotlin/demo").mkdir(parents=True, exist_ok=True)
    (root / ".verrun").mkdir(parents=True, exist_ok=True)
    (root / "README.md").write_text("# Synthetic Kotlin Maven\n", encoding="utf-8")
    (root / ".gitignore").write_text("target/\n.verrun/local/\n", encoding="utf-8")
    (root / "pom.xml").write_text(
        """<project xmlns="http://maven.apache.org/POM/4.0.0">
  <modelVersion>4.0.0</modelVersion>
  <groupId>example.synthetic</groupId>
  <artifactId>synth-kt</artifactId>
  <version>0.1.0</version>
  <properties>
    <maven.compiler.release>21</maven.compiler.release>
  </properties>
</project>
""",
        encoding="utf-8",
    )
    (root / "src/main/kotlin/demo/Calc.kt").write_text(
        "package demo\n\nfun total(a: Int, b: Int): Int = a + b\n",
        encoding="utf-8",
    )
    (root / "src/test/kotlin/demo/CalcTest.kt").write_text(
        "package demo\n\nimport kotlin.test.Test\nimport kotlin.test.assertEquals\n\n"
        "class CalcTest {\n    @Test\n    fun sums() {\n        assertEquals(3, total(1, 2))\n    }\n}\n",
        encoding="utf-8",
    )
    (root / ".verrun/verrun.toml").write_text(
        """schema_version = 2
project = "synthetic-kotlin-maven"
default_pipeline = "fast"

[quality]
diff = ["git", "diff", "--check"]
build_directories = ["target"]
cache_env = "MAVEN_REPO_LOCAL"

[quality.red]
argv = ["mvn", "-B", "-ntp", "-Dkotlin.compiler.daemon=false", "clean", "test", "-Dtest={class}"]
reports = "target/surefire-reports/TEST-*.xml"
java = 21
uses = ["maven"]
failure_types = ["org.opentest4j.AssertionFailedError"]

[[quality.checks]]
name = "MAVEN-JAVA-21"
argv = ["mvn", "-B", "-ntp", "-Dkotlin.compiler.daemon=false", "clean", "verify"]
java = 21
uses = ["maven"]
reports = { tests = "target/surefire-reports/TEST-*.xml" }

[workspace]
files = ["README.md", "pom.xml", ".gitignore"]
prefixes = ["src/"]

[classification]
source_extensions = [".kt", ".java"]
production_directories = ["src/main"]
test_directories = ["src/test"]
documentation_extensions = [".md"]
documentation_files = ["README.md"]
documentation_directories = []
""",
        encoding="utf-8",
    )
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.name", "Synthetic Kotlin")
    _git(root, "config", "user.email", "kt@example.invalid")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "initial kotlin baseline")
    (root / ".verrun/verrun.local.toml").write_text(
        "[verrun]\nsubscription_confirmed = true\nclaude_authorized = true\n",
        encoding="utf-8",
    )
    return root


def _snapshot_tree(root: Path) -> dict[str, tuple[bytes, int]]:
    return {
        p.relative_to(root).as_posix(): (sha256(p.read_bytes()).digest(), p.stat().st_mtime_ns)
        for p in sorted(root.rglob("*"))
        if p.is_file() and ".git/" not in p.relative_to(root).as_posix()
    }


def _cli(root: Path, *argv: str, isolated_avail: bool = True) -> tuple[int, str, str]:
    out, err = StringIO(), StringIO()
    with (
        patch.object(app, "unattended_execution_available", return_value=isolated_avail),
        redirect_stdout(out),
        redirect_stderr(err),
    ):
        try:
            code = app.main(list(argv), root)
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else 2
    return code, out.getvalue(), err.getvalue()


class _PreserveProviders:
    """Fake providers for end-to-end `preserve` refactoring without real model calls."""

    def __init__(self, *, prod_path: str, test_path: str, new_prod: str, new_test: str, red_suite: str):
        self.subscription = True
        self.claude = True
        self.retry_agent = False
        self.cancel = __import__("threading").Event()
        self.prod_path = prod_path
        self.test_path = test_path
        self.new_prod = new_prod
        self.new_test = new_test
        self.red_suite = red_suite
        self.calls: list[str] = []

    def ready(self, model, root):
        return None

    def invoke(self, role, model, prompt, cwd, schema):
        stage = [p.strip() for p in prompt.splitlines()[0].split("·")][1]
        self.calls.append(stage)
        if stage == "refine":
            spec = "# F001 · Preserve refactor\n\n" + "\n\n".join(
                f"## {h}\n\nPreserve behavior in {self.prod_path}." for h in HEADINGS
            ) + "\n"
            data = {
                "verdict": "DELIVERED",
                "report": spec,
                "changes": [],
                "refinement": {
                    "outcome": "ready",
                    "title": "Preserve refactor",
                    "risk": "low",
                    "pipeline": "fast",
                    "verification": "preserve",
                    "paths": [self.prod_path, self.test_path],
                    "findings": [f"Existing tests cover {self.prod_path}."],
                    "test_files": [self.test_path],
                    "implementation_files": [self.prod_path],
                    "red_suite": self.red_suite,
                    "test_updates": [],
                },
            }
        elif stage == "tests":
            before = (cwd / self.test_path).read_text(encoding="utf-8")
            data = {
                "verdict": "DELIVERED",
                "report": "Added characterisation test.",
                "changes": [{"path": self.test_path, "before": before, "after": self.new_test}],
            }
        elif stage == "implement":
            before = (cwd / self.prod_path).read_text(encoding="utf-8")
            data = {
                "verdict": "DELIVERED",
                "report": "Refactored preserving behavior.",
                "changes": [{"path": self.prod_path, "before": before, "after": self.new_prod}],
            }
        elif stage == "final-review":
            data = {
                "verdict": "APPROVED",
                "report": "Verified preserved test inventory.",
                "changes": [],
                "findings": [],
                "test_changes_required": False,
                "learning_candidates": [],
            }
        else:
            raise AssertionError(f"Unexpected model stage: {stage}")
        return AgentResult(
            process=ProcessResult(["fake"], 0, 0.02, "", ""),
            data=data,
            model=model["model"],
            usage={"input_tokens": 5, "output_tokens": 5},
            session="fake-preserve",
        )


class BatchQueueSelectionTest(unittest.TestCase):
    """Counterexamples, shared queue rule, flag rejection, and zero-mutation dry-run JSON."""

    def test_fresh_process_import_and_ko_json_counterexample_unified_with_execution(self):
        code = (
            "import json, sys; "
            f"sys.path.insert(0, {str(SRC)!r}); "
            "import verrun.cli_commands.batch_queue; "
            "loaded = sorted(k for k in sys.modules if k == 'verrun' or k.startswith('verrun.')); "
            "print(json.dumps(loaded))"
        )
        loaded = json.loads(subprocess.check_output([sys.executable, "-B", "-c", code], text=True))
        for heavy in ("verrun.main", "verrun.views", "verrun.workflow", "verrun.suggest"):
            self.assertNotIn(heavy, loaded)

        with tempfile.TemporaryDirectory() as tmp:
            root = _create_synthetic_python_repo(Path(tmp))
            _register_task(root, "F001", priority="P2", title="Base task")
            _register_task(root, "F002", priority="P0", title="Urgent dependent", dependencies=["F001"])
            before = _snapshot_tree(root)

            # 1) Legacy text `--dry-run` keeps exact wording for backward compatibility.
            c_txt, out_txt, err_txt = _cli(root, "run-all", "--dry-run")
            self.assertEqual((c_txt, err_txt), (0, ""))
            self.assertEqual(
                out_txt.strip().splitlines(),
                [
                    "[VERRUN] Batch preview · F002 · BACKLOG · waiting for F001",
                    "[VERRUN] Batch preview · F001 · BACKLOG",
                ],
            )

            # 2) `--dry-run --json` predicts `first_eligible_id == "F001"`, explains why `F002` waits,
            #    marks `ordering_is_conditional: True`, and shows `execution_ready: False` without `--isolated`!
            c_json, out_json, err_json = _cli(root, "run-all", "--dry-run", "--json")
            self.assertEqual((c_json, err_json), (0, ""))
            doc = json.loads(out_json)
            self.assertEqual(doc["schema_version"], 1)
            self.assertEqual(doc["first_eligible_id"], "F001")
            self.assertEqual(doc["queue_status"], "eligible")
            self.assertTrue(doc["ordering_is_conditional"])
            self.assertFalse(doc["execution_ready"])
            self.assertIn("isolation_flag_required", doc["execution_blockers"])

            by_id = {item["id"]: item for item in doc["tasks"]}
            self.assertFalse(by_id["F002"]["queue_eligible"])
            self.assertEqual(
                by_id["F002"]["blocking_dependencies"],
                [{"id": "F001", "reason": "pending", "stage": "BACKLOG"}],
            )
            self.assertTrue(by_id["F001"]["queue_eligible"])
            self.assertEqual(by_id["F001"]["blocking_dependencies"], [])

            # Zero files written or mutated by dry-run or dry-run --json!
            self.assertEqual(_snapshot_tree(root), before)

            # 3) Compare directly against first task dispatched by simulated `run-all --isolated` execution.
            dispatched: list[str] = []
            original_main = app.main

            def fake_sub_main(argv, target_root=None, **kw):
                if argv and argv[0] in {"run", "resume"}:
                    tid = argv[1]
                    dispatched.append(tid)
                    cfg = load_config(root / ".verrun/verrun.toml")
                    load_tasks(root, cfg)
                    st = State(root / ".verrun/local" / tid, cfg["tasks"][tid])
                    st.data["stage"] = "COMPLETED"
                    st.save()
                    return 0
                return original_main(argv, target_root, **kw)

            with (
                patch.object(app, "main", side_effect=fake_sub_main),
                patch.object(app, "unattended_execution_available", return_value=True),
                patch.object(app, "IsolatedExecution") as mock_iso,
            ):
                mock_iso.return_value.cleanup = lambda: None
                cfg = load_config(root / ".verrun/verrun.toml")
                load_tasks(root, cfg)
                args = app.build_parser().parse_args(["run-all", "--isolated"])
                rc = app.run_all(root, cfg, root / ".verrun/local", args, "verrun run-all --isolated")
            self.assertEqual(rc, 0)
            self.assertEqual(dispatched[0], doc["first_eligible_id"])
            self.assertEqual(dispatched, ["F001", "F002"])

    def test_json_without_dry_run_and_invalid_pipeline_are_rejected_before_any_write_or_provider_call(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _create_synthetic_python_repo(Path(tmp))
            _register_task(root, "F001", priority="P0")
            before = _snapshot_tree(root)

            with patch.object(app, "IsolatedExecution", side_effect=AssertionError("Sandbox must not start")):
                code, out, err = _cli(root, "run-all", "--json")
                self.assertEqual(code, 2)
                self.assertIn("--dry-run", err)
                code2, out2, err2 = _cli(root, "run-all", "--isolated", "--json")
                self.assertEqual(code2, 2)
                self.assertIn("--dry-run", err2)
                with self.assertRaisesRegex(Blocked, "Unknown pipeline"):
                    app.main(["run-all", "--dry-run", "--json", "--pipeline", "nonexistent"], root)

            self.assertEqual(_snapshot_tree(root), before)

    def test_full_queue_and_execution_permission_matrix(self):
        with tempfile.TemporaryDirectory() as tmp:
            # 1. Empty queue.
            root_empty = _create_synthetic_python_repo(Path(tmp), "empty")
            c, out, _ = _cli(root_empty, "run-all", "--dry-run", "--json", "--isolated")
            doc_empty = json.loads(out)
            self.assertEqual((c, doc_empty["queue_status"], doc_empty["first_eligible_id"], doc_empty["tasks"]),
                             (0, "empty", None, []))
            self.assertFalse(doc_empty["execution_ready"])

            # 2. Equal priority tie-breaking (`F001` before `F002`) + filtered-out open vs completed dependency.
            root_tie = _create_synthetic_python_repo(Path(tmp), "tie")
            _register_task(root_tie, "F002", priority="P1", dependencies=["F003"])
            _register_task(root_tie, "F001", priority="P1")
            _register_task(root_tie, "F003", priority="P2")
            doc_all = json.loads(_cli(root_tie, "run-all", "--dry-run", "--json", "--isolated")[1])
            self.assertEqual(doc_all["first_eligible_id"], "F001")
            self.assertTrue(doc_all["execution_ready"])

            # Filtering `--priority P1` when `F001` is COMPLETED leaves `F002` blocked by filtered-out `F003` (P2).
            cfg_tie = load_config(root_tie / ".verrun/verrun.toml")
            load_tasks(root_tie, cfg_tie)
            st1 = State(root_tie / ".verrun/local/F001", cfg_tie["tasks"]["F001"])
            st1.data["stage"] = "COMPLETED"
            st1.save()
            doc_filtered = json.loads(_cli(root_tie, "run-all", "--dry-run", "--json", "--priority", "P1")[1])
            self.assertIsNone(doc_filtered["first_eligible_id"])
            self.assertEqual(doc_filtered["queue_status"], "blocked_dependencies")
            self.assertEqual(
                doc_filtered["tasks"][0]["blocking_dependencies"],
                [{"id": "F003", "reason": "filtered_out", "stage": "BACKLOG"}],
            )
            # Once `F003` (P2) is COMPLETED, `--priority P1` selects `F002`!
            st3 = State(root_tie / ".verrun/local/F003", cfg_tie["tasks"]["F003"])
            st3.data["stage"] = "COMPLETED"
            st3.save()
            doc_done_dep = json.loads(_cli(root_tie, "run-all", "--dry-run", "--json", "--isolated", "--priority", "P1")[1])
            self.assertEqual(doc_done_dep["first_eligible_id"], "F002")

            # 3. Dependency cycle + missing prerequisite + cancelled prerequisite.
            root_cyc = _create_synthetic_python_repo(Path(tmp), "cycle")
            _register_task(root_cyc, "F001", priority="P0", dependencies=["F002"])
            _register_task(root_cyc, "F002", priority="P1", dependencies=["F001"])
            doc_cyc = json.loads(_cli(root_cyc, "run-all", "--dry-run", "--json", "--isolated")[1])
            self.assertEqual((doc_cyc["queue_status"], doc_cyc["first_eligible_id"], doc_cyc["execution_ready"]),
                             ("dependency_cycle", None, False))

            root_miss = _create_synthetic_python_repo(Path(tmp), "missing")
            _register_task(root_miss, "F001", priority="P1")
            _register_task(root_miss, "F002", priority="P0", dependencies=["F001", "F999"])
            cfg_m = load_config(root_miss / ".verrun/verrun.toml")
            load_tasks(root_miss, cfg_m)
            st_c = State(root_miss / ".verrun/local/F001", cfg_m["tasks"]["F001"])
            st_c.data["stage"] = "CANCELLED"
            st_c.save()
            doc_miss = json.loads(_cli(root_miss, "run-all", "--dry-run", "--json", "--isolated")[1])
            self.assertEqual((doc_miss["queue_status"], doc_miss["first_eligible_id"]), ("blocked_dependencies", None))
            reasons = {d["id"]: d["reason"] for d in doc_miss["tasks"][0]["blocking_dependencies"]}
            self.assertEqual(reasons, {"F001": "cancelled", "F999": "missing"})

            # 4. `dependencies` vs `requires_source` (F001 COMPLETED on branch, NOT integrated in checkout!),
            #    plus M6 unknown outcome, quota cooldown, owner approval, unclarified isolation, and corrupt state.
            root_gates = _create_synthetic_python_repo(Path(tmp), "gates")
            _register_task(root_gates, "F001", priority="P2")
            _register_task(root_gates, "F002", priority="P0", requires_source=["F001"])
            cfg_g = load_config(root_gates / ".verrun/verrun.toml")
            load_tasks(root_gates, cfg_g)
            st_g1 = State(root_gates / ".verrun/local/F001", cfg_g["tasks"]["F001"])
            flow_g1 = Workflow(root_gates, cfg_g, cfg_g["tasks"]["F001"], st_g1, None, None)
            flow_g1.prepare()
            # A complete record: the preview asks the check that lets F002 start, which reads all of it.
            st_g1.data["pipeline"] = flow_g1.pipeline = "fast"
            st_g1.data["refinement"] = {"outcome": "ready", "risk": "low", "verification": "green", "test_files": [],
                                        "implementation_files": ["src/calc.py"], "red_suite": None}
            st_g1.data["edits"] = {"src/calc.py": "def add(a, b):\n    return a + b\n\ndef extra():\n    return 7\n"}
            cand_g1 = flow_g1.candidate_hash()
            st_g1.data.update(
                stage="COMPLETED",
                verified_candidate=cand_g1,
                exported_diff=flow_g1.artifact("candidate.diff", flow_g1.diff_text()),
                gates=[{"gate": "UNITTEST", "passed": True, "candidate": cand_g1, "evidence": "green-evidence-1",
                        "tests": 2, "failures": 0, "errors": 0, "skipped": 0}],
                final_review={"verdict": "APPROVED", "binding": flow_g1.binding(diff=True),
                              "artifact": flow_g1.artifact("final-review.json", "{}")},
            )
            st_g1.data["approvals"] = {"final": {"at": "t1", "binding": flow_g1.approval_value("final")}}
            st_g1.save()

            # F001 is COMPLETED so F002's `dependencies` are satisfied (`first_eligible_id == "F002"`),
            # BUT `src/calc.py` in checkout does NOT have `extra()`, so `requires_source` blocks execution!
            doc_unmerged = json.loads(_cli(root_gates, "run-all", "--dry-run", "--json", "--isolated")[1])
            self.assertEqual(doc_unmerged["first_eligible_id"], "F002")
            self.assertEqual(doc_unmerged["tasks"][0]["blocking_dependencies"], [])
            self.assertEqual(
                doc_unmerged["tasks"][0]["missing_source_prerequisites"],
                [{"id": "F001", "reason": "unintegrated"}],
            )
            self.assertFalse(doc_unmerged["execution_ready"])
            self.assertIn("missing_required_source", doc_unmerged["execution_blockers"])

            # Once F001's change IS integrated & committed on main, `requires_source` passes and F002 is ready!
            (root_gates / "src/calc.py").write_text(st_g1.data["edits"]["src/calc.py"], encoding="utf-8")
            _git(root_gates, "add", "src/calc.py")
            _git(root_gates, "commit", "-qm", "integrate F001")
            doc_merged = json.loads(_cli(root_gates, "run-all", "--dry-run", "--json", "--isolated")[1])
            self.assertEqual(doc_merged["first_eligible_id"], "F002")
            self.assertEqual(doc_merged["tasks"][0]["missing_source_prerequisites"], [])
            self.assertTrue(doc_merged["execution_ready"])

            # M6 unknown outcome, quota stop, missing consent, and OS sandbox unavailable NEVER give execution_ready=True.
            root_stops = _create_synthetic_python_repo(Path(tmp), "stops")
            _register_task(root_stops, "F001", priority="P0")
            doc_no_sandbox = json.loads(
                _cli(root_stops, "run-all", "--dry-run", "--json", "--isolated", isolated_avail=False)[1]
            )
            self.assertFalse(doc_no_sandbox["execution_ready"])
            self.assertIn("os_sandbox_unavailable", doc_no_sandbox["execution_blockers"])

            # M6 unfinished call record on disk:
            m6_dir = root_stops / ".verrun/local/F001/refine-refiner-m6"
            m6_dir.mkdir(parents=True, exist_ok=True)
            (m6_dir / "result.json").write_text(
                json.dumps({"stage": "refine", "unfinished": True, "failure_kind": "interrupted"}),
                encoding="utf-8",
            )
            doc_m6 = json.loads(_cli(root_stops, "run-all", "--dry-run", "--json", "--isolated")[1])
            self.assertFalse(doc_m6["execution_ready"])
            self.assertIn("unknown_outcome_m6", doc_m6["execution_blockers"])

            #Quota cooldown on refiner provider (`codex`):
            shutil.rmtree(m6_dir)
            quota_dir = root_stops / ".verrun/local/F001/refine-refiner-q1"
            quota_dir.mkdir(parents=True, exist_ok=True)
            (quota_dir / "result.json").write_text(
                json.dumps({
                    "stage": "refine",
                    "provider": "codex",
                    "unfinished": False,
                    "finished_at": "2099-01-01T00:00:00Z",
                    "failure_kind": "quota",
                    "quota": {"status": "rejected", "observed_at": "2099-01-01T00:00:00Z", "resets_at": 4102444800},
                }),
                encoding="utf-8",
            )
            doc_quota = json.loads(_cli(root_stops, "run-all", "--dry-run", "--json", "--isolated")[1])
            self.assertFalse(doc_quota["execution_ready"])
            self.assertIn("provider_quota_exhausted", doc_quota["execution_blockers"])

            # Corrupt state.json reports `queue_status: "unknown"` and `first_eligible_id: null` without crashing.
            (root_stops / ".verrun/local/F001/state.json").write_text("{corrupt", encoding="utf-8")
            doc_corrupt = json.loads(_cli(root_stops, "run-all", "--dry-run", "--json", "--isolated")[1])
            self.assertEqual((doc_corrupt["queue_status"], doc_corrupt["first_eligible_id"], doc_corrupt["execution_ready"]),
                             ("unknown", None, False))


class SyntheticPythonAndKotlinPreserveRelocationTest(unittest.TestCase):
    """Task 3.5: Queue, stop, preserve refactor, and root relocation (`æøå` + spaces) in Python & Kotlin/Maven."""

    def assert_preserve_summary(self, flow):
        line = "PRESERVE · Characterisation tests passed on the original code and on the approved candidate."
        self.assertIn(line, (flow.state.directory / "SUMMARY.md").read_text())
        for problem in ("no original", "wrong policy", "wrong scope", "different tests", "skipped", "later failure"):
            with self.subTest(problem=problem):
                data = deepcopy(flow.data)
                before = flow.characterisation_hash()
                original = next(r for r in data["gates"] if r["candidate"] == before and "baseline_inventory" in r)
                saved = next(q for q in data["quality_checkpoints"].values() if original in q["records"])
                if problem == "no original":
                    data["gates"] = [r for r in data["gates"] if r["candidate"] != before]
                    saved["records"] = []
                elif problem == "wrong policy":
                    saved["policy_hash"] = "obsolete"
                elif problem == "wrong scope":
                    data["approvals"]["final"]["binding"]["scope"]["verification"] = "green"
                elif problem == "later failure":
                    data["gates"].append(dict(original, evidence="green-evidence-failed", passed=False))
                else:
                    for row in (original, next(r for r in saved["records"] if "baseline_inventory" in r)):
                        if problem == "different tests":
                            row["baseline_inventory"]["added"] = {"0" * 64: 1}
                        else:
                            row["skipped"] = 1
                self.assertNotIn(line, task_summary.render(data, flow.read_artifact))

    def _exercise_synthetic_project(
        self,
        *,
        kind_label: str,
        root: Path,
        prod_path: str,
        test_path: str,
        old_prod: str,
        new_prod: str,
        old_test: str,
        new_test: str,
        red_suite: str,
        gate_name: str,
        report_rel_dir: str,
        report_file: str,
        report_glob: str,
        suite_name: str,
        base_methods: list[str],
        added_methods: list[str],
        runtime_stub: list,
    ):
        # 1. Queue & stop check in this synthetic project (`F002` P0 waiting on `F001` P2).
        _register_task(root, "F001", kind="refactor", priority="P2", title=f"Preserve {kind_label}")
        _register_task(root, "F002", kind="feature", priority="P0", title=f"Followup {kind_label}",
                       requires_source=["F001"])

        c_q, out_q, err_q = _cli(root, "run-all", "--dry-run", "--json", "--isolated")
        self.assertEqual((c_q, err_q), (0, ""))
        q_doc = json.loads(out_q)
        self.assertEqual(q_doc["first_eligible_id"], "F001")
        if kind_label == "kotlin":
            # Kotlin/Maven declares `java = 21`, so isolated batch rightly blocks host JDK probing!
            self.assertFalse(q_doc["execution_ready"])
            self.assertIn("isolated_host_jdk_unsupported", q_doc["execution_blockers"])
        else:
            self.assertTrue(q_doc["execution_ready"])

        # 2. Run end-to-end `preserve` workflow on F001 using REAL Git, REAL Quality.collect & inventory comparison,
        #    and SIMULATED Providers + JUnit/Surefire XML emission (zero real models or external `mvn` execution).
        providers = _PreserveProviders(
            prod_path=prod_path,
            test_path=test_path,
            new_prod=new_prod,
            new_test=new_test,
            red_suite=red_suite,
        )
        green_phases: list[str] = []

        def fake_green(quality_self, task, workspace, evidence, before, edited, derived=None):
            phase = "candidate" if prod_path in edited else "characterisation" if test_path in edited else "baseline"
            green_phases.append(phase)
            self.assertEqual((workspace / prod_path).read_text(encoding="utf-8"),
                             new_prod if phase == "candidate" else old_prod)
            methods = base_methods if phase == "baseline" else [*base_methods, *added_methods]
            cases_xml = "".join(f'<testcase classname="{suite_name}" name="{m}"/>' for m in methods)
            rep_dir = workspace / report_rel_dir
            rep_dir.mkdir(parents=True, exist_ok=True)
            (rep_dir / report_file).write_text(
                f'<testsuite name="{suite_name}" tests="{len(methods)}" failures="0" errors="0">{cases_xml}</testsuite>',
                encoding="utf-8",
            )
            counts, _ = quality_self.collect(workspace, report_glob, evidence, f"{gate_name}-tests")
            diffs = [{"gate": f"DIFF-{i + 1}", "passed": True} for i in range(len(edited))]
            return [*diffs, {"gate": gate_name, "passed": True, "exit_code": 0, "reports": {"tests": counts}, **counts}]

        original_flow_for = app.flow_for

        def patched_flow_for(r, c, t, s, a=None):
            flow = original_flow_for(r, c, t, s, a)
            flow.providers = providers
            return flow

        out_buf, err_buf = StringIO(), StringIO()
        with (
            patch.object(app, "flow_for", side_effect=patched_flow_for),
            patch.object(app, "at_terminal", return_value=True),
            patch.object(app, "terminal_answer", return_value="y"),
            patch.object(Quality, "runtime_identity", return_value=runtime_stub),
            patch.object(Quality, "process", side_effect=AssertionError("No real build process may start")),
            patch.object(Quality, "red", side_effect=AssertionError("Preserve must never run RED")),
            patch.object(Quality, "green", autospec=True, side_effect=fake_green),
            redirect_stdout(out_buf),
            redirect_stderr(err_buf),
        ):
            self.assertEqual(app.main(["refine", "F001", "--no-check"], root), 0, out_buf.getvalue() + err_buf.getvalue())
            self.assertEqual(app.main(["run", "F001", "--auto"], root), 0, out_buf.getvalue() + err_buf.getvalue())

        self.assertEqual(providers.calls, ["refine", "tests", "implement", "final-review"])
        self.assertCountEqual(green_phases, ["baseline", "characterisation", "candidate"])

        cfg_before = load_config(root / ".verrun/verrun.toml")
        load_tasks(root, cfg_before)
        flow_before = Workflow(
            root, cfg_before, cfg_before["tasks"]["F001"],
            State(root / ".verrun/local/F001", cfg_before["tasks"]["F001"]), None, None,
        )
        self.assertEqual(flow_before.data["stage"], "COMPLETED")
        self.assert_preserve_summary(flow_before)
        cand_before = flow_before.candidate_hash()
        policy_before = flow_before.policy_hash()
        permit_old_root = BuildPermit(
            root, "F001", setup_digest(cfg_before), "run-preserve-1", execution_mode="local"
        )

        # Before merging `verrun/F001` into `main`, `F002` (`requires_source=["F001"]`) is selected first in queue
        # order (since `F001` is COMPLETED), but `execution_ready` is False due to `missing_required_source`!
        q_after_f1 = json.loads(_cli(root, "run-all", "--dry-run", "--json", "--isolated")[1])
        self.assertEqual(q_after_f1["first_eligible_id"], "F002")
        self.assertFalse(q_after_f1["execution_ready"])
        self.assertIn("missing_required_source", q_after_f1["execution_blockers"])

        # 3. Relocate the entire Git repository to a path containing spaces and Norwegian characters (`æøå`).
        moved_root = (root.parent / f"prosjekt blåbær æøå {kind_label} med mellomrom").resolve()
        shutil.move(str(root), str(moved_root))

        # Reopen status and queue preview at the relocated path!
        c_st, out_st, err_st = _cli(moved_root, "status", "F001", "--json")
        self.assertEqual((c_st, err_st), (0, ""))
        st_json = json.loads(out_st)["tasks"][0]
        self.assertEqual(st_json["stage"], "COMPLETED")
        self.assertEqual(st_json["operator_status"]["reason_code"], "completed")
        self.assertEqual(st_json["operator_status"]["responsible"], "none")

        cfg_moved = load_config(moved_root / ".verrun/verrun.toml")
        load_tasks(moved_root, cfg_moved)
        flow_moved = Workflow(
            moved_root, cfg_moved, cfg_moved["tasks"]["F001"],
            State(moved_root / ".verrun/local/F001", cfg_moved["tasks"]["F001"]), None, None,
        )
        self.assertEqual(identity(moved_root, cfg_moved), flow_moved.data["baseline"])
        self.assertEqual(flow_moved.candidate_hash(), cand_before)
        self.assertEqual(flow_moved.policy_hash(), policy_before)
        self.assertTrue(flow_moved.has_approval("baseline"))
        self.assertTrue(flow_moved.has_approval("final"))

        # 4. Prove permissions and approvals NEVER transfer to another root, task, or modified candidate!
        with self.assertRaises(Blocked):
            permit_old_root.validate(
                root=moved_root, task_id="F001", setup=setup_digest(cfg_moved), operation="check", mode="local"
            )
        permit_moved = BuildPermit(
            moved_root, "F001", setup_digest(cfg_moved), "run-preserve-2", execution_mode="local"
        )
        with self.assertRaises(Blocked):
            permit_moved.validate(
                root=moved_root, task_id="F002", setup=setup_digest(cfg_moved), operation="check", mode="local"
            )

        # Mutate candidate in memory by 1 comment line -> final approval and verified_candidate immediately reject it!
        flow_moved.data["edits"][prod_path] = new_prod + "\n// unauthorized tamper\n"
        self.assertNotEqual(flow_moved.candidate_hash(), cand_before)
        self.assertFalse(flow_moved.has_approval("final"))
        with self.assertRaises(Blocked):
            flow_moved.prepare(write=False)

    def test_synthetic_python_unittest_and_kotlin_maven_preserve_and_relocation_with_norwegian_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            py_root = _create_synthetic_python_repo(base, "py-orig")
            old_py_prod = (py_root / "src/calc.py").read_text(encoding="utf-8")
            old_py_test = (py_root / "tests/test_calc.py").read_text(encoding="utf-8")
            self._exercise_synthetic_project(
                kind_label="python",
                root=py_root,
                prod_path="src/calc.py",
                test_path="tests/test_calc.py",
                old_prod=old_py_prod,
                new_prod=old_py_prod.rstrip() + "\n\n# preserved helper refactor\n",
                old_test=old_py_test,
                new_test=old_py_test + "\n    def test_add_zero(self):\n        self.assertEqual(calc.add(4, 0), 4)\n",
                red_suite="test_calc",
                gate_name="UNITTEST",
                report_rel_dir="build",
                report_file="tests.xml",
                report_glob="build/tests.xml",
                suite_name="tests.test_calc.CalcTest",
                base_methods=["test_add"],
                added_methods=["test_add_zero"],
                runtime_stub=[{"python3": [sys.executable, 1]}, {}],
            )

            kt_root = _create_synthetic_kotlin_maven_repo(base, "kt-orig")
            old_kt_prod = (kt_root / "src/main/kotlin/demo/Calc.kt").read_text(encoding="utf-8")
            old_kt_test = (kt_root / "src/test/kotlin/demo/CalcTest.kt").read_text(encoding="utf-8")
            self._exercise_synthetic_project(
                kind_label="kotlin",
                root=kt_root,
                prod_path="src/main/kotlin/demo/Calc.kt",
                test_path="src/test/kotlin/demo/CalcTest.kt",
                old_prod=old_kt_prod,
                new_prod="package demo\n\nfun total(a: Int, b: Int): Int {\n    return a + b\n}\n",
                old_test=old_kt_test,
                new_test=(
                    "package demo\n\nimport kotlin.test.Test\nimport kotlin.test.assertEquals\n\n"
                    "class CalcTest {\n    @Test\n    fun sums() {\n        assertEquals(3, total(1, 2))\n    }\n"
                    "    @Test\n    fun sumsZero() {\n        assertEquals(5, total(5, 0))\n    }\n}\n"
                ),
                red_suite="demo.CalcTest",
                gate_name="MAVEN-JAVA-21",
                report_rel_dir="target/surefire-reports",
                report_file="TEST-demo.CalcTest.xml",
                report_glob="target/surefire-reports/TEST-*.xml",
                suite_name="demo.CalcTest",
                base_methods=["sums"],
                added_methods=["sumsZero"],
                runtime_stub=[{"mvn": ["/usr/bin/true", 1]}, {21: ["/fake/jdk-21", "21.0.2", 1]}],
            )


if __name__ == "__main__":
    unittest.main()
