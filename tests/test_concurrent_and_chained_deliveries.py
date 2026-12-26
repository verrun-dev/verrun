"""End-to-end proofs for concurrent same-checkout deliveries, conflicts, AoE rules, and 10+10 chains.

Every test runs with Python 3.11+ standard library only, fake model providers, real temporary Git
repositories, isolated Git config, and real Quality (unittest_junit.py). Zero sleep, zero network,
zero skipped tests.
"""
from copy import deepcopy
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS / "src"))

from verrun import cli_inspect, commit, source_requirements, views
from verrun.cli_commands import task_stops
from verrun.controller import Controller, ReadOnlyController
from verrun.core import Blocked, INTERRUPTED, State, identity, load_config
from verrun.intake import HEADINGS, load_tasks, register
from verrun.providers import AgentResult, ProcessFailure, ProcessResult
from verrun.quality import Quality
from verrun.workflow import Workflow

FIXTURE = Path(__file__).resolve().parent / "fixtures/python-project"
GIT_CLEAN_ENV_KEYS = ("HOME", "XDG_CONFIG_HOME", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM")


def _isolated_env(home_dir):
    env = dict(os.environ)
    env["HOME"] = str(home_dir)
    env["XDG_CONFIG_HOME"] = str(home_dir / ".config")
    env["GIT_CONFIG_GLOBAL"] = "/dev/null"
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    return env


def _git(cwd, env, *args, check=True):
    proc = subprocess.run(
        ["git", "-c", "core.fsmonitor=false", *args],
        cwd=cwd, env=env, capture_output=True, text=True, check=False,
    )
    if check and proc.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed ({proc.returncode}): {proc.stdout}{proc.stderr}")
    return proc.stdout.strip() if check else proc


def _build_workflow(root, task_id, models):
    cfg = load_config(root / ".verrun/verrun.toml", include_local=False)
    load_tasks(root, cfg)
    task = cfg["tasks"][task_id]
    local = root / cfg["verrun"]["local_directory"]
    state = State(local / task_id, task)
    quality = Quality(cfg, local / "cache/checks", root=root, task_id=task_id)
    return Workflow(root, cfg, task, state, models, quality)


def _approve(flow, kind):
    if not flow.approve(kind, lambda _kind, _binding: True):
        raise AssertionError(f"Expected {kind} approval for {flow.task['id']}")


def _drive_to_branch(root, task_id, models, *, auto_final=True):
    """Run one task end-to-end inside its own lock and return (flow, branch_sha)."""
    flow = _build_workflow(root, task_id, models)
    with flow.state.lock():
        if flow.data["stage"] == "BACKLOG":
            flow.refine()
        if not flow.has_approval("baseline"):
            _approve(flow, "baseline")
            flow.grant(flow.planned_calls())
        if flow.data["stage"] in INTERRUPTED:
            flow.state.move(flow.data["resume_stage"], "Explicit resume")
        flow.advance()
        if flow.data["stage"] == "PLAN_APPROVAL_REQUIRED":
            _approve(flow, "plan")
            flow.advance()
        if auto_final and flow.data["stage"] == "FINAL_APPROVAL_REQUIRED":
            _approve(flow, "final")
            flow.advance()
        if flow.data["stage"] == "COMPLETED":
            planned = commit.plan(flow)
            made = planned["existing"] or commit.create(root, planned)
            return flow, made
    return flow, None


def _spec_report(task_id, title):
    return f"# {task_id} · {title}\n\n" + "\n".join(
        f"## {heading}\n\nVerified synthetic scope.\n" for heading in HEADINGS
    )


class ScriptedModels:
    """Thread-safe fake model provider with deterministic barriers and cancellation hooks."""

    def __init__(self, spec_by_stage, *, cancel=None, on_invoke=None, fail_on=None):
        self.spec_by_stage = spec_by_stage
        self.cancel = cancel or threading.Event()
        self.on_invoke = on_invoke
        self.fail_on = fail_on or {}
        self.stages = []
        self._lock = threading.Lock()

    def invoke(self, role, model, prompt, cwd, schema):
        match = re.match(r"Task (\S+) · (\S+) · ", prompt)
        task_id, stage = match.groups()
        with self._lock:
            self.stages.append(stage)
        if stage in self.fail_on:
            raise self.fail_on[stage]
        if self.on_invoke:
            self.on_invoke(task_id, stage, "before")
        payload = deepcopy(self.spec_by_stage[stage])
        result = {
            "task_id": task_id,
            "stage": stage,
            "verdict": payload.pop("verdict", "APPROVED" if "review" in stage else "DELIVERED"),
            "report": payload.pop("report", "## Evidence\nSynthetic report.\n"),
            "changes": payload.pop("changes", []),
            **payload,
        }
        required = json.loads(schema.read_text())["required"]
        if "previous_findings" in required and "previous_findings" not in result:
            result["previous_findings"] = []
        if "test_changes_required" in required and "test_changes_required" not in result:
            result["test_changes_required"] = False
        agent = AgentResult(ProcessResult(["fake"], 0, 0.01, "", ""), result, model["model"], {}, "fake-session")
        if self.on_invoke:
            self.on_invoke(task_id, stage, "after")
        return agent


def _aoe_first_match(pane_text, rules):
    """Exact first-match-wins evaluator matching AoE's documented status_rules semantics."""
    for state_name, pattern in rules:
        if re.search(pattern, pane_text):
            return state_name
    return "unknown"


class ConcurrentAndChainedDeliveriesTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.sandbox = Path(self._tmp.name).resolve()
        self.home = self.sandbox / "home"
        self.home.mkdir()
        self.env = _isolated_env(self.home)
        self._saved_env = {key: os.environ.get(key) for key in GIT_CLEAN_ENV_KEYS}
        for key in GIT_CLEAN_ENV_KEYS:
            os.environ[key] = self.env[key]
        self.addCleanup(self._restore_env)

    def _restore_env(self):
        for key, value in self._saved_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def _make_python_repo(self, name="repo", *, with_changelog=False, extra_files=None):
        root = self.sandbox / name
        shutil.copytree(FIXTURE, root, ignore=shutil.ignore_patterns("build", "__pycache__", "local"))
        if with_changelog:
            toml = (root / ".verrun/verrun.toml").read_text()
            toml = toml.replace(
                'files = ["README.md", ".gitignore"]',
                'files = ["README.md", ".gitignore", "CHANGELOG.md"]',
            ).replace(
                'documentation_files = ["README.md"]',
                'documentation_files = ["README.md", "CHANGELOG.md"]',
            )
            (root / ".verrun/verrun.toml").write_text(toml)
            (root / "CHANGELOG.md").write_text("# Changelog\n\n## Unreleased\n")
        for rel, content in (extra_files or {}).items():
            target = root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content)
        _git(root, self.env, "init", "-q", "-b", "main")
        # Both fixture commands and the engine's own commit-tree run in this repository.
        _git(root, self.env, "config", "--local", "user.name", "Owner")
        _git(root, self.env, "config", "--local", "user.email", "owner@example.invalid")
        _git(root, self.env, "add", "-A")
        _git(root, self.env, "commit", "-qm", "baseline")
        return root

    def _checkout_snapshot(self, root):
        files = {
            path.relative_to(root).as_posix(): path.read_bytes()
            for path in sorted(root.rglob("*"))
            if path.is_file() and ".git" not in path.parts and "local" not in path.parts
        }
        return (
            _git(root, self.env, "rev-parse", "HEAD"),
            _git(root, self.env, "symbolic-ref", "HEAD"),
            _git(root, self.env, "ls-files", "--stage"),
            _git(root, self.env, "status", "--porcelain", "--untracked-files=all"),
            files,
        )

    def _calc_models(self, task_id, *, on_invoke=None, cancel=None, fail_on=None, fix="    return a + b\n"):
        marker = f"[{task_id} regression]"
        last = "    def test_double(self):\n        self.assertEqual(double(3), 6)\n"
        added = f'\n    def test_adds(self):\n        self.assertEqual(add(2, 2), 4, "{marker} sum")\n'
        return ScriptedModels({
            "refine": {
                "report": _spec_report(task_id, "Fix add"),
                "refinement": {
                    "outcome": "ready", "risk": "low", "pipeline": "fast", "verification": "red",
                    "title": "Fix add so that it adds",
                    "paths": ["src/calc.py", "tests/test_calc.py"],
                    "test_files": ["tests/test_calc.py"],
                    "implementation_files": ["src/calc.py"],
                    "findings": ["src/calc.py:2 subtracts"],
                    "red_suite": "test_calc",
                    "test_updates": [],
                },
            },
            "tests": {"changes": [{"path": "tests/test_calc.py", "before": last, "after": last + added}]},
            "implement": {"changes": [{"path": "src/calc.py", "before": "    return a - b\n", "after": fix}]},
            "final-review": {"verdict": "APPROVED", "test_changes_required": False},
        }, on_invoke=on_invoke, cancel=cancel, fail_on=fail_on)

    def _rates_models(self, task_id, *, on_invoke=None, cancel=None):
        marker = f"[{task_id} regression]"
        last = "    def test_zero(self):\n        self.assertEqual(discount(0), 0)\n"
        added = f'\n    def test_tier(self):\n        self.assertEqual(discount(100), 10, "{marker} tier")\n'
        return ScriptedModels({
            "refine": {
                "report": _spec_report(task_id, "Fix discount"),
                "refinement": {
                    "outcome": "ready", "risk": "low", "pipeline": "fast", "verification": "red",
                    "title": "Apply tier discount correctly",
                    "paths": ["src/rates.py", "tests/test_rates.py"],
                    "test_files": ["tests/test_rates.py"],
                    "implementation_files": ["src/rates.py"],
                    "findings": ["src/rates.py:2 returns 0"],
                    "red_suite": "test_rates",
                    "test_updates": [],
                },
            },
            "tests": {"changes": [{"path": "tests/test_rates.py", "before": last, "after": last + added}]},
            "implement": {"changes": [{"path": "src/rates.py", "before": "    return 0\n", "after": "    return amount // 10\n"}]},
            "final-review": {"verdict": "APPROVED", "test_changes_required": False},
        }, on_invoke=on_invoke, cancel=cancel)

    def test_two_concurrent_tasks_in_same_checkout_deliver_branches_without_touching_checkout(self):
        root = self._make_python_repo(extra_files={
            "src/rates.py": "def discount(amount):\n    return 0\n",
            "tests/test_rates.py": (
                "import unittest\nfrom rates import discount\n\n"
                "class RatesTest(unittest.TestCase):\n"
                "    def test_zero(self):\n        self.assertEqual(discount(0), 0)\n"
            ),
        })
        cfg = load_config(root / ".verrun/verrun.toml", include_local=False)
        id_a, _ = register(root, cfg, "Fix add so that it adds", "bug", "P1", [])
        id_b, _ = register(root, cfg, "Apply ten percent discount", "feature", "P1", [])
        self.assertEqual((id_a, id_b), ("F001", "F002"))
        before = self._checkout_snapshot(root)
        base_sha = before[0]

        overlap = threading.Barrier(2, timeout=15)
        order = []
        order_lock = threading.Lock()

        def sync(task_id, stage, phase):
            if stage == "implement" and phase == "before":
                with order_lock:
                    order.append((task_id, "enter"))
                overlap.wait()
                with order_lock:
                    order.append((task_id, "overlap"))

        models_a = self._calc_models(id_a, on_invoke=sync)
        models_b = self._rates_models(id_b, on_invoke=sync)
        results = {}
        errors = []

        def worker(task_id, models):
            try:
                results[task_id] = _drive_to_branch(root, task_id, models)
            except BaseException as exc:  # pragma: no cover - surfaced in assertion below
                errors.append((task_id, exc))

        t_a = threading.Thread(target=worker, args=(id_a, models_a))
        t_b = threading.Thread(target=worker, args=(id_b, models_b))
        t_a.start()
        t_b.start()
        t_a.join(timeout=60)
        t_b.join(timeout=60)
        self.assertFalse(t_a.is_alive() or t_b.is_alive(), "Concurrent delivery did not finish")
        self.assertEqual(errors, [])
        self.assertEqual(len([item for item in order if item[1] == "overlap"]), 2)

        flow_a, sha_a = results[id_a]
        flow_b, sha_b = results[id_b]
        self.assertEqual((flow_a.data["stage"], flow_b.data["stage"]), ("COMPLETED", "COMPLETED"))
        self.assertEqual(models_a.stages, ["refine", "tests", "implement", "final-review"])
        self.assertEqual(models_b.stages, ["refine", "tests", "implement", "final-review"])
        self.assertEqual(_git(root, self.env, "rev-parse", f"verrun/{id_a}^"), base_sha)
        self.assertEqual(_git(root, self.env, "rev-parse", f"verrun/{id_b}^"), base_sha)
        self.assertEqual(_git(root, self.env, "rev-parse", f"verrun/{id_a}"), sha_a)
        self.assertEqual(_git(root, self.env, "rev-parse", f"verrun/{id_b}"), sha_b)
        self.assertEqual(
            sorted(_git(root, self.env, "diff", "--name-only", base_sha, f"verrun/{id_a}").splitlines()),
            ["src/calc.py", "tests/test_calc.py"],
        )
        self.assertEqual(
            sorted(_git(root, self.env, "diff", "--name-only", base_sha, f"verrun/{id_b}").splitlines()),
            ["src/rates.py", "tests/test_rates.py"],
        )
        self.assertEqual(self._checkout_snapshot(root), before)

    def test_interrupt_task_a_while_task_b_finishes_then_resume_a_without_duplicate_calls(self):
        root = self._make_python_repo(extra_files={
            "src/rates.py": "def discount(amount):\n    return 0\n",
            "tests/test_rates.py": (
                "import unittest\nfrom rates import discount\n\n"
                "class RatesTest(unittest.TestCase):\n"
                "    def test_zero(self):\n        self.assertEqual(discount(0), 0)\n"
            ),
        })
        cfg = load_config(root / ".verrun/verrun.toml", include_local=False)
        id_a, _ = register(root, cfg, "Fix add so that it adds", "bug", "P1", [])
        id_b, _ = register(root, cfg, "Apply ten percent discount", "feature", "P1", [])
        overlap = threading.Barrier(2, timeout=15)
        cancel_a = threading.Event()
        b_done = threading.Event()

        def sync_a(task_id, stage, phase):
            if stage == "tests" and phase == "after":
                overlap.wait()

        def sync_b(task_id, stage, phase):
            if stage == "tests" and phase == "after":
                overlap.wait()

        models_a = self._calc_models(id_a, on_invoke=sync_a, cancel=cancel_a)
        models_b = self._rates_models(id_b, on_invoke=sync_b)
        outcome = {}
        errors = []

        def run_a():
            try:
                flow = _build_workflow(root, id_a, models_a)
                with flow.state.lock():
                    flow.refine()
                    _approve(flow, "baseline")
                    flow.grant(flow.planned_calls())

                    def interrupt_at_impl():
                        if flow.data["stage"] == "IMPLEMENTATION":
                            raise KeyboardInterrupt()

                    flow.on_stage = interrupt_at_impl
                    try:
                        flow.advance()
                    except KeyboardInterrupt:
                        task_stops.record_interrupt(flow)
                        flow.collect_runs()
                        flow.state.save()
                    outcome["a_stage"] = flow.data["stage"]
                    outcome["a_resume"] = flow.data.get("resume_stage")
            except BaseException as exc:  # pragma: no cover
                errors.append(("a", exc))

        def run_b():
            try:
                outcome["b"] = _drive_to_branch(root, id_b, models_b)
                b_done.set()
            except BaseException as exc:  # pragma: no cover
                errors.append(("b", exc))

        t_a = threading.Thread(target=run_a)
        t_b = threading.Thread(target=run_b)
        t_a.start()
        t_b.start()
        t_a.join(timeout=60)
        t_b.join(timeout=60)
        self.assertFalse(t_a.is_alive() or t_b.is_alive(), "Concurrent delivery did not finish")
        self.assertEqual(errors, [])
        self.assertTrue(b_done.is_set())
        self.assertEqual(outcome["b"][0].data["stage"], "COMPLETED")
        self.assertEqual(outcome["a_stage"], "PAUSED")
        self.assertEqual(outcome["a_resume"], "IMPLEMENTATION")

        # Resume F001 in a fresh Workflow object without re-approving baseline or re-running refine/tests.
        resumed_models = self._calc_models(id_a)
        resumed_flow, sha_a = _drive_to_branch(root, id_a, resumed_models)
        self.assertEqual(resumed_flow.data["stage"], "COMPLETED")
        self.assertIsNotNone(sha_a)
        self.assertEqual(resumed_models.stages, ["implement", "final-review"])
        self.assertEqual(models_a.stages + resumed_models.stages, ["refine", "tests", "implement", "final-review"])

    def test_conflict_matrix_lock_moved_head_shared_file_declined_approval_quota_and_worktrees(self):
        root = self._make_python_repo()
        cfg = load_config(root / ".verrun/verrun.toml", include_local=False)
        id_a, _ = register(root, cfg, "First calc fix", "bug", "P1", [])
        id_b, _ = register(root, cfg, "Second calc fix", "bug", "P1", [])
        base_sha = _git(root, self.env, "rev-parse", "HEAD")

        # 1. Real cross-process OS lock contention on same ID while F002 remains unlocked.
        holder = subprocess.Popen(
            [
                sys.executable, "-B", "-c",
                (
                    "import sys; sys.path.insert(0, sys.argv[1]); "
                    "from pathlib import Path; "
                    "from verrun.core import State, load_config; "
                    "from verrun.intake import load_tasks; "
                    "root = Path(sys.argv[2]); cfg = load_config(root / '.verrun/verrun.toml', include_local=False); "
                    "load_tasks(root, cfg); local = root / cfg['verrun']['local_directory']; "
                    "st = State(local / sys.argv[3], cfg['tasks'][sys.argv[3]]); "
                    "cm = st.lock(); cm.__enter__(); print('READY', flush=True); "
                    "sys.stdin.readline(); cm.__exit__(None, None, None)"
                ),
                str(SCRIPTS / "src"), str(root), id_a,
            ],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=self.env,
        )
        try:
            self.assertEqual(holder.stdout.readline().strip(), "READY")
            with self.assertRaisesRegex(Blocked, "Another controller owns this task"):
                with _build_workflow(root, id_a, self._calc_models(id_a)).state.lock():
                    self.fail("Expected lock conflict on F001")
            with _build_workflow(root, id_b, self._calc_models(id_b)).state.lock():
                pass
        finally:
            holder.stdin.write("\n")
            holder.stdin.flush()
            holder.stdin.close()
            self.assertEqual(holder.wait(timeout=10), 0)
        with _build_workflow(root, id_a, self._calc_models(id_a)).state.lock():
            pass

        # 2. Declined baseline approval -> 0 execution calls, no branch.
        declined_models = self._calc_models(id_b)
        declined_flow = _build_workflow(root, id_b, declined_models)
        with declined_flow.state.lock():
            declined_flow.refine()
            self.assertFalse(declined_flow.approve("baseline", lambda kind, binding: False))
            self.assertFalse(declined_flow.has_approval("baseline"))
            with self.assertRaisesRegex(Blocked, "no final approval"):
                commit.plan(declined_flow)
        self.assertEqual(declined_models.stages, ["refine"])

        # 3. Quota exhaustion preserves completed work and never switches to another provider.
        quota_models = self._calc_models(
            id_a,
            fail_on={"implement": ProcessFailure(
                "quota", "developer",
                ProcessResult(["gemini"], 1, 0.1, "", "ResourceExhausted: quota limit reached"),
            )},
        )
        quota_flow = _build_workflow(root, id_a, quota_models)
        with quota_flow.state.lock():
            quota_flow.refine()
            _approve(quota_flow, "baseline")
            quota_flow.grant(quota_flow.planned_calls())
            try:
                quota_flow.advance()
                self.fail("Expected quota ProcessFailure")
            except ProcessFailure as exc:
                task_stops.record_failure(quota_flow, "run", exc)
                quota_flow.collect_runs()
                quota_flow.state.save()
        self.assertEqual(quota_flow.data["stage"], "BLOCKED")
        self.assertEqual(quota_flow.data["resume_stage"], "IMPLEMENTATION")
        self.assertTrue(quota_flow.has_approval("baseline"))
        self.assertEqual(quota_models.stages, ["refine", "tests", "implement"])

        # 4. Shared file on both F001 and F002 from original baseline -> two separate branches, warning after merge.
        repo_shared = self._make_python_repo(name="shared")
        s_cfg = load_config(repo_shared / ".verrun/verrun.toml", include_local=False)
        s_a, _ = register(repo_shared, s_cfg, "Shared calc A", "bug", "P1", [])
        s_b, _ = register(repo_shared, s_cfg, "Shared calc B", "bug", "P1", [])
        s_base = _git(repo_shared, self.env, "rev-parse", "HEAD")
        _, sha_sa = _drive_to_branch(repo_shared, s_a, self._calc_models(s_a))
        _, sha_sb = _drive_to_branch(repo_shared, s_b, self._calc_models(s_b, fix="    return (a + b)\n"))
        self.assertNotEqual(sha_sa, sha_sb)
        _git(repo_shared, self.env, "merge", "--ff-only", f"verrun/{s_a}")
        pos_warning = commit.position(repo_shared, s_base, ["src/calc.py"], f"verrun/{s_b}")
        self.assertIn("change files the candidate changes", pos_warning)
        self.assertIn("src/calc.py", pos_warning)

        # 5. Moved HEAD makes a pending task report baseline_changed identically in views, Controller, ReadOnlyController.
        repo_drift = self._make_python_repo(name="drift")
        d_cfg = load_config(repo_drift / ".verrun/verrun.toml", include_local=False)
        d_a, _ = register(repo_drift, d_cfg, "Drift task A", "bug", "P1", [])
        d_b, _ = register(repo_drift, d_cfg, "Drift task B", "bug", "P1", [])
        _drive_to_branch(repo_drift, d_a, self._calc_models(d_a))
        d_flow_b = _build_workflow(repo_drift, d_b, self._calc_models(d_b))
        with d_flow_b.state.lock():
            d_flow_b.refine()
            _approve(d_flow_b, "baseline")
        _git(repo_drift, self.env, "merge", "--ff-only", f"verrun/{d_a}")

        def make_flow(r, c, t, st):
            return Workflow(r, c, t, st, None, Quality(c, r / c["verrun"]["local_directory"] / "cache/checks",
                                                       root=r, task_id=t["id"]))

        drift_flow = make_flow(repo_drift, load_config(repo_drift / ".verrun/verrun.toml", include_local=False),
                               d_flow_b.task, State(d_flow_b.state.directory, d_flow_b.task))
        status_view = views.status(drift_flow, cli_inspect.look(drift_flow), settled=True)
        ctrl = Controller(repo_drift, make_flow, cli_inspect.look)
        ro = ReadOnlyController(repo_drift, make_flow, cli_inspect.look)
        status_ctrl = ctrl.call("status", {"task": d_b})
        status_ro = ro.call("status", {"task": d_b})
        self.assertEqual(
            (status_view["stop_code"], status_ctrl["stop_code"], status_ro["stop_code"]),
            ("baseline_changed", "baseline_changed", "baseline_changed"),
        )

        # 6. Two independent Git repos both allocate F001 cleanly vs. linked Git worktrees colliding on verrun/F001.
        repo_1 = self._make_python_repo(name="indep-1")
        repo_2 = self._make_python_repo(name="indep-2")
        for repo_item in (repo_1, repo_2):
            r_cfg = load_config(repo_item / ".verrun/verrun.toml", include_local=False)
            rid, _ = register(repo_item, r_cfg, "Calc fix", "bug", "P1", [])
            self.assertEqual(rid, "F001")
            _, rsha = _drive_to_branch(repo_item, rid, self._calc_models(rid))
            self.assertIsNotNone(rsha)

        wt_base = self._make_python_repo(name="wt-base")
        wt_two = self.sandbox / "wt-two"
        _git(wt_base, self.env, "worktree", "add", "-b", "second", str(wt_two))
        cfg_1 = load_config(wt_base / ".verrun/verrun.toml", include_local=False)
        cfg_2 = load_config(wt_two / ".verrun/verrun.toml", include_local=False)
        self.assertEqual(register(wt_base, cfg_1, "Worktree task 1", "bug", "P1", [])[0], "F001")
        self.assertEqual(register(wt_two, cfg_2, "Worktree task 2", "bug", "P1", [])[0], "F001")
        _drive_to_branch(wt_base, "F001", self._calc_models("F001"))
        wt_flow_2 = _build_workflow(wt_two, "F001", self._calc_models("F001", fix="    return (a + b)\n"))
        with wt_flow_2.state.lock():
            wt_flow_2.refine()
            _approve(wt_flow_2, "baseline")
            wt_flow_2.grant(wt_flow_2.planned_calls())
            wt_flow_2.advance()
            _approve(wt_flow_2, "final")
            wt_flow_2.advance()
            with self.assertRaisesRegex(Blocked, "already exists and is not exactly this candidate"):
                commit.plan(wt_flow_2)

    def test_aoe_status_rules_fail_in_both_directions_versus_json_status_and_readonly_controller(self):
        waiting_first = [("waiting", r"\[y/N\]"), ("running", r"\[MODEL\]")]
        running_first = [("running", r"\[MODEL\]"), ("waiting", r"\[y/N\]")]
        old_prompt_new_progress = "? Approve baseline scope [y/N] y\n[MODEL] F001 · implement\n"
        old_progress_new_prompt = "[MODEL] F001 · tests\n? Allow 3 extra calls for implement [y/N]\n"

        # First-match unanchored rules fail in opposite directions:
        self.assertEqual(_aoe_first_match(old_prompt_new_progress, waiting_first), "waiting")
        self.assertEqual(_aoe_first_match(old_progress_new_prompt, running_first), "running")

        # Authoritative JSON status agrees across views.status, Controller, and ReadOnlyController.
        root = self._make_python_repo(name="aoe-status")
        cfg = load_config(root / ".verrun/verrun.toml", include_local=False)
        task_id, _ = register(root, cfg, "Fix add", "bug", "P1", [])
        flow = _build_workflow(root, task_id, self._calc_models(task_id))
        with flow.state.lock():
            flow.refine()

        def make_flow(r, c, t, st):
            return Workflow(r, c, t, st, None, Quality(c, r / c["verrun"]["local_directory"] / "cache/checks",
                                                       root=r, task_id=t["id"]))

        ctrl = Controller(root, make_flow, lambda f: {})
        ro = ReadOnlyController(root, make_flow, lambda f: {})
        view_s = views.status(make_flow(root, load_config(root / ".verrun/verrun.toml", include_local=False),
                                        flow.task, State(flow.state.directory, flow.task)),
                              settled=True)
        ctrl_s = ctrl.call("status", {"task": task_id})
        ro_s = ro.call("status", {"task": task_id})
        self.assertEqual((view_s["stage"], ctrl_s["stage"], ro_s["stage"]), ("REFINED", "REFINED", "REFINED"))
        self.assertTrue(view_s["needs_approval"] and ctrl_s["needs_approval"] and ro_s["needs_approval"])
        self.assertEqual(view_s["stop_code"], ctrl_s["stop_code"])
        self.assertEqual(view_s["stop_code"], ro_s["stop_code"])

    def test_twenty_production_files_as_ten_plus_ten_with_requires_source_and_seam_defect(self):
        root = self._make_python_repo(
            name="chain20",
            with_changelog=True,
            extra_files={
                "src/pipeline/__init__.py": "",
                "tests/test_smoke.py": (
                    "import unittest\n\n"
                    "class SmokeTest(unittest.TestCase):\n"
                    "    def test_ok(self):\n        self.assertTrue(True)\n"
                ),
            },
        )
        cfg = load_config(root / ".verrun/verrun.toml", include_local=False)
        id_1, _ = register(root, cfg, "Deliver step 1 modules s01..s10", "feature", "P1", [])
        id_2, _ = register(root, cfg, "Deliver step 2 modules s11..s20", "feature", "P1", [id_1],
                           requires_source=[id_1])
        self.assertEqual((id_1, id_2), ("F001", "F002"))

        step1_prod = [f"src/pipeline/s{i:02d}.py" for i in range(1, 11)]
        step1_changes = []
        for idx in range(1, 11):
            if idx == 1:
                body = "def run_s01(value):\n    return {'amount': int(value) + 1}\n"
            elif idx < 10:
                prev = f"s{idx - 1:02d}"
                body = f"from pipeline.{prev} import run_{prev}\n\ndef run_s{idx:02d}(value):\n    data = run_{prev}(value)\n    return {{'amount': data['amount'] + 1}}\n"
            else:
                body = (
                    "from pipeline.s09 import run_s09\n\n"
                    "def run_s10(value):\n"
                    "    data = run_s09(value)\n"
                    "    return {'amount': data['amount'] + 1, 'unit': 'ore'}\n"
                )
            step1_changes.append({"path": f"src/pipeline/s{idx:02d}.py", "before": "", "after": body})
        step1_changes.append({
            "path": "CHANGELOG.md",
            "before": "## Unreleased\n",
            "after": "## Unreleased\n- Added step 1 pipeline modules s01..s10.\n",
        })
        step1_tests = [
            {
                "path": "tests/test_step1_a.py", "before": "",
                "after": (
                    "import unittest\nfrom pipeline.s05 import run_s05\n\n"
                    "class Step1ATest(unittest.TestCase):\n"
                    "    def test_s05(self):\n        self.assertEqual(run_s05(0)['amount'], 5)\n"
                ),
            },
            {
                "path": "tests/test_step1_b.py", "before": "",
                "after": (
                    "import unittest\nfrom pipeline.s10 import run_s10\n\n"
                    "class Step1BTest(unittest.TestCase):\n"
                    "    def test_s10_amount(self):\n        self.assertEqual(run_s10(0)['amount'], 10)\n"
                ),
            },
        ]
        models_1 = ScriptedModels({
            "refine": {
                "report": _spec_report(id_1, "Step 1 pipeline"),
                "refinement": {
                    "outcome": "ready", "risk": "low", "pipeline": "fast", "verification": "green",
                    "title": "Add pipeline modules s01 through s10",
                    "paths": ["src/pipeline/__init__.py", "tests/test_smoke.py", "CHANGELOG.md"],
                    "test_files": ["tests/test_step1_a.py", "tests/test_step1_b.py"],
                    "implementation_files": step1_prod,  # CHANGELOG.md is auto-added by intake
                    "findings": ["src/pipeline/__init__.py exists"],
                    "red_suite": None,
                    "test_updates": [],
                },
            },
            "tests": {"changes": step1_tests},
            "implement": {"changes": step1_changes},
            "final-review": {"verdict": "APPROVED", "test_changes_required": False},
        })
        flow_1, sha_1 = _drive_to_branch(root, id_1, models_1)
        self.assertEqual(flow_1.data["stage"], "COMPLETED")
        self.assertTrue(flow_1.data.get("automatic_changelog"))
        self.assertIsNotNone(sha_1)
        step1_diff_files = sorted(_git(root, self.env, "diff", "--name-only", f"verrun/{id_1}^", f"verrun/{id_1}").splitlines())
        self.assertEqual(len(step1_diff_files), 13)  # 10 prod + 2 test + 1 auto CHANGELOG.md

        # Before merging verrun/F001: --depends-on alone does not check working-tree files,
        # whereas --requires-source blocks with SourceRequired naming missing modules.
        id_dep_only, _ = register(root, load_config(root / ".verrun/verrun.toml", include_local=False),
                                  "Dep only check", "feature", "P2", [id_1])
        dep_only_flow = _build_workflow(root, id_dep_only, ScriptedModels({}))
        current_manifest = identity(root, dep_only_flow.cfg)["manifest"]
        source_requirements.check(dep_only_flow, current_manifest)
        req_flow = _build_workflow(root, id_2, ScriptedModels({}))
        with self.assertRaises(source_requirements.SourceRequired) as raised:
            source_requirements.check(req_flow, current_manifest)
        self.assertIn("src/pipeline/s01.py", str(raised.exception))
        self.assertIn("src/pipeline/s10.py", str(raised.exception))

        # Merge Step 1, then run Step 2 (importing s10 and extending CHANGELOG.md via new_notes).
        _git(root, self.env, "merge", "--ff-only", f"verrun/{id_1}")
        step2_prod = [f"src/pipeline/s{i:02d}.py" for i in range(11, 21)]
        step2_changes = []
        for idx in range(11, 21):
            if idx == 11:
                body = (
                    "from pipeline.s10 import run_s10\n\n"
                    "def run_s11(value):\n"
                    "    data = run_s10(value)\n"
                    "    if data.get('unit') != 'ore':\n"
                    "        raise ValueError(f\"unexpected unit: {data.get('unit')!r}\")\n"
                    "    return {'amount': data['amount'] + 1, 'unit': 'ore'}\n"
                )
            else:
                prev = f"s{idx - 1:02d}"
                body = (
                    f"from pipeline.{prev} import run_{prev}\n\n"
                    f"def run_s{idx:02d}(value):\n"
                    f"    data = run_{prev}(value)\n"
                    "    return {'amount': data['amount'] + 1, 'unit': data['unit']}\n"
                )
            step2_changes.append({"path": f"src/pipeline/s{idx:02d}.py", "before": "", "after": body})
        step2_changes.append({
            "path": "CHANGELOG.md",
            "before": "## Unreleased\n- Added step 1 pipeline modules s01..s10.\n",
            "after": (
                "## Unreleased\n"
                "- Added step 2 pipeline modules s11..s20.\n"
                "- Added step 1 pipeline modules s01..s10.\n"
            ),
        })
        step2_tests = [
            {
                "path": "tests/test_step2_a.py", "before": "",
                "after": (
                    "import unittest\nfrom pipeline.s15 import run_s15\n\n"
                    "class Step2ATest(unittest.TestCase):\n"
                    "    def test_s15(self):\n        self.assertEqual(run_s15(0)['amount'], 15)\n"
                ),
            },
            {
                "path": "tests/test_step2_b.py", "before": "",
                "after": (
                    "import unittest\nfrom pipeline.s20 import run_s20\n\n"
                    "class Step2BTest(unittest.TestCase):\n"
                    "    def test_s20(self):\n        self.assertEqual(run_s20(0), {'amount': 20, 'unit': 'ore'})\n"
                ),
            },
        ]
        step2_spec = {
            "refine": {
                "report": _spec_report(id_2, "Step 2 pipeline"),
                "refinement": {
                    "outcome": "ready", "risk": "low", "pipeline": "fast", "verification": "green",
                    "title": "Add pipeline modules s11 through s20",
                    "paths": ["src/pipeline/s10.py", "tests/test_step1_b.py", "CHANGELOG.md"],
                    "test_files": ["tests/test_step2_a.py", "tests/test_step2_b.py"],
                    "implementation_files": [*step2_prod, "CHANGELOG.md"],
                    "findings": ["src/pipeline/s10.py returns amount and unit"],
                    "red_suite": None,
                    "test_updates": [],
                },
            },
            "tests": {"changes": step2_tests},
            "implement": {"changes": step2_changes},
            "final-review": {"verdict": "APPROVED", "test_changes_required": False},
        }
        models_2a = ScriptedModels(step2_spec)
        flow_2a = _build_workflow(root, id_2, models_2a)
        with flow_2a.state.lock():
            flow_2a.refine()
            _approve(flow_2a, "baseline")
            flow_2a.grant(flow_2a.planned_calls())

            def interrupt_step2():
                if flow_2a.data["stage"] == "IMPLEMENTATION":
                    raise KeyboardInterrupt()

            flow_2a.on_stage = interrupt_step2
            try:
                flow_2a.advance()
                self.fail("Expected KeyboardInterrupt before implementation")
            except KeyboardInterrupt:
                task_stops.record_interrupt(flow_2a)
                flow_2a.collect_runs()
                flow_2a.state.save()
        self.assertEqual(flow_2a.data["stage"], "PAUSED")

        models_2b = ScriptedModels(step2_spec)
        flow_2b, sha_2 = _drive_to_branch(root, id_2, models_2b)
        self.assertEqual(flow_2b.data["stage"], "COMPLETED")
        self.assertIsNotNone(sha_2)
        self.assertEqual(models_2a.stages + models_2b.stages, ["refine", "tests", "implement", "final-review"])
        _git(root, self.env, "merge", "--ff-only", f"verrun/{id_2}")

        # Verify all 20 production files + 4 new test files exist and pass combined verification.
        self.assertEqual(len([p for p in (root / "src/pipeline").glob("s*.py")]), 20)
        self.assertEqual(len([p for p in (root / "tests").glob("test_step*.py")]), 4)
        combined = subprocess.run(
            [
                sys.executable, "-B", str(SCRIPTS / "src/verrun/unittest_junit.py"),
                "--path", "src", "--output", str(self.sandbox / "combined.xml"),
                "--jobs", "1", "--discover", "tests",
            ],
            cwd=root, env=self.env, capture_output=True, text=True, check=False,
        )
        self.assertEqual(combined.returncode, 0, combined.stdout + combined.stderr)

        # Inject a cross-step seam bug in a temp copy: step-1 tests stay GREEN alone, combined suite FAILS.
        seam = self.sandbox / "chain20-seam"
        shutil.copytree(root, seam, ignore=shutil.ignore_patterns(".git", "local"))
        s10 = seam / "src/pipeline/s10.py"
        s10.write_text(s10.read_text().replace("'unit': 'ore'", "'unit': 'kr'"))
        step1_only = subprocess.run(
            [
                sys.executable, "-B", str(SCRIPTS / "src/verrun/unittest_junit.py"),
                "--path", "src", "--output", str(self.sandbox / "seam-step1.xml"),
                "tests/test_step1_a.py", "tests/test_step1_b.py",
            ],
            cwd=seam, env=self.env, capture_output=True, text=True, check=False,
        )
        self.assertEqual(step1_only.returncode, 0, step1_only.stdout + step1_only.stderr)
        combined_seam = subprocess.run(
            [
                sys.executable, "-B", str(SCRIPTS / "src/verrun/unittest_junit.py"),
                "--path", "src", "--output", str(self.sandbox / "seam-combined.xml"),
                "--jobs", "1", "--discover", "tests",
            ],
            cwd=seam, env=self.env, capture_output=True, text=True, check=False,
        )
        self.assertNotEqual(combined_seam.returncode, 0)
        self.assertIn("unexpected unit", (self.sandbox / "seam-combined.xml").read_text())
