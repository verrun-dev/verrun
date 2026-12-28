"""Unified read-only operator_status across CLI `status --json` and `ReadOnlyController`.

Covers:
1. Two simultaneous `F001` tasks in separate project roots with only Git on PATH
   without Warp, AoE, tmux, or Tailscale, proving zero file creation, zero state mutation,
   and zero model calls.
2. Active sibling thread with an in-flight `"unfinished": true` call record (`working` / `engine`,
   never misclassified as M6 `unknown_outcome`).
3. True unknown outcome (M6) across Ctrl-C pause before first resume, declined crash prompt with
   `extra_calls_since`, `SIGKILL` in non-interrupted `IMPLEMENTATION`, and unreadable call record
   without artifact — vs clarified interruptions (`clarified_unfinished`, including clarified
   corrupt `result.json`, and saved deliverables).
4. Saved/replayed writer answers, call-limit and extra-call refusals, quota stops, unavailable /
   corrupt `state.json`, and completed/cancelled tasks carrying stale stop notes or drift.
5. Baseline drift distinguishing `refine`, `approve_baseline`, and `inspect`, and proving missing
   `needs_approval` never grants permission.
6. Strict closed vocabulary, zero private/path/command/model/hash leakage, 38-column fixed-text
   rendering, and JSON-RPC error responses for unknown methods, unknown parameters, extra top-level
   fields, and unregistered tasks.
"""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC))

from verrun import controller, main as app, views
from verrun.core import State, load_config
from verrun.intake import load_tasks
from verrun.workflow import Workflow


CLEAN_ENV = {
    "HOME": str(Path.home()),
    "PATH": "/usr/bin:/bin",
    "LANG": "en_US.UTF-8",
    "GIT_OPTIONAL_LOCKS": "0",
    "PYTHONDONTWRITEBYTECODE": "1",
    "NO_COLOR": "1",
    "PYTHONPATH": str(SRC),
}


def _git_program() -> Path:
    # Keep the runner's Git. On an isolated Mac /usr/bin/git is an Xcode launcher.
    program = shutil.which("git")
    if not program:
        raise FileNotFoundError("Operator tests require Git on the test runner's PATH")
    return Path(program).absolute()


def _git(root: Path, *args: str) -> str:
    return subprocess.check_output(
        [_git_program(), "-c", "core.fsmonitor=false", *args], cwd=root, env=CLEAN_ENV, text=True
    ).strip()


def _create_project(base: Path, name: str, *, project_title: str) -> tuple[Path, dict, dict]:
    root = (base / name).resolve()
    fixture = Path(__file__).resolve().parent / "fixtures/python-project"
    shutil.copytree(fixture, root)
    verrun_toml = (root / ".verrun/verrun.toml").read_text(encoding="utf-8")
    verrun_toml = __import__("re").sub(
        r'^project\s*=\s*"[^"]*"',
        f'project = "{project_title}"',
        verrun_toml,
        count=1,
        flags=__import__("re").M,
    )
    (root / ".verrun/verrun.toml").write_text(verrun_toml, encoding="utf-8")
    (root / ".gitignore").write_text("build/\n.verrun/local/\n__pycache__/\n", encoding="utf-8")
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.name", "Operator Test")
    _git(root, "config", "user.email", "operator@example.invalid")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", f"init {project_title}")
    (root / ".verrun/verrun.local.toml").write_text(
        "[verrun]\nsubscription_confirmed = true\nclaude_authorized = true\n",
        encoding="utf-8",
    )
    request = "Private specification body with secret_path=/private/secret and model codex."
    task = {
        "id": "F001",
        "directory": ".verrun/local/tasks/F001",
        "kind": "feature",
        "priority": "P1",
        "title": f"Private title for {project_title}",
        "imported": False,
        "dependencies": [],
        "requires_source": [],
        "intake_hash": sha256(request.encode()).hexdigest(),
    }
    tdir = root / task["directory"]
    tdir.mkdir(parents=True, exist_ok=True)
    (tdir / "SPEC.md").write_text(f"# F001 · {task['title']}\n\n## Request\n\n{request}\n", encoding="utf-8")
    (tdir / "intake.json").write_text(json.dumps(task, indent=2) + "\n", encoding="utf-8")
    cfg = load_config(root / ".verrun/verrun.toml")
    load_tasks(root, cfg)
    return root, cfg, cfg["tasks"]["F001"]


def _tree_fingerprint(root: Path) -> tuple[str, str, dict[str, tuple[bytes, int]]]:
    head = _git(root, "rev-parse", "HEAD")
    dirty = _git(root, "status", "--porcelain")
    files = {
        p.relative_to(root).as_posix(): (sha256(p.read_bytes()).digest(), p.stat().st_mtime_ns)
        for p in sorted(root.rglob("*"))
        if p.is_file() and ".git/" not in p.relative_to(root).as_posix()
    }
    return head, dirty, files


def _make_ro(root: Path) -> controller.ReadOnlyController:
    return controller.ReadOnlyController(
        root,
        lambda r, c, t, s: Workflow(r, c, t, s, None, None),
        app.look,
    )


def _rpc_line(ro: controller.ReadOnlyController, payload: dict) -> dict:
    out = StringIO()
    controller.serve(ro, StringIO(json.dumps(payload) + "\n"), out)
    return json.loads(out.getvalue().strip())


class OperatorStatusPureModuleTest(unittest.TestCase):
    """Import isolation, closed lists, missing-needs_approval safety, and 38-char compact formatting."""

    def test_fresh_process_import_loads_only_three_modules_and_keeps_stop_decisions_at_fifteen(self):
        code = (
            "import json, sys; "
            f"sys.path.insert(0, {str(SRC)!r}); "
            "import verrun.task_views.operator_status; "
            "op_loaded = sorted(k for k in sys.modules if k == 'verrun' or k.startswith('verrun.')); "
            "print(json.dumps(op_loaded))"
        )
        op_loaded = json.loads(subprocess.check_output([sys.executable, "-B", "-c", code], env=CLEAN_ENV, text=True))
        self.assertEqual(
            op_loaded,
            ["verrun", "verrun.task_views", "verrun.task_views.operator_status"],
        )

        sd_code = (
            "import json, sys; "
            f"sys.path.insert(0, {str(SRC)!r}); "
            "import verrun.task_views.stop_decisions; "
            "loaded = sorted(k for k in sys.modules if k == 'verrun' or k.startswith('verrun.')); "
            "print(json.dumps(loaded))"
        )
        sd_loaded = json.loads(subprocess.check_output([sys.executable, "-B", "-c", sd_code], env=CLEAN_ENV, text=True))
        self.assertLessEqual(len(sd_loaded), 15, f"stop_decisions loaded too many modules: {sd_loaded}")

    def test_missing_needs_approval_grants_no_permission_and_all_compact_lines_fit_38_chars(self):
        from verrun.task_views import operator_status as ops

        # Unapproved REFINED with ready outcome and needs_approval=None/False still requires owner approval!
        for stage in ("REFINED", "PLAN_APPROVAL_REQUIRED", "FINAL_APPROVAL_REQUIRED"):
            res = ops.derive_operator_status(
                ops.OperatorFacts(
                    task_id="F001",
                    stage=stage,
                    activity="idle",
                    stop_code=None,
                    needs_approval=None,
                    has_baseline_approval=False,
                    refinement_outcome="ready",
                    model_calls=1,
                )
            )
            self.assertEqual((res["reason_code"], res["responsible"], res["activity"]),
                             ("approval", "owner", "waiting_for_approval"))

        # Every closed-list combination renders in <= 38 ASCII characters with zero untrusted prose.
        for reason in ops.REASON_CODES:
            actions = ("approve_baseline", "refine", "inspect") if reason == "baseline_changed" else (None,)
            for action in actions:
                for calls in (0, 1, 14, None):
                    sample = {
                        "schema_version": 1,
                        "id": "F001",
                        "stage": "unknown" if reason == "unavailable" else "IMPLEMENTATION",
                        "activity": "unknown" if reason == "unavailable" else "idle",
                        "reason_code": reason,
                        "responsible": "unknown" if reason == "unavailable" else "operator",
                        "baseline_action": action,
                        "model_calls": calls,
                    }
                    line = ops.format_compact_line("rabattlab", sample)
                    self.assertLessEqual(len(line), 38, f"Exceeded 38 cols ({len(line)}): {line!r}")
                    self.assertTrue(line.isascii() and line.isprintable(), line)


class TwoProjectsAndCleanPathTest(unittest.TestCase):
    """Two simultaneous F001 in separate roots on clean PATH without Warp, AoE, tmux, or Tailscale."""

    def test_parallel_f001_in_two_roots_on_clean_path_match_cli_and_controller_without_writes(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            # Hosted Linux runners may include tmux in /usr/bin. Expose only the Git used by status.
            tools = base / "bin"
            tools.mkdir()
            (tools / "git").symlink_to(_git_program())
            env = dict(CLEAN_ENV, PATH=str(tools))
            for tool in ("warp", "aoe", "tmux", "tailscale"):
                self.assertIsNone(shutil.which(tool, path=env["PATH"]))
            # Project alpha: fresh BACKLOG without state.json on disk!
            alpha_root, _, _ = _create_project(base, "alpha-secret-project", project_title="alpha-private")
            # Project beta: drifted policy on unrefined BACKLOG -> baseline_changed / refine, 0 calls.
            beta_root, beta_cfg, beta_task = _create_project(base, "beta-secret-project", project_title="beta-private")
            beta_state = State(beta_root / ".verrun/local/F001", beta_task)
            beta_flow = Workflow(beta_root, beta_cfg, beta_task, beta_state, None, None)
            beta_flow.prepare()
            beta_state.data["policy_hash"] = "0" * 64
            beta_state.save()

            self.assertFalse((alpha_root / ".verrun/local/F001/state.json").exists())
            alpha_before = _tree_fingerprint(alpha_root)
            beta_before = _tree_fingerprint(beta_root)

            def query_checkout(root: Path) -> tuple[dict, dict, dict]:
                cli_proc = subprocess.run(
                    [sys.executable, "-B", "-m", "verrun.main", "status", "F001", "--json"],
                    cwd=root, env=env, stdin=subprocess.DEVNULL,
                    capture_output=True, text=True, check=True, timeout=20,
                )
                cli_task, = json.loads(cli_proc.stdout)["tasks"]
                wire = (
                    json.dumps({"jsonrpc": "2.0", "id": 1, "method": "status", "params": {"task": "F001"}}) + "\n"
                    + json.dumps({"jsonrpc": "2.0", "id": 2, "method": "operator_status", "params": {"task": "F001"}}) + "\n"
                )
                rpc_proc = subprocess.run(
                    [sys.executable, "-B", "-m", "verrun.main", "serve", "--stdio", "--read-only"],
                    cwd=root, env=env, input=wire,
                    capture_output=True, text=True, check=True, timeout=20,
                )
                r1, r2 = [json.loads(line) for line in rpc_proc.stdout.splitlines()]
                self.assertNotIn("error", r1)
                self.assertNotIn("error", r2)
                return cli_task, r1["result"], r2["result"]

            with ThreadPoolExecutor(max_workers=2) as pool:
                (alpha_cli, alpha_ro_status, alpha_op), (beta_cli, beta_ro_status, beta_op) = list(
                    pool.map(query_checkout, [alpha_root, beta_root])
                )

            # Existing status schema_version=1 and fixed 6-key contract on alpha remain untouched!
            self.assertEqual(
                set(alpha_ro_status),
                {"schema_version", "id", "stage", "stop_code", "needs_approval", "model_calls"},
            )
            # CLI operator_status and ReadOnlyController operator_status are byte-for-byte identical!
            self.assertEqual(alpha_cli["operator_status"], alpha_op)
            self.assertEqual(beta_cli["operator_status"], beta_op)

            self.assertEqual(alpha_op, {
                "schema_version": 1,
                "id": "F001",
                "stage": "BACKLOG",
                "activity": "idle",
                "reason_code": "ready",
                "responsible": "operator",
                "baseline_action": None,
                "model_calls": 0,
            })
            self.assertEqual(beta_op, {
                "schema_version": 1,
                "id": "F001",
                "stage": "BACKLOG",
                "activity": "idle",
                "reason_code": "baseline_changed",
                "responsible": "operator",
                "baseline_action": "refine",
                "model_calls": 0,
            })

            # Zero leakage of project names, paths, commands, model names, titles, or hashes.
            serialized = json.dumps([alpha_op, beta_op])
            for forbidden in ("alpha", "beta", "private", "secret", "verrun", "/", "codex", "claude", "gemini"):
                self.assertNotIn(forbidden, serialized)

            # Zero files created (alpha still has no state.json!) and zero bytes/mtimes changed!
            self.assertFalse((alpha_root / ".verrun/local/F001/state.json").exists())
            self.assertEqual(_tree_fingerprint(alpha_root), alpha_before)
            self.assertEqual(_tree_fingerprint(beta_root), beta_before)


class OperatorStatusScenarioMatrixTest(unittest.TestCase):
    """Counterexamples and full matrix of active sibling, M6, drift, refusals, quota, corrupt state, and RPC errors."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root, self.cfg, self.task = _create_project(
            Path(self.tmp.name), "proj-matrix", project_title="secret-proj"
        )

    def _state_and_flow(self) -> tuple[State, Workflow]:
        state = State(self.root / ".verrun/local/F001", self.task)
        flow = Workflow(self.root, self.cfg, self.task, state, None, None)
        return state, flow

    def _write_call_record(self, name: str, content: dict | str) -> Path:
        run_dir = self.root / ".verrun/local/F001" / name
        run_dir.mkdir(parents=True, exist_ok=True)
        target = run_dir / "result.json"
        text = content if isinstance(content, str) else json.dumps(content)
        target.write_text(text, encoding="utf-8")
        return target

    def _check_both(self) -> dict:
        ro = _make_ro(self.root)
        op = ro.call("operator_status", {"task": "F001"})
        cfg, local = ro.project()
        t = cfg["tasks"]["F001"]
        flow = Workflow(self.root, cfg, t, State(local / "F001", t), None, None)
        flow.collect_runs()
        cli_info = views.status(flow, app.look(flow), settled=True)
        self.assertEqual(cli_info["operator_status"], op)
        self.assertEqual(
            set(op),
            {"schema_version", "id", "stage", "activity", "reason_code", "responsible",
             "baseline_action", "model_calls"},
        )
        return op

    def test_active_sibling_thread_with_unfinished_marker_is_working_engine_not_m6(self):
        state, flow = self._state_and_flow()
        flow.prepare()
        state.data.update(
            stage="IMPLEMENTATION",
            timing={"active_seconds": 0.0, "active": {"pid": os.getpid(), "since": __import__("time").monotonic()}},
        )
        state.save()
        self._write_call_record(
            "implement-developer-live1",
            {"stage": "implement", "unfinished": True, "failure_kind": "interrupted", "started_at": "2026-12-26T17:00:01Z"},
        )
        op = self._check_both()
        self.assertEqual(op["activity"], "working")
        self.assertEqual(op["reason_code"], "active_run")
        self.assertEqual(op["responsible"], "engine")
        self.assertEqual(op["model_calls"], 1)

    def test_counterexample_sigkill_in_implementation_and_leaked_extra_calls_since_both_report_m6_owner(self):
        state, flow = self._state_and_flow()
        flow.prepare()
        # Case 1: Worker died with SIGKILL during IMPLEMENTATION (not in INTERRUPTED; dead PID).
        state.data.update(
            stage="IMPLEMENTATION",
            timing={"active": {"pid": 99999991, "since": 1.0}},
        )
        state.save()
        self._write_call_record(
            "implement-developer-dead1",
            {"stage": "implement", "unfinished": True, "failure_kind": "interrupted"},
        )
        with patch("verrun.timing.owner_running", return_value=False):
            op_sigkill = self._check_both()
        self.assertEqual(
            (op_sigkill["reason_code"], op_sigkill["responsible"]),
            ("unknown_outcome", "owner"),
            "Dead worker in IMPLEMENTATION with unfinished call record must report M6 unknown_outcome",
        )

        # Case 2: Ctrl-C pause with declined crash prompt that left `extra_calls_since` in timing.
        state.data.update(
            stage="PAUSED",
            resume_stage="IMPLEMENTATION",
            timing={"extra_calls_since": 10.0},
            events=[{"from": "IMPLEMENTATION", "to": "PAUSED", "at": "t1", "note": "Interrupted by owner"}],
        )
        state.save()
        op_paused = self._check_both()
        self.assertEqual((op_paused["reason_code"], op_paused["responsible"], op_paused["activity"]),
                         ("unknown_outcome", "owner", "paused"))

    def test_counterexample_clarified_corrupt_record_and_saved_answer_clear_m6(self):
        state, flow = self._state_and_flow()
        flow.prepare()
        # Corrupt/unreadable result.json on disk -> initially M6 unknown_outcome.
        self._write_call_record("implement-developer-corrupt1", "{broken json")
        state.data.update(
            stage="PAUSED",
            resume_stage="IMPLEMENTATION",
            events=[{"from": "IMPLEMENTATION", "to": "PAUSED", "at": "t1", "note": "Interrupted by owner"}],
        )
        state.save()
        op_unclarified = self._check_both()
        self.assertEqual((op_unclarified["reason_code"], op_unclarified["responsible"]), ("unknown_outcome", "owner"))

        # Owner clarifies the interruption at an interactive terminal (`clarified_unfinished` recorded).
        state.data["clarified_unfinished"] = ["implement-developer-corrupt1"]
        state.save()
        op_clarified = self._check_both()
        self.assertEqual(
            (op_clarified["reason_code"], op_clarified["responsible"], op_clarified["model_calls"]),
            ("paused", "operator", 1),
            "Clarified corrupt call record must stay counted (1) and no longer block as M6 unknown_outcome",
        )

    def test_replayed_answer_refusals_quota_refinement_incomplete_and_terminal_stages(self):
        state, flow = self._state_and_flow()
        flow.prepare()

        # 1. Saved empty writer answer (`replayed_answer`).
        empty_note = (
            "The writer proposed no file changes; its reasons are in a.md. "
            "A resume replays this saved answer: add --retry-agent to ask again."
        )
        state.data.update(
            stage="BLOCKED",
            resume_stage="IMPLEMENTATION",
            events=[{"from": "IMPLEMENTATION", "to": "BLOCKED", "at": "t1", "note": empty_note}],
        )
        state.save()
        self.assertEqual(self._check_both()["reason_code"], "replayed_answer")
        self.assertEqual(self._check_both()["responsible"], "operator")

        # 2. Quota stop.
        state.data.update(
            stage="BLOCKED",
            resume_stage="IMPLEMENTATION",
            events=[{"from": "IMPLEMENTATION", "to": "BLOCKED", "at": "t2", "note": "codex: quota"}],
        )
        state.save()
        op_quota = self._check_both()
        self.assertEqual((op_quota["reason_code"], op_quota["responsible"], op_quota["activity"]),
                         ("quota", "operator", "blocked"))

        # 3. Declined extra calls vs call_limit.
        extra_note = (
            "Waiting for your yes to 2 model calls beyond the 3 approved with the scope: "
            "correct by developer on codex/m. Why: failed check"
        )
        state.data.update(
            stage="PAUSED",
            resume_stage="IMPLEMENTATION",
            events=[{"from": "IMPLEMENTATION", "to": "PAUSED", "at": "t3", "note": extra_note}],
        )
        state.save()
        op_extra = self._check_both()
        self.assertEqual((op_extra["reason_code"], op_extra["responsible"]), ("extra_calls", "owner"))

        state.data.update(
            stage="PAUSED",
            resume_stage="IMPLEMENTATION",
            timing={"extra_calls_since": 5.0},
            events=[{"from": "IMPLEMENTATION", "to": "PAUSED", "at": "t4",
                     "note": "Model call limit reached: 8 of 8 used"}],
        )
        state.save()
        op_limit = self._check_both()
        self.assertEqual((op_limit["reason_code"], op_limit["responsible"], op_limit["activity"]),
                         ("call_limit", "owner", "paused"))

        # 4. Refinement incomplete (`needs_clarification`).
        from verrun.workflow_context import CONTEXT_LEVEL, PROMPT_CONTEXT

        state.data.pop("baseline", None)
        state.data.pop("stale", None)
        state.data.update(
            stage="REFINED",
            pipeline="fast",
            timing={},
            events=[],
            **{PROMPT_CONTEXT: CONTEXT_LEVEL},
            refinement={
                "outcome": "needs_clarification",
                "title": "Clarify",
                "risk": "low",
                "pipeline": "fast",
                "verification": "green",
                "paths": [],
                "findings": [],
                "test_files": [],
                "implementation_files": [],
                "red_suite": None,
                "test_updates": [],
            },
        )
        flow.pipeline = "fast"
        flow.configure_scope(state.data["refinement"])
        flow.prepare()
        state.save()
        op_inc = self._check_both()
        self.assertEqual((op_inc["reason_code"], op_inc["responsible"]), ("refinement_incomplete", "operator"))

        # 5. Completed & cancelled tasks with stale stop note and policy drift ignore old stop prose!
        diff_art = flow.artifact("candidate.diff", "")
        cand_hash = flow.candidate_hash()
        for terminal, expected_code in (("COMPLETED", "completed"), ("CANCELLED", "cancelled")):
            state.data.update(
                stage=terminal,
                stale=True,
                policy_hash="0" * 64,
                exported_diff=diff_art,
                approvals={"final": {"at": "t4", "binding": {"diff_hash": cand_hash}}},
                events=[{"from": "IMPLEMENTATION", "to": "PAUSED", "at": "t5",
                         "note": "An earlier model call was interrupted with unknown outcome: implement (x)."}],
            )
            state.save()
            op_done = self._check_both()
            self.assertEqual(
                (op_done["stage"], op_done["activity"], op_done["reason_code"],
                 op_done["responsible"], op_done["baseline_action"]),
                (terminal, expected_code, expected_code, "none", None),
            )

    def test_baseline_drift_distinguishes_refine_approve_baseline_and_inspect(self):
        state, flow = self._state_and_flow()
        flow.prepare()
        # 1) Unrefined task with drifted policy -> `refine` (operator).
        state.data["policy_hash"] = "0" * 64
        state.save()
        op_refine = self._check_both()
        self.assertEqual(
            (op_refine["reason_code"], op_refine["baseline_action"], op_refine["responsible"]),
            ("baseline_changed", "refine", "operator"),
        )

        # 2) Refined ready task whose unrelated policy drifted while scope files still match -> `approve_baseline` (owner).
        (self.root / ".verrun/local/F001/state.json").unlink()
        flow = Workflow(self.root, self.cfg, self.task, State(self.root / ".verrun/local/F001", self.task), None, None)
        flow.prepare()
        flow.data.update(
            stage="REFINED",
            refinement={
                "outcome": "ready",
                "title": "Add subtract",
                "risk": "low",
                "pipeline": "fast",
                "verification": "green",
                "paths": ["src/calc.py"],
                "findings": ["ok"],
                "test_files": ["tests/test_calc.py"],
                "implementation_files": ["src/calc.py"],
                "red_suite": None,
                "test_updates": [],
            },
            policy_hash="0" * 64,
        )
        flow.configure_scope(flow.data["refinement"])
        flow.state.save()
        op_approve = self._check_both()
        self.assertEqual(
            (op_approve["reason_code"], op_approve["baseline_action"], op_approve["responsible"]),
            ("baseline_changed", "approve_baseline", "owner"),
        )

        # 3) Unreadable baseline comparison (and missing baseline_changes action) -> `inspect` (operator), NEVER `approve_baseline`!
        flow.data["baseline"] = {"commit": "0" * 40, "fingerprint": "broken", "manifest": None}
        flow.data["stale"] = True
        flow.state.save()
        op_inspect = self._check_both()
        self.assertEqual(
            (op_inspect["reason_code"], op_inspect["baseline_action"], op_inspect["responsible"]),
            ("baseline_changed", "inspect", "operator"),
        )

    def test_unavailable_corrupt_state_returns_unknown_without_crashing_and_invalid_rpc_returns_errors(self):
        ro = _make_ro(self.root)
        state_path = self.root / ".verrun/local/F001/state.json"
        state_path.parent.mkdir(parents=True, exist_ok=True)

        for corrupt_payload in (
            "{not-valid-json",
            json.dumps({"task_id": "F001", "stage": "BACKLOG", "timing": None, "events": [], "approvals": {}}),
            json.dumps({"task_id": "F001", "stage": "REFINED", "timing": {}, "events": [], "approvals": None}),
        ):
            state_path.write_text(corrupt_payload, encoding="utf-8")
            before_bytes = state_path.read_bytes()
            reply = _rpc_line(ro, {"jsonrpc": "2.0", "id": 7, "method": "operator_status", "params": {"task": "F001"}})
            self.assertNotIn("error", reply)
            self.assertEqual(reply["result"], {
                "schema_version": 1,
                "id": "F001",
                "stage": "unknown",
                "activity": "unknown",
                "reason_code": "unavailable",
                "responsible": "unknown",
                "baseline_action": None,
                "model_calls": None,
            })
            # Legacy `status` on corrupt `timing: null` returns -32602 instead of crashing stdio loop with AttributeError!
            legacy_reply = _rpc_line(ro, {"jsonrpc": "2.0", "id": 8, "method": "status", "params": {"task": "F001"}})
            self.assertEqual(legacy_reply["error"]["code"], -32602)
            self.assertNotIn("secret-proj", json.dumps(legacy_reply))
            self.assertEqual(state_path.read_bytes(), before_bytes)

        # Unknown methods (-32601), unknown params (-32602), extra top-level keys (-32602), unknown task (-32602).
        r_unknown_method = _rpc_line(ro, {"jsonrpc": "2.0", "id": 9, "method": "approve", "params": {"task": "F001"}})
        self.assertEqual(r_unknown_method["error"]["code"], -32601)

        for bad_req in (
            {"jsonrpc": "2.0", "id": 10, "method": "operator_status", "params": {"task": "F001", "decision": "approve"}},
            {"jsonrpc": "2.0", "id": 11, "method": "operator_status", "params": {}},
            {"jsonrpc": "2.0", "id": 12, "method": "operator_status", "params": {"task": "../F001"}},
            {"jsonrpc": "2.0", "id": 13, "method": "operator_status", "params": {"task": "F999"}},
            {"jsonrpc": "2.0", "id": 14, "method": "operator_status", "params": {"task": "F001"}, "decision": "approve"},
        ):
            rep = _rpc_line(ro, bad_req)
            self.assertEqual(rep["error"]["code"], -32602, f"Expected -32602 for {bad_req}, got {rep}")


if __name__ == "__main__":
    unittest.main()
