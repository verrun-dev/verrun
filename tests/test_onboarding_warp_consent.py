"""Consent clarity, setup-outcome separation, and narrow Warp terminal wrapping tests.

Uses synthetic Python/Gemini/Claude/local repositories only. No real CLI, model, network, or
personal configuration files are read or executed.
"""
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import onboarding, ui, views
from verrun.core import Blocked, State, load_config, profile
from verrun.providers import Providers
from verrun.workflow import Workflow


class FakeTerminal(StringIO):
    def isatty(self):
        return True


def _synthetic_machine(*, providers=("gemini", "codex"), local_present=False, states=None):
    states = states or {}
    all_providers = {}
    for name in ("codex", "claude", "gemini"):
        if name in providers:
            default_state = "model catalog available" if name == "gemini" else "signed in"
            all_providers[name] = {
                "ok": True,
                "version": "1.5.23" if name == "gemini" else "1.0.0",
                "path": f"/bin/{name}",
                "sign_in": {"state": states.get(name, default_state), "detail": "synthetic"},
            }
        else:
            all_providers[name] = {"ok": False, "detail": f"Executable not found: {name}"}
    return {
        "python": "3.13.0",
        "required": {"git": "/usr/bin/git"},
        "providers": all_providers,
        "build": {"python3": "/usr/bin/python3", "java": {}},
        "source_problem": None,
        "repository": {"commit": True, "tasks": False},
        "recommended": {"glow": "/bin/glow", "delta": "/bin/delta", "bat": "/bin/bat", "rg": "/bin/rg"},
        "install_hint": None,
        "local_configuration": local_present,
        "pipelines": ["fast", "standard"],
        "subscription_confirmed": False,
        "claude_authorized": False,
        "used": ["claude", "codex", "gemini"],
        "auth_checked": True,
        "display_problems": [],
        "credential_names_excluded": [],
    }


def _make_repo(parent: Path, name: str) -> Path:
    root = (parent / name).resolve()
    shutil.copytree(Path(__file__).parent / "fixtures/python-project", root)
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    return root


class OnboardingWarpConsentTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.parent = Path(self.tmp.name).resolve()

    def _run_setup(self, root: Path, answers, *, machine=None, provider=None, cols=80, colour=False,
                   local_text=None, mode=0o600):
        local = root / onboarding.LOCAL_FILE
        if local_text is not None:
            local.write_text(local_text)
            local.chmod(mode)
        cfg = load_config(root / ".verrun/verrun.toml")
        found = machine or _synthetic_machine(local_present=local.is_file())
        stream = FakeTerminal() if colour else StringIO()
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}
        if not colour:
            env["NO_COLOR"] = "1"
        said = []
        prompts = []
        script = iter(answers or ())

        def ask(question):
            prompts.append(question)
            said.append(question)
            ans = next(script, "")
            if isinstance(ans, BaseException):
                raise ans
            return ans

        with patch.dict(os.environ, env, clear=True), \
                patch.object(sys, "stdout", stream), \
                patch("shutil.get_terminal_size", return_value=os.terminal_size((cols, 24))), \
                patch.object(onboarding, "survey", return_value=found), \
                patch.object(onboarding, "sign_in_status", return_value=("model catalog available", "synthetic")):
            code = onboarding.setup(
                root, cfg, ask=ask if answers is not None else None,
                run=lambda *a, **k: subprocess.CompletedProcess(a, 0),
                which=lambda n: None if n == "brew" else f"/bin/{n}",
                out=said.append, provider=provider,
            )
        return code, "\n".join(said), prompts

    # ---- Characterization tests ----

    def test_char_enter_never_rolls_back_existing_consent(self):
        root = _make_repo(self.parent, "rabattlab")
        initial = (
            "[verrun]\nsubscription_confirmed = true\nclaude_authorized = true\n"
            '[display]\ndiff_viewer = "terminal"\n'
        )
        code, said, _ = self._run_setup(root, ["", ""], local_text=initial, mode=0o640)
        local = root / onboarding.LOCAL_FILE
        self.assertEqual(local.read_text(), initial)
        self.assertEqual(local.stat().st_mode & 0o777, 0o640)

    def test_char_declined_save_preserves_bytes_and_permissions(self):
        root = _make_repo(self.parent, "rabattlab")
        initial = '# custom note\n[verrun]\nsubscription_confirmed = false\n[display]\ndiff_viewer = "manual"\n'
        code, _, _ = self._run_setup(root, ["n", "n"], provider="gemini", local_text=initial, mode=0o640)
        local = root / onboarding.LOCAL_FILE
        self.assertEqual(code, 1)
        self.assertEqual(local.read_bytes(), initial.encode())
        self.assertEqual(local.stat().st_mode & 0o777, 0o640)

    def test_char_local_only_provider_needs_no_subscription_consent(self):
        root = _make_repo(self.parent, "locallab")
        local_cfg = (
            '[providers.local]\nendpoint = "http://127.0.0.1:11434/v1"\n'
            'permissions = "read-only"\nauthentication = "local-loopback"\n'
            'default_model = "coder:7b"\n[display]\ndiff_viewer = "terminal"\n'
        )
        machine = _synthetic_machine(providers=(), local_present=True)
        machine["providers"]["local"] = {
            "ok": True, "version": "local API", "path": "http://127.0.0.1:11434/v1",
            "sign_in": {"state": "model catalog available", "detail": "local loopback"},
        }
        code, said, prompts = self._run_setup(root, ["y"], machine=machine, provider="local", local_text=local_cfg)
        self.assertEqual(code, 0, said)
        self.assertFalse(any("subscription" in q.lower() for q in prompts))

    def test_char_two_projects_with_same_f001_stay_isolated_and_active_job_waits(self):
        rabatt = _make_repo(self.parent, "rabattlab")
        frakt = _make_repo(self.parent, "fraktlab")
        (rabatt / ".verrun/verrun.local.toml").write_text(
            "[verrun]\nsubscription_confirmed = true\nclaude_authorized = true\n"
        )
        (frakt / ".verrun/verrun.local.toml").write_text(
            "[verrun]\nsubscription_confirmed = false\nclaude_authorized = false\n"
        )

        def make_flow(root, stage, *, active=False, runs=0):
            cfg = load_config(root / ".verrun/verrun.toml")
            task = {"id": "F001", "directory": ".verrun/local/tasks/F001", "kind": "feature",
                    "priority": "P2", "title": root.name, "imported": False, "dependencies": []}
            tdir = root / task["directory"]
            tdir.mkdir(parents=True, exist_ok=True)
            (tdir / "SPEC.md").write_text(f"# F001 · {root.name}\n")
            state = State(root / ".verrun/local/F001", task)
            state.data.update(stage=stage, pipeline="standard", runs=[{"stage": "implement"}] * runs)
            if active:
                from time import monotonic
                state.data["timing"] = {"active_seconds": 5.0, "extra_call_wait_seconds": 0.0,
                                        "active": {"since": monotonic(), "pid": os.getpid()}}
            else:
                state.data.update(
                    resume_stage="FINAL_REVIEW", autonomy={"limit": 9},
                    events=[{"from": "FINAL_REVIEW", "to": "PAUSED", "at": "2026-12-26T10:00:00+00:00",
                             "note": "Model call limit reached: 8 of 9 used"}],
                )
            state.save()
            for i in range(runs):
                rd = state.directory / f"implement-developer-{i}"
                rd.mkdir(parents=True, exist_ok=True)
                (rd / "result.json").write_text(json.dumps({"stage": "implement", "verdict": "DELIVERED"}))
            return Workflow(root, cfg, task, state, None, None)

        r_flow = make_flow(rabatt, "IMPLEMENTATION", active=True, runs=2)
        f_flow = make_flow(frakt, "PAUSED", active=False, runs=8)
        r_info = views.status(r_flow, settled=True)
        f_info = views.status(f_flow, settled=True)
        self.assertEqual(r_info["id"], "F001")
        self.assertEqual(f_info["id"], "F001")
        self.assertEqual(r_info["timing"]["activity"], "working")
        self.assertEqual(r_info["model_calls"]["total"], 2)
        self.assertEqual(f_info["model_calls"]["total"], 8)
        self.assertNotIn("resume", " ".join(r_info["next"]["commands"]))
        self.assertEqual(f_info["stop_code"], "call_limit")

    # ---- Defect-detecting (RED) tests ----

    def test_gemini_no_subscription_yes_save_warns_explicitly_and_blocks_calls(self):
        root = _make_repo(self.parent, "rabattlab")
        for provider_arg, answers in (
            (None, ["gemini", "n", "y", "terminal"]),
            ("gemini", ["n", "y", "terminal"]),
        ):
            with self.subTest(provider_arg=provider_arg):
                (root / onboarding.LOCAL_FILE).unlink(missing_ok=True)
                code, said, prompts = self._run_setup(root, answers, provider=provider_arg)
                self.assertEqual(code, 1, said)
                self.assertIn("Save Gemini roles without subscription permission?", "\n".join(prompts))
                self.assertIn("Gemini calls through Verrun will stay blocked until you give permission.", said)
                self.assertIn("rabattlab", said)
                self.assertIn(".verrun/verrun.local.toml", said)
                self.assertNotIn("checked billing", said.lower())
                self.assertNotIn("verified billing", said.lower())
                saved = load_config(root / ".verrun/verrun.toml")
                self.assertFalse(saved["verrun"].get("subscription_confirmed", False))
                self.assertEqual({r["provider"] for r in saved["roles"].values()}, {"gemini"})
                with self.assertRaisesRegex(Blocked, "subscription"):
                    Providers(saved, subscription=False).ready(profile(saved, "refiner"), root)

    def warp_setup(self, root, answers, **options):
        machine = _synthetic_machine(providers=("codex", "claude", "gemini"), local_present=True)
        return self._run_setup(root, answers, machine=machine, **options)

    def test_back_at_claude_question_corrects_subscription_before_any_save(self):
        root = _make_repo(self.parent, "back-early")
        code, said, prompts = self.warp_setup(root, ["", "", "b", "y", "y", "y", "1"],
                                              local_text=onboarding.starter_text(root))
        flat = " ".join(said.split())
        self.assertEqual(code, 0, said)
        self.assertLess(flat.index("b returns to the subscription question"), flat.index("Allow Verrun"))
        self.assertEqual(sum("Use your existing subscriptions" in p for p in prompts), 2)
        self.assertEqual(flat.count("Proposed changes"), 1)
        saved = load_config(root / ".verrun/verrun.toml")["verrun"]
        self.assertTrue(saved["subscription_confirmed"] and saved["claude_authorized"])

    def test_saved_partial_setup_explains_the_exact_next_answers(self):
        root = _make_repo(self.parent, "partial")
        code, said, _ = self.warp_setup(root, ["", "", "y", "y", "1"],
                                       local_text=onboarding.starter_text(root))
        flat = " ".join(said.split())
        self.assertEqual(code, 1)
        self.assertIn("Save with cloud calls blocked?", flat)
        self.assertIn("Claude is already authorized", flat)
        self.assertIn("press Enter to keep it", flat)
        saved = load_config(root / ".verrun/verrun.toml")["verrun"]
        self.assertFalse(saved["subscription_confirmed"])
        self.assertTrue(saved["claude_authorized"])

    def test_enter_through_setup_explains_which_permissions_are_missing(self):
        root = _make_repo(self.parent, "enter")
        starter = onboarding.starter_text(root)
        code, said, _ = self.warp_setup(root, ["", "", "", "1"], local_text=starter)
        self.assertEqual(code, 1)
        flat = " ".join(said.split())
        self.assertIn("No personal settings are needed for these roles", flat)
        self.assertIn("Cloud calls still need permission", flat)
        self.assertIn("Claude also needs a separate yes", flat)
        self.assertEqual((root / onboarding.LOCAL_FILE).read_text(), starter)

    def test_warp_enter_then_claude_yes_can_be_corrected_before_saving(self):
        root = _make_repo(self.parent, "backend")
        starter = onboarding.starter_text(root)
        choices = ["", "", "y", "b", "y", "y", "y", "3"]
        code, said, prompts = self.warp_setup(root, choices, local_text=starter)
        flat = " ".join(said.split())
        self.assertEqual(code, 0, said)
        self.assertLess(flat.index("Cloud calls are blocked"), flat.index("Allow Verrun to use your Claude"))
        self.assertIn("Claude permission alone cannot enable them", flat)
        self.assertIn("b goes back to permissions", flat)
        self.assertEqual(sum("Providers to use" in p for p in prompts), 1)
        self.assertEqual(sum("Use your existing subscriptions" in p for p in prompts), 2)
        self.assertEqual(flat.count("Proposed changes"), 2)
        saved = load_config(root / ".verrun/verrun.toml")
        self.assertTrue(saved["verrun"]["subscription_confirmed"])
        self.assertTrue(saved["verrun"]["claude_authorized"])
        self.assertEqual(saved["display"]["diff_viewer"], "vscode")

    def test_saving_after_enter_then_claude_yes_does_not_grant_subscription(self):
        root = _make_repo(self.parent, "decline")
        code, said, _ = self.warp_setup(root, ["", "", "y", "y", "3"], local_text=onboarding.starter_text(root))
        self.assertEqual(code, 1)
        self.assertIn("Cloud calls are blocked", " ".join(said.split()))
        saved = load_config(root / ".verrun/verrun.toml")
        self.assertFalse(saved["verrun"]["subscription_confirmed"])
        self.assertTrue(saved["verrun"]["claude_authorized"])
        self.assertEqual(saved["display"]["diff_viewer"], "vscode")
        code, said, prompts = self.warp_setup(root, ["y", ""])
        self.assertEqual(code, 0, said)
        self.assertIn("Revoke", prompts[-1])
        self.assertIn("Enter keeps your Claude permission", " ".join(said.split()))
        saved = load_config(root / ".verrun/verrun.toml")
        self.assertTrue(saved["verrun"]["subscription_confirmed"])
        self.assertTrue(saved["verrun"]["claude_authorized"])
        self.assertEqual(saved["display"]["diff_viewer"], "vscode")

    def test_back_discards_unsaved_answers_and_keeps_the_provider(self):
        root = _make_repo(self.parent, "restart")
        code, said, prompts = self.warp_setup(root, ["n", "y", "back", "y", "n", "y", ""], provider="claude")
        self.assertEqual(code, 1)
        saved = load_config(root / ".verrun/verrun.toml")
        self.assertTrue(saved["verrun"]["subscription_confirmed"])
        self.assertFalse(saved["verrun"].get("claude_authorized", False))
        self.assertEqual({r["provider"] for r in saved["roles"].values()}, {"claude"})
        self.assertIn("without Claude permission", " ".join(said.split()))

    def test_back_and_abort_do_not_overwrite_the_starter(self):
        root = _make_repo(self.parent, "abort")
        starter = onboarding.starter_text(root)
        code, said, _ = self.warp_setup(root, ["", "", "y", "b", "y", "y", ""], local_text=starter)
        self.assertEqual(code, 1)
        self.assertIn("Setup aborted", said)
        self.assertEqual((root / onboarding.LOCAL_FILE).read_text(), starter)

    def test_full_consent_save_matrix_and_interruption_safety(self):
        # y/y, y/n, n/y, n/n, Enter/Enter on Gemini first-time setup
        cases = (
            (["gemini", "y", "y", "terminal"], 0, True, True),
            (["gemini", "y", "n"], 1, False, None),
            (["gemini", "n", "y", "terminal"], 1, True, False),
            (["gemini", "n", "n"], 1, False, None),
            (["gemini", "", ""], 1, False, None),
        )
        for idx, (answers, expected_code, should_exist, sub_val) in enumerate(cases):
            with self.subTest(answers=answers):
                root = _make_repo(self.parent, f"matrix-{idx}")
                code, said, _ = self._run_setup(root, answers)
                self.assertEqual(code, expected_code, said)
                local = root / onboarding.LOCAL_FILE
                self.assertEqual(local.is_file(), should_exist)
                if should_exist:
                    self.assertEqual(load_config(root / ".verrun/verrun.toml")["verrun"].get("subscription_confirmed", False), sub_val)

        # EOF and Ctrl-C during save question preserve original file bytes & permissions.
        for exc in (EOFError(), KeyboardInterrupt()):
            with self.subTest(exc=type(exc).__name__):
                root = _make_repo(self.parent, f"exc-{type(exc).__name__}")
                initial = '# keep\n[verrun]\nsubscription_confirmed = false\n'
                local = root / onboarding.LOCAL_FILE
                local.write_text(initial)
                local.chmod(0o640)
                with self.assertRaises(type(exc)):
                    self._run_setup(root, ["n", exc], provider="gemini", local_text=initial, mode=0o640)
                self.assertEqual(local.read_bytes(), initial.encode())
                self.assertEqual(local.stat().st_mode & 0o777, 0o640)

        # Claude-specific authorization: subscription y, Claude n, save y -> warns Claude blocked!
        root_claude = _make_repo(self.parent, "claudelab")
        code, said, prompts = self._run_setup(
            root_claude, ["claude", "y", "n", "y", "terminal"],
            machine=_synthetic_machine(providers=("claude",)),
        )
        self.assertEqual(code, 1, said)
        self.assertIn("Claude", "\n".join(prompts[-2:]))
        self.assertIn("Claude calls through Verrun will stay blocked", said)

        # Revocation on existing settings warns before saving.
        root_rev = _make_repo(self.parent, "revokelab")
        granted = '[verrun]\nsubscription_confirmed = true\n[roles.refiner]\nprovider = "gemini"\nmodel = "gemini-4-carbon-medium"\n[display]\ndiff_viewer = "terminal"\n'
        code, said, _ = self._run_setup(root_rev, ["y"], local_text=granted)
        self.assertEqual(code, 1, said)
        self.assertIn("will stay blocked", said)
        self.assertFalse(load_config(root_rev / ".verrun/verrun.toml")["verrun"]["subscription_confirmed"])

        # Missing terminal (ask=None) changes nothing.
        root_notty = _make_repo(self.parent, "nottylab")
        code, _, _ = self._run_setup(root_notty, None)
        self.assertEqual(code, 1)
        self.assertFalse((root_notty / onboarding.LOCAL_FILE).exists())

        # Concurrent modification while prompt is open raises Blocked and preserves external edit.
        root_race = _make_repo(self.parent, "racelab")
        before = '# v1\n[verrun]\nsubscription_confirmed = false\n'
        local = root_race / onboarding.LOCAL_FILE
        local.write_text(before)
        with self.assertRaisesRegex(Blocked, "changed while this command ran"):
            def racing_ask(q):
                if "Save " in q or "Write " in q:
                    local.write_text(before + "# external edit\n")
                    return "y"
                return "n"
            cfg = load_config(root_race / ".verrun/verrun.toml")
            with patch.object(onboarding, "survey", return_value=_synthetic_machine(local_present=True)):
                onboarding.setup(root_race, cfg, provider="gemini", ask=racing_ask,
                                 which=lambda n: None if n == "brew" else f"/bin/{n}", out=lambda *_: None)
        self.assertTrue(local.read_text().endswith("# external edit\n"))

    def test_shared_settings_changed_during_confirmation_leave_consent_untouched(self):
        root = _make_repo(self.parent, "shared-race")
        shared = root / ".verrun/verrun.toml"
        local = root / onboarding.LOCAL_FILE
        before = '[verrun]\nsubscription_confirmed = false\n'
        local.write_text(before)

        def answer(question):
            if "Write " in question or "Save " in question:
                shared.write_text(shared.read_text().replace('project = "calc"', 'project = "other"'))
            return "y"

        with patch.object(onboarding, "survey", return_value=_synthetic_machine(local_present=True)):
            with self.assertRaisesRegex(Blocked, "changed while this command ran"):
                onboarding.setup(root, load_config(shared), provider="gemini", ask=answer,
                                 which=lambda _: None, out=lambda *_: None)
        self.assertEqual(local.read_text(), before)
        self.assertIn('project = "other"', shared.read_text())

    def test_narrow_warp_terminal_widths_40_80_120_colour_and_plain(self):
        for cols in (40, 80, 120):
            for colour in (False, True):
                with self.subTest(cols=cols, colour=colour):
                    root = _make_repo(self.parent, f"warp-{cols}-{int(colour)}")
                    code, said, _ = self._run_setup(
                        root, ["gemini", "n", "y", "terminal"],
                        cols=cols, colour=colour,
                    )
                    self.assertEqual(code, 1)
                    plain_text = said if not colour else __import__("re").sub(r"\x1b\[[0-9;]*m", "", said)
                    over = [
                        (i, ui.visible_length(line), line)
                        for i, line in enumerate(plain_text.splitlines(), 1)
                        if ui.visible_length(line) > cols
                    ]
                    self.assertEqual(over, [], f"Lines overflow {cols} columns: {over[:5]}")
                    flat = " ".join(plain_text.split())
                    self.assertIn(f"warp-{cols}-{int(colour)}", flat)
                    self.assertIn(".verrun/verrun.local.toml", flat)
                    self.assertIn("Gemini calls through Verrun will stay blocked until you give permission.", flat)
                    self.assertIn("Save Gemini roles without subscription permission?", flat)


if __name__ == "__main__":
    unittest.main()
